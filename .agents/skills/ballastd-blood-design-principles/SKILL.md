---
name: ballastd-blood-design-principles
description: "Durable principles for decisions about ballastd-blood. Use before designing, changing or judging any ballastd-blood feature, fix or benchmark."
---

# ballastd-blood design principles

1. Same contract as ballastd: leases and reservations, admit only above the safety floor, verified release.
2. Blood's own checks first: model checking in spec/ against ballast.core before behaviour tests (docs/verification.md).
3. Match ballastd behaviour where docs/differences.md does not list a deliberate difference.
4. Experiment status: Blood is pre-alpha; the Python ballastd stays the one for real work (README).
5. Keep the Blood toolchain current with its migration tool.
