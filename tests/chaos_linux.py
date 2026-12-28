import contextlib
import http.client
import json
import os
import random
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from harness import BLOOD, TOKEN, Daemon, workload

MIB = 1 << 20
HOST = "127.0.0.1"
CLIENTS = 24


def until(check, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.02)
    raise AssertionError(f"timeout waiting for {check.__name__}")


def call(d, method, path, body=None):
    status, reply = d.call(method, path, body, timeout=25, fresh=True)
    assert status == (201 if method == "POST" else 200), (path, status, reply)
    return reply


def state(d):
    return call(d, "GET", "/status")


def settled(d):
    s = state(d)
    p = s["pools"][0]
    return not (s["leases"] or s["reservations"] or s["workloads"]) and (
        p["reserved_bytes"], p["reservation_debt_bytes"], p["debt_bytes"], p["headroom_bytes"], p["admissible_bytes"]
    ) == (0, 0, 0, 80 * MIB, 64 * MIB)


def start(d):
    d.process = subprocess.Popen(d.argv(), start_new_session=True,
                                 env={**os.environ, "BALLASTD_MUTATE_TOKEN": TOKEN})

    def ready():
        assert d.process.poll() is None, d.process.returncode
        try:
            return d.call("GET", "/ready", fresh=True, timeout=1)[0] == 200
        except OSError:
            return False

    until(ready)


@contextlib.contextmanager
def daemon(limit=1):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    assert port >= 10000
    tree = workload("tree", "16MiB", argv='["/bin/sh", "-c", "sleep 90 & sleep 90 & wait"]')
    d = Daemon("blood", port, [tree], capacity=80 * MIB, floor=16 * MIB,
               api=f"queue_limit = {limit}\n")
    try:
        start(d)
        until(lambda: settled(d))
        yield d
    finally:
        if d.process and d.process.poll() is None:
            try:
                os.killpg(d.process.pid, signal.SIGTERM)
                d.process.wait(6)
            except subprocess.TimeoutExpired:
                os.killpg(d.process.pid, signal.SIGKILL)
                d.process.wait(3)
                raise


def reserve(d, owner, size=16, wait=0):
    return call(d, "POST", "/reservations", {
        "owner": owner, "size": f"{size}MiB", "wait_s": wait
    })["reservation"]["reservation_id"]


def drop(d, owner, rid):
    call(d, "DELETE", f"/reservations/{rid}", {"owner": owner})


@contextlib.contextmanager
def queued_socket(d):
    with contextlib.ExitStack() as stack:
        clients = {}
        for owner in ("gone", "overflow"):
            conn = http.client.HTTPConnection(HOST, d.port, timeout=3)
            stack.callback(conn.close)
            conn.request("POST", "/reservations", json.dumps({
                "owner": owner, "size": "64MiB", "wait_s": 30
            }), {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
            clients[conn.sock] = conn
        ready, _, _ = select.select(list(clients), [], [], 3)
        assert len(ready) == 1
        response = clients.pop(ready[0]).getresponse()
        assert response.status == 503 and json.load(response)["error"]["code"] == "queue_full"
        yield next(iter(clients))


def storm():
    with daemon(CLIENTS) as d, ThreadPoolExecutor(CLIENTS + 1) as pool:
        gate = reserve(d, "gate", 64)
        barrier = threading.Barrier(CLIENTS + 1, timeout=5)
        owners = [f"client{i}" for i in range(CLIENTS + 1)]
        random.Random(186).shuffle(owners)

        def race(owner):
            barrier.wait()
            status, reply = d.call("POST", "/reservations", {
                "owner": owner, "size": "16MiB", "wait_s": 20
            }, fresh=True, timeout=25)
            if status == 503:
                assert reply["error"]["code"] == "queue_full", reply
                return None
            assert status == 201, (status, reply)
            return reply["reservation"]["reservation_id"]

        pending = {owner: pool.submit(race, owner) for owner in owners}
        refused, waiting = wait(pending.values(), timeout=5, return_when=FIRST_COMPLETED)
        assert len(waiting) == CLIENTS and len(refused) == 1
        assert refused.pop().result() is None
        pending = {o: f for o, f in pending.items() if f in waiting}
        drop(d, "gate", gate)
        seen = set()
        while pending:
            def admitted():
                done = {o: f.result() for o, f in pending.items() if f.done()}
                assert len(done) <= 4, done
                return done if len(done) == 4 else None

            batch = until(admitted)
            s = state(d)
            p = s["pools"][0]
            assert {r["owner"]: r["reservation_id"] for r in s["reservations"]} == batch
            assert len(s["reservations"]) == 4 and not s["leases"]
            assert (p["reserved_bytes"], p["reservation_debt_bytes"], p["debt_bytes"], p["headroom_bytes"]) == (
                64 * MIB, 64 * MIB, 0, 16 * MIB
            ), p
            releases = []
            for owner, rid in batch.items():
                assert rid not in seen
                seen.add(rid)
                del pending[owner]
                releases.append(pool.submit(drop, d, owner, rid))
            for future in releases:
                future.result(timeout=5)
        assert len(seen) == CLIENTS
        until(lambda: settled(d))
        active = {}
        expected = {int(rid.removeprefix("rsv-"), 16) for rid in seen | {gate}}
        for line in (d.home / "state" / "journal").read_text().splitlines():
            record = json.loads(line[17:])
            if record["t"] == "hold":
                expected.remove(record["id"])
                active[record["id"]] = record["bytes"]
                assert sum(active.values()) <= 64 * MIB, active
            elif record["t"] == "drop":
                del active[record["id"]]
        assert not active and not expected, (active, expected)


def tree(d, ttl=60):
    lease = call(d, "POST", "/leases", {"owner": "test", "workload": "tree", "ttl_s": ttl})
    root = Path("/sys/fs/cgroup")
    assert (root / "cgroup.controllers").exists()
    group = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                 if line.startswith("0::"))
    unit = (root / group.lstrip("/")).parent
    assert unit.name == Path(os.environ["BBTEST_DIR"]).name + ".service"
    scope = unit / "workloads" / lease["workload_id"]

    def populated():
        pids = {int(p) for p in (scope / "cgroup.procs").read_text().split()}
        names = {pid: Path(f"/proc/{pid}/comm").read_text().strip() for pid in pids}
        if sorted(names.values()) == ["sh", "sleep", "sleep"]:
            assert int((scope / "memory.current").read_text()) > 0
            return pids, next(pid for pid in pids if names[pid] == "sh")

    pids, leader = until(populated)
    return lease["lease"]["lease_id"], scope, pids, leader


def gone(d, scope, pids):
    return (not scope.exists() and all(not Path(f"/proc/{p}").exists() for p in pids)
            and settled(d))


def disconnect_and_kill():
    with daemon() as d:
        gate = reserve(d, "gate", 64)
        with queued_socket(d) as waiting:
            assert not select.select([waiting], [], [], 0)[0]
        drop(d, "gate", gate)
        drop(d, "next", reserve(d, "next", 64, 3))
        until(lambda: settled(d))
        for expire in (True, False):
            lid, scope, pids, leader = tree(d, 3 if expire else 60)
            os.kill(leader, signal.SIGKILL)
            until(lambda: not Path(f"/proc/{leader}").exists())
            assert set((scope / "cgroup.procs").read_text().split()) == set(map(str, pids - {leader}))
            assert [x["lease_id"] for x in state(d)["leases"]] == [lid]
            if not expire:
                (scope / "cgroup.kill").write_text("1")
            until(lambda: gone(d, scope, pids))
            drop(d, "reuse", reserve(d, "reuse", 64))


def recovery():
    with daemon() as d:
        lid, scope, pids, _ = tree(d)
        kept = reserve(d, "keep")
        removed = reserve(d, "remove")
        drop(d, "remove", removed)
        with queued_socket(d) as stale:
            d.crash()
            assert stale.recv(1) == b""
        journal = d.home / "state" / "journal"
        assert journal.stat().st_size
        with journal.open("ab") as out:
            out.write(b'0123456789abcdef {"t":"dr')
        start(d)
        s = state(d)
        assert [x["lease_id"] for x in s["leases"]] == [lid]
        assert [x["reservation_id"] for x in s["reservations"]] == [kept]
        assert set(map(int, (scope / "cgroup.procs").read_text().split())) == pids
        rid = reserve(d, "new")
        assert rid not in (kept, removed)
        drop(d, "new", rid)
        drop(d, "keep", kept)
        call(d, "DELETE", f"/leases/{lid}", {"owner": "test"})
        until(lambda: gone(d, scope, pids))
        d.crash()
        start(d)
        until(lambda: settled(d))


def mcp():
    frames = ['{', '[]', '{"jsonrpc":"2.0","method":']
    frames.extend(json.dumps({"jsonrpc": "2.0", "method": "ping", "id": i}) for i in range(32))
    frames.append('{"jsonrpc":')
    env = {k: v for k, v in os.environ.items() if "BALLAST" not in k}
    env["BALLAST_URL"] = "http://127.0.0.1:1"
    with subprocess.Popen([BLOOD, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          env=env, start_new_session=True, text=True) as proc:
        try:
            output, _ = proc.communicate("\n".join(frames), timeout=5)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
        assert proc.returncode == 0
    replies = [json.loads(line) for line in output.splitlines()]
    assert len(replies) == len(frames) and all(r["jsonrpc"] == "2.0" for r in replies)
    for reply, code in zip(replies[:3] + replies[-1:], [-32700, -32600, -32700, -32700]):
        assert reply["id"] is None and reply["error"]["code"] == code and "result" not in reply
    for i, reply in enumerate(replies[3:-1]):
        assert reply == {"jsonrpc": "2.0", "id": i, "result": {}}, reply


TESTS = (storm, disconnect_and_kill, mcp, recovery)


def main():
    passed = 0
    for test in TESTS:
        with tempfile.TemporaryDirectory(prefix="peo186-", dir="/tmp") as home:
            run = subprocess.run([
                "systemd-run", "--user", "--quiet", "--collect", "--wait", "--pipe",
                f"--unit={Path(home).name}.service",
                "-p", "Delegate=yes", "-p", "DelegateSubgroup=supervisor",
                "-p", "RuntimeMaxSec=70", "-p", "TimeoutStopSec=5",
                f"--setenv=BBTEST_DIR={home}", sys.executable, str(Path(__file__).resolve()),
                "--worker", test.__name__
            ], capture_output=True, text=True)
            ok = run.returncode == 0
            if not ok:
                print(run.stdout, run.stderr, file=sys.stderr)
            passed += ok
            print("PASS" if ok else "FAIL", test.__name__, flush=True)
    print(f"{passed} passed, {len(TESTS) - passed} failed")
    return int(passed != len(TESTS))


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Assertions must be enabled")
    if len(sys.argv) == 1:
        sys.exit(main())
    assert len(sys.argv) == 3 and sys.argv[1] == "--worker"
    assert os.environ["BBTEST_DIR"].startswith("/tmp/peo186-")
    {test.__name__: test for test in TESTS}[sys.argv[2]]()
