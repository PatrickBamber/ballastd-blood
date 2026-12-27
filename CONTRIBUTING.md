# Contributing to ballastd-blood

## How contributions work

- **Issues are welcome.** Please leave out tokens, IP addresses and private paths.
- **Pull requests are by invitation only for now.** Please open an issue first; unsolicited pull requests may be closed without review.
- **Security reports go through private vulnerability reporting,** never through public issues. Use the repository's Security tab, "Report a vulnerability".
- Workflows from outside contributors only run after maintainer approval, and CI runs only on GitHub-hosted runners.
- `main` is protected: force pushes and deletion are blocked.

## Platform support

`v0.1.0` is Linux-first. macOS on Apple Silicon is planned for `v0.2.0`, and Windows for `v0.3.0`.

## Development setup

The build needs Linux, Clang 16 or newer, and Blood 0.0.25. The README describes the build, the tests and the model checker,
both inside the no-network container (`sandbox/run.sh`) and directly.

```sh
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood
sh spec/run.sh
python3 spec/mutants.py
bash scripts/hygiene.sh
```

CI runs the same steps on a GitHub-hosted Linux runner.

## Licence

Contributions are accepted under the Apache License 2.0, the licence of this repository.
