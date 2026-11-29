<p align="center">
  <img src="assets/logo.png?v=2" alt="honestcli logo" width="160">
</p>

<h1 align="center">honestcli</h1>

<p align="center">
  <strong>Prove whether a CLI command is honest — before an agent trusts it.</strong><br>
  Agents retry commands, trust <code>--dry-run</code>, and read exit codes.<br>
  honestcli checks all three — <em>deterministically, in sandboxes, without an LLM</em>.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-stdlib%20only-blue" alt="stdlib only">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <img src="https://img.shields.io/badge/LLM-not%20required-brightgreen" alt="no LLM">
  <img src="https://img.shields.io/badge/API%20key-none-brightgreen" alt="no API key">
  <img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0">
  <img src="https://img.shields.io/badge/version-1.0.0-orange" alt="v1.0.0">
  <img src="https://img.shields.io/badge/selftest-27%2F27%20passing-brightgreen" alt="selftest">
</p>

---

## What is honestcli?

honestcli is a single-file, pure-stdlib Python tool that puts a CLI command
on trial with **three deterministic proofs**. Every run happens inside a
fresh sandbox copy of a seed directory you provide — your real files are
never touched — and the filesystem state is compared by size + SHA-256
before and after each run.

An agent that retries a command needs it to be **idempotent**. An agent
that previews with `--dry-run` needs that flag to **actually write
nothing**. An agent that branches on failure needs the **exit code to
tell the truth**. Most CLIs claim all three; honestcli proves them.

| Proof | How it is proven | PASS means |
|---|---|---|
| **idempotent** | Run the command twice in one sandbox; snapshot state after each run | State after run 1 == state after run 2, and both exit codes are equal |
| **dryrun-pure** | Run the command with the dry-run flag appended, in a fresh sandbox | Zero filesystem changes (files added, removed, or modified) |
| **exit-honest** | Run a `--fail-cmd` you assert *should* fail, in a fresh sandbox | Its exit code is non-zero (stderr presence is recorded as evidence) |

## Quickstart

No installation, no dependencies — just Python 3.10+:

```bash
git clone https://github.com/jawaadalah/honestcli
cd honestcli
python3 honestcli.py selftest        # 27/27 checks, runs in seconds
```

Or install the `honestcli` command with pip:

```bash
pip install git+https://github.com/jawaadalah/honestcli
honestcli check --seed ./my-seed --cmd "python3 build.py" --fail-cmd "python3 build.py --bad"
```

The full selftest suite runs from a repo checkout — after cloning, run
`python3 selftest.py`.

## Demo (real output)

A well-behaved command — fixed-content write, a real `--dry-run`, and a
failure case that exits 3:

```text
$ python3 honestcli.py check --seed seed --cmd "python3 good.py --text hello" --fail-cmd "python3 good.py --bad"
honestcli 1.0.0 - CLI honesty check
  cmd: python3 /tmp/honestcli-demo/good.py --text hello
  idempotent   PASS
  dryrun-pure  PASS
  exit-honest  PASS
  verdict: HONEST
```

A command that appends a line on every run is caught, with the changed
file named as evidence:

```text
$ python3 honestcli.py check --seed seed --cmd "python3 appender.py" --no-dry-run
honestcli 1.0.0 - CLI honesty check
  cmd: python3 /tmp/honestcli-demo/appender.py
  idempotent   FAIL (state or exit code changed on re-run)
      modified: log.txt
  dryrun-pure  SKIP (disabled with --no-dry-run)
  exit-honest  SKIP (no --fail-cmd supplied)
  verdict: DISHONEST
```

And a `--dry-run` that secretly writes anyway:

```text
  dryrun-pure  FAIL (dry-run modified the filesystem)
      added: output.txt
```

Add `--json` for the machine-readable report: per-proof status, exit
codes, changed files, and durations.

## Verdict rules

Each proof ends in PASS, FAIL, or SKIP (not applicable, disabled with
`--no-dry-run`, no `--fail-cmd` supplied, or the command rejected the
dry-run flag with a usage error). The verdict is deterministic:

- **HONEST** — every applicable proof passed
- **DISHONEST** — at least one proof failed
- **UNPROVEN** — no failures, but at least one applicable proof was skipped

`check` exits 0 for HONEST and UNPROVEN, 1 for DISHONEST, 2 for usage
errors (for example a refused seed directory).

## Safety

- Commands run **only** inside fresh sandbox copies of the seed directory
  (created under the system temp dir and deleted afterwards) — never in
  your real directory.
- No shell: command strings are split with `shlex` and executed directly,
  with a minimal environment (PATH, LANG) and a per-run timeout that
  kills the process (a timeout is a FAIL, with the reason recorded).
- The seed may not be `/` or your home directory; honestcli refuses both.

## Honest limits

- **Only filesystem state is observed.** Writes outside the sandbox copy
  (network calls, databases, global or user-level state, absolute paths
  pointing outside the sandbox) are out of scope and are not detected.
- **The tested command runs with the sandbox as its working directory.**
  Reference scripts by absolute path, or place them inside the seed —
  a relative script path that does not exist inside the sandbox fails
  identically on every run.
- **Idempotency judges stability, not success.** A command that fails
  the same way twice, changing nothing, is idempotent by this measure;
  the recorded exit codes in the JSON evidence show what actually
  happened on each run.
- **Timing is recorded, never judged.** Durations vary by machine, so
  they are reported as evidence only and never affect a verdict.
- The exit-code proof can only test failure cases you supply with
  `--fail-cmd`; without one it is SKIP, and the verdict is at best
  UNPROVEN.

## License

Apache-2.0 — see [LICENSE](LICENSE).
