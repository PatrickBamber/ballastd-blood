# Contributing to ballastd-blood

## How contributions work

- **Issues are welcome.** Please leave out tokens, IP addresses and private paths.
- **Pull requests are by invitation only for now.** Please open an issue first; unsolicited pull requests may be closed without review.
- **Security reports go through private vulnerability reporting,** never through public issues. Use the repository's Security tab, "Report a vulnerability".
- Workflows from outside contributors only run after maintainer approval, and CI runs only on GitHub-hosted runners.
- `main` is protected: force pushes and deletion are blocked.

## Platform support

Linux is supported since `v0.1.0` and macOS on Apple Silicon since `v0.2.0`. Windows is planned for `v0.3.0` and does not work yet.

## Development setup

The build needs Linux or macOS on Apple Silicon, Clang 16 or newer, and Blood 0.0.25. The README describes the build, the tests and the
model checker, on Linux both inside the no-network container (`sandbox/run.sh`) and directly.

```sh
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood
sh spec/run.sh
python3 spec/mutants.py
bash scripts/hygiene.sh
```

CI runs the same steps on a GitHub-hosted Linux runner, and all but the deliberate faults on a macOS arm64 runner. On both it also puts
the real daemon through its tests. The parsers of the macOS tools are tested on both.

## Licence

Contributions are accepted under the Apache License 2.0, the licence of this repository.
