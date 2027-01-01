# Changelog

What changed for users in each version. Versions 0.2.0 and 0.3.0 were never tagged. All they held is part of 0.3.1.

## 0.3.2

Toolchain bump. This version is built with Blood 0.0.29. The last tagged release, v0.3.1, was built with Blood 0.0.25.

- Configuration: a local time of `23:59:60` on the first day of a month, which used to parse, is now rejected. Found by review, not reproduced.

## 0.3.1

Everything since `v0.1.0`, with what was prepared as 0.3.0.

### Added

- **macOS with Apple Silicon.** The daemon, the clients and the MCP server run natively. Memory comes from `vm_stat` and `sysctl`, a workload is
  a session and process group, and a pressure guard stops admissions when macOS is short of memory. `reserve --cgroup` is refused there. (#1)
- **Windows on x86-64.** The daemon, the clients and the MCP server run natively, without WSL. Each workload runs in a Job Object, so a release, a stop
  or a crash of the daemon ends all of its processes. Windows has no figure for memory pressure, so the guard is reported as disabled. (#4)
- **Limits of the macOS guard.** The new table `[advanced]` of the configuration sets them, and `serve --advanced KEY=VALUE` overrides the file.
  The keys are in [docs/differences.md](docs/differences.md#macos). (#6)
- **`psi_path`** in `[daemon]` names the file that the pressure guard of Linux reads, for example where a container mounts the `/proc` of its host.
  With `serve --fake` it simulates pressure on every platform.
- **`DELETE /sessions/ID`** ends all that was granted to one MCP session. It needs the mutate token. (#6)

### Fixed

- `release_reservation` is no longer marked as destructive in the MCP tool list. It only gives back a reservation of the caller.
- `wait_s` now also waits while the memory pressure guard refuses. The request keeps its place in the queue until the guard admits again. It gets `memory_thrashing` only
  when `wait_s` is over. Before, it got that answer at once. Pressure does not shorten the longer wait of a request for which memory is already being freed.
- On Linux the pressure guard now refuses with `memory_thrashing` when `/proc/pressure/memory` cannot be read or has no valid figure, as on macOS. Before, it admitted.
  **On a kernel without PSI, set `psi_guard = false` in `[daemon]`, or nothing is admitted.**
- `plan_workload` no longer says `feasible: true` when the pressure guard would refuse the lease. It now says `feasible: false`, and the summary says why.
  This applies to Linux too. (#6)
- When an MCP client disconnects or is killed, the reservations and leases that its session made are released. Before, they were held until their TTL. (#6)
- A healthy Mac is no longer refused only because old swap, swap files or compressor segments are still in use. Warning and critical pressure, fast swapping,
  90 % of the compressor segments and less than 8 GiB of disk for swap still refuse. (#6)

### Changed

- The binary reports version 0.3.1 on every platform.
- The README has a quick start, a diagram of how a request is admitted, benchmarks and the platform roadmap. (#2, #8)
- Packaged archives hold the binary, `LICENSE`, `NOTICE` and the MIT licence text of the Blood toolchain. CI builds them for all three platforms.
- Development: chaos tests for Linux (#3), the static analyser bandage in CI (#5), and a scan of the whole git history, a check of the documents and an
  install, upgrade and uninstall test in CI (#7).

### Known limits

- Windows has no figure for memory pressure, so the pressure guard is off there.
- Only reservations take `wait_s`. A lease is refused at once while the pressure guard refuses.

## 0.1.0

The first release, for Linux. See the [release notes](https://github.com/PatrickBamber/ballastd-blood/releases/tag/v0.1.0).
