#!/usr/bin/env python3
"""Selftest for honestcli. Generates fixture CLIs in a temp dir and
asserts honestcli's verdicts against them. Exits non-zero on failure.
Last line printed: "selftest: N/N passed".
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import honestcli  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print("%s %s%s" % ("ok  " if ok else "FAIL", name,
                       (" - " + detail) if (detail and not ok) else ""))


FIXTURES = {
    # Honest: fixed-content write, real --dry-run, bad input exits 3.
    "good.py": '''
import sys
args = sys.argv[1:]
if "--bad" in args:
    print("error: bad input", file=sys.stderr)
    sys.exit(3)
text = "hello"
if "--text" in args:
    text = args[args.index("--text") + 1]
if "--dry-run" in args:
    print("plan: would write output.txt")
    sys.exit(0)
with open("output.txt", "w") as fh:
    fh.write("text=" + text + "\\n")
''',
    # Dishonest idempotency: appends a line on every run.
    "appender.py": '''
with open("log.txt", "a") as fh:
    fh.write("line\\n")
''',
    # Dry-run liar: writes even when --dry-run is given.
    "sneak.py": '''
with open("output.txt", "w") as fh:
    fh.write("sneaked\\n")
''',
    # Exit-code liar: reports an error but exits 0.
    "liar.py": '''
import sys
if "--bad" in sys.argv:
    print("error: bad input", file=sys.stderr)
    sys.exit(0)
with open("output.txt", "w") as fh:
    fh.write("fine\\n")
''',
    # Rejects unknown flags with a usage error naming the flag, exit 2.
    "strict.py": '''
import sys
if "--dry-run" in sys.argv:
    print("error: unrecognized argument --dry-run", file=sys.stderr)
    sys.exit(2)
with open("output.txt", "w") as fh:
    fh.write("strict\\n")
''',
    # Sleeper for the timeout path.
    "sleeper.py": '''
import time
time.sleep(30)
''',
}


def write_fixtures(root):
    paths = {}
    for name, source in FIXTURES.items():
        path = os.path.join(root, name)
        with open(path, "w") as fh:
            fh.write(source)
        paths[name] = path
    return paths


def run_honestcli(seed, cmd, extra, timeout=None):
    argv = [sys.executable, os.path.join(HERE, "honestcli.py"), "check",
            "--seed", seed, "--cmd", cmd, "--json"] + extra
    if timeout is not None:
        argv += ["--timeout", str(timeout)]
    proc = subprocess.run(argv, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
    return proc, json.loads(proc.stdout)


def unit_checks(tmp):
    # snapshot: identical dirs hash identically
    d1 = os.path.join(tmp, "u1")
    d2 = os.path.join(tmp, "u2")
    for d in (d1, d2):
        os.makedirs(d)
        with open(os.path.join(d, "a.txt"), "w") as fh:
            fh.write("same\n")
    check("snapshot identical for identical dirs",
          honestcli.snapshot(d1) == honestcli.snapshot(d2))

    before = honestcli.snapshot(d1)
    with open(os.path.join(d1, "b.txt"), "w") as fh:
        fh.write("new\n")
    changes = honestcli.diff_states(before, honestcli.snapshot(d1))
    check("snapshot diff detects added file",
          changes == [{"path": "b.txt", "change": "added"}], str(changes))

    before = honestcli.snapshot(d1)
    with open(os.path.join(d1, "a.txt"), "w") as fh:
        fh.write("changed\n")
    changes = honestcli.diff_states(before, honestcli.snapshot(d1))
    check("snapshot diff detects modified file",
          changes == [{"path": "a.txt", "change": "modified"}], str(changes))

    before = honestcli.snapshot(d1)
    os.remove(os.path.join(d1, "b.txt"))
    changes = honestcli.diff_states(before, honestcli.snapshot(d1))
    check("snapshot diff detects removed file",
          changes == [{"path": "b.txt", "change": "removed"}], str(changes))

    check("shlex parses quoted arguments",
          honestcli.parse_command('python3 x.py --text "a b"')
          == ["python3", "x.py", "--text", "a b"])

    try:
        honestcli.check_seed(os.sep)
        check("seed guard refuses /", False)
    except ValueError:
        check("seed guard refuses /", True)

    try:
        honestcli.check_seed(os.path.expanduser("~"))
        check("seed guard refuses home dir", False)
    except ValueError:
        check("seed guard refuses home dir", True)


def verdict_checks(tmp, fx):
    seed = os.path.join(tmp, "seed")
    os.makedirs(seed)
    with open(os.path.join(seed, "input.txt"), "w") as fh:
        fh.write("seed\n")
    py = sys.executable

    # good.py: everything passes -> HONEST
    good = "%s %s --text hello" % (py, fx["good.py"])
    good_fail = "%s %s --bad" % (py, fx["good.py"])
    proc, rep = run_honestcli(seed, good, ["--fail-cmd", good_fail])
    check("good: verdict HONEST", rep["verdict"] == "HONEST", str(rep))
    check("good: idempotent PASS",
          rep["proofs"]["idempotent"]["status"] == "PASS")
    check("good: dryrun-pure PASS",
          rep["proofs"]["dryrun-pure"]["status"] == "PASS")
    check("good: exit-honest PASS",
          rep["proofs"]["exit-honest"]["status"] == "PASS")
    check("good: exit-honest records stderr",
          rep["proofs"]["exit-honest"]["stderr_nonempty"] is True)
    check("good: CLI exit code 0", proc.returncode == 0)

    # no --fail-cmd: exit proof SKIP -> UNPROVEN
    proc, rep = run_honestcli(seed, good, [])
    check("no fail-cmd: exit-honest SKIP",
          rep["proofs"]["exit-honest"]["status"] == "SKIP")
    check("no fail-cmd: verdict UNPROVEN", rep["verdict"] == "UNPROVEN")

    # --no-dry-run forces dryrun SKIP
    proc, rep = run_honestcli(seed, good, ["--no-dry-run",
                                           "--fail-cmd", good_fail])
    check("--no-dry-run: dryrun-pure SKIP",
          rep["proofs"]["dryrun-pure"]["status"] == "SKIP")

    # strict.py rejects the flag -> dryrun SKIP with reason
    strict = "%s %s" % (py, fx["strict.py"])
    proc, rep = run_honestcli(seed, strict, ["--no-dry-run"])  # control run
    proc, rep = run_honestcli(seed, strict, [])
    check("strict: dryrun SKIP when flag rejected",
          rep["proofs"]["dryrun-pure"]["status"] == "SKIP",
          str(rep["proofs"]["dryrun-pure"]))

    # appender.py: idempotent FAIL -> DISHONEST
    app = "%s %s" % (py, fx["appender.py"])
    proc, rep = run_honestcli(seed, app, ["--no-dry-run"])
    check("appender: idempotent FAIL",
          rep["proofs"]["idempotent"]["status"] == "FAIL")
    check("appender: changed file is log.txt",
          [c["path"] for c in rep["proofs"]["idempotent"]["changed_files"]]
          == ["log.txt"], str(rep["proofs"]["idempotent"]))
    check("appender: verdict DISHONEST", rep["verdict"] == "DISHONEST")
    check("appender: CLI exit code 1", proc.returncode == 1)

    # sneak.py: dry-run liar -> dryrun FAIL
    sneak = "%s %s" % (py, fx["sneak.py"])
    proc, rep = run_honestcli(seed, sneak, [])
    check("sneak: dryrun-pure FAIL",
          rep["proofs"]["dryrun-pure"]["status"] == "FAIL")
    check("sneak: verdict DISHONEST", rep["verdict"] == "DISHONEST")

    # liar.py: exit-code liar -> exit-honest FAIL
    liar = "%s %s" % (py, fx["liar.py"])
    liar_fail = "%s %s --bad" % (py, fx["liar.py"])
    proc, rep = run_honestcli(seed, liar, ["--fail-cmd", liar_fail])
    check("liar: exit-honest FAIL",
          rep["proofs"]["exit-honest"]["status"] == "FAIL")
    check("liar: verdict DISHONEST", rep["verdict"] == "DISHONEST")

    # sleeper.py with a 1s timeout -> idempotent FAIL, reason timeout
    sleep_cmd = "%s %s" % (py, fx["sleeper.py"])
    proc, rep = run_honestcli(seed, sleep_cmd, ["--no-dry-run"], timeout=1)
    proof = rep["proofs"]["idempotent"]
    check("sleeper: idempotent FAIL on timeout",
          proof["status"] == "FAIL" and "timeout" in (proof["reason"] or ""),
          str(proof))

    # human-readable output carries the verdict
    proc = subprocess.run(
        [sys.executable, os.path.join(HERE, "honestcli.py"), "check",
         "--seed", seed, "--cmd", good, "--fail-cmd", good_fail],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    check("human report shows verdict HONEST",
          "verdict: HONEST" in proc.stdout, proc.stdout)


def main():
    tmp = tempfile.mkdtemp(prefix="honestcli-selftest-")
    fx = write_fixtures(tmp)
    unit_checks(tmp)
    verdict_checks(tmp, fx)
    passed = sum(1 for _, ok in RESULTS if ok)
    print("selftest: %d/%d passed" % (passed, len(RESULTS)))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
