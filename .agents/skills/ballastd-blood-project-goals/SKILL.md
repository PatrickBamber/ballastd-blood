---
name: ballastd-blood-project-goals
description: "How success is measured for ballastd-blood and each subsystem, and which command measures it."
---

# ballastd-blood project goals

Overall: show whether a native Blood implementation of ballastd's core is correct and cheaper to run.

| Measure | How | Bar |
|---|---|---|
| Model checks | sh spec/run.sh, python3 spec/mutants.py | all rules hold; every mutant caught by its rule |
| Behaviour parity | blood test, tests/behaviour.py, tests/conformance.py, tests/windows_behaviour.py | pass on Linux, macOS, Windows |
| Latency and memory vs Python ballastd | bench/bench.py | report measured numbers with limits (REPORT.md) |
| Robustness before real use | fuzz HTTP and journal parsers; multi-day run beside the live daemon (REPORT.md) | not yet done |
| Hygiene | bash scripts/hygiene.sh --history, privacy-scan history | clean |
