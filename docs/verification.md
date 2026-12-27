# Verification

The checker is `verify.spec` of Blood's own `verify` package. It visits every state a model can reach. The models do not copy the rules:
they call `ballast.core`, the same functions that the daemon calls, and compare the result with a separate account of what should be true.

`spec/run.sh` runs every rule on every configuration. `spec/mutants.py` then breaks the real source of `ballast.core`, one line at a time,
builds the checker again and expects the named rule to fail. Each mutant is judged by its own rule alone.

## Rules

TLA means `formal/BallastdLedger.tla` of ballastd.

| Rule | Meaning | From | Mutants |
|---|---|---|---|
| ChargedOnce | Headroom is what was seen, less each charge or its use, whichever is larger | TLA ExactLedger, FlatHold; `ledger.py` | double, forget, clamp, doubleHold, forgetHold, doubleStart, assumeStart |
| CreditOnlyWhatIsGone | Only memory of a workload that is verified gone is credited, once, until the next sweep | TLA VerifiedCredit, UniqueCredit | earlyCredit, duplicate, staleCredit |
| NoOverbooking | All charges and reservations and the floor fit in the pool | `ledger.py` | overbook |
| NeverAdmitBelowFloor | No admission leaves less than the floor | TLA SafeDecision | noFloor |
| NeverStartBelowFloor | The same when an admitted workload starts | TLA SafeDecision | skipCheck |
| OneStartPerPool | One workload loads at a time in each pool | TLA OneStartup | noGate |
| NoDoubleGrant | Each live lease or reservation is in the ledger exactly once | `lease.py`, `reservation.py` | grantTwice, leak, leakHold |
| FreedExactlyOnce | What ended gives its charge back, once | TLA VerifiedCredit | freeTwice |
| IdsNeverReused | An identifier is never given out twice | `lease.py` | sameId |
| OnlyTheOwner | Nobody else renews or releases | `lease.py` | anyOwner, anyHoldOwner |
| EndedStaysEnded | A released lease is never live again | `lease.py` | renewStopping, releaseStopping |
| NoEarlyExpiry | Nothing expires before its time | TLA VerifiedTimers | earlyTimer, earlyHoldTimer, renewIgnored |
| ExpiredIsNotRenewed | A renewal after that time is refused | `lease.py` | renewExpired, renewExpiredHold |
| ExpiryLeavesNoneBehind | The expiry pass ends everything that is due | `lease.py` | lateTimer |
| BoundedQueue | No more waiters than the limit | new here | oneTooMany |
| QueueIsTheWaiters | The queue holds exactly those who wait, in order | new here | ghostWaiter |
| NobodyJumpsTheQueue | Nobody gets memory ahead of an earlier waiter for the same pool | new here | jumpQueue |
| NoAdmissionWhileDraining | A drain admits nobody | `service.py` | admitDraining |
| NoWaitPastDeadline | The deadline pass leaves nobody waiting who is due | `service.py` | lateDeadline |
| EveryWaitIsAnswered | Each wait ends (liveness) | TLA Progress | lateDeadline |
| NobodyStarves | Each waiter is served (liveness) | TLA Progress | jumpQueue |
| NoOrphanProcess | No process runs that the journal does not know | TLA LeaseRecovery | lose |
| LeaseSurvivesCrash | A running workload keeps its lease after a crash | TLA LeaseRecovery | neverAdopt, compactNoRun |
| ReleaseSurvivesCrash | A released lease does not come back | TLA LeaseRecovery | forgetStop, compactNoStop |
| RenewalSurvivesCrash | A confirmed renewal is kept | TLA LeaseRecovery | forgetRenewal |
| IdsNeverReusedAfterCrash | Also not after a restart | `lease.py` | forgetSerial, compactNoSerial |
| HoldSurvivesCrash | A confirmed reservation and its renewal are kept | `store` | loseHold, compactNoHolds |
| DropSurvivesCrash | A released reservation does not come back | `store` | forgetDrop, compactBeforeDrop |
| MemoryCountedOnce | No page counts for two reservations, or for a reservation and a workload | new here | threadIds, trustPlace, forgetInner, forgetPlace, onlyOnRequest |
| ApartIsMeasured | A target that surely shares nothing is neither refused nor left unmeasured | new here | tooWary, tooWaryOfGroups |
| CreditIsNotTheWorkloads | A process is never credited with more than it maps of memory charged outside the workload | new here | allCredit |
| DiskMatchesMemory | Replaying the journal gives the ledger in memory | `store` | forgetEnd, compactBeforeEnd |
| ComesBackUp | After a crash the daemon is up again (liveness) | TLA Recovery | stuckRestart, in the model |

## The journal

The recovery model can call the journal full at any moment. The next record then replaces it by a snapshot, as the daemon does. The snapshot is `Core.records`,
the same function in both. `Core.reflects` says whether the ledger already shows what a record says; while it does not, nothing is compacted.

`compactBeforeEnd` and `compactBeforeDrop` bring back a fault this daemon had: it wrote the record first and changed the ledger afterwards, so that the snapshot
kept what had just ended. Each of them takes two edits, since `Core.reflects` alone prevents the damage. One is in the model, because the order of the two
steps is in `src/daemon/engine.blood`, which the checker does not run. `tests/behaviour.py` forces a compaction at each kind of record in the real daemon.

## Targets

The attribution model runs `src/daemon/claims.blood`, which the daemon asks on each request and each sweep. Its world has a process with a second thread, a twin with the same
address space, a third process, four cgroups inside and beside one another, and the scope of a workload. Processes allocate and move, and each page stays charged where it was allocated.
The model takes from the kernel what the daemon reads there: which process a thread belongs to, who shares an address space and who is where. It found a twin inside a workload that the daemon had missed.
For MemoryCountedOnce and ApartIsMeasured no process leaves the workload. A second configuration lets processes leave and checks CreditIsNotTheWorkloads: the credit that
`claims.blood` computes from the pages a process maps and the pages charged to the workload scope is never more than the pages it maps that are charged elsewhere.
It has no forked children, which share pages, and no lag in the counters. `tests/behaviour.py` covers the fork on the real kernel; see `differences.md`.

## Fairness

- EveryWaitIsAnswered assumes that the clock goes on and that the deadline pass runs.
- NobodyStarves has no deadlines. It assumes that whoever holds memory gives it back some day, and that the daemon looks again at each waiter that would fit.
- ComesBackUp assumes that something starts the daemon again.

Without the clock, the holders or the second look, the checker shows a run in which somebody waits forever. `spec/run.sh` prints these as VIOLATED.

## Platforms

The proofs and the mutants are about code that has no I/O and is the same on every platform. They run on Linux and on macOS with the same result.
The parsers of `vm_stat` and `sysctl`, the choice of the lowest estimate and the rule that tells a process group from a later one with its id are unit tests over fixed text and
fixed facts, so they run on Linux too. `tests/smoke.py` and `tests/behaviour.py` put the real daemon through its steps on either system.

## What this does not show

- The models are small: two workloads and a reservation, two identifiers and five ticks, four clients and two places, two grants, a reservation and two crashes. A proof covers all states of that model, not every number.
- Pools are `ram`, `vram` and `cpu`. The rule is the same for each. The daemon itself has only memory pools, like the Python one: nothing measures or limits CPU.
- "Below the floor" is judged by the last sweep. Memory that another program takes after it is seen at the next one.
- The choice of victims, cooldowns, HTTP, the journal's bytes and process handling are not in the models. `tests` covers those on the real binary. The TLA rule CoolEvictsNobody is such a test.
- 15 of the 18 faults of the TLA specification have a mutant of the same name here. `overHold` has none, because the unsigned arithmetic would stop the program. `ignoreCool` and `earlyCool` concern cooldowns, which are not modelled.

## Benchmark on macOS

`bench/macos.py` starts both daemons in turn on one Apple Silicon Mac that was also in ordinary use, 12 rounds after a warm-up. Python is ballastd `v0.6.3` on Python 3.13.
Each figure is the median, with the quartiles in brackets.

| | Samples each | ballastd-blood 0.2.0 | Python |
|---|---|---|---|
| Start to `/ready`, ms | 12 | 30.3 (25.1 to 36.4) | 320.5 (314.7 to 341.4) |
| Acquire over HTTP, ms | 120 | 10.5 (10.0 to 11.1) | 35.7 (34.9 to 37.7) |
| Resident memory when idle, MiB | 12 | 3.2 (3.2 to 3.2) | 64.0 (64.0 to 64.1) |

It is one machine and one session, and says nothing about Linux or about a loaded daemon.

## Conformance

`build/spec walks N` prints every step that a small model allows from every state it reaches with N grants, with the status code, the number of leases and
reservations, and the headroom that must follow. `tests/conformance.py` replays them over HTTP against the built binary, or against the Python ballastd.
