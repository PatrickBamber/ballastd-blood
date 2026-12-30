---
name: ballastd-blood-project-goals
description: "How success is measured for ballastd-blood, and which command measures each part."
---

# ballastd-blood project goals

Overall: find out whether a native Blood implementation of ballastd's core is correct and cheaper to run.

| Measure | How | Bar |
|---|---|---|
| Model checks | sh spec/run.sh, python3 spec/mutants.py (Linux, macOS) | every rule PROVED; only the three queue cases named "without fair ..." or "without a fair clock" print VIOLATED, as expected; every mutant caught by its own rule |
| Behaviour of the Blood daemon | every OS: blood test (unit tests); Linux and macOS: tests/conformance.py blood 2 18101 (daemon against the model), tests/behaviour.py blood (behaviour suite); Windows: tests/windows_behaviour.py (behaviour suite, no conformance run) | pass on each OS; these runs do not compare with Python v0.6.3, so a pass does not show parity |
| Latency and memory vs Python ballastd | bench/run.sh (Linux, runs bench/bench.py), bench/macos.py (macOS); none on Windows | report measured numbers with limits (REPORT.md, docs/verification.md) |
| Robustness before real use | fuzz HTTP and journal parsers; multi-day run beside the live daemon (REPORT.md) | not yet done |
| Hygiene | bash scripts/hygiene.sh (tracked files), also with --history (commits) | clean |
