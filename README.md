<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg">
    <img alt="ballastd-blood" src="docs/assets/banner-light.svg" width="100%">
  </picture>
</p>

<p align="center">
  A native implementation of the core of ballastd in the <a href="https://github.com/anomalyco/blood">Blood</a> language.
  It hands out leases and memory reservations to parallel AI coding agents and local models, and admits new work only when it fits above a safety floor.
</p>

<p align="center">
  <a href="https://github.com/PatrickBamber/ballastd-blood/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/PatrickBamber/ballastd-blood/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/PatrickBamber/ballastd-blood/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/PatrickBamber/ballastd-blood?style=flat"></a>
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-blue?style=flat"></a>
  <a href="https://github.com/anomalyco/blood"><img alt="Blood 0.0.29" src="https://img.shields.io/badge/blood-0.0.29-b7413e?style=flat"></a>
</p>

Parallel AI coding agents (Claude Code, Codex and similar) and local models compete for memory on a machine where
CPU and GPU share it. The daemon hands out leases and memory reservations for that work, and it admits new work
only when it fits above a safety floor.

It runs on Linux, on macOS with Apple Silicon and natively on Windows. The binary reports version 0.3.2 on every platform.
What changed in each version is in [CHANGELOG.md](CHANGELOG.md).

This is an experiment. Blood is pre-alpha software (0.0.29 here). Use the Python ballastd for real work.

## Quick start

1. Build the binary for your platform: [Linux](#build-and-check-on-linux), [macOS](#build-and-check-on-macos) or
   [Windows](#build-and-check-on-windows).
2. Start the daemon with your own configuration file, then use the client commands. On Linux:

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

`my-model` stands for a workload that the configuration names. The macOS command and the `--fake` mode are under [Run](#run).

## How a request is admitted

```mermaid
flowchart TD
    A["Client command or MCP call"] --> B{"Bearer token valid?"}
    B -- "no" --> R["Refuse"]
    B -- "yes" --> C["Read memory telemetry"]
    C --> D{"Fits above the safety floor?"}
    D -- "yes" --> E["Write the grant to the journal"]
    E --> F["Lease: launch the workload<br/>Reservation: hold the memory"]
    D -- "no" --> G{"May it wait, and has the queue room?"}
    G -- "yes" --> H["Queue, first come first served"]
    H -- "look again" --> C
    G -- "no" --> R
```

- There is one queue per shared pool, and at most `api.queue_limit` (64) requests wait. A request behind another for the same pool does not overtake it.
- A request may wait while its `wait_s` lasts, or while memory is already being freed for it.
- On Linux and macOS a guard refuses new work while the system is short of memory, or when its pressure cannot be read. A reservation with `wait_s` waits
  for the guard too, and gets `memory_thrashing` only when that time is over.
- To make room, the daemon may stop running workloads, but none with a higher priority than the request and none that the configuration
  sets to `evictable = false`.
- The journal is flushed before an answer says that something was granted.

The protection of each step is in [docs/security.md](docs/security.md).

## Compared with the Python ballastd

The reference is ballastd at tag `v0.6.3`.

| Area | Python ballastd | ballastd-blood |
|---|---|---|
| Core routes, their JSON and status codes | Reference | The same |
| Dashboard, tray, metrics and history | Yes | Not here |
| Docker workloads and readiness probes | Yes | Not here |
| Auto Optimise | Yes | Not here |
| MCP server | stdio and HTTP | stdio only, without `doctor` and the Auto Optimise tools |
| Bearer token | Can serve loopback without one | Always required |
| Store | SQLite | Append-only journal with a checksum on each record |
| Requests that wait for memory | No queue at `v0.6.3`, each looks again by itself | One queue per shared pool, first come first served |

A configuration that uses a missing feature is refused; it is not ignored. The full list is in
[docs/differences.md](docs/differences.md).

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
| v0.2.0 | macOS with Apple Silicon | Never tagged, part of v0.3.1, [pull request #1](https://github.com/PatrickBamber/ballastd-blood/pull/1) |
| v0.3.0 | Windows | Never tagged, part of v0.3.1, [pull request #4](https://github.com/PatrickBamber/ballastd-blood/pull/4) |
| v0.3.1 | All three | Released |
| v0.3.2 | All three | Current version, see the [changelog](CHANGELOG.md) |

Versions 0.2.0 and 0.3.0 were never tagged. Builds of main reported 0.2.0, on all three platforms.

## Known limits

- Windows has no figure for memory pressure, so the pressure guard is off there. Admission still keeps the safety floor.
- On Linux without `/proc/pressure/memory`, nothing is admitted until `psi_guard = false` in `[daemon]` turns the guard off.
- Only reservations take `wait_s`. A lease is refused at once while the pressure guard refuses.
- Security limits are in [docs/security.md](docs/security.md#known-limits).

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

Everything runs in a container without a network. `sandbox/run.sh` needs a writable copy of a Blood 0.0.29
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

This needs Apple Silicon, the Xcode command line tools (Clang 16 or newer) and the official `blood-0.0.29-macos-arm64.tar.gz`,
SHA-256 `f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86`. There is no container; the steps run directly.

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
`blood-0.0.29-windows-x86_64.zip`, SHA-256 `d171ec135ccffc0ef69a218c25bcb349578775ad614adc26799cbc832d1388bb`.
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

## Security notes

A static scan with `blood-scanner` reports these. They are here on purpose:

- **Unsafe code:** `src/main.blood` grants `std.Unsafe` in two places, one for Windows and one for Linux and macOS, and only for `serve`. The grant is
  for two groups of calls by address: NVML for GPU memory on Linux, and the macOS functions that read processes, their memory and the free space for
  swap. Blood 0.0.29 has no safe API for such calls. On Windows neither group is called, but `serve` is shared code and still needs the grant.
- **Native code:** `ffi` in `package.blood` lists the operating system functions that the program may call. Blood's permissions do not limit what they do.
- **Starting programs:** the daemon starts the workloads of its configuration: on Linux and macOS through its own launch helper, on Windows directly in a
  Job Object, with a helper to interrupt them. On macOS it also runs `sysctl` and `vm_stat`. The clients start the command that you give them, on Linux
  through `systemd-run` where that works. The MCP server starts a helper of its own.
- **Cryptography:** bearer tokens are compared as BLAKE3 digests in constant time, and the journal has BLAKE3 checksums. Both use Blood's
  standard library, which has had no independent audit. There is no TLS.

Details and known limits are in [docs/security.md](docs/security.md).

## Licence

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The Blood toolchain is MIT, see [licenses/blood-MIT.txt](licenses/blood-MIT.txt).
`python3 scripts/package.py build/ballastd-blood dist` packs a binary together with these texts.
