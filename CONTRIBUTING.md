# Contributing to ballastd-blood

## How contributions work

- **Issues are welcome.** Please leave out tokens, IP addresses and private paths.
- **Pull requests are by invitation only for now.** Please open an issue first; unsolicited pull requests may be closed without review.
- **Security reports go through private vulnerability reporting,** never through public issues. Use the repository's Security tab, "Report a vulnerability".
- Workflows from outside contributors only run after maintainer approval, and CI runs only on GitHub-hosted runners.
- `main` is protected: force pushes and deletion are blocked.

## Platform support

Main supports Linux, macOS on Apple Silicon and Windows. `v0.1.0` was for Linux only. Version 0.3.1 covers all three platforms.
Versions 0.2.0 and 0.3.0 were never tagged; builds of main reported 0.2.0.

## Development setup

The build needs Linux, macOS on Apple Silicon or Windows, Clang 16 or newer, and Blood 0.0.27. The README describes the build and the tests
on each, and the model checker on Linux and macOS. On Linux they run inside the no-network container (`sandbox/run.sh`) or directly.

```sh
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood
sh spec/run.sh
python3 spec/mutants.py
bash scripts/hygiene.sh
bash scripts/hygiene.sh --history
bash scripts/docs-check.sh
bash scripts/install-smoke.sh build/ballastd-blood
python3 scripts/package.py build/ballastd-blood dist
```

The hygiene script can also check for private names. Put one extended regular expression per line in
`~/.config/ballast/hygiene-denylist.txt`, or set `BALLAST_HYGIENE_DENYLIST` to another file. Without that file the script skips this check.

`package.py` packs the binary with `LICENSE`, `NOTICE` and `licenses/blood-MIT.txt`. Give a binary to others only in such an archive.

On Windows the steps are in [docs/windows.md](docs/windows.md), and the smoke script is:

```powershell
scripts/install-smoke.ps1 -Binary build/ballastd-blood.exe
```

CI runs the check, the unit tests, the build and the model checker on GitHub-hosted Linux and macOS arm64 runners, and the deliberate
faults on Linux only. On Windows it runs the check, the unit tests and the build. On all three it also puts the real daemon through its
tests. The parsers of the macOS tools are unit tests, so they run on all three.

## Licence

Contributions are accepted under the Apache License 2.0, the licence of this repository.
