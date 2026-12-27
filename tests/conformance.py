import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from harness import ROOT, Daemon, workload

GIB = 1 << 30


def replay(daemon, walk):
    slots, done = [], []
    for step in walk.split():
        action, want = step.split("=")
        status, jobs, holds, headroom = (int(x) for x in want.split("/"))
        parts = action.split(":")
        if parts[0] == "acquire":
            got, body = daemon.call("POST", "/leases", {"workload": "two", "owner": parts[1]})
            if got == 201:
                slots.append(("leases", body["lease"]["lease_id"]))
        elif parts[0] == "reserve":
            got, body = daemon.call("POST", "/reservations", {"size": "3GiB", "owner": parts[1], "evict": False})
            if got == 201:
                slots.append(("reservations", body["reservation"]["reservation_id"]))
        elif parts[0] == "drain":
            got, body = daemon.call("POST", "/drain", {})
        else:
            kind, name = slots[int(parts[1])]
            if parts[0] == "renew":
                got, body = daemon.call("POST", f"/{kind}/{name}/renew", {"owner": parts[2]})
            else:
                got, body = daemon.call("DELETE", f"/{kind}/{name}", {"owner": parts[2]})
        _, state = daemon.call("GET", "/status")
        seen = (got, len(state["leases"]), len(state["reservations"]), state["pools"][0]["headroom_bytes"])
        done.append(step)
        if seen != (status, jobs, holds, headroom):
            return f"DISAGREES after {' '.join(done)}: the daemon gave {seen} {body}"
    status, _ = daemon.call("POST", "/drain", {})
    return None if status == 200 else f"the closing drain gave {status}"


def run(kind, grants, port):
    walks = subprocess.run([ROOT / "build" / "spec", "walks", str(grants)], capture_output=True, text=True, check=True).stdout.splitlines()
    shares = [walks[i::4] for i in range(4)]

    def share(number):
        with Daemon(kind, port + number, [workload("two", "2GiB"), "[policies.two]\nevictable = false\n"], fake=True) as daemon:
            return [bad for walk in shares[number] if (bad := replay(daemon, walk))]

    with ThreadPoolExecutor(4) as pool:
        bad = [line for part in pool.map(share, range(4)) for line in part]
    steps = sum(len(w.split()) for w in walks)
    print(f"{kind}: {len(walks) - len(bad)} of {len(walks)} walks agree with the model ({steps} steps, {grants} grants)")
    for line in bad[:5]:
        print("  " + line)
    return not bad


if __name__ == "__main__":
    kind, grants, port = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    sys.exit(0 if run(kind, grants, port) else 1)
