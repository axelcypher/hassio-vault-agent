"""Tests of the add-on scripts without Docker: what happens to the files in /config,
to the secrets in Vault and to Home Assistant, above all when something goes wrong.

    sudo python3 -m unittest discover -s tests

The scripts run unchanged under their real path, but in a private mount namespace in
which only a temporary folder is writable and /etc/hosts is a copy. The vault command
(fake_vault.py) and sleep are fakes, the Supervisor is a small server on 127.0.0.1;
bash, jq, yq and curl are real. Needs Linux and root (or user namespaces) and yq by
Mike Farah, like in the image. tests/e2e.sh covers the image and the real Vault.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "vault_agent/rootfs/usr"
UNSHARE = ["unshare", "--mount", "--pid", "--fork", "--kill-child"] + (["--map-root-user"] if os.geteuid() else [])
SANDBOX = """
mount --bind "$BOX" "$BOX" &&
mount -t overlay overlay -o "lowerdir=$BOX/usr/lib:/usr/lib" /usr/lib &&
mount --bind "$BOX/hosts" /etc/hosts &&
mount -o remount,bind,ro / || exit 99
"$@"
"""
# No test waits. The action loop (sleep 5) gets $LOOP_ROUNDS rounds, the start script
# $AGENT_RUNS runs of Vault Agent; 0 = the caller hangs until the test is over.
SLEEP = """#!/bin/sh
echo "$1" >> "$BOX/sleeps"
rounds="$AGENT_RUNS"; [ "$1" = 5 ] && rounds="$LOOP_ROUNDS"
[ "$rounds" = 0 ] && exec /bin/sleep infinity
if [ "$1" = 5 ]; then
    [ "$(grep -cx 5 "$BOX/sleeps")" -le "$rounds" ] || kill "$PPID"
else
    [ "$(grep -cvx 5 "$BOX/sleeps")" -lt "$rounds" ]
fi
"""
HAND_WRITTEN = "# hand written\nmqtt_password: 'gäa $HOME \"x\"'   # broker\n\npin: 98765\n"
SAME_VALUES = '"pin": 98765\n"mqtt_password": "gäa $HOME \\"x\\""\n'
NEW_PASSWORD = '"mqtt_password": "n3w-passw0rd"\n"pin": 98765\n'
RESTART = ["/core/check", "/core/restart"]
JANUARY_2020 = 1577836800


def setUpModule():
    if not sys.platform.startswith("linux"):
        raise unittest.SkipTest("the scripts run on Linux only")
    for tool in ("bash", "jq", "curl", "yq", "unshare"):
        if not shutil.which(tool):
            raise RuntimeError(f"{tool} is missing")
    version = subprocess.run(["yq", "--version"], capture_output=True, text=True).stdout
    if "mikefarah" not in version:
        raise RuntimeError(f"needs yq v4 by Mike Farah (yq-go in the image), found: {version.strip()}")
    if subprocess.run([*UNSHARE, "true"]).returncode:
        raise RuntimeError("needs root (sudo) or user namespaces")


class Supervisor(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self.server.requests.append((self.path, body, self.headers.get("Authorization")))
        status, answer = self.server.answers.get(self.path, (200, '{"result": "ok", "data": {}}'))
        self.send_response(status)
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer.encode())
        if self.path == "/core/restart":
            self.server.restarted.set()

    def log_message(self, *args):
        pass


class AddonTest(unittest.TestCase):
    def setUp(self):
        self.box = Path(tempfile.mkdtemp(prefix="vault-agent-test-"))
        self.addCleanup(shutil.rmtree, self.box)
        self.config, self.data = self.box / "config", self.box / "data"
        for folder in ("bin", "config", "data", "tmp", "usr/lib/vault-agent"):
            (self.box / folder).mkdir(parents=True)
        for script in (SCRIPTS / "lib/vault-agent").iterdir():
            self.install(f"usr/lib/vault-agent/{script.name}", script.read_text())
        self.install("bin/vault", (REPO / "tests/fake_vault.py").read_text())
        self.install("bin/sleep", SLEEP)
        (self.box / "hosts").write_text("127.0.0.1 localhost\n")

        self.supervisor = ThreadingHTTPServer(("127.0.0.1", 0), Supervisor)
        self.supervisor.requests, self.supervisor.answers = [], {}
        self.supervisor.restarted = threading.Event()
        self.addCleanup(self.supervisor.server_close)
        self.addCleanup(self.supervisor.shutdown)
        threading.Thread(target=self.supervisor.serve_forever, args=(0.01,), daemon=True).start()

        defaults = subprocess.run(["yq", "-o=json", ".options", REPO / "vault_agent/config.yaml"],
                                  capture_output=True, check=True).stdout
        self.options = {**json.loads(defaults), "vault_addr": "http://127.0.0.1:8200",
                        "role_id": "the-role-id", "secret_id": "the-secret-id"}

    def install(self, name, text):
        (self.box / name).write_text(text)
        (self.box / name).chmod(0o755)

    def environment(self, agent_runs=1, loop_rounds=0, debounce=0):
        return {
            "PATH": f"{self.box}/bin:{os.environ['PATH']}", "HOME": str(self.box), "TMPDIR": f"{self.box}/tmp",
            "LANG": "C.UTF-8", "TZ": os.environ.get("TZ", "Europe/Berlin"), "BOX": str(self.box),
            "AGENT_RUNS": str(agent_runs), "LOOP_ROUNDS": str(loop_rounds), "VA_DEBOUNCE": str(debounce),
            "VA_DATA_DIR": str(self.data), "VA_HA_CONFIG_DIR": str(self.config), "VA_RUN_DIR": f"{self.box}/run",
            "VA_SUPERVISOR_URL": f"http://127.0.0.1:{self.supervisor.server_port}", "SUPERVISOR_TOKEN": "the-supervisor-token",
        }

    def run_script(self, script, **environment):
        result = subprocess.run([*UNSHARE, "sh", "-c", SANDBOX, "sh", "bash", str(script)], timeout=120, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.environment(**environment))
        self.assertNotEqual(result.returncode, 99, result.stdout)
        return result.stdout

    def start(self, *rounds, agent_runs=1, **options):
        """Starts the add-on once and returns its log. A round is what Vault Agent renders one after the
        other: one text per template (secrets.yaml first), None = Vault has no answer for this template."""
        (self.data / "options.json").write_text(json.dumps({**self.options, **options}))
        (self.box / "rounds.json").write_text(json.dumps(rounds))
        return self.run_script(SCRIPTS / "bin/vault-agent-run", agent_runs=agent_runs)

    def loop(self, rounds=3, debounce=0):
        """Lets the action loop look for changes a few times, returns its log and the paths called at the Supervisor."""
        self.supervisor.requests.clear()
        (self.box / "sleeps").unlink(missing_ok=True)
        log = self.run_script("/usr/lib/vault-agent/action-loop.sh", loop_rounds=rounds, debounce=debounce)
        self.assertEqual((self.box / "sleeps").read_text().split(), ["5"] * (rounds + 1), "the loop must not end by itself")
        return log, [path for path, *_ in self.supervisor.requests]

    def live(self, name, text=None):
        if text is not None:
            (self.config / name).write_bytes(text.encode())
        return (self.config / name).read_bytes().decode()

    def copies(self):
        """The copies of replaced files, oldest first."""
        return sorted(f for f in (self.data / "backups").rglob("*") if f.is_file())

    def vault_calls(self):
        file = self.box / "vault-calls"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def assert_untouched(self, name, text):
        self.assertEqual(self.live(name), text)
        self.assertEqual(self.copies(), [])
        self.assertEqual(self.loop()[1], [], "Home Assistant must be left alone")


class SecretsYaml(AddonTest):
    def test_same_values_leave_a_hand_written_file_alone(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        before = (self.config / "secrets.yaml").stat()
        log = self.start([SAME_VALUES], secrets_yaml=True)
        self.assertIn("secrets.yaml: unchanged", log)
        self.assert_untouched("secrets.yaml", HAND_WRITTEN)
        after = (self.config / "secrets.yaml").stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_changed_value_replaces_the_file_keeps_a_copy_and_restarts_once(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        log = self.start([SAME_VALUES], [NEW_PASSWORD], [NEW_PASSWORD], secrets_yaml=True)
        self.assertEqual(self.live("secrets.yaml"), NEW_PASSWORD)
        self.assertEqual([c.read_text() for c in self.copies()], [HAND_WRITTEN])
        self.assertEqual(self.loop()[1], RESTART)
        self.assertEqual(self.loop()[1], [], "one change, one restart")
        self.assertEqual([f.name for f in self.config.iterdir()], ["secrets.yaml"], "nothing else lands in /config")
        for file in (self.config / "secrets.yaml", self.data / "rendered/secrets", *self.copies()):
            self.assertEqual(file.stat().st_mode & 0o777, 0o600, file)
        for folder in (self.data / "backups", self.data / "rendered", self.box / "run"):
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700, folder)
        for value in ("n3w-passw0rd", "gäa", "98765"):
            self.assertNotIn(value, log)

    def test_vault_without_an_answer_changes_nothing(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        self.start([None], [None], secrets_yaml=True, agent_runs=3)
        self.assertEqual(len(self.vault_calls()), 3, "the agent is started again when it stops")
        self.assert_untouched("secrets.yaml", HAND_WRITTEN)

    def test_key_missing_in_vault_keeps_the_file_and_names_only_the_key(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        log = self.start(['"mqtt_password": "n3w-passw0rd"\n'], secrets_yaml=True)
        self.assertIn("Vault is missing keys that the live file has: pin", log)
        self.assertNotIn("98765", log)
        self.assertNotIn("n3w-passw0rd", log)
        self.assert_untouched("secrets.yaml", HAND_WRITTEN)

    def test_key_may_disappear_when_the_option_allows_it(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        self.start(['"pin": 98765\n'], secrets_yaml=True, allow_key_removal=True)
        self.assertEqual(self.live("secrets.yaml"), '"pin": 98765\n')
        self.assertEqual([c.read_text() for c in self.copies()], [HAND_WRITTEN])

    def test_empty_or_broken_result_never_replaces_the_file(self):
        for text in ("", "# only the header\n", "just text\n", "- a\n- b\n", '"pin": [98765\n', '"mqtt_password": "cut o'):
            with self.subTest(text):
                self.live("secrets.yaml", HAND_WRITTEN)
                log = self.start([text], secrets_yaml=True, allow_key_removal=True)
                self.assertIn("live file kept", log)
                self.assert_untouched("secrets.yaml", HAND_WRITTEN)

    def test_extra_secret_without_a_value_keeps_the_file(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        extra = [{"name": "ntfy_token", "path": "/server/ntfy", "key": "TOKEN"}, {"name": "google", "path": "google", "key": "id"}]
        log = self.start([NEW_PASSWORD + '"ntfy_token": null\n"google": "x"\n'], secrets_yaml=True, extra_secrets=extra)
        self.assertIn("extra_secrets without value in Vault: ntfy_token.", log)
        self.assert_untouched("secrets.yaml", HAND_WRITTEN)
        self.start([NEW_PASSWORD + '"ntfy_token": "t"\n"google": "x"\n'], secrets_yaml=True, extra_secrets=extra)
        self.assertIn('"ntfy_token": "t"', self.live("secrets.yaml"))

    @unittest.expectedFailure
    def test_unreadable_file_is_not_replaced_when_keys_are_missing(self):
        """BUG HA-8: a typo in the live secrets.yaml switches off the protection against missing keys."""
        self.live("secrets.yaml", HAND_WRITTEN + "added_by_hand: @typo\n")
        self.start(['"mqtt_password": "n3w-passw0rd"\n'], secrets_yaml=True)
        self.assertIn("pin: 98765", self.live("secrets.yaml"))


class ExtraFiles(AddonTest):
    ACCOUNT = '{\n  "client_email": "ha@example.test",\n  "private_key": "-----BEGIN-----\\nXYZ\\n"\n}\n'

    def test_files_are_created_with_their_folders(self):
        pem = "-----BEGIN KEY-----\r\n$HOME `id` \\n \"ä\"\r\n-----END KEY-----\n\n"
        self.start([self.ACCOUNT, pem], files=[
            {"path": "google", "destination": "google/dienst konto ü.json"},
            {"path": "/server/tls", "key": "key", "destination": "ssl/ha.pem"}])
        self.assertEqual(json.loads(self.live("google/dienst konto ü.json"))["private_key"], "-----BEGIN-----\nXYZ\n")
        self.assertEqual(self.live("ssl/ha.pem"), pem)
        self.assertEqual((self.config / "ssl/ha.pem").stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.box / "vault-paths").read_text().split(), ["kv/data/homeassistant/google", "kv/data/server/tls"])
        self.assertEqual(self.loop()[1], RESTART, "two files, one restart")

    def test_empty_or_broken_json_never_replaces_the_file(self):
        for text in ("", "null\n", '{"client_email": "ha@'):
            with self.subTest(text):
                self.live("account.json", self.ACCOUNT)
                self.assertIn("live file kept", self.start([text], files=[{"path": "google", "destination": "account.json"}]))
                self.assert_untouched("account.json", self.ACCOUNT)

    def test_same_content_in_another_format_is_not_a_change(self):
        self.live("account.json", json.dumps(dict(reversed(json.loads(self.ACCOUNT).items()))))
        self.live("ha.pem", "KEY\n")
        log = self.start([self.ACCOUNT, "KEY\n"], files=[{"path": "google", "destination": "account.json"},
                                                         {"path": "tls", "key": "key", "destination": "ha.pem"}])
        self.assertEqual(log.count(": unchanged"), 2)
        self.assert_untouched("ha.pem", "KEY\n")

    @unittest.expectedFailure
    def test_missing_or_empty_field_never_replaces_a_raw_file(self):
        """BUG HA-1: a field missing in Vault replaces the file with the text "<no value>", an empty one with nothing."""
        for text in ("<no value>\n", "\n"):
            with self.subTest(text):
                self.live("ha.pem", "GOOD KEY\n")
                self.start([text], files=[{"path": "tls", "key": "key", "destination": "ha.pem"}])
                self.assertEqual(self.live("ha.pem"), "GOOD KEY\n")

    @unittest.expectedFailure
    def test_secret_without_fields_never_replaces_a_json_file(self):
        """BUG HA-1: an empty secret in Vault replaces the file with "{}"."""
        self.live("account.json", self.ACCOUNT)
        self.start(["{}\n"], files=[{"path": "google", "destination": "account.json"}])
        self.assertEqual(self.live("account.json"), self.ACCOUNT)

    def test_destinations_outside_of_config_are_refused(self):
        outside = self.box / "outside.json"
        bad = [str(outside), "../outside.json", "sub/../../outside.json", "..", "", "secrets.yaml"]
        self.live("secrets.yaml", HAND_WRITTEN)
        log = self.start(['{"good": true}\n', '{"bad": true}\n'],
                         files=[{"path": "x", "destination": d} for d in bad] + [{"path": "good", "destination": "good.json"}])
        self.assertEqual(log.count("[ERROR] files["), len(bad))
        self.assertFalse(outside.exists())
        self.assertEqual(self.live("secrets.yaml"), HAND_WRITTEN)
        self.assertEqual(self.live("good.json"), '{"good": true}\n', "the valid entry behind them still works")
        self.assertEqual(sorted(f.name for f in self.config.iterdir()), ["good.json", "secrets.yaml"])


class Failures(AddonTest):
    BIG = '"mqtt_password": "%s"\n"pin": 98765\n' % ("x" * 4000)

    def test_full_disk_keeps_the_file(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        log = self.start([self.BIG, "DISK FULL"], secrets_yaml=True)
        self.assertNotIn("updated from Vault", log)
        self.assertEqual(self.live("secrets.yaml"), HAND_WRITTEN)
        self.assertEqual(self.loop()[1], [])
        for file in self.config.iterdir():
            if file.name != "secrets.yaml":
                self.assertEqual(file.stat().st_mode & 0o077, 0, "a leftover must not be readable by others")

    def test_next_start_repeats_a_deployment_that_failed(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        self.start([self.BIG, "DISK FULL"], secrets_yaml=True)
        self.start([self.BIG], secrets_yaml=True)
        self.assertEqual(self.live("secrets.yaml"), self.BIG)
        self.assertEqual([f.name for f in self.config.iterdir()], ["secrets.yaml"], "the half-written file is gone")
        self.assertEqual(self.loop()[1], RESTART)

    @unittest.expectedFailure
    def test_failed_deployment_is_repeated_while_the_addon_runs(self):
        """BUG HA-5: a change whose deployment failed once stays undeployed until the next change or start."""
        self.live("secrets.yaml", HAND_WRITTEN)
        self.start([self.BIG, "DISK FULL"], [self.BIG], [self.BIG], secrets_yaml=True)
        self.assertEqual(self.live("secrets.yaml"), self.BIG)

    def fill_copies(self):
        """Ten older copies, one per day, as ten earlier changes leave them behind."""
        self.live("secrets.yaml", HAND_WRITTEN)
        self.start([NEW_PASSWORD], secrets_yaml=True)
        first = self.copies()[0]
        for day in range(1, 11):
            copy = first.with_name(f"202001{day:02}-120000")
            copy.write_text(f"pin: {day}\n")
            os.utime(copy, (JANUARY_2020 + day * 86400,) * 2)
        first.unlink()

    def test_only_the_ten_newest_copies_are_kept(self):
        self.fill_copies()
        self.start([SAME_VALUES], secrets_yaml=True)
        texts = [c.read_text() for c in self.copies()]
        self.assertEqual(texts, [f"pin: {day}\n" for day in range(2, 11)] + [NEW_PASSWORD])

    @unittest.expectedFailure
    def test_copy_of_a_restored_file_is_kept(self):
        """BUG HA-6: the copy is deleted at once when the replaced file has an older date than ten other copies."""
        self.fill_copies()
        self.live("secrets.yaml", "mqtt_password: restored\npin: 1\n")
        os.utime(self.config / "secrets.yaml", (JANUARY_2020,) * 2)
        self.start([NEW_PASSWORD], secrets_yaml=True)
        self.assertIn("mqtt_password: restored\npin: 1\n", [c.read_text() for c in self.copies()])


class Start(AddonTest):
    def test_without_credentials_nothing_is_rendered(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        for name in ("vault_addr", "role_id", "secret_id"):
            with self.subTest(name):
                self.assertIn("must be set", self.start([NEW_PASSWORD], secrets_yaml=True, import_token="t", **{name: ""}))
                self.assertEqual(self.vault_calls(), [])
                self.assert_untouched("secrets.yaml", HAND_WRITTEN)

    def test_nothing_is_managed_by_default(self):
        self.live("secrets.yaml", HAND_WRITTEN)
        self.assertIn("nothing to render", self.start([NEW_PASSWORD]))
        self.assertEqual(self.vault_calls(), [])
        self.assert_untouched("secrets.yaml", HAND_WRITTEN)

    def test_credentials_stay_private(self):
        log = self.start([NEW_PASSWORD], secrets_yaml=True)
        everything = log + json.dumps(self.vault_calls())
        self.assertNotIn("the-secret-id", everything)
        self.assertNotIn("the-role-id", everything)
        holders = [f for f in (self.box / "run").rglob("*") if f.is_file() and "the-secret-id" in f.read_text()]
        self.assertEqual([f.stat().st_mode & 0o777 for f in holders], [0o600])

    def test_certificate_check_is_only_off_on_request(self):
        for skip in (False, True):
            with self.subTest(skip):
                (self.box / "vault-calls").unlink(missing_ok=True)
                self.start(secrets_yaml=True, tls_skip_verify=skip)
                self.assertEqual([c["skip_verify"] for c in self.vault_calls()], ["true" if skip else None])
                self.assertRegex((self.box / "run/agent.hcl").read_text(), rf"tls_skip_verify\s*= {str(skip).lower()}\n")

    def test_host_entries_are_added_once(self):
        for _ in range(2):
            self.start(hosts=["192.0.2.10 vault.example.test"])
        self.assertEqual((self.box / "hosts").read_text(), "127.0.0.1 localhost\n192.0.2.10 vault.example.test\n")


class RestartOfHomeAssistant(AddonTest):
    REFUSED = (400, '{"result": "error", "message": "another job is running"}')
    changes = 0

    def change(self, **options):
        self.changes += 1
        self.start([f'{{"n": {self.changes}}}\n'], files=[{"path": "x", "destination": "x.json"}], **options)

    def test_start_script_runs_the_action_loop(self):
        (self.data / "options.json").write_text(json.dumps({**self.options, "files": [{"path": "x", "destination": "x.json"}]}))
        (self.box / "rounds.json").write_text('[["{\\"a\\": 1}"]]')
        addon = subprocess.Popen([*UNSHARE, "sh", "-c", SANDBOX, "sh", "bash", str(SCRIPTS / "bin/vault-agent-run")],
                                 stdout=subprocess.DEVNULL, env=self.environment(agent_runs=0, loop_rounds=100000))
        try:
            self.assertTrue(self.supervisor.restarted.wait(60), "no restart after a change")
        finally:
            addon.kill()
            addon.wait()

    def test_waits_until_no_further_change_arrives(self):
        self.change()
        self.assertEqual(self.loop(debounce=3600)[1], [])
        self.assertEqual(self.loop()[1], RESTART)
        self.assertEqual({token for *_, token in self.supervisor.requests}, {"Bearer the-supervisor-token"})

    def test_no_restart_when_the_config_check_does_not_pass(self):
        for answer in ((400, '{"result": "error", "message": "Invalid config for [mqtt]: got \'n3w-passw0rd\'"}'),
                       (502, "<html>Bad Gateway</html>"), (200, "")):
            with self.subTest(answer):
                self.supervisor.answers["/core/check"] = answer
                self.change()
                log, calls = self.loop()
                self.assertEqual(set(calls), {"/core/check"})
                self.assertIn("config check failed, no restart/reload", log)
                self.assertNotIn("n3w-passw0rd", log)

    def test_loop_survives_a_supervisor_that_is_not_there(self):
        self.change()
        port, self.supervisor.server_port = self.supervisor.server_port, 1
        self.assertIn("config check failed", self.loop()[0])
        self.supervisor.server_port = port
        self.change()
        self.assertEqual(self.loop()[1], RESTART)

    def test_reload_or_nothing_instead_of_a_restart(self):
        self.change(on_change="reload")
        self.assertEqual(self.loop()[1], ["/core/check", "/core/api/services/homeassistant/reload_all"])
        self.change(on_change="none")
        self.assertEqual(self.loop()[1], [])

    def test_refused_restart_is_reported(self):
        """The Supervisor refuses the restart (HTTP 400)."""
        self.supervisor.answers["/core/restart"] = self.REFUSED
        self.change()
        self.assertIn("[ERROR]", self.loop()[0])

    def test_failed_check_or_restart_is_made_up_for(self):
        """Also across a restart of the add-on: every loop() is a new process."""
        for path in RESTART:
            with self.subTest(path):
                self.supervisor.answers = {path: self.REFUSED}
                self.change()
                self.loop()
                self.supervisor.answers = {}
                self.assertEqual(self.loop()[1], RESTART)

    def test_waits_before_the_next_attempt(self):
        """A lasting problem does not call the Supervisor every 5 seconds."""
        for path, calls in ((RESTART[0], RESTART[:1]), (RESTART[1], RESTART)):
            with self.subTest(path):
                self.supervisor.answers = {path: self.REFUSED}
                self.change()
                log, called = self.loop(rounds=6)
                self.assertEqual(called, calls)
                self.assertIn("next attempt in 5 minutes", log)

    @unittest.expectedFailure
    def test_config_check_can_be_switched_off(self):
        """BUG HA-4: check_config: false has no effect, a failing check still prevents the restart."""
        self.supervisor.answers["/core/check"] = (400, '{"result": "error", "message": "Invalid config"}')
        self.change(check_config=False)
        self.assertEqual(self.loop()[1], ["/core/restart"])


class Import(AddonTest):
    PATH = "kv/data/homeassistant/secrets"
    TOKEN = "hvs.import-token"

    def run_import(self, secrets_yaml=None, vault=None, **problem):
        """Starts the add-on with import_token; vault is the content of the secret (version 3) before the start."""
        if secrets_yaml is not None:
            self.live("secrets.yaml", secrets_yaml)
        if vault is not None:
            (self.box / "kv.json").write_text(json.dumps({self.PATH: {"version": 3, "data": vault}}))
        (self.box / "vault-problem.json").write_text(json.dumps(problem))
        log = self.start(import_token=self.TOKEN)
        self.assertNotIn(self.TOKEN, log + json.dumps(self.vault_calls()))
        self.assertEqual(list((self.box / "tmp").iterdir()), [], "no secrets left in temporary files")
        if secrets_yaml is not None:
            self.assertEqual(self.live("secrets.yaml"), secrets_yaml, "the import only reads secrets.yaml")
        return log

    def in_vault(self):
        return json.loads((self.box / "kv.json").read_text())[self.PATH]

    def test_adds_missing_keys_and_changes_nothing_else(self):
        log = self.run_import("mqtt: from-file\npin: 1234\nnew: 'n'\n", {"mqtt": "from-vault", "only_vault": {"a": 1}})
        self.assertEqual(self.in_vault(), {"version": 4, "data": {"mqtt": "from-vault", "only_vault": {"a": 1}, "pin": 1234, "new": "n"}})
        self.assertIn("import: added to kv/homeassistant/secrets: new, pin", log)

    def test_creates_the_secret_and_keeps_every_value_as_it_is(self):
        values = {"quotes": "a'b\"c", "dollar": "$HOME `id` $(id) %s \\n", "umlaut": "Grüße 🚿", "code": "0815", "number": 98765,
                  "yes": "yes", "empty": "", "key": "-----BEGIN-----\nabc\n-----END-----\n", "spaces": "  x  ", "with-dash.dot": "#no comment"}
        log = self.run_import(json.dumps(values, ensure_ascii=False).replace(', "', ',\n"'))
        self.assertEqual(self.in_vault(), {"version": 1, "data": values})
        for value in ("a'b", "Grüße", "0815", "98765", "BEGIN"):
            self.assertNotIn(value, log + json.dumps(self.vault_calls(), ensure_ascii=False))

    def test_windows_line_endings_and_block_text(self):
        self.run_import("# note\r\nmqtt: abc\r\nkey: |\r\n  line 1\r\n  line 2\r\n")
        self.assertEqual(self.in_vault()["data"], {"mqtt": "abc", "key": "line 1\nline 2\n"})

    def test_nothing_new_writes_nothing(self):
        self.run_import("mqtt: from-file\n", {"mqtt": "from-vault"})
        self.assertEqual(self.in_vault(), {"version": 3, "data": {"mqtt": "from-vault"}})

    def test_failing_vault_changes_nothing_and_the_addon_still_starts(self):
        denied = "Error making API request.\n\nCode: 403. Errors:\n\n* permission denied hvs.import-token\n"
        for problem in ({"get": denied}, {"get": 'Get "https://vault.example.test": connection refused\n'}, {"put": "Code: 403. Errors:\n"}):
            with self.subTest(problem):
                self.live("secrets.yaml", "mqtt: from-file\n")
                (self.box / "kv.json").write_text(json.dumps({self.PATH: {"version": 3, "data": {"pin": 1}}}))
                (self.box / "vault-problem.json").write_text(json.dumps(problem))
                log = self.start(['{"a": 1}\n'], import_token=self.TOKEN, files=[{"path": "x", "destination": "x.json"}])
                self.assertIn("Import of secrets.yaml failed", log)
                self.assertNotIn(self.TOKEN, log)
                self.assertEqual(self.in_vault(), {"version": 3, "data": {"pin": 1}})
                self.assertEqual(self.live("x.json"), '{"a": 1}\n')

    def test_change_made_by_somebody_else_at_the_same_time_is_not_overwritten(self):
        (self.box / "changed-meanwhile.json").write_text('{"mqtt": "rotated"}')
        self.assertIn("import: writing kv/homeassistant/secrets failed", self.run_import("pin: 1\n", {"mqtt": "old"}))
        self.assertEqual(self.in_vault(), {"version": 4, "data": {"mqtt": "rotated"}})

    def test_unreadable_secrets_yaml_is_not_imported(self):
        for text in ("a: [b\n", "- a\n- b\n", "just text\n", ""):
            with self.subTest(text):
                self.assertIn("could not be parsed", self.run_import(text, {"mqtt": "from-vault"}))
                self.assertEqual(self.in_vault()["version"], 3)

    def test_without_secrets_yaml_there_is_nothing_to_import(self):
        self.assertIn("nothing to import", self.run_import(vault={"mqtt": "from-vault"}))
        self.assertEqual(self.in_vault()["version"], 3)

    def test_token_is_removed_and_all_other_options_stay(self):
        self.options.update(base_path="haus/ha", files=[{"path": "x", "destination": "ä b.json"}])
        self.run_import("mqtt: x\n")
        self.assertIn("kv/data/haus/ha/secrets", (self.box / "kv.json").read_text())
        (path, body, _), = self.supervisor.requests
        self.assertEqual(path, "/addons/self/options")
        self.assertEqual(json.loads(body), {"options": self.options})

    def test_warning_when_the_token_cannot_be_removed(self):
        self.supervisor.answers["/addons/self/options"] = (400, '{"result": "error", "message": "not valid"}')
        self.assertIn("could not remove import_token", self.run_import("mqtt: x\n"))

    @unittest.expectedFailure
    def test_leading_zeros_survive(self):
        """BUG HA-3: 0815 without quotes is a text for Home Assistant, the import writes the number 815."""
        self.run_import("alarm_code: 0815\n")
        self.assertEqual(self.in_vault()["data"], {"alarm_code": "0815"})

    @unittest.expectedFailure
    def test_import_into_a_deleted_secret(self):
        """BUG HA-7: the import stops with a jq error when the latest version in Vault was deleted."""
        (self.box / "kv.json").write_text(json.dumps({self.PATH: {"version": 3, "data": None}}))
        self.run_import("mqtt: x\n")
        self.assertEqual(self.in_vault(), {"version": 4, "data": {"mqtt": "x"}})


if __name__ == "__main__":
    unittest.main()
