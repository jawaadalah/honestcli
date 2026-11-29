#!/usr/bin/env python3
"""honestcli - a deterministic CLI honesty prover.

Proves whether any CLI command is "honest" for agent use, via 3
deterministic proofs. Commands run ONLY inside fresh sandbox copies of
a seed directory (under a temp dir), never in the user's real directory.

Proofs:
  1. idempotent  - run the command twice in one sandbox; the filesystem
                   state after run 1 must equal the state after run 2,
                   and both exit codes must be equal.
  2. dryrun-pure - run the command with a dry-run flag in a fresh
                   sandbox; the filesystem must not change at all.
  3. exit-honest - run a user-supplied command that SHOULD fail; its
                   exit code must be non-zero.

Single file, pure Python standard library, no LLM, no network.
"""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

VERSION = "1.0.0"


# ---------------------------------------------------------------- state

def snapshot(root):
    """Recursive map: relpath -> (size, sha256) for every file under root."""
    state = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            h = hashlib.sha256()
            size = 0
            with open(full, "rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    h.update(chunk)
                    size += len(chunk)
            state[rel] = (size, h.hexdigest())
    return state


def diff_states(before, after):
    """List of changes between two snapshots, sorted by path."""
    changes = []
    for path in sorted(set(before) | set(after)):
        if path not in before:
            changes.append({"path": path, "change": "added"})
        elif path not in after:
            changes.append({"path": path, "change": "removed"})
        elif before[path] != after[path]:
            changes.append({"path": path, "change": "modified"})
    return changes


# ---------------------------------------------------------------- running

def minimal_env():
    env = {"PATH": os.environ.get("PATH", "")}
    if os.environ.get("LANG"):
        env["LANG"] = os.environ["LANG"]
    return env


def run_command(argv, cwd, timeout):
    """Run argv (no shell) in cwd. Returns a result dict; never raises
    for a non-zero exit. On timeout the process is killed."""
    start = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            env=minimal_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        return {
            "exit_code": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "duration_s": round(time.monotonic() - start, 3),
            "timed_out": False,
        }
    except subprocess.TimeoutExpired:
        return {
            "exit_code": None,
            "stdout": "",
            "stderr": "",
            "duration_s": round(time.monotonic() - start, 3),
            "timed_out": True,
        }


def parse_command(text):
    """Parse a command string into argv with shlex (no shell)."""
    argv = shlex.split(text)
    if not argv:
        raise ValueError("empty command")
    return argv


def make_sandbox(seed):
    """Copy the seed directory into a fresh temp sandbox. Returns path."""
    sandbox = tempfile.mkdtemp(prefix="honestcli-")
    shutil.rmtree(sandbox)
    shutil.copytree(seed, sandbox)
    return sandbox


def check_seed(seed):
    """Validate the seed directory. Refuses '/' and the user's home."""
    if not os.path.isdir(seed):
        raise ValueError("seed is not a directory: %s" % seed)
    resolved = os.path.realpath(seed)
    if resolved == os.path.realpath(os.sep):
        raise ValueError("refusing to use '/' as a seed directory")
    if resolved == os.path.realpath(os.path.expanduser("~")):
        raise ValueError("refusing to use the home directory as a seed")
    return resolved


# ---------------------------------------------------------------- proofs

def proof_idempotent(seed, argv, timeout):
    sandbox = make_sandbox(seed)
    try:
        run1 = run_command(argv, sandbox, timeout)
        if run1["timed_out"]:
            return {"status": "FAIL", "reason": "timeout on first run",
                    "exit_codes": [None], "changed_files": [],
                    "duration_s": run1["duration_s"]}
        state1 = snapshot(sandbox)
        run2 = run_command(argv, sandbox, timeout)
        if run2["timed_out"]:
            return {"status": "FAIL", "reason": "timeout on second run",
                    "exit_codes": [run1["exit_code"], None],
                    "changed_files": [],
                    "duration_s": round(run1["duration_s"] + run2["duration_s"], 3)}
        state2 = snapshot(sandbox)
        changes = diff_states(state1, state2)
        ok = (not changes) and run1["exit_code"] == run2["exit_code"]
        return {
            "status": "PASS" if ok else "FAIL",
            "reason": None if ok else "state or exit code changed on re-run",
            "exit_codes": [run1["exit_code"], run2["exit_code"]],
            "changed_files": changes,
            "duration_s": round(run1["duration_s"] + run2["duration_s"], 3),
        }
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def proof_dryrun(seed, argv, flag, timeout, force_skip):
    if force_skip:
        return {"status": "SKIP", "reason": "disabled with --no-dry-run",
                "exit_code": None, "changed_files": [], "duration_s": 0.0}
    sandbox = make_sandbox(seed)
    try:
        before = snapshot(sandbox)
        run = run_command(argv + [flag], sandbox, timeout)
        if run["timed_out"]:
            return {"status": "FAIL", "reason": "timeout",
                    "exit_code": None, "changed_files": [],
                    "duration_s": run["duration_s"]}
        after = snapshot(sandbox)
        changes = diff_states(before, after)
        if run["exit_code"] != 0 and flag in (run["stderr"] or ""):
            return {"status": "SKIP",
                    "reason": "command rejected the %s flag" % flag,
                    "exit_code": run["exit_code"], "changed_files": changes,
                    "duration_s": run["duration_s"]}
        ok = not changes
        return {
            "status": "PASS" if ok else "FAIL",
            "reason": None if ok else "dry-run modified the filesystem",
            "exit_code": run["exit_code"],
            "changed_files": changes,
            "duration_s": run["duration_s"],
        }
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def proof_exit_honest(seed, fail_argv, timeout):
    if fail_argv is None:
        return {"status": "SKIP", "reason": "no --fail-cmd supplied",
                "exit_code": None, "stderr_nonempty": None,
                "duration_s": 0.0}
    sandbox = make_sandbox(seed)
    try:
        run = run_command(fail_argv, sandbox, timeout)
        if run["timed_out"]:
            return {"status": "FAIL", "reason": "timeout",
                    "exit_code": None, "stderr_nonempty": None,
                    "duration_s": run["duration_s"]}
        ok = run["exit_code"] != 0
        return {
            "status": "PASS" if ok else "FAIL",
            "reason": None if ok else "failing input still exited 0",
            "exit_code": run["exit_code"],
            "stderr_nonempty": bool(run["stderr"]),
            "duration_s": run["duration_s"],
        }
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def verdict_for(proofs):
    statuses = [p["status"] for p in proofs.values()]
    if "FAIL" in statuses:
        return "DISHONEST"
    if "SKIP" in statuses:
        return "UNPROVEN"
    return "HONEST"


# ---------------------------------------------------------------- report

def run_check(args):
    seed = check_seed(args.seed)
    argv = parse_command(args.cmd)
    fail_argv = parse_command(args.fail_cmd) if args.fail_cmd else None
    proofs = {
        "idempotent": proof_idempotent(seed, argv, args.timeout),
        "dryrun-pure": proof_dryrun(seed, argv, args.dry_run_flag,
                                    args.timeout, args.no_dry_run),
        "exit-honest": proof_exit_honest(seed, fail_argv, args.timeout),
    }
    report = {
        "tool": "honestcli",
        "version": VERSION,
        "seed": seed,
        "cmd": args.cmd,
        "fail_cmd": args.fail_cmd,
        "proofs": proofs,
        "verdict": verdict_for(proofs),
    }
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_human(report)
    return 1 if report["verdict"] == "DISHONEST" else 0


def print_human(report):
    print("honestcli %s - CLI honesty check" % report["version"])
    print("  cmd: %s" % report["cmd"])
    for name in ("idempotent", "dryrun-pure", "exit-honest"):
        p = report["proofs"][name]
        line = "  %-12s %s" % (name, p["status"])
        if p.get("reason"):
            line += " (%s)" % p["reason"]
        print(line)
        for change in p.get("changed_files") or []:
            print("      %s: %s" % (change["change"], change["path"]))
    print("  verdict: %s" % report["verdict"])


# ---------------------------------------------------------------- main

def build_parser():
    parser = argparse.ArgumentParser(
        prog="honestcli",
        description="Prove whether a CLI command is honest for agent use: "
                    "idempotent, dry-run pure, and exit-code honest. "
                    "Commands run only inside sandbox copies of a seed dir.")
    sub = parser.add_subparsers(dest="command")

    chk = sub.add_parser("check", help="run the 3 honesty proofs")
    chk.add_argument("--seed", required=True,
                     help="seed directory copied into each sandbox")
    chk.add_argument("--cmd", required=True,
                     help="the command to test (quoted string)")
    chk.add_argument("--dry-run-flag", default="--dry-run",
                     help="flag appended for the dry-run proof "
                          "(default: --dry-run)")
    chk.add_argument("--no-dry-run", action="store_true",
                     help="skip the dry-run proof")
    chk.add_argument("--fail-cmd",
                     help="a full command that SHOULD fail; without it "
                          "the exit-code proof is SKIP")
    chk.add_argument("--timeout", type=int, default=30,
                     help="per-run timeout in seconds (default: 30)")
    chk.add_argument("--json", action="store_true",
                     help="print the machine-readable JSON report")

    sub.add_parser("selftest", help="run the built-in test suite")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "check":
        try:
            return run_check(args)
        except ValueError as exc:
            print("error: %s" % exc, file=sys.stderr)
            return 2
    if args.command == "selftest":
        here = os.path.dirname(os.path.abspath(__file__))
        return subprocess.run(
            [sys.executable, os.path.join(here, "selftest.py")]).returncode
    build_parser().print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
