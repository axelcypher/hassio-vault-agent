#!/usr/bin/env python3
"""Stands in for the vault command in test_scripts.py.

`vault kv get|put` works on $BOX/kv.json and answers like the CLI of Vault 1.21.
`vault agent` reads the generated config and writes what $BOX/rounds.json says. Like
the real agent it runs a template's command only when the rendered file has changed.
"""
import json
import os
import re
import resource
import subprocess
import sys
from pathlib import Path

BOX = Path(os.environ["BOX"])


def load(name, default):
    file = BOX / name
    return json.loads(file.read_text()) if file.exists() else default


def fail(text):
    sys.stderr.write(text)
    sys.exit(2)


def kv(action, args):
    flags = dict(a.lstrip("-").split("=", 1) for a in args if a.startswith("-"))
    path, *source = [a for a in args if not a.startswith("-")]
    path = f"{flags['mount']}/data/{path}"
    store = load("kv.json", {})
    problem = load("vault-problem.json", {}).get(action)
    if problem:
        fail(problem)
    entry = store.get(path)
    if action == "get":
        if not entry:
            fail(f"No value found at {path}\n")
        print(json.dumps({"data": {"data": entry["data"], "metadata": {"version": entry["version"]}}}))
        if meanwhile := load("changed-meanwhile.json", None):  # somebody else writes after our read
            store[path] = {"version": entry["version"] + 1, "data": meanwhile}
            (BOX / "kv.json").write_text(json.dumps(store))
        return
    version = entry["version"] if entry else 0
    if "cas" in flags and int(flags["cas"]) != version:
        fail(f"Error writing data to {path}: Error making API request.\n\nCode: 400. Errors:\n\n"
             "* check-and-set parameter did not match the current version\n")
    store[path] = {"version": version + 1, "data": json.loads(Path(source[0].lstrip("@")).read_text())}
    (BOX / "kv.json").write_text(json.dumps(store))


def agent(config):
    blocks = re.findall(r"^template \{.*?^\}", Path(config).read_text(), re.S | re.M)
    templates = []
    for block in blocks:
        value = {k: json.loads(v) for k, v in re.findall(r'^\s*(source|destination|perms|command)\s*=\s*(["\[].*)$', block, re.M)}
        templates.append(value)
        with open(BOX / "vault-paths", "a") as paths:
            paths.write("".join(p + "\n" for p in re.findall(r'secret "([^"]+)"', Path(value["source"]).read_text())))
    rounds = load("rounds.json", [])
    (BOX / "rounds.json").write_text("[]")
    for texts in rounds:
        full_disk = texts[-1:] == ["DISK FULL"]
        for template, text in zip(templates, texts):
            target = Path(template["destination"])
            if text is None or (target.exists() and target.read_bytes() == text.encode()):
                continue
            target.write_bytes(text.encode())
            target.chmod(int(template["perms"], 8))
            # a full disk: no file can grow beyond 1 KiB, the write breaks off in the middle
            limit = (lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024))) if full_disk else None
            subprocess.run(template["command"], preexec_fn=limit, restore_signals=not full_disk)


with open(BOX / "vault-calls", "a") as calls:
    calls.write(json.dumps({"args": sys.argv[1:], "skip_verify": os.environ.get("VAULT_SKIP_VERIFY")}) + "\n")
if sys.argv[1] == "agent":
    agent(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("-config=")))
elif sys.argv[1:3] in (["kv", "get"], ["kv", "put"]):
    kv(sys.argv[2], sys.argv[3:])
else:
    fail(f"unexpected call: {sys.argv[1:]}\n")
