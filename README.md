# ballastd-blood

A native implementation of the core of ballastd in the [Blood](https://github.com/anomalyco/blood) language.
Parallel AI coding agents (Claude Code, Codex and similar) and local models compete for memory on a machine where
CPU and GPU share it. The daemon hands out leases and memory reservations for that work, and it admits new work
only when it fits above a safety floor.

It runs on Linux, on macOS with Apple Silicon and natively on Windows. The binary reports version 0.2.0 on every platform.

This is an experiment. Blood is pre-alpha software (0.0.25 here). Use the Python ballastd for real work.

## Benchmarks

Measured against Python ballastd v0.6.3 on the same machine. All values are medians.

| Measure | Blood | Python | Ratio |
|---|---|---|---|
| Cold start to first `/health` | 16.443 ms | 260.885 ms | 15.9x |
| Lease acquire | 2.125 ms | 28.073 ms | 13.2x |
| Lease release, just after acquire | 2.202 ms | 11.633 ms | 5.3x |
| RSS idle, 3 s after start | 2.8 MiB | 58.5 MiB | 20.9x |
| RSS with 20 leases and 20 reservations | 21.0 MiB | 78.9 MiB | 3.8x |

- The benchmark was run on the binary of fix round 2 and not repeated after round 3. The measured commit was not recorded.
- The workload is `sleep`. Real model servers take seconds to load, so users would barely notice the faster acquire.
- Releasing a lease that was held for seconds takes about as long in both, 2.0 s at the median and up to 3.3 s.
  The kernel sets that time.
- This is not a replacement for the Python daemon. It has only the core, and Blood is pre-alpha.

The full method, percentiles and limits are in [REPORT.md](REPORT.md).

## Platform roadmap

| Version | Platform | State |
|---|---|---|
| v0.1.0 | Linux | [Released](https://github.com/PatrickBamber/ballastd-blood/releases/tag/v0.1.0) |
| v0.2.0 | macOS with Apple Silicon | Merged on main, not tagged or released, [pull request #1](https://github.com/PatrickBamber/ballastd-blood/pull/1) |
| v0.3.0 | Windows | Merged on main, not tagged or released, [pull request #4](https://github.com/PatrickBamber/ballastd-blood/pull/4) |

Platform support landed without a version bump or a tag, so a binary built from main reports 0.2.0.

## Live dogfooding

The daemon ran as an isolated systemd user service on Linux ARM64. Claude Code 2.1.358 drove it over the stdio MCP server.

The first live pass found three bugs, all fixed since:

- A leased workload that exited by itself with exit code 0 was recorded as `failed`, and no exit code was exposed.
- `release_lease` on a lease whose workload had already exited returned `unknown_lease`, the same as for a lease that
  never existed.
- SIGTERM during an active lease stopped the workload and left no orphans, but logged no `daemon.stop` audit line.

On the second live pass Claude Code reported all six steps passed in both runs:

- **Run 1:** a pytest workload exited by itself. The release then returned `already_exited` true, outcome `completed`
  and exit code 0.
- **Run 2:** a `mem-256` workload was released while still held. Nothing was left behind.

## What is here

| Part | Where |
|---|---|
| Ledger, admission, expiry and queue rules, without any I/O | `src/core` |
| Daemon: HTTP API, journal, sweeps, launching and stopping workloads | `src/daemon` |
| Linux telemetry: meminfo, pressure, cgroup v2, NVML | `src/host/telemetry.blood`, `src/host/nvml.blood` |
| macOS telemetry: `vm_stat`, `sysctl`, process groups | `src/host/macos.blood`, `src/host/darwin.blood` |
| Windows telemetry and workloads: memory, processes, Job Objects | `src/host/windows.blood` |
| Commands `status`, `run`, `reserve`, `link` | `src/client` |
| MCP server over stdio | `src/mcp` |
| Models that the Blood model checker explores | `src/spec`, `spec` |
| Tests against the built binary | `tests` |
| Benchmark harness | `bench` |

Differences from the Python ballastd are in [docs/differences.md](docs/differences.md), the proofs in
[docs/verification.md](docs/verification.md) and the security notes in [docs/security.md](docs/security.md).

## Build and check on Linux

Everything runs in a container without a network. `sandbox/run.sh` needs a writable copy of a Blood 0.0.25
toolchain home (the directory that holds `.blood`), by default `~/.cache/ballastd-blood-toolchain`;
`BLOOD_SANDBOX_HOME` names another one. The two packages in `package.lock` must be in that copy already.

```sh
sandbox/run.sh blood check
sandbox/run.sh blood test
sandbox/run.sh blood build ballast.main -o build/ballastd-blood
sandbox/run.sh spec/run.sh
sandbox/run.sh python3 spec/mutants.py
```

These start real daemons on loopback ports and need a systemd user manager:

```sh
python3 tests/smoke.py 18099
python3 tests/behaviour.py blood
python3 tests/conformance.py blood 2 18101
python3 tests/clients.py
bench/run.sh /absolute/path/for/results
python3 bench/syncs.py blood /absolute/path/for/results /absolute/path/for/work
```

`conformance.py` and `behaviour.py` take `python` instead of `blood` to put the Python ballastd through the same tests.
`clients.py` compares with the Python ballastd at tag `v0.6.3`; `BALLASTD_PYTHON` names its `ballast` command.

## Build and check on macOS

This needs Apple Silicon, the Xcode command line tools (Clang 16 or newer) and the official `blood-0.0.25-macos-arm64.tar.gz`,
SHA-256 `d480f13c805a11a829297fd5dcc9cb0cef71fbcbbacae87725dd3edaabdbe566`. There is no container; the steps run directly.

```sh
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood
sh spec/run.sh
python3 spec/mutants.py
python3 tests/smoke.py 18099
python3 tests/behaviour.py blood
python3 tests/conformance.py blood 2 18101
python3 tests/clients.py
python3 bench/macos.py /absolute/path/for/results
```

`behaviour.py` names each test that it skips because macOS has no cgroups, thread ids or `/dev/shm`, and runs macOS tests in their place.

## Build and check on Windows

This needs x86-64 Windows, Clang 16 or newer with `lld-link`, the MSVC libraries, a Windows SDK and the official
`blood-0.0.25-windows-x86_64.zip`, SHA-256 `5a1b0c39c73243f5371d05e60f9f9880255f1d8e3b5069a86c4c77f4bf81b914`.
`LIB` must name the library directories, as it does in the x64 Native Tools prompt. There is no container; the steps run directly.

```powershell
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood.exe
python tests/windows_behaviour.py
```

The oldest supported versions of Windows and what differs from Linux are in [docs/windows.md](docs/windows.md).

## Run

On Linux:

```sh
export BALLASTD_MUTATE_TOKEN=$(openssl rand -hex 32)
systemd-run --user -p Delegate=yes -p DelegateSubgroup=supervisor -E BALLASTD_MUTATE_TOKEN \
  "$PWD/build/ballastd-blood" serve --config /absolute/path/ballastd.toml --port 18091

export BALLAST_URL=http://127.0.0.1:18091
build/ballastd-blood status
build/ballastd-blood reserve 4GiB -- ./render
build/ballastd-blood run my-model -- ./client
build/ballastd-blood mcp
```

On macOS there is no systemd. Start the daemon directly; `cgroup_parent` has no effect:

```sh
export BALLASTD_MUTATE_TOKEN=$(openssl rand -hex 32)
build/ballastd-blood serve --config /absolute/path/ballastd.toml --port 18091
```

What macOS cannot do as Linux does is in [docs/differences.md](docs/differences.md#macos).

`serve --fake` pretends that all memory is free and starts no processes.

## Licence

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
