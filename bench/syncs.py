import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = os.urandom(16).hex()
PORTS = {"blood": 18091, "python": 18092}
PAIRS = 20


def call(port, method, path, body=None):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as reply:
        return json.loads(reply.read() or b"null")


def main(kind, out, work):
    port, out = PORTS[kind], Path(out)
    work = Path(work) / kind
    work.mkdir(parents=True)
    config = work / "ballastd.toml"
    config.write_text(re.sub(r"(?m)^port = .*", f"port = {port}", (ROOT / "bench/bench.toml").read_text()))
    program = [str(ROOT / "build/ballastd-blood")] if kind == "blood" else [str(Path.home() / ".local/bin/ballast")]
    trace, unit = out / f"syncs-{kind}.strace", f"bbtest-syncs-{kind}"
    subprocess.run(
        ["systemd-run", "--quiet", "--user", f"--unit={unit}", "-p", "Delegate=yes", "-p", "DelegateSubgroup=supervisor",
         "-E", f"BALLASTD_MUTATE_TOKEN={TOKEN}", "strace", "-f", "-ttt", "-e", "trace=fsync,fdatasync", "-e", "signal=none",
         "-o", str(trace), *program, "serve", "--config", str(config)],
        check=True,
    )
    windows = {}
    try:
        for _ in range(300):
            try:
                call(port, "GET", "/health")
                break
            except OSError:
                time.sleep(0.05)

        def timed(name, *request):
            time.sleep(0.05)
            start = time.time()
            reply = call(port, *request)
            windows.setdefault(name, []).append((start, time.time()))
            return reply

        for _ in range(PAIRS):
            lease = timed("lease_acquire", "POST", "/leases", {"workload": "tiny", "owner": "syncs"})
            timed("lease_release", "DELETE", f"/leases/{(lease.get('lease') or lease)['lease_id']}", {"owner": "syncs"})
            held = timed("reserve", "POST", "/reservations", {"size": "64MiB", "owner": "syncs"})
            timed("unreserve", "DELETE", f"/reservations/{(held.get('reservation') or held)['reservation_id']}", {"owner": "syncs"})
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit], check=False)
    stamps = [float(line.split()[1]) for line in trace.read_text().splitlines() if "resumed" not in line and "sync(" in line]
    counts = {name: sorted(sum(a <= t <= b for t in stamps) for a, b in spans) for name, spans in windows.items()}
    print(json.dumps({"kind": kind, "syncs_per_request": counts, "total": len(stamps)}))


if __name__ == "__main__":
    main(*sys.argv[1:])
