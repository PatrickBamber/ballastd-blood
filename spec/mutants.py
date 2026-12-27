import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / ".tmp" / "mutants"
LEDGER = "src/core/ledger.blood"
RECORD = "src/core/record.blood"
CLAIMS = "src/daemon/claims.blood"
RESTART = "src/spec/recovery.blood"

MUTANTS = [
    ("double", "ledger", "ChargedOnce", LEDGER, "above(j.charge[pool], j.used[pool])", "j.charge[pool]"),
    ("forget", "ledger", "ChargedOnce", LEDGER, "for j in c.jobs { sum += j.debt(pool) }", "for j in c.jobs { if j.phase != Phase.Starting { sum += j.debt(pool) } }"),
    ("clamp", "ledger", "ChargedOnce", LEDGER, "    has.to_i64() - c.job_debt(pool).to_i64() - c.hold_debt(pool).to_i64()\n", "    let left = has.to_i64() - c.job_debt(pool).to_i64() - c.hold_debt(pool).to_i64()\n    if left < 0 { 0 } else { left }\n"),
    ("doubleHold", "ledger", "ChargedOnce", LEDGER, ".Some(used) => above(h.bytes, used),", ".Some(_) => h.bytes,"),
    ("forgetHold", "ledger", "ChargedOnce", LEDGER, "for h in c.holds { sum += h.debt(pool) }", "for h in c.holds { sum += h.debt(pool) * 0 }"),
    ("doubleStart", "ledger", "ChargedOnce", LEDGER, "if j.phase == Phase.Reserved || !j.measured {", "if j.phase == Phase.Reserved || j.phase == Phase.Starting || !j.measured {"),
    ("assumeStart", "ledger", "ChargedOnce", LEDGER, "if j.phase == Phase.Reserved || !j.measured {", "if j.phase == Phase.Starting {\n        0\n    } else if j.phase == Phase.Reserved || !j.measured {"),
    ("earlyCredit", "ledger", "CreditOnlyWhatIsGone", LEDGER, "    let .Some(at) = c.job_at(lease) else { fail Refusal.UnknownLease }\n    c.jobs[at].phase = Phase.Stopping\n", "    let .Some(at) = c.job_at(lease) else { fail Refusal.UnknownLease }\n    for p in 0..c.pools.len() { c.pools[p].credit += c.jobs[at].used[p] }\n    c.jobs[at].phase = Phase.Stopping\n"),
    ("duplicate", "ledger", "CreditOnlyWhatIsGone", LEDGER, "c.pools[p].credit += c.jobs[at].used[p]", "c.pools[p].credit += c.jobs[at].used[p] * 2"),
    ("staleCredit", "ledger", "CreditOnlyWhatIsGone", LEDGER, "        c.pools[p].credit = 0\n", ""),
    ("overbook", "ledger", "NoOverbooking", LEDGER, "c.headroom(p) < (c.pools[p].floor + need[p]).to_i64()", "c.headroom(p) < c.pools[p].floor.to_i64()"),
    ("noFloor", "ledger", "NeverAdmitBelowFloor", LEDGER, "c.headroom(p) < (c.pools[p].floor + need[p]).to_i64()", "c.headroom(p) < need[p].to_i64()"),
    ("skipCheck", "ledger", "NeverStartBelowFloor", LEDGER, "            if c.headroom(p) < c.pools[p].floor.to_i64() { fail Refusal.Short(p) }\n", ""),
    ("noGate", "ledger", "OneStartPerPool", LEDGER, "if j.phase == Phase.Starting && j.charge[p] > 0 { fail Refusal.StartInFlight(p) }", "let _ = j.phase"),
    ("grantTwice", "lifecycle", "NoDoubleGrant", LEDGER, "    c.jobs.push(move job)\n", "    c.jobs.push(job.clone())\n    c.jobs.push(move job)\n"),
    ("leak", "lifecycle", "NoDoubleGrant", LEDGER, "    let _ = c.jobs.remove(at) ?? fail Refusal.UnknownLease\n", "    let _ = at\n"),
    ("leakHold", "lifecycle", "NoDoubleGrant", LEDGER, "    c.holds.remove(at) ?? fail Refusal.UnknownHold\n", "    c.holds[at].clone()\n"),
    ("freeTwice", "lifecycle", "FreedExactlyOnce", LEDGER, "    if c.jobs[at].measured && c.observed_at < verified_at {\n        for p in 0..c.pools.len() { c.pools[p].credit += c.jobs[at].used[p] }", "    if verified_at == 0 {\n        for p in 0..c.pools.len() { c.pools[p].credit += c.jobs[at].charge[p] }"),
    ("sameId", "lifecycle", "IdsNeverReused", LEDGER, "    c.serial += 1\n", ""),
    ("anyOwner", "lifecycle", "OnlyTheOwner", LEDGER, "    if c.jobs[at].owner != owner { fail Refusal.LeaseOwnerMismatch }\n", "    let _ = owner\n"),
    ("anyHoldOwner", "lifecycle", "OnlyTheOwner", LEDGER, "    if c.holds[at].owner != owner { fail Refusal.HoldOwnerMismatch }\n", "    let _ = owner\n"),
    ("renewStopping", "lifecycle", "EndedStaysEnded", LEDGER, "    if c.jobs[at].phase == Phase.Stopping { fail Refusal.LeaseStopping }\n    c.jobs[at].renewed = now\n", "    c.jobs[at].renewed = now\n"),
    ("releaseStopping", "lifecycle", "EndedStaysEnded", LEDGER, "    if c.jobs[at].phase == Phase.Stopping { fail Refusal.LeaseStopping }\n    c.jobs[at].phase = Phase.Stopping\n", "    c.jobs[at].phase = Phase.Stopping\n"),
    ("earlyTimer", "lifecycle", "NoEarlyExpiry", LEDGER, "at != NEVER && now >= at", "at != NEVER && now + 1 >= at"),
    ("earlyHoldTimer", "lifecycle", "NoEarlyExpiry", LEDGER, "    now >= h.expires()\n", "    now + 1 >= h.expires()\n"),
    ("renewIgnored", "lifecycle", "NoEarlyExpiry", LEDGER, "(if j.renewed > j.armed { j.renewed } else { j.armed }) + j.idle", "j.armed + j.idle"),
    ("renewExpired", "lifecycle", "ExpiredIsNotRenewed", LEDGER, "    if c.jobs[at].is_expired(now) { fail Refusal.LeaseExpired }\n", ""),
    ("renewExpiredHold", "lifecycle", "ExpiredIsNotRenewed", LEDGER, "    if c.holds[at].is_expired(now) { fail Refusal.HoldExpired }\n", ""),
    ("lateTimer", "lifecycle", "ExpiryLeavesNoneBehind", LEDGER, "at != NEVER && now >= at", "at != NEVER && now > at"),
    ("oneTooMany", "queue", "BoundedQueue", LEDGER, "c.queue.len() >= c.queue_limit", "c.queue.len() > c.queue_limit"),
    ("ghostWaiter", "queue", "QueueIsTheWaiters", LEDGER, "    c.dequeue(ticket)\n    c.jobs.push(move job)\n", "    c.jobs.push(move job)\n"),
    ("jumpQueue", "queue", "NobodyJumpsTheQueue", LEDGER, "if shares(t.need, need) { return true }", "if shares(t.need, need) { return false }"),
    ("admitDraining", "queue", "NoAdmissionWhileDraining", LEDGER, "    if c.draining { fail Refusal.Draining }\n    c.satisfiable(need)?\n", "    c.satisfiable(need)?\n"),
    ("lateDeadline", "queue", "NoWaitPastDeadline", LEDGER, "if now >= t.deadline { out.push(t.id) }", "if now > t.deadline { out.push(t.id) }"),
    ("lateDeadline", "queue", "EveryWaitIsAnswered", LEDGER, "if now >= t.deadline { out.push(t.id) }", "if now > t.deadline { out.push(t.id) }"),
    ("jumpQueue", "queue", "NobodyStarves", LEDGER, "if shares(t.need, need) { return true }", "if shares(t.need, need) { return false }"),
    ("lose", "recovery", "NoOrphanProcess", RECORD, "            c.jobs.push(job.clone())\n", ""),
    ("neverAdopt", "recovery", "LeaseSurvivesCrash", RECORD, "alive && c.jobs[at].phase == Phase.Running", "alive && c.jobs[at].phase == Phase.Starting"),
    ("forgetStop", "recovery", "ReleaseSurvivesCrash", RECORD, "c.jobs[at].phase = Phase.Stopping", "c.jobs[at].phase = c.jobs[at].phase"),
    ("forgetRenewal", "recovery", "RenewalSurvivesCrash", RECORD, "c.jobs[i].renewed = at", "c.jobs[i].armed = at"),
    ("forgetSerial", "recovery", "IdsNeverReusedAfterCrash", RECORD, "if serial > c.serial { c.serial = serial }", "if serial > c.serial { c.serial = c.serial }"),
    ("forgetEnd", "recovery", "DiskMatchesMemory", RECORD, ".End { lease } => c.jobs.retain({ j => j.lease != lease }),", ".End { lease } => c.jobs.retain({ j => j.lease != lease || true }),"),
    ("loseHold", "recovery", "HoldSurvivesCrash", RECORD, "            c.holds.push(hold.clone())\n", ""),
    ("forgetDrop", "recovery", "DropSurvivesCrash", RECORD, ".Drop { id } => c.holds.retain({ h => h.id != id }),", ".Drop { id } => c.holds.retain({ h => h.id != id || true }),"),
    ("compactNoHolds", "recovery", "HoldSurvivesCrash", RECORD, "    for h in c.holds { out.push(.Keep(h.clone())) }\n", ""),
    ("compactNoRun", "recovery", "LeaseSurvivesCrash", RECORD, "        if j.phase == Phase.Running || j.phase == Phase.Stopping { out.push(.Run(j.lease)) }\n", ""),
    ("compactNoStop", "recovery", "ReleaseSurvivesCrash", RECORD, "        if j.phase == Phase.Stopping { out.push(.Stop(j.lease)) }\n", ""),
    ("compactNoSerial", "recovery", "IdsNeverReusedAfterCrash", RECORD, "[.Serial(c.serial)]", "[.Serial(0)]"),
    ("compactBeforeDrop (model and guard)", "recovery", "DropSurvivesCrash", (
        (RECORD, ".Drop { id } => c.hold_at(id) is .None,", ".Drop { .. } => true,"),
        (RESTART, "                    let _ = n.core.release_hold(s.kept[0].id, \"b\")?\n                    write(mut n, .Drop(s.kept[0].id))\n", "                    write(mut n, .Drop(s.kept[0].id))\n                    let _ = n.core.release_hold(s.kept[0].id, \"b\")?\n"),
    )),
    ("compactBeforeEnd (model and guard)", "recovery", "DiskMatchesMemory", (
        (RECORD, ".End { lease } => c.job_at(lease) is .None,", ".End { .. } => true,"),
        (RESTART, "                    n.core.job_gone(s.processes[at].id, 0)?\n                    write(mut n, .End(s.processes[at].id))\n", "                    write(mut n, .End(s.processes[at].id))\n                    n.core.job_gone(s.processes[at].id, 0)?\n"),
    )),
    ("threadIds", "attribution", "MemoryCountedOnce", CLAIMS, "return if a.space == b.space {", "return if a.pid == b.pid && a.ticks == b.ticks {"),
    ("trustPlace", "attribution", "MemoryCountedOnce", CLAIMS, "    if a.cgroup is .None || b.cgroup is .None {\n", "    if false {\n"),
    ("forgetInner", "attribution", "MemoryCountedOnce", CLAIMS, "    if c.cgroup is .Some(path) { ballast.host.in_scope(scope, path) } else { false }\n", "    false\n"),
    ("forgetPlace", "attribution", "MemoryCountedOnce", CLAIMS, "    if c.group is .Some(group) && ballast.host.in_scope(group, scope) { return true }\n", "    if c.group is .Some(group) && c.cgroup is .Some(_) && ballast.host.in_scope(group, scope) { return true }\n"),
    ("onlyOnRequest", "attribution", "MemoryCountedOnce", CLAIMS, "out.push(conflict(claim, scopes, others) is .None)", "out.push(conflict(claim, scopes, others) is .None || true)"),
    ("tooWary", "attribution", "ApartIsMeasured", CLAIMS, "return if a.space == b.space {", "return if a.space == b.space || true {"),
    ("tooWaryOfGroups", "attribution", "ApartIsMeasured", CLAIMS, "    if a.cgroup is .None || b.cgroup is .None {\n", "    if a.cgroup is .None || b.cgroup is .None || a.inode != b.inode {\n"),
    ("allCredit", "attribution", "CreditIsNotTheWorkloads", CLAIMS, "if used > workloads { used - workloads } else { 0 }", "used"),
    ("stuckRestart (model)", "recovery", "ComesBackUp", RESTART, "                .Recover => {\n", "                .Recover => {\n                    if s.disk.jobs.len() > 0 { return .None }\n"),
]


def run(number):
    name, model, rule, *change = MUTANTS[number]
    edits = change[0] if len(change) == 1 else [change]
    home = WORK / str(number)
    shutil.rmtree(home, ignore_errors=True)
    home.mkdir(parents=True)
    shutil.copytree(ROOT / "src", home / "src")
    for extra in ("package.blood", "package.lock"):
        shutil.copy(ROOT / extra, home / extra)
    for file, old, new in edits:
        path = home / file
        text = path.read_text()
        if text.count(old) != 1:
            return False, f"BROKEN MUTANT | {name} | {rule} | the source has {text.count(old)} matches"
        path.write_text(text.replace(old, new))
    built = subprocess.run(["blood", "build", "ballast.spec.main", "-o", "spec"], cwd=home, capture_output=True, text=True)
    if built.returncode:
        return False, f"BROKEN MUTANT | {name} | {rule} | {(built.stdout + built.stderr)[:600]}"
    listed = subprocess.run(["./spec"], cwd=home, capture_output=True, text=True).stdout.splitlines()
    picked = [row.split(" | ")[0] for row in listed if row.split(" | ")[1] == model and row.split(" | ")[3] == rule]
    out = subprocess.run(["./spec", *picked], cwd=home, capture_output=True, text=True)
    hits = [row for row in out.stdout.splitlines() if row.startswith("VIOLATED")]
    shutil.rmtree(home, ignore_errors=True)
    if not hits:
        return False, f"MISSED | {name} | {model} | {rule} | {out.stdout.strip()} {out.stderr[:300]}"
    steps = min(hits, key=lambda row: int(re.search(r"steps=(\d+)", row).group(1)))
    return True, f"CAUGHT | {name} | {model} | {rule} | {len(hits)} of {len(picked)} configurations | " + " | ".join(steps.split(" | ")[4:])


def main():
    picked = [int(a) for a in sys.argv[1:]] or range(len(MUTANTS))
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(run, picked))
    for _, line in results:
        print(line)
    caught = sum(ok for ok, _ in results)
    print(f"{caught} of {len(results)} mutants caught")
    return 0 if caught == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
