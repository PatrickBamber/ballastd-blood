"""Cold start, lease acquire and idle memory of ballastd-blood and the Python ballastd on one Mac.

    BALLASTD_PYTHON=/path/to/ballast python3 bench/macos.py RESULTS_DIRECTORY [ROUNDS]

One daemon runs at a time, on the same loopback port, with the same configuration and a new state directory. The order
changes with each round (AB, BA, AB, ...). The first round only warms the caches and is not counted. Raw rows go to
RESULTS_DIRECTORY, which must not be in this repository.
"""

import csv
import ctypes
import http.client
import json
import os
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = {"blood": os.environ.get("BALLASTD_BLOOD", str(ROOT / "build" / "ballastd-blood")), "python": os.environ.get("BALLASTD_PYTHON", "ballast")}
PORT = 18099
TOKEN = os.urandom(16).hex()
SETTLE_S = 2.0
ACQUIRES = 10
CONFIG = f"""state_dir = "state"
[api]
host = "127.0.0.1"
port = {PORT}
[daemon]
driver = "process"
sweep_interval_s = 0.5
[[topology.pools]]
id = "unified"
kind = "unified"
capacity_bytes = {8 << 30}
floor_bytes = {256 << 20}
[[topology.domains]]
id = "host"
kind = "host"
pool = "unified"
[[workloads]]
name = "idle"
charges = {{ host = "64MiB" }}
stop_grace_s = 2.0
[workloads.launch]
argv = ["/bin/sleep", "600"]
"""


def call(method, path, body=None, conn=None):
    own = conn or http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    own.request(method, path, body=None if body is None else json.dumps(body), headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    answer = own.getresponse()
    raw = answer.read()
    if conn is None:
        own.close()
    return answer.status, json.loads(raw)


def memory(pid):
    out = ctypes.create_string_buffer(96)
    if ctypes.CDLL(None).proc_pid_rusage(pid, 0, out) != 0:
        raise OSError("proc_pid_rusage")
    return struct.unpack_from("<QQ", out, 64)


def one(kind):
    home = Path(tempfile.mkdtemp(prefix="bbmac-"))
    config = home / "ballastd.toml"
    config.write_text(CONFIG)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "BALLASTD_MUTATE_TOKEN": TOKEN}
    with open(home / "log", "wb") as log:
        began = time.perf_counter()
        process = subprocess.Popen([PROGRAMS[kind], "serve", "--config", str(config)], env=env, stdout=log, stderr=log)
        try:
            while True:
                try:
                    if call("GET", "/ready")[0] == 200:
                        break
                except OSError:
                    pass
                if process.poll() is not None or time.perf_counter() - began > 30:
                    raise SystemExit(f"{kind} did not start: {(home / 'log').read_text()[-1500:]}")
                time.sleep(0.001)
            cold = (time.perf_counter() - began) * 1000
            time.sleep(SETTLE_S)
            resident, footprint = memory(process.pid)
            acquires = []
            for _ in range(ACQUIRES):
                began = time.perf_counter()
                status, body = call("POST", "/leases", {"workload": "idle", "owner": "bench"})
                acquires.append((time.perf_counter() - began) * 1000)
                if status != 201:
                    raise SystemExit(f"{kind}: {body}")
                status, body = call("DELETE", f"/leases/{body['lease']['lease_id']}", {"owner": "bench"})
                if status != 200:
                    raise SystemExit(f"{kind}: {body}")
        finally:
            process.send_signal(signal.SIGTERM)
            process.wait(20)
    shutil.rmtree(home, ignore_errors=True)
    return cold, resident, footprint, acquires


def spread(values):
    values = sorted(values)
    quarters = statistics.quantiles(values, n=4, method="inclusive")
    return {"n": len(values), "median": round(statistics.median(values), 2), "p25": round(quarters[0], 2), "p75": round(quarters[2], 2), "min": round(values[0], 2), "max": round(values[-1], 2)}


def main():
    results, rounds = Path(sys.argv[1]).resolve(), int(sys.argv[2]) if len(sys.argv) > 2 else 12
    if results.is_relative_to(ROOT):
        raise SystemExit("raw results do not belong in this repository")
    results.mkdir(parents=True, exist_ok=True)
    rows = []
    for number in range(rounds + 1):
        for kind in ("blood", "python") if number % 2 else ("python", "blood"):
            cold, resident, footprint, acquires = one(kind)
            if number:
                rows += [(number, kind, "cold_start_ready_ms", 0, cold), (number, kind, "idle_rss_mib", 0, resident / 2**20), (number, kind, "idle_footprint_mib", 0, footprint / 2**20)]
                rows += [(number, kind, "lease_acquire_ms", i, ms) for i, ms in enumerate(acquires)]
    with open(results / "raw.csv", "w", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(("round", "implementation", "metric", "sample", "value"))
        writer.writerows(rows)
    summary = {m: {k: spread([r[4] for r in rows if r[1] == k and r[2] == m]) for k in PROGRAMS} for m in dict.fromkeys(r[2] for r in rows)}
    (results / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
