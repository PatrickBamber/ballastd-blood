---
name: ballastd-blood-empirical-research
description: "Test a new ballastd-blood ask or idea against ballastd-blood-design-principles and ballastd-blood-project-goals with evidence before building it."
---

# ballastd-blood empirical research

1. Write the claim in one sentence, with the subsystem and the number that would show it worked. Fix the bar before running anything.
2. Check ballastd-blood-design-principles. A hard conflict (admit below the floor, credit unverified release, diverge from ballastd v0.6.3 without a listed difference) stops the idea unless Patrick decides otherwise.
3. Find the measure in ballastd-blood-project-goals. If none exists, propose one and mark it TODO.
4. Get evidence, cheapest first: `blood check` and `blood test` on every OS; `sh spec/run.sh` and `python3 spec/mutants.py` on Linux or macOS for core rules; `tests/conformance.py` and `tests/behaviour.py` on Linux and macOS, `tests/windows_behaviour.py` on Windows; `bench/run.sh` on Linux or `bench/macos.py` on macOS for latency and memory (no Windows benchmark yet). The full commands with their arguments are in ballastd-blood-project-goals.
5. Compare before and after on the same commit base and machine. Keep every result, including failures.
6. Write the verdict with evidence paths.

Pass: principles hold, the measure meets the bar, model checks and mutants meet the bar in ballastd-blood-project-goals, no regression on other platforms, evidence is real output. Fail: any principle broken, worse measure, or missing evidence.

Skill edits: blinded A/B on the same real past tasks; adopt only if the result improves without breaking a principle.
