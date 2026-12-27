# ballastd-blood

A native implementation of the core of ballastd in the [Blood](https://github.com/anomalyco/blood) language.
It hands out leases and memory reservations on a machine whose memory is shared by CPU and GPU, and it admits
new work only when that work fits above a safety floor.

It runs on Linux and, since 0.2.0, on macOS with Apple Silicon. Windows is not supported yet; it is planned for 0.3.0.

This is an experiment. Blood is pre-alpha software (0.0.25 here). Use the Python ballastd for real work.

## What is here

| Part | Where |
|---|---|
| Ledger, admission, expiry and queue rules, without any I/O | `src/core` |
| Daemon: HTTP API, journal, sweeps, launching and stopping workloads | `src/daemon` |
| Linux telemetry: meminfo, pressure, cgroup v2, NVML | `src/host/telemetry.blood`, `src/host/nvml.blood` |
| macOS telemetry: `vm_stat`, `sysctl`, process groups | `src/host/macos.blood`, `src/host/darwin.blood` |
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
