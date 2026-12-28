# Native ballastd engine in Blood

27 December 2026, after the third fix round. Binary: sha256 `633f7ca12d205e5129faf9f3daea71ad77ca63d8d4640f6d69aa8a316dc92758`.
The tests, proofs and transcripts were run on it. The benchmark was run on the binary of round 2 and not repeated.
The baseline is Python ballastd at tag `v0.6.3`, which is the installed package.

Labels: **[M]** measured or observed in a saved file, **[I]** inferred, **[G]** guess.

## Result

- The binary works as daemon, command line client and MCP server. Behaviour tests 40 of 40, client tests 24 of 24, unit tests 15 of 15. **[M]**
- All 33 rules are proved, in 61 of 61 runs of the checker. All 59 deliberate faults are caught, and each rule has at least one. **[M]**
- Against Python, by the median: a lease is granted 13.2 times faster and released 5.3 times faster, a cold start is 15.9 times faster, and memory is 20.9 times smaller idle and 3.8 times smaller under load. **[M]**
- **Releasing a lease that was held for seconds takes about as long in both, 2.0 s at the median and up to 3.3 s.** The kernel sets that time, not the language. **[M]** for the times, **[I]** for the cause.
- It is not a replacement for the Python daemon. It has only the core, and Blood is pre-alpha.

## Fix round 3

A verification of round 2 left two medium findings open. Both were reproduced first. **[M]**

| Finding | Cause | Fix | Regression test |
|---|---|---|---|
| A workload process whose name is not UTF-8 made each sweep fail, and with it `/ready`, leases and reservations (503), while a reservation named a process. A reserved process with such a name blocked every other target (422) | Linux cuts a name at 15 bytes, also inside a character, and `/proc/PID/status` and `stat` were decoded strictly | What the kernel says about a process or a cgroup is decoded lossily. The configuration is still decoded strictly | `a_workload_process_with_a_name_that_is_not_text`, `a_workload_that_names_itself_so_that_it_is_not_text`, `a_reserved_process_that_takes_a_name_that_is_not_text` |
| A child that was forked in a workload and left it was counted beside it: 300 MiB as 453, with four children as 549 | The memory that the members map was taken for memory charged to the workload and mapped by nobody else. After a fork the parent and the child map the same pages | From a reserved process the whole anonymous memory of the workloads is subtracted | `a_child_forked_in_a_workload_that_leaves_is_not_counted_twice`, `members_that_share_or_brought_their_memory_hide_nothing` |

| 300 MiB in a workload, seen by the reservations of who left, in MiB **[M]** | Before | After |
|---|---|---|
| One forked child | 152 | 0 |
| Four forked children | 4 times 61 | 0 |
| Members brought memory from elsewhere | 300 | 3 |
| Members share memory by fork | 300 | 0 |

- **The exact answer is not available.** Without root the kernel does not say which cgroup a page is charged to. The new rule is a bound that is always on the safe side, apart from the lag of the kernel's counters.
- **Its price:** beside a workload with much anonymous memory a reserved process gets little or no credit, also if the two have nothing in common. An unrelated process of 300 MiB beside a workload of 300 MiB got 3 MiB. Name a cgroup to be measured exactly.
- The five tests above fail on the binary of round 2. `a_process_unrelated_to_a_small_workload_keeps_its_credit` covers what was already right.
- The model of targets now has a configuration in which processes leave the workload, with the rule CreditIsNotTheWorkloads. Forks are not in it; the tests cover them.

## Fix round 2

A second review found that one memory could still be counted under two names. Both findings were reproduced first, on this daemon and on Python `v0.6.3`, which has them too. **[M]**

| Finding | Cause | Fix | Regression test |
|---|---|---|---|
| High: eight reservations of 1 GiB for eight threads of one process were all granted | Targets were compared by pid, but `/proc/TID` works for every thread and shows the memory of the whole process | A thread id is resolved to its process (`Tgid`) on each request and each sweep, also for ids already in the journal | `a_thread_id_names_its_process`, `a_journal_that_names_threads_is_not_believed`, `a_process_whose_leader_has_ended_is_no_target` |
| Medium: a process that had left a reserved cgroup was counted beside it | Only its present cgroup was looked at, but memory stays charged where it was allocated | A process and a cgroup are never both measured. A second one gets 422; if both are in the journal, both are held in full. Beside a workload the process got credit only within two bounds, which round 3 replaced | `a_group_and_a_process_that_left_it_are_not_both_measured`, `a_process_that_left_a_workload_is_not_credited_for_its_memory` |
| Found here: two processes with one address space (`CLONE_VM`) were counted twice | They have different pids and different `Tgid` | Compared with `kcmp`, also with the members of workloads | `processes_that_share_their_memory_are_one_target` |

- **Looking at the present cgroup is not enough.** It cannot show the reported case, because the process has left by then. Without root the kernel does not say which cgroup a page belongs to. So the strict rule also refuses a process and a cgroup that have nothing in common; name a cgroup in both.
- One case beside a workload was left open in this round and is closed in round 3. `docs/differences.md` lists every other name that was checked.
- The six tests above fail on the binary of round 1. `a_reused_pid_is_another_process` covers a case that was already right.
- A model of targets was added. It found one more hole while it was written: a process outside a workload that shares its memory with one inside. That is fixed too.
- The test for targets that come to overlap now moves a process into a workload, since a process beside a cgroup is refused from the start.

## Fix round 1

An independent review found defects that the first version of this report did not know of. Each was reproduced first. **[M]**

| Finding | Cause | Regression test |
|---|---|---|
| High: compaction of the journal brought back released reservations, or the daemon did not start again | A record was written before the ledger changed. A compaction at that moment kept what had just ended | `compaction_at_every_commit_keeps_the_state` (11 kinds of record, 3 restarts each), `a_failed_compaction_loses_nothing`; model rules HoldSurvivesCrash and DropSurvivesCrash, 8 more mutants |
| High: one process could back many reservations | Nothing compared the targets with each other or with the workloads | `memory_is_never_attributed_twice`, `targets_that_come_to_overlap_are_held_in_full`, both also on Python |
| Medium: 503 when the capacity is below the physical memory | Used memory was also reported as available, and the sweep then refused itself | `a_capacity_below_the_physical_memory`, also on Python |
| A tracked `.pyc` held a personal path | `bench/__pycache__` was not ignored, and the scan skipped binary files | the scan now reads binary files |
| `link connect` failed without the parent directory | Only the last directory was made | `links_in_a_new_directory` |

All new behaviour tests fail on the old binary. Forced compaction damaged its state at 10 of the 11 kinds of record, five of them through the `--fake` fault below. The same work showed five more faults, fixed with them:

- After a compaction and two restarts, `--fake` lost its leases.
- A cgroup path that ends in `/` got past the checks.
- A process whose memory cannot be read was accepted as a target.
- Repeating the same attribution was refused; Python accepts it.
- A compaction that failed made the request fail, although its record was safe.

**The first model did not contain compaction or reservations after a crash.** Its proofs were right, but about too little.

## Benchmark

Benchmark commit: not recorded. The figures are from the binary of fix round 2, and the first commit of this repository already holds the report of fix round 3, so the measured commit predates the published history.

Same machine, session, client, configuration, transport (loopback HTTP, a new connection for each request) and kernel files for telemetry. 10 rounds for each daemon, order alternating, one daemon at a time. Both ran outside the no-network container, because they need cgroups that systemd delegates.

### Latency, in ms **[M]**

| Measure | n each | Blood p50 | p95 | p99 | Python p50 | p95 | p99 | p50 ratio | Round 1: Blood p50 | Python p50 | Ratio |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Cold start to first `/health` | 40 | 16.443 | 25.475 | 27.213 | 260.885 | 284.427 | 308.621 | 15.9 | 15.030 | 265.078 | 17.6 |
| Lease acquire | 1000 | 2.125 | 3.177 | 11.775 | 28.073 | 37.386 | 42.236 | 13.2 | 2.037 | 28.577 | 14.0 |
| Lease release, just after acquire | 1000 | 2.202 | 3.602 | 4.906 | 11.633 | 17.008 | 269.852 | 5.3 | 2.145 | 13.434 | 6.3 |
| Lease release, after 3 s held | 20 | 2060.202 | 2194.386 | 2256.872 | 2032.709 | 3307.956 | 3316.154 | 1.0 | 1744.383 | 2032.602 | 1.2 |
| Reserve | 2000 | 0.546 | 0.938 | 1.212 | 2.225 | 3.080 | 3.561 | 4.1 | 0.545 | 2.487 | 4.6 |
| Release a reservation | 2000 | 0.508 | 0.886 | 1.164 | 1.041 | 1.571 | 1.808 | 2.0 | 0.500 | 1.218 | 2.4 |
| `/health` | 2000 | 0.147 | 0.186 | 0.212 | 0.265 | 0.564 | 0.653 | 1.8 | 0.155 | 0.255 | 1.7 |

- **The fixes of round 2 show no clear cost here.** The new and the round 1 binary, 5 interleaved rounds each, p50: acquire 1.891 and 2.118 ms, release 1.983 and 2.304 ms, reserve 0.547 and 0.618 ms, `/health` 0.154 and 0.165 ms. Cold start was 20.801 and 16.142 ms, with only 10 starts each.
- The reservations in the benchmark name no process, so the cost of the new comparisons is not in these numbers.
- **`/health`** takes either about 0.04 ms or about 0.15 ms in a round, with all binaries. The 5.8 of the first session had more of the fast rounds; do not quote it.
- **The tail of release.** 5 of 1000 Blood releases and 23 of 1000 Python releases took over 100 ms. The slowest took 2,569 ms and 2,806 ms. Blood's p99 does not show its five.
- With n = 20 or 40, p99 is simply the slowest one.

### Memory, median of 10 rounds **[M]**

| State | Measure | Blood | Python | Ratio | Ratio in round 1 |
|---|---|---|---|---|---|
| Idle, 3 s after start | RSS | 2.8 MiB | 58.5 MiB | 20.9 | 20.8 |
| | PSS | 1.6 MiB | 52.2 MiB | 32.7 | 32.6 |
| 20 leases and 20 reservations | RSS | 21.0 MiB | 78.9 MiB | 3.8 | 3.8 |
| | PSS | 17.5 MiB | 70.6 MiB | 4.0 | 3.9 |

Each daemon was one process at both moments. The `sleep` workloads are the same for both and are not counted.

### A later Python **[M]**

Commit `c556a29` is 20 commits after `v0.6.3`, still calls itself 0.6.3 and has a queue of its own. A separate run of 5 rounds in round 1, p50 in ms, Blood and then Python:
cold start 13.396 and 305.843, acquire 2.261 and 30.198, release 2.380 and 14.208, release after 3 s 1617.681 and 2043.575, reserve 0.575 and 2.726.
Memory: 2.8 and 63.1 MiB idle, 21.0 and 83.8 MiB under load. It ran from its source archive with the packages of the installed `v0.6.3`; both name the same dependencies.

### What limits each number

- **Cold start, Python:** importing the server module alone takes 238 ms **[M]**, so imports are most of the 261 ms **[I]**. **Blood:** the program starts and prints its version in 0.35 ms **[M]**. The rest is opening the journal, setting up cgroups and the first sweep **[I]**.
- **Acquire:** Blood flushes to disk 2 times and Python 5 times, the same in 20 of 20 traced requests **[M]**. One flush takes 0.32 to 0.43 ms here (median, by session) **[M]**. So flushes are about 0.6 to 0.9 ms of Blood's 2.0 ms, but only about 2 ms of Python's 26 ms **[I]**. Python also starts each workload through a new interpreter, which takes 7 ms by itself **[M]**. The rest is Python code and thread changes **[G]**.
- **Release:** both flush 2 times **[M]**. Python's group near 270 ms fits its 0.25 s poll **[I]**.
- **Release after 3 s, and the 2 s tail:** the processes are gone in about 0.25 ms, but the kernel's `memory.stat` still shows their memory for another 593 to 1,212 ms **[M]**, separate probe. Both daemons wait for it, because crediting memory early would break the safety rule **[I]**.
- **Reserve:** 1 flush in both **[M]**. Blood's 0.546 ms is mostly that flush **[I]**.
- **Memory:** Blood grows from 2.8 to 21 MiB when the first workload is measured, because it then loads NVIDIA's NVML library **[I]**. Python's 58 MiB are the interpreter and its modules **[I]**.

### Conditions and limits

- 1-minute load average 0.75 to 2.62 at the edges of the rounds; governor `performance`; 20 cores; at least 23.0 GiB available memory. **[M]**
- Several model servers and a Python ballastd stayed up. Most swap was in use (about 15.7 of 16 GiB). **[M]**
- The workload is `sleep`. Real model servers take seconds to load, so users would barely notice the faster acquire **[I]**.
- A keep-alive series is in the raw data but not in the table. Python takes 41 ms there against 0.08 ms. That fits delayed TCP acknowledgement, not work by ballastd **[I]**, so it would flatter Blood.

## Model checking

The checker runs the daemon's own ledger code, not a copy of its rules. A fault is an edit of that real source; `stuckRestart` edits the model, and the two `compactBefore` faults edit both. Counterexamples have 1 to 7 steps. **[M]**

| Model | Rule | Result | States, per configuration | Mutants caught (counterexample steps) |
|---|---|---|---|---|
| ledger | ChargedOnce | proved 3 of 3 | 677,102, 35,254, 1,039,120 | double (4), forget (2), clamp (5), doubleHold (4), forgetHold (1), doubleStart (4), assumeStart (2) |
| ledger | CreditOnlyWhatIsGone | proved 3 of 3 | 677,102, 35,254, 1,039,120 | earlyCredit (5), duplicate (5), staleCredit (6) |
| ledger | NeverAdmitBelowFloor | proved 3 of 3 | 677,102, 35,254, 1,039,120 | noFloor (2) |
| ledger | NeverStartBelowFloor | proved 3 of 3 | 677,102, 35,254, 1,039,120 | skipCheck (5) |
| ledger | NoOverbooking | proved 3 of 3 | 677,102, 35,254, 1,039,120 | overbook (2) |
| ledger | OneStartPerPool | proved 3 of 3 | 677,102, 35,254, 1,039,120 | noGate (4) |
| lifecycle | EndedStaysEnded | proved 3 of 3 | 50,966, 38,234, 38,234 | renewStopping (3), releaseStopping (3) |
| lifecycle | ExpiredIsNotRenewed | proved 3 of 3 | 50,966, 38,234, 38,234 | renewExpired (4), renewExpiredHold (4) |
| lifecycle | ExpiryLeavesNoneBehind | proved 3 of 3 | 50,966, 38,234, 38,234 | lateTimer (4) |
| lifecycle | FreedExactlyOnce | proved 3 of 3 | 50,966, 38,234, 38,234 | freeTwice (3) |
| lifecycle | IdsNeverReused | proved 3 of 3 | 50,966, 38,234, 38,234 | sameId (2) |
| lifecycle | NoDoubleGrant | proved 3 of 3 | 50,966, 38,234, 38,234 | grantTwice (1), leak (3), leakHold (2) |
| lifecycle | NoEarlyExpiry | proved 3 of 3 | 50,966, 38,234, 38,234 | earlyTimer (3), earlyHoldTimer (3), renewIgnored (5) |
| lifecycle | OnlyTheOwner | proved 3 of 3 | 50,966, 38,234, 38,234 | anyOwner (2), anyHoldOwner (2) |
| queue | BoundedQueue | proved 1 of 1 | 742 | oneTooMany (4) |
| queue | NoAdmissionWhileDraining | proved 1 of 1 | 742 | admitDraining (2) |
| queue | NoWaitPastDeadline | proved 1 of 1 | 742 | lateDeadline (5) |
| queue | NobodyJumpsTheQueue | proved 1 of 1 | 742 | jumpQueue (3) |
| queue | QueueIsTheWaiters | proved 1 of 1 | 742 | ghostWaiter (4) |
| queue | EveryWaitIsAnswered | proved 1 of 1 | 742 | lateDeadline (6) |
| queue | NobodyStarves | proved 1 of 1 | 85 | jumpQueue (2) |
| attribution | MemoryCountedOnce | proved 1 of 1 | 11,648 | threadIds (3), trustPlace (4), forgetInner (3), forgetPlace (3), onlyOnRequest (3) |
| attribution | CreditIsNotTheWorkloads | proved 1 of 1 | 1,728 | allCredit (2) |
| attribution | ApartIsMeasured | proved 1 of 1 | 11,648 | tooWary (2), tooWaryOfGroups (2) |
| recovery | ComesBackUp | proved 1 of 1 | 27,166 | stuckRestart (model) (2) |
| recovery | DiskMatchesMemory | proved 1 of 1 | 27,166 | forgetEnd (4), compactBeforeEnd (model and guard) (5) |
| recovery | DropSurvivesCrash | proved 1 of 1 | 27,166 | forgetDrop (4), compactBeforeDrop (model and guard) (5) |
| recovery | HoldSurvivesCrash | proved 1 of 1 | 27,166 | loseHold (3), compactNoHolds (4) |
| recovery | IdsNeverReusedAfterCrash | proved 1 of 1 | 27,166 | forgetSerial (4), compactNoSerial (6) |
| recovery | LeaseSurvivesCrash | proved 1 of 1 | 27,166 | neverAdopt (5), compactNoRun (6) |
| recovery | NoOrphanProcess | proved 1 of 1 | 27,166 | lose (2) |
| recovery | ReleaseSurvivesCrash | proved 1 of 1 | 27,166 | forgetStop (6), compactNoStop (7) |
| recovery | RenewalSurvivesCrash | proved 1 of 1 | 27,166 | forgetRenewal (6) |

NobodyStarves and EveryWaitIsAnswered are liveness rules with stated fairness: the clock goes on, holders give memory back some day, and the daemon looks again at waiters. Without any one of these the checker finds an endless wait, as expected (3 of 3 runs). Sources in Python and TLA for each rule are in `docs/verification.md`.

**Conformance [M]:** the model's own walks were replayed over HTTP. Blood agrees in 581 of 581 (2,129 steps) and in 4,757 of 4,757 (25,041 steps). Python agrees in the same 581 of 581.

**Not proved:**

- The models are small (two workloads, one reservation, a few clients, five ticks, two crashes). A proof covers every state of that model, not every size.
- CPU admission is proved for the general rule only. The daemon has memory pools only, like Python.
- 15 of the 18 TLA faults are mirrored. `overHold` cannot be expressed, and `ignoreCool` and `earlyCool` concern cooldowns, which are tested but not modelled.
- HTTP, journal bytes, choice of victims and process handling are tested, not proved.
- What the kernel says about a process (`Tgid`, `kcmp`, its cgroup) is an input of the attribution model. A process that leaves a workload is in it only for the rule about its credit, and forks and the lag of the counters are not in it.
- The order of "change the ledger, then write" is in the daemon, which the checker does not run. Tests force it at each kind of record.

## The real program **[M]**

| Transcript | Shows |
|---|---|
| Command line | `status`, `run`, `reserve`, `link`. Exit codes: 0, that of the command (9), 2 bad argument, 3 unreachable, 4 refused, 5 wrong token, 127 no such program, 143 after SIGTERM, with the reservation released |
| curl | All 12 core routes. Without a token 11 answer 401 and `/health` 200. Wrong owner 409, second release 404, does not fit 409, unknown field 422, a target counted twice 422, also by thread id and for a process beside a cgroup, body over 64 KiB 413 |
| MCP | 16 requests over stdio: handshake, tool list, lease and reservation life, wrong owner, `../drain` as an identifier refused, unknown method, broken JSON |

The Python client works against the Blood daemon and the other way round.

## Security

**Attack surface added:** one HTTP port on loopback while the daemon runs, one MCP process on stdio, one state directory. Nothing is installed or left running.

| Part | Protection | Evidence **[M]** |
|---|---|---|
| Address | Loopback only, other hosts refused at the start | `ss -ltnp`: `127.0.0.1:18091`, `ballastd-blood` |
| Routes | Bearer token on all but `/health`, compared as BLAKE3 digests in constant time | 401 on 11 of 11 routes without a token, 401 with a wrong one, 403 for a read token on `/drain` |
| Fail closed | No start without a token of 16 characters or more; unknown configuration refused | behaviour test `it_refuses_to_start_unsafely` |
| Input | Limits on head, body, depth, time and connections | 413 for 70,000 bytes, 422 for an unknown field |
| Launching | Only configured programs; no descriptor of the daemon or token is passed on | behaviour tests |
| Build and proofs | Docker without network, capabilities or host secrets, read-only root | only `lo`, no route, "Network is unreachable", `CapEff` 0, `NoNewPrivs` 1 |
| Files | Scan of all tracked files, also binary ones, for keys, tokens, addresses, machine name and home paths | no matches; the binary holds no home path |

- No cryptography or TLS was written. The constant-time comparison comes from Blood's standard library and was not timed.
- Any program of the same user can read the daemon's token from its environment.
- `link` has no pairing, because there is no TLS. It only stores an address, and the client sends a token only to loopback or to a Tailscale address.
- No sanitizer or fuzzing run was made. Blood's compiler has had no independent audit.

## Differences and deviations

- **Reference:** tag `v0.6.3`, the same as the installed package file for file. The TLA files came from a later commit (`d8edb97`).
- **Network:** `blood pkg lock` needed the network, once in each round. Its checksums are in `package.lock`. Everything else in Blood ran without a network.
- **Queue:** the bounded, first come first served queue is not in Python `v0.6.3`, where each request waits by itself. Later commits have a queue (`orchestrator/queue.py`); this one is not modelled on it.
- **Store:** a journal with checksums, not SQLite.
- **Attribution:** stricter than Python, see above.
- **Left out:** readiness probes, Docker workloads, metrics, dashboard, Auto Optimise, TLS pairing. The full list is in `docs/differences.md`.

## Friction with Blood 0.0.25

- `blood pkg lock` fails offline, and a toolchain cache inside the workspace is refused.
- Everyday pieces are missing: no `join` or `contains` on arrays, no `for` over a buffer, and frequent explicit `move` and `clone`.
- File descriptors are linear values. That is safe, but it shapes all code that handles connections and children.
- The checker's conformance helper cannot do I/O, so the walks are exported and replayed from Python.
- The linker warning about `-z pack-relative-relocs` is harmless.
- What worked well: one ledger source for daemon and checker, short counterexamples, one small binary, builds that repeat byte for byte.

Tests found real defects in this daemon, now fixed: a delayed answer was lost when the client had asked to close the connection, workloads inherited one extra descriptor, and memory of an attributed process was read as zero. Two rules were also too weak to see their fault and were made stricter.

## Next

1. Keep Python in production. **[I]**
2. The cheapest gains for Python are probably fewer commits per acquire and a lighter launcher than a new interpreter. **[G]**
3. Before any real use of the Blood daemon: fuzz the HTTP and journal parsers, and let it run for days beside the live one. The review shows why. **[I]**
