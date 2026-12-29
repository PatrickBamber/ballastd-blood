# Differences from the Python ballastd

The reference is ballastd at tag `v0.6.3`. The core routes, their JSON and their status codes are the same, and the tests
in `tests` put both daemons and both clients through the same steps.

## Not here

- Readiness probes, Docker workloads, metrics, the dashboard, history, Auto Optimise, `doctor`, `init`, `service` and `tray`.
  A configuration that uses one of these is refused; it is not ignored.
- Unix sockets, TLS and HTTP/2.
- The MCP tools `doctor`, `plan_optimise`, `optimise` and the Auto Optimise settings, and MCP over HTTP.
- `reserve --docker`. Give the cgroup of the container with `--cgroup`.
- `link` pairing. In Python a link is mutual TLS between two daemons. Here `link connect HOST PORT --name NAME` only records the address
  of a daemon that answers on `/health`, and `--link NAME` uses it. `invite`, `approve`, `accept`, `listen`, `pending`, `proposals`,
  `introduce`, `revoke` and `share-back` exit with 2 and say why.

## Different

- **Bearer token.** Python can serve loopback without a token. This daemon does not start without `BALLASTD_MUTATE_TOKEN`.
- **Address.** It binds 127.0.0.1 and refuses any other host. The clients send a token only to loopback or to a Tailscale IPv4 address.
- **Queue.** Requests that wait for memory form one queue per shared pool, first come first served, at most `api.queue_limit` (64) long.
  A longer queue is refused with 503 `queue_full`. Python has no queue at `v0.6.3`: each waiting request looks again by itself.
  Later commits, which still call themselves 0.6.3, have one of their own (`orchestrator/queue.py`, with several orders to choose from). It was not a model for this one.
- **Attribution.** A target is refused with 422, or held in full, whenever its memory may already be counted. Python does this only for the same pid, for cgroups inside
  one another and for a process that is in the cgroup now. See [One memory, one reservation](#one-memory-one-reservation). A target is also measured at once and not at the next sweep.
- **Store.** An append-only journal with a checksum on each record, not SQLite. A torn last record is dropped, any other damage stops the start.
  Past 1 MiB, or twice its size after the last time, it is replaced by a snapshot. If that fails, the longer journal stays in use.
- **Identifiers.** `lease-` and `rsv-` have a serial number and 16 random bits. Python uses 48 random bits. Neither is a secret.
- **Commands.** Options come before COMMAND. A second plain argument starts COMMAND also without `--`.
- **Endings.** Each of `endings` in `/status` also has `exit_code` and `signal`, both null unless `reason` is `exited`. A workload whose first process ended by itself with
  exit code 0 has the `outcome` `completed`, which Python does not have. Another code, a signal or an unknown status is `failed`. The status is unknown for a workload
  that was adopted after a restart, since only the parent of a process can read it.
- **Releasing what has exited.** `DELETE /leases/{id}` by its owner answers 200 with `state` `exited`, `already_exited` true, `outcome`, `exit_code` and `signal` when the workload had
  already ended by itself, as often as it is asked, and so does the MCP tool `release_lease`.
  The answer comes as soon as the exit status is known. Memory that the workload left behind, such as a file in `/dev/shm`, stays charged until it is free. The daemon remembers the last 256 endings until it stops. After that, and for a lease that never was, the answer is 404 `unknown_lease`.
- **Pressure that cannot be read.** On Linux the guard reads `/proc/pressure/memory`. When that file is missing, cannot be read or has no valid figure, each admission is refused with 503 `memory_thrashing`,
  as on macOS, and `psi` of `/status` gives the reason. Python admits. A kernel without PSI therefore admits nothing until `psi_guard = false` in `[daemon]` turns the guard off.
- **`psi_path`.** This key of `[daemon]` names another file to read instead, by its absolute path, for example where a container mounts the `/proc` of its host. With `serve --fake` it simulates pressure
  on every system; without it a fake daemon has none. Otherwise macOS and Windows ignore it.
- **`wait_s`.** A request that has stopped nobody when its `wait_s` is over is refused, even if the memory has come free since, and stops nobody later. Memory that is already being freed for it by then extends the wait
  to at most `admission_timeout_s`; a request behind another in the queue gets no such extension.
  A request with `wait_s` also waits in the queue while the pressure guard refuses. If the guard still refuses when `wait_s` is over, the answer is 503 `memory_thrashing`. Without `wait_s`, and for a lease, that answer comes at once.
- **Memory of an exited workload.** When it could change who is stopped, a request waits up to 5 s for it before it stops anybody, but only as long as `admission_timeout_s` still covers
  the longest `stop_grace_s` of the possible victims plus 2.5 s. With a shorter `admission_timeout_s` it stops them at once.
- **SIGTERM and SIGINT** stop every workload, each within its `stop_grace_s`, then log `event=daemon.stop` and exit with 0. Reservations are kept. Python leaves
  its workloads to the service manager and adopts those that still run; here that happens only after a crash. Give the unit a `TimeoutStopSec` above the longest `stop_grace_s` plus 5 s.
- **Restart by systemd 258 and later.** After a crash with `KillMode=process`, while a workload still runs, systemd fails to start the unit again:
  `Failed to spawn executor: Device or resource busy`. This was seen on Ubuntu 26.04. The likely reason is that systemd starts the new process in the top cgroup of the unit, which the kernel
  refuses while the memory controller is enabled there. The daemon has no way round it yet, so continuous integration tests the restart on Ubuntu 24.04.
- **Audit log.** A request that has to wait in the queue is logged as `event=request.queued` with its owner and the length of the queue.
- **`/ready`** calls the store `journal v1`. **405** names every method of a route in `allow`.

- **MCP hints.** `release_reservation` has `destructiveHint` false, since it only gives back a reservation of the caller. Only `release_lease`, which stops a workload, and `drain` are marked as destructive.
- **MCP disconnect.** When the client of `mcp` goes away, a helper process releases the reservations and leases that this session made and still holds. Calls get 2 s more once input has ended.
  The requests of `mcp` carry a random id in the header `ballastd-session`, and `DELETE /sessions/ID` (mutate scope) ends all that was granted under it, even if the answer never arrived.
  The daemon then refuses requests for memory with that id (`session_closed`) for 2 min longer than the longest wait for memory, however many sessions end meanwhile.
  To make that enough, a request with an id is refused if its first byte came more than 1 min plus that wait before (`request_too_old`). With 65,536 ended sessions to remember, requests with any id get `too_many_sessions` until there is room; requests without an id are not affected.

## One memory, one reservation

A reservation that names a cgroup or a process owes only what that target does not use yet. If two reservations, or a reservation and a workload, count the same
memory, the daemon promises memory that is not there. A new target that may do so gets 422 `invalid_reservation`. One that comes to do so later is
not measured: `usage_bytes` is null and `debt_bytes` is the whole reservation. The check runs on each request and on each sweep.

| Other name for the same memory | Here | Python v0.6.3 |
|---|---|---|
| A thread id. `/proc/TID` works for each thread and shows the memory of the whole process | The process it belongs to (`Tgid`) is the target. The answer shows the pid of that process | Counted for each thread |
| A process that shares its address space (`clone` with `CLONE_VM`) | One target, found with `kcmp`. Where the kernel has no `kcmp`, only one process can be a target, and none beside a workload | Counted twice |
| A process that was in a cgroup and left it | A process and a cgroup are never both measured, see below | Counted twice |
| A process that was in a workload and left it | The workload is measured, the process for its memory less the anonymous memory of all workloads, see below | Counted twice |
| A process whose first thread has ended while others run | Not a target: the pid no longer has a start time that can be trusted | The pid is refused, a thread id is measured |
| A pid that was given to another process | Not measured: the start time differs | The same |
| A forked child | Measured. The kernel divides shared pages among the processes that map them (`Pss`) | The same |
| `/proc/PID/task/TID`, `/a/../b`, `/a/`, `//a` | A pid is a number and a cgroup path must be canonical. Anything else is refused | The same |
| A pid from another pid namespace | A pid is always read in the namespace of the daemon, where a process has one pid. A pid from inside a container names some other process or none | The same |
| Shared memory and `tmpfs` | Never counted for a process, and charged to one cgroup | The same |

**A process that moved.** Linux charges a page to the cgroup in which it was allocated and leaves it there when the process moves. Where a process is now therefore
does not say where its memory is charged: 300 MiB allocated in `/a` show up in `/a` and in the process, wherever it goes. The same holds for a child that was forked in `/a`
and never seen there. Only root can ask the kernel which cgroup a page belongs to (`/proc/kpagecgroup`). So the daemon does not guess: while one reservation names a cgroup,
another that names a process is refused, and the other way round, even if the two have nothing in common. Name a cgroup in both; cgroups that are not inside one another never share a charge.

**Workloads.** The same rule for workloads would make a process useless as a target as soon as anything runs, so there the daemon subtracts. A process is credited with
its anonymous memory (`Pss_Anon`) less the whole `anon` counter of each workload scope, and never with less than nothing. The counter includes the cgroups below the scope.
Of the pages that the process maps, those charged to a workload cannot be more than that counter, so what is left is surely charged elsewhere.

Nothing is taken off for what the members of the workload map. Which cgroup a page is charged to, only root can ask (`/proc/kpagecgroup`), and members may map pages
that are charged elsewhere, share pages among themselves, or share them with a process that left. A child that was forked in the workload and left shares its pages with
the parent that stayed: they count for the workload and not for the child. The same holds for a process that left while the members who stay brought memory from
elsewhere or share theirs, and for a process that shares its address space with a member of a cgroup below the scope.

The price: beside a workload with much anonymous memory, a reserved process gets too little credit, down to none, even if the two have nothing in common. The reservation
then owes more than it needs to, which errs towards less admission. GPU memory is not affected: NVML attributes it by pid. To measure a job exactly, run it in its own
cgroup and name that cgroup.

What remains: the counters of the kernel can lag by up to about 2 s, and they are read one after another. While memory is allocated or moves, a figure can be off until a later sweep.

## macOS

macOS has no cgroups, no PSI and no systemd. This is what takes their place on Apple Silicon.

| | Linux | macOS |
|---|---|---|
| Available memory | `MemAvailable` | The lowest of three: free, speculative and the larger of inactive and purgeable pages; free, purgeable and file-backed pages; `kern.memorystatus_level` percent of `hw.memsize`. The same as in Python |
| Pressure that stops admissions | PSI `some` 50, `full` 20 | The level of the kernel is warning or critical, 90 % of the compressor segments, 100 MiB/s written to swap, or less than 8 GiB free for swap. The limits of `[advanced]` below change this. `psi_guard = false` turns it off. The PSI fields of `/status` are null, `level` and `available_percent` are set |
| Boot | `boot_id` | `kern.bootsessionuuid` |
| A workload is | A cgroup | A session and process group, named by the pid and the start time of its first process |
| Memory of a workload | `memory.current` less file cache | What its largest process holds: the lower of resident memory and physical footprint. Python takes the resident memory |
| Memory of a reserved process | `Pss_Anon` | The lower of resident memory and physical footprint |
| `reserve --cgroup` | Measured | Refused with 422 |
| `reserve ... -- COMMAND` | In a scope of its own | The process of COMMAND is measured, without its children |
| GPU memory | NVML | Not measured by itself. What a process does not show as resident stays charged |

A figure that is missing, repeated or malformed is an error. The sweep then fails, or the admission is refused; it is never read as 0.

**Limits of the guard.** The table `[advanced]` of the configuration takes the key names of Python. `serve --advanced KEY=VALUE`, which can be repeated, overrides the file.
A number of 0 turns its check off. The defaults differ from those of Python, which also refuses at 60 % of the segments, at swap of half the memory and at 8 swap files.
Swap that was written long ago stays in use, so a healthy 16 GiB Mac at the normal level can be beyond all three and would admit nothing. The segments keep a higher limit as a backstop,
because macOS can stop when they run out while the level is still normal.

| Key | Value | Default |
|---|---|---|
| `macos_refuse_at_warning` | `true` or `false` | `true` |
| `macos_refuse_at_critical` | `true` or `false` | `true` |
| `macos_segments_percent` | 0 to 100, of the compressor segment limit | 90 |
| `macos_swap_used_percent` | 0 to 1000, of the physical memory | 0 |
| `macos_swapfiles` | 0 to 100, a whole number | 0 |
| `macos_swapout_bytes_per_s` | Bytes written to swap each second | `100MiB` |
| `macos_vm_free_bytes` | Bytes of disk free for swap | `8GiB` |

**Which group is it?** A group id can be used again once the group is empty. The daemon therefore keeps the first process of a workload unreaped until no other member is left, so `ps` may show it
as a zombie for that time. After a restart it is no longer the parent. Then the group counts as the workload's while its first process is there with the recorded start time, or
while a member that was seen in it before still is. If nothing proves it either way, the charge stays and nothing is signalled.

**Less exact than Linux.** Only the largest process of a workload is credited, since forked processes share pages and macOS counts them in each. For the same reason a process and a child
that it forked cannot both be the target of a reservation. A child that has called `exec` has a memory of its own and can. Two children of one parent can, and pages they still share count for both. A process that leaves the group of its workload is not stopped with it.
