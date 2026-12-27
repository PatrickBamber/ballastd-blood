import json
import math
import sys
from pathlib import Path


def rank(values, q):
    values = sorted(values)
    return values[max(0, math.ceil(q * len(values)) - 1)]


def main(folder):
    folder = Path(folder)
    rows = [json.loads(line) for line in (folder / "rounds.jsonl").read_text().splitlines()]
    colds = [json.loads(line) for line in (folder / "cold_start.jsonl").read_text().splitlines()]
    kinds = ("blood", "python")
    print("| measure | n each | Blood p50 | p95 | p99 | Python p50 | p95 | p99 | ratio of p50 |\n|---|---|---|---|---|---|---|---|---|")
    series = [("cold start", {k: [r["cold_ns"] for r in colds + rows if r["kind"] == k] for k in kinds})]
    for name in rows[0]["ns"]:
        series.append((name, {k: [x for r in rows if r["kind"] == k for x in r["ns"][name]] for k in kinds}))
    for name, got in series:
        cells = [f"{rank(got[k], q) / 1e6:.3f}" for k in kinds for q in (0.5, 0.95, 0.99)]
        print(f"| {name} (ms) | {len(got['blood'])} | {' | '.join(cells)} | {rank(got['python'], 0.5) / rank(got['blood'], 0.5):.1f}x |")
    print("\n| memory, median of rounds (range) | Blood | Python | ratio |\n|---|---|---|---|")
    for state in ("idle", "after_latency", "loaded"):
        for field in ("VmRSS_kib", "Pss_kib", "Private_Dirty_kib"):
            sums = {k: [sum(p[field] for p in r[state]) / 1024 for r in rows if r["kind"] == k] for k in kinds}
            cells = [f"{rank(sums[k], 0.5):.1f} MiB ({min(sums[k]):.1f} to {max(sums[k]):.1f})" for k in kinds]
            print(f"| {state} {field[:-4]} | {' | '.join(cells)} | {rank(sums['python'], 0.5) / rank(sums['blood'], 0.5):.1f}x |")
    procs = {k: sorted({len(r[s]) for r in rows if r["kind"] == k for s in ("idle", "loaded")}) for k in kinds}
    syncs = [int(r["syncs"]) for r in rows if r["syncs"]]
    probe = [x for line in (folder / "fdatasync.jsonl").read_text().splitlines() for x in json.loads(line)["ns"]]
    loads = [float(r[w]["loadavg"][0]) for r in rows for w in ("before", "after")]
    print(f"\ndaemon processes: {procs}; journal syncs per Blood round: {sorted(set(syncs))}")
    print(f"raw 200-byte append + fdatasync: p50 {rank(probe, 0.5) / 1e6:.3f} ms, p99 {rank(probe, 0.99) / 1e6:.3f} ms, n={len(probe)}")
    print(f"load average (1 min) at round edges: {min(loads)} to {max(loads)}")
    print(f"held {sorted({tuple(r['held']) for r in rows})}, left after release {sorted({tuple(r['left']) for r in rows})}")


if __name__ == "__main__":
    main(sys.argv[1])
