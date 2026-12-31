---
name: ballastd-blood-project-goals
description: "How success is measured for ballastd-blood, and which command measures each part."
---

# ballastd-blood project goals

Overall: find out whether a native Blood implementation of ballastd's core is correct and cheaper to run.

| Measure | What it checks | Bar |
|---|---|---|
| Model checks (Linux, macOS) | `spec/run.sh` checks every rule; `spec/mutants.py` breaks the source and expects the named rule to fail | every rule PROVED (CI expects 61 such lines); only the three queue cases named "without fair ..." or "without a fair clock" print VIOLATED, as expected; every mutant caught by its own rule (CI expects 59 of 59) |
| Behaviour of the Blood daemon | `blood test`: unit tests, every OS. `tests/conformance.py` (Linux, macOS): replays the model's walks over HTTP and compares status code, number of leases and reservations, and headroom with the model. `tests/behaviour.py` (Linux, macOS) and `tests/windows_behaviour.py` (Windows): run the built binary and compare it with results written in the tests | pass on each OS. With `blood` as argument no Python daemon runs, so a pass does not show parity with ballastd v0.6.3 |
| Latency and memory vs Python ballastd | `bench/run.sh` (Linux): cold start, request latency, memory idle and under load. `bench/macos.py` (macOS): cold start, lease acquire, idle memory. None on Windows | report measured numbers with limits (REPORT.md for Linux, docs/verification.md for macOS) |
| Robustness before real use | fuzz HTTP and journal parsers; multi-day run beside the live daemon (REPORT.md) | not yet done |
| Hygiene | `scripts/hygiene.sh`: tracked files; with `--history`: commits | clean |

## Commands

Run them in the root of the repository. Set up the toolchain first:

- All: the Blood version that package.blood pins, Clang 16 or newer, and Python 3.10 or newer on `PATH` as `python3` (as `python` on Windows).
- Linux: README.md, "Build and check on Linux". The commands below run directly, without the container.
- macOS: Apple Silicon and the Xcode command line tools (README.md, "Build and check on macOS").
- Windows: x86-64, at least Windows 10 22H2, Windows 11 22H2 or Windows Server 2025, `lld-link`, the MSVC libraries, a Windows SDK, and `LIB` set to the library directories, as in the x64 Native Tools prompt (docs/windows.md, "Build and test").

Model checks, Linux and macOS:

```sh
blood pkg fetch
sh spec/run.sh
python3 spec/mutants.py
```

Behaviour, Linux and macOS:

```sh
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood
blood build ballast.spec.main -o build/spec
python3 tests/conformance.py blood 2 18101
```

Then the behaviour suite. On Linux, the setup that is known to work is the job `linux-daemon` in .github/workflows/ci.yml, on Ubuntu 24.04 with a systemd user manager. On another machine, check at least these:

- systemd 254 to 257. The tests set `DelegateSubgroup`, which came with 254, and from 258 a restart test can fail (docs/differences.md, "Restart by systemd 258 and later").
- cgroup v2, with the memory controller delegated to the user manager.
- Readable `/proc/pressure/memory`, and a user journal that `journalctl --user` can read.
- `/usr/bin/python3`, several GiB of free memory, and a writable `/dev/shm` with at least 256 MB free.

```sh
systemd-run --user --quiet --wait --pipe --collect --same-dir -E "PATH=$PATH" python3 tests/behaviour.py blood
```

On macOS:

```sh
python3 tests/behaviour.py blood
```

Behaviour, Windows (PowerShell). Do not use the `python` of a virtual environment: it starts the real interpreter as a child process, and tests that look at one process then fail.

```powershell
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood.exe
python tests/windows_behaviour.py
```

Latency and memory need `build/ballastd-blood` from above and the `ballast` command of Python ballastd v0.6.3 on `PATH`. Give a new results directory outside the repository for each run.

Linux. The second command prints the summary. Check at least these first:

- A systemd user manager, and cgroup v2 with the memory controller delegated to it.
- Readable `/proc/pressure/memory` and `/proc/pressure/io`, and the command `ss`.
- A readable `/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor`. Many virtual machines lack it, and the benchmark then stops with an error.
- At least 4 GiB of free memory, and the ports 18091 and 18092 free.

```sh
BALLASTD_PYTHON="$(command -v ballast)" sh bench/run.sh "$HOME/ballastd-blood-results/linux-1"
python3 bench/summary.py "$HOME/ballastd-blood-results/linux-1"
```

macOS. It prints the summary itself:

```sh
BALLASTD_PYTHON="$(command -v ballast)" python3 bench/macos.py "$HOME/ballastd-blood-results/macos-1"
```

Hygiene. Use Bash 4 or newer: `--history` calls `mapfile`, which the `/bin/bash` of macOS does not have. On Windows use Git Bash. `--history` also needs a full clone, not a shallow one, with the refs of `origin` fetched:

```sh
bash scripts/hygiene.sh
bash scripts/hygiene.sh --history
```
