# Changelog

What changed for users in each version. Version 0.2.0 was never tagged. Builds of main reported it, and all it held is part of 0.3.0.

## 0.3.0

Everything since `v0.1.0`.

### Added

- **macOS with Apple Silicon.** The daemon, the clients and the MCP server run natively. Memory comes from `vm_stat` and `sysctl`, a workload is
  a session and process group, and a pressure guard stops admissions when macOS is short of memory. `reserve --cgroup` is refused there. (#1)
- **Windows on x86-64.** The daemon, the clients and the MCP server run natively, without WSL. Each workload runs in a Job Object, so a release, a stop
  or a crash of the daemon ends all of its processes. Windows has no figure for memory pressure, so the guard is reported as disabled. (#4)
- **Limits of the macOS guard.** The new table `[advanced]` of the configuration sets them, and `serve --advanced KEY=VALUE` overrides the file.
  The keys are in [docs/differences.md](docs/differences.md#macos). (#6)
- **`DELETE /sessions/ID`** ends all that was granted to one MCP session. It needs the mutate token. (#6)

### Fixed

- `plan_workload` no longer says `feasible: true` when the pressure guard would refuse the lease. It now says `feasible: false`, and the summary says why.
  This applies to Linux too. (#6)
- When an MCP client disconnects or is killed, the reservations and leases that its session made are released. Before, they were held until their TTL. (#6)
- A healthy Mac is no longer refused only because old swap, swap files or compressor segments are still in use. Warning and critical pressure, fast swapping,
  90 % of the compressor segments and less than 8 GiB of disk for swap still refuse. (#6)

### Changed

- The binary reports version 0.3.0 on every platform.
- The README has a quick start, a diagram of how a request is admitted, benchmarks and the platform roadmap. (#2, #8)
- Development: chaos tests for Linux (#3), the static analyser bandage in CI (#5), and a scan of the whole git history, a check of the documents and an
  install, upgrade and uninstall test in CI (#7).

### Known limits

- `wait_s` waits for memory that is in use. It does not wait while the pressure guard refuses: such a request gets `memory_thrashing` at once.
- On Linux, when `/proc/pressure/memory` cannot be read, the pressure guard does not refuse. On macOS a figure that cannot be read refuses the admission.

## 0.1.0

The first release, for Linux. See the [release notes](https://github.com/PatrickBamber/ballastd-blood/releases/tag/v0.1.0).
