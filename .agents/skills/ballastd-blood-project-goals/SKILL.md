---
name: ballastd-blood-project-goals
description: "How success is measured for ballastd-blood, and which command measures each part."
---

# ballastd-blood project goals

Overall: find out whether a native Blood implementation of ballastd's core is correct and cheaper to run.

| Measure | How | Bar |
|---|---|---|
| Model checks | sh spec/run.sh, python3 spec/mutants.py (Linux, macOS) | every rule PROVED; only the three queue cases named "without fair ..." or "without a fair clock" print VIOLATED, as expected; every mutant caught by its own rule |
| Behaviour parity with v0.6.3 | Linux and macOS: blood test, tests/behaviour.py, tests/conformance.py; Windows: blood test, tests/windows_behaviour.py (no conformance run) | pass on each OS |
| Latency and memory vs Python ballastd | bench/run.sh (Linux, runs bench/bench.py), bench/macos.py (macOS); none on Windows | report measured numbers with limits (REPORT.md, docs/verification.md) |
| Robustness before real use | fuzz HTTP and journal parsers; multi-day run beside the live daemon (REPORT.md) | not yet done |
| Hygiene | bash scripts/hygiene.sh (tracked files), also with --history (commits) | clean |
