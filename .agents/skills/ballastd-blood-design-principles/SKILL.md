---
name: ballastd-blood-design-principles
description: "Durable principles for decisions about ballastd-blood. Use before designing, changing or judging any ballastd-blood feature, fix or benchmark."
---

# ballastd-blood design principles

1. Same core contract as ballastd v0.6.3: leases and reservations, admit only when what is left stays at or above the safety floor, verified release.
2. Check the rules before behaviour: `sh spec/run.sh` (Linux, macOS) model-checks ballast.core and the PID attribution in src/daemon/claims.blood (docs/verification.md). Run it before the behaviour tests.
3. Match ballastd v0.6.3 in the core routes unless docs/differences.md lists the difference.
4. Experiment status: Blood is pre-alpha; the Python ballastd stays the one for real work (README).
5. Keep the Blood toolchain current with its migration tool: on Linux or macOS `blood rewrite --to VERSION` previews, and with `--apply` it writes and updates the pin in package.blood; in Blood 0.0.29 it does not run on Windows (`blood rewrite --help` shows the options). Then set the same version and its archive checksums in .github/workflows/ci.yml, .github/workflows/windows.yml and the docs.
