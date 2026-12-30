# Windows

The daemon, the clients and the MCP server run as native x86-64 Windows programs. There is no WSL and no POSIX layer.
Windows 11 22H2, Windows 10 22H2 or Windows Server 2025 is the oldest version that reports the private working set that the
daemon measures. On an older one a sweep fails with `probe_error`, and nothing is admitted while a process has to be measured.

## Build and test

The build needs Blood 0.0.27, Clang 16 or newer with `lld-link`, the MSVC libraries and a Windows SDK. `LIB` must name the
library directories, as it does in the x64 Native Tools prompt.

```powershell
blood pkg fetch
blood check
blood test
blood build ballast.main -o build/ballastd-blood.exe
python tests/windows_behaviour.py
```

## How it works

The engine reads `/proc` and `/sys/fs/cgroup`. On Windows `src/host/windows.blood` answers for these paths, so there is one
engine and one set of proofs.

| Linux | Windows |
|---|---|
| `/proc/meminfo` | `GlobalMemoryStatusEx`. Available memory is the lower of free physical memory and what is left of the commit limit, as an allocation fails when either runs out |
| Swap total and free | The commit limit and what is left of it. The limit is physical memory plus page files |
| File cache | `SystemCache` of `GetPerformanceInfo` |
| Memory of a workload or a process | The private working set |
| Boot id | The start time of the System process |
| cgroup | An unnamed Job Object |
| SIGTERM | CTRL_BREAK to the process group of the workload |
| `cgroup.kill` | `TerminateJobObject` |
| Pressure (PSI) | None. `psi_guard` and `psi_path` have no effect, except `psi_path` with `serve --fake`. `/status` shows the guard as disabled and its figures as null |
| Unified GPU memory through NVML | Not measured. A pool of the kind `vram` fails its sweep |

A probe that fails is an error. It never reads as 0.

## Workloads

- Each workload has its own job with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. The process is created inside the job, so there is no
  moment at which it runs outside. Descendants join the job and cannot break away.
- Only the daemon has a handle to the job, and no child inherits it. When the daemon ends, for whatever reason, Windows closes
  the handle and ends the workloads. So nothing is adopted after a crash: the next start ends the leases and keeps the reservations.
- `launch.argv[0]` is an absolute path, or a plain name that is looked up in the `PATH` of the workload, which is
  `System32` and the Windows directory unless the configuration sets it. A `PATH` with a directory that has no drive, such as
  `.`, `C:.` or a network share, is refused for such a lookup. `.bat` and `.cmd` files are refused.
- A workload gets `NUL` as standard streams, its configured environment, `PATH`, `SystemRoot` and `windir`, and nothing else.
- A stop sends CTRL_BREAK, waits up to `stop_grace_s` and then terminates the job. If the first process has already ended, or
  has no console, its descendants get no event. Neither does a descendant that started a process group or a console of its own.
  They are terminated after the grace period.
- Exit codes are reported as Windows gives them. There are no signals, so `signal` is always null.
- CTRL_C, CTRL_BREAK and closing its console stop the daemon in an orderly way. Any other way to end it is a crash.

## Security

| Surface | Protection |
|---|---|
| Job handles | Unnamed jobs, so no other process can open them by name. Not inheritable |
| Process creation | The program path is resolved first and passed on its own, not only in the command line. The current directory is not searched. The child inherits one handle, to `NUL` |
| Process ids | The handle of the first process stays open while its job exists, so its pid cannot be reused. Members are checked with `IsProcessInJob` before they are measured. Nothing is terminated by pid |
| CTRL_BREAK helper | Runs inside the job of the workload that it interrupts, without the tokens of the daemon. It names the process group of that workload, so another process that shares the console gets no event |
| State directory | Has the access rights of its parent. POSIX modes do not exist here, so keep it inside the profile of the user |
| Refused requests | The daemon closes its side first and drops further input for about 2 s, because Windows would discard the refusal otherwise |
