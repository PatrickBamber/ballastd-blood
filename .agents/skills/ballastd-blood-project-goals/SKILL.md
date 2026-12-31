---
name: ballastd-blood-project-goals
description: "How success is measured for ballastd-blood, and which command measures each part."
---

# ballastd-blood project goals

Overall: find out whether a native Blood implementation of ballastd's core is correct and cheaper to run.

| Measure | What it checks | Bar |
|---|---|---|
| Model checks (Linux, macOS) | `spec/run.sh` checks every rule; `spec/mutants.py` breaks the source and expects the named rule to fail | every rule PROVED; only the three queue cases named "without fair ..." or "without a fair clock" print VIOLATED, as expected; every mutant caught by its own rule |
| Behaviour of the Blood daemon | `blood test`: unit tests, every OS. `tests/conformance.py` (Linux, macOS): replays the model's walks over HTTP and compares status code, number of leases and reservations, and headroom with the model. `tests/behaviour.py` (Linux, macOS) and `tests/windows_behaviour.py` (Windows): run the built binary and compare it with results written in the tests | pass on each OS. With `blood` as argument no Python daemon runs, so a pass does not show parity with ballastd v0.6.3 |
| Latency and memory vs Python ballastd | `bench/run.sh` (Linux): cold start, request latency, memory idle and under load. `bench/macos.py` (macOS): cold start, lease acquire, idle memory. None on Windows | report measured numbers with limits (REPORT.md for Linux, docs/verification.md for macOS) |
| Robustness before real use | fuzz HTTP and journal parsers; multi-day run beside the live daemon (REPORT.md) | not yet done |
| Hygiene | `scripts/hygiene.sh`: tracked files; with `--history`: commits | clean |

## Commands

Run them in the root of the repository, with the Blood version that package.blood pins.

Model checks, Linux and macOS:

```sh
blood pkg fetch
sh spec/run.sh
python3 spec/mutants.py
```

Behaviour, Linux and macOS:

```sh
blood pkg fetch
blood test
blood build ballast.main -o build/ballastd-blood
blood build ballast.spec.main -o build/spec
python3 tests/conformance.py blood 2 18101
```

Then the behaviour suite. On Linux it needs a systemd user manager:

```sh
systemd-run --user --quiet --wait --pipe --collect --same-dir -E "PATH=$PATH" python3 tests/behaviour.py blood
```

On macOS:

```sh
python3 tests/behaviour.py blood
```

Behaviour, Windows (PowerShell):

```powershell
blood pkg fetch
blood test
blood build ballast.main -o build/ballastd-blood.exe
python tests/windows_behaviour.py
```

Latency and memory need `build/ballastd-blood` from above and the `ballast` command of Python ballastd v0.6.3 on `PATH`. Give a new results directory outside the repository for each run.

Linux, with a systemd user manager. The second command prints the summary:

```sh
BALLASTD_PYTHON="$(command -v ballast)" sh bench/run.sh "$HOME/ballastd-blood-results/linux-1"
python3 bench/summary.py "$HOME/ballastd-blood-results/linux-1"
```

macOS. It prints the summary itself:

```sh
BALLASTD_PYTHON="$(command -v ballast)" python3 bench/macos.py "$HOME/ballastd-blood-results/macos-1"
```

Hygiene:

```sh
bash scripts/hygiene.sh
bash scripts/hygiene.sh --history
```
