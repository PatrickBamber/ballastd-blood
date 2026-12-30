import contextlib
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness import BLOOD, READ, TOKEN, Daemon, blake3, workload
from host import LINUX, MACOS, SLEEP, SYSTEM_PYTHON, alive, boot_id, group_members, start_ticks
from smoke import Agent

KIND = sys.argv[1] if len(sys.argv) > 1 else "blood"
PORT = 18121 if KIND == "blood" else 18181
BOTH, OWN, ELSEWHERE = [], [], {}


def both(test):
    BOTH.append(test)
    return test


def own(test):
    OWN.append(test)
    return test


def linux(why):
    """Runs on Linux only: macOS lacks what the test is about."""
    def mark(test):
        if not LINUX:
            ELSEWHERE[test.__name__] = f"Linux only: {why}"
        return test
    return mark


def macos(why):
    def mark(test):
        if not MACOS:
            ELSEWHERE[test.__name__] = f"macOS only: {why}"
        return test
    return mark


def acquire(d, name, owner="a", **more):
    return d.call("POST", "/leases", {"workload": name, "owner": owner, **more}, fresh=True)


def reserve(d, size, owner="a", **more):
    return d.call("POST", "/reservations", {"size": size, "owner": owner, **more}, fresh=True)


def queued(d, owner, tries=600):
    """Waits until the daemon says that a request of `owner` is in its queue."""
    for _ in range(tries):
        if f"event=request.queued owner={owner} " in d.said():
            return
        time.sleep(0.02)
    raise AssertionError(f"no request of {owner} was queued: {d.said()}")


def pool(d):
    return d.call("GET", "/status", fresh=True)[1]["pools"][0]


def pids_of(d):
    if MACOS:
        return group_members({x["pid"] for x in d.call("GET", "/leases", fresh=True)[1]})
    group = Path(f"/proc/{d.pid}/cgroup").read_text().strip().partition("::")[2]
    top = Path("/sys/fs/cgroup" + group).parent
    return {int(p) for f in top.glob("workloads/*/cgroup.procs") for p in f.read_text().split()}


BASE = dict(capacity=100 << 30, floor=1 << 30)


def roomy(port, *more, **options):
    return Daemon(KIND, port, [workload("small", "64MiB"), *more], **{**BASE, **options})


def tight(port, *more, **options):
    return Daemon(KIND, port, [workload("two", "2GiB"), *more], fake=True, **options)


@both
def eviction_makes_room_for_a_higher_priority(port):
    more = [workload("big", "4GiB"), "[policies.big]\npriority = 5\n"]
    with tight(port, *more) as d:
        first = acquire(d, "two")[1]
        status, second = acquire(d, "big", "b")
        assert status == 201 and second["evicted"] == [first["workload_id"]], (status, second)
        status, body = d.call("POST", f"/leases/{first['lease']['lease_id']}/renew", {"owner": "a"})
        assert (status, body["error"]["code"]) == (410, "lease_evicted"), (status, body)
        want = f"{first['workload_id']} was stopped to free memory for workload {second['workload_id']}, which ended lease {first['lease']['lease_id']}. Do not start it again right away. Retry after 60 s."
        assert body["error"]["message"] == want, (want, body["error"]["message"])
        status, body = acquire(d, "two", "c")
        assert status == 409, (status, body)


@both
def a_lower_priority_evicts_nobody(port):
    more = [workload("big", "4GiB"), "[policies.big]\npriority = 5\n"]
    with tight(port, *more) as d:
        assert acquire(d, "big")[0] == 201
        status, body = acquire(d, "two", "b")
        assert (status, body["error"]["code"]) == (409, "insufficient_memory"), (status, body)
        assert len(d.call("GET", "/leases")[1]) == 1


@both
def an_evicted_profile_cools_down_before_it_evicts(port):
    with tight(port, workload("other", "4GiB")) as d:
        assert acquire(d, "two")[0] == 201
        assert acquire(d, "other", "b")[0] == 201
        status, body = acquire(d, "two", "a")
        assert status == 409, (status, body)
        leases = d.call("GET", "/leases")[1]
        assert [x["owner"] for x in leases] == ["b"], leases


@both
def a_reservation_waits_until_there_is_room(port):
    with tight(port) as d:
        held = reserve(d, "4GiB")[1]["reservation"]["reservation_id"]
        with ThreadPoolExecutor(1) as other:
            began = time.monotonic()
            later = other.submit(reserve, d, "4GiB", "b", wait_s=10)
            time.sleep(0.5)
            assert not later.done()
            assert d.call("DELETE", f"/reservations/{held}", {"owner": "a"})[0] == 200
            assert later.result()[0] == 201
            assert 0.4 < time.monotonic() - began < 3


@both
def a_wait_ends_at_its_deadline(port):
    with tight(port) as d:
        reserve(d, "4GiB")
        began = time.monotonic()
        status, body = reserve(d, "4GiB", "b", wait_s=1)
        took = time.monotonic() - began
        assert (status, body["error"]["code"]) == (409, "insufficient_memory"), body
        assert 0.9 < took < 2.5, took


@both
def leases_and_reservations_expire_on_time(port):
    with tight(port) as d:
        acquire(d, "two", ttl_s=1.5)
        reserve(d, "1GiB", ttl_s=1.5)
        time.sleep(1.0)
        assert pool(d)["headroom_bytes"] == 3 << 30
        time.sleep(1.5)
        state = d.call("GET", "/status")[1]
        assert (state["leases"], state["reservations"]) == ([], []), state
        assert state["pools"][0]["headroom_bytes"] == 6 << 30


@both
def renewing_keeps_an_idle_lease(port):
    with tight(port) as d:
        lease = acquire(d, "two", idle_ttl_s=1.2)[1]["lease"]["lease_id"]
        for _ in range(4):
            time.sleep(0.6)
            assert d.call("POST", f"/leases/{lease}/renew", {"owner": "a"})[0] == 200
        time.sleep(2.0)
        assert d.call("POST", f"/leases/{lease}/renew", {"owner": "a"})[0] in (404, 410)


@both
def a_release_ends_the_process_and_its_group(port):
    with roomy(port, workload("tree", "64MiB", argv='["/bin/sh", "-c", "sleep 600 & sleep 600"]')) as d:
        lease = acquire(d, "tree")[1]["lease"]["lease_id"]
        time.sleep(0.2)
        running = pids_of(d)
        assert len(running) >= 2, running
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[0] == 200
        assert not [p for p in running if alive(p)]


@both
def a_stubborn_process_is_killed_after_its_grace(port):
    with roomy(port, workload("deaf", "64MiB", argv='["/bin/sh", "-c", "trap \\"\\" TERM; while :; do sleep 1; done"]')) as d:
        lease = acquire(d, "deaf")[1]["lease"]["lease_id"]
        time.sleep(0.3)
        running = pids_of(d)
        began = time.monotonic()
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[0] == 200
        assert 1.5 < time.monotonic() - began < 6
        assert not [p for p in running if alive(p)]


@both
def a_killed_daemon_adopts_what_still_runs(port):
    d = roomy(port)
    d.kill_mode = "process"
    d.properties = ["-p", "Restart=always", "-p", "RestartSec=0.5"]
    with d:
        kept = acquire(d, "small")[1]["lease"]["lease_id"]
        held = reserve(d, "1GiB")[1]["reservation"]["reservation_id"]
        running = pids_of(d)
        os.kill(d.pid, signal.SIGKILL)
        time.sleep(0.2)
        assert all(alive(p) for p in running)
        d.wait_ready()
        state = d.call("GET", "/status")[1]
        assert [x["lease_id"] for x in state["leases"]] == [kept], state["leases"]
        assert [x["reservation_id"] for x in state["reservations"]] == [held]
        assert pids_of(d) == running
        assert d.call("DELETE", f"/leases/{kept}", {"owner": "a"})[0] == 200
        assert not [p for p in running if alive(p)]


@both
def a_workload_that_ends_loses_its_lease(port):
    with roomy(port, workload("short", "64MiB", argv=json.dumps([SLEEP, "1"]))) as d:
        assert acquire(d, "short")[0] == 201
        time.sleep(4)
        assert d.call("GET", "/leases")[1] == []


@both
def a_program_that_does_not_exist_is_reported(port):
    with roomy(port, workload("none", "64MiB", argv='["/nonexistent/program"]')) as d:
        status, body = acquire(d, "none")
        assert status >= 500, (status, body)
        time.sleep(0.5)
        assert d.call("GET", "/leases")[1] == []


@both
def an_attributed_reservation_owes_only_what_is_unused(port):
    with roomy(port) as d, eater(300) as job:
        try:
            boot = boot_id()
            status, body = reserve(d, "1GiB", pid=job.pid, boot_id=boot)
            assert status == 201, body
            time.sleep(1.5)
            one = d.call("GET", "/reservations")[1][0]
            assert one["attribution"] == "pid" and one["usage_bytes"] > 280 << 20, one
            assert one["debt_bytes"] == (1 << 30) - one["usage_bytes"], one
        finally:
            job.kill()


@both
def draining_ends_everything_and_opens_again(port):
    with tight(port) as d:
        acquire(d, "two")
        reserve(d, "1GiB")
        assert d.call("POST", "/drain", {})[0] == 200
        assert d.call("GET", "/leases")[1] == []
        assert reserve(d, "1GiB")[0] == 201
        assert d.call("POST", "/drain", {"close": True})[0] == 200
        assert reserve(d, "1GiB")[0] == 503


@both
def scopes_are_enforced_on_every_route(port):
    with tight(port) as d:
        routes = [("GET", "/ready"), ("GET", "/status"), ("GET", "/leases"), ("POST", "/leases"), ("POST", "/leases/x/renew"), ("DELETE", "/leases/x"),
                  ("GET", "/reservations"), ("POST", "/reservations"), ("POST", "/reservations/x/renew"), ("DELETE", "/reservations/x"), ("POST", "/drain")]
        assert d.call("GET", "/health", token=None, fresh=True)[0] == 200
        for method, path in routes:
            body = None if method == "GET" else {}
            assert d.call(method, path, body, token=None, fresh=True)[0] == 401, (method, path)
            assert d.call(method, path, body, token=TOKEN[:-1] + "x", fresh=True)[0] == 401, (method, path)
            seen = d.call(method, path, body, token=READ, fresh=True)[0]
            assert seen == (200 if method == "GET" else 403), (method, path, seen)


@own
def the_queue_is_bounded_and_fair(port):
    """The second request fits at any time but while the first is granted, so it is served early if it is not kept behind
    the first, and 2 s after it if it is. The order in which the answers arrive then does not depend on the client."""
    with tight(port, api="queue_limit = 2\n") as d:
        held = reserve(d, "4GiB")[1]["reservation"]["reservation_id"]
        order = []

        def ask(name, size):
            status, body = reserve(d, size, name, wait_s=30, ttl_s=2)
            order.append((name, status))
            return status, body

        with ThreadPoolExecutor(4) as pool_:
            first = pool_.submit(ask, "first", "5GiB")
            queued(d, "first")
            second = pool_.submit(ask, "second", "1GiB")
            queued(d, "second")
            status, body = reserve(d, "1GiB", "third", wait_s=1)
            assert (status, body["error"]["code"]) == (503, "queue_full"), body
            status, body = reserve(d, "1GiB", "fourth")
            assert status == 409, (status, body)
            assert order == []
            d.call("DELETE", f"/reservations/{held}", {"owner": "a"})
            (status, one), (other, two) = first.result(), second.result()
            assert (status, other) == (201, 201), (one, two)
            assert [name for name, _ in order] == ["first", "second"], order
            assert one["reservation"]["expires_at_ns"] <= two["reservation"]["created_at_ns"], (one, two)


@own
def a_client_that_leaves_gives_up_its_place(port):
    with tight(port, api="queue_limit = 1\n") as d:
        held = reserve(d, "4GiB")[1]["reservation"]["reservation_id"]
        s = socket.create_connection(("127.0.0.1", d.port))
        body = json.dumps({"size": "4GiB", "owner": "gone", "wait_s": 30})
        s.sendall(f"POST /reservations HTTP/1.1\r\nhost: x\r\nauthorization: Bearer {TOKEN}\r\ncontent-length: {len(body)}\r\n\r\n{body}".encode())
        time.sleep(0.3)
        s.close()
        time.sleep(0.7)
        d.call("DELETE", f"/reservations/{held}", {"owner": "a"})
        status, reply = reserve(d, "4GiB", "next")
        assert status == 201, (status, reply)
        assert [r["owner"] for r in d.call("GET", "/reservations")[1]] == ["next"]


@own
@linux("read from /proc; a_workload_starts_clean is the same check on macOS")
def workloads_inherit_no_descriptors(port):
    with roomy(port) as d:
        acquire(d, "small")
        for p in pids_of(d):
            fds = {f.name: os.readlink(f) for f in Path(f"/proc/{p}/fd").iterdir()}
            assert set(fds) <= {"0", "1", "2"} and set(fds.values()) == {"/dev/null"}, fds
            held = Path(f"/proc/{p}/environ").read_bytes()
            assert b"TOKEN" not in held, held
            masks = dict(row.split(":\t") for row in Path(f"/proc/{p}/status").read_text().splitlines() if ":\t" in row)
            assert int(masks["SigBlk"], 16) == 0 and int(masks["SigIgn"], 16) == 0, masks["SigBlk"]


@own
def hostile_requests_are_refused(port):
    def raw(d, data, limit=8):
        s = socket.create_connection(("127.0.0.1", d.port), timeout=limit)
        s.sendall(data)
        out = b""
        try:
            while part := s.recv(4096):
                out += part
        except TimeoutError:
            pass
        s.close()
        return out.split(b"\r\n")[0]

    auth = f"authorization: Bearer {TOKEN}\r\n".encode()
    with tight(port) as d:
        assert b"413" in raw(d, b"POST /leases HTTP/1.1\r\n" + auth + b"content-length: 70000\r\n\r\n")
        assert b"431" in raw(d, b"GET /status HTTP/1.1\r\nx: " + b"a" * 20000)
        assert b"400" in raw(d, b"POST /leases HTTP/1.1\r\n" + auth + b"content-length: 2\r\ncontent-length: 3\r\n\r\n{}")
        assert b"501" in raw(d, b"POST /leases HTTP/1.1\r\n" + auth + b"transfer-encoding: chunked\r\n\r\n0\r\n\r\n")
        assert b"400" in raw(d, b"\x00\x01\x02\r\n\r\n")
        assert b"505" in raw(d, b"GET /health HTTP/2.0\r\n\r\n")
        assert b"401" in raw(d, b"POST /leases HTTP/1.1\r\ncontent-length: 60000\r\n\r\n")
        for body in (b"{", b"[" * 60000, b'{"owner":"a","workload":"two","x":1}', b'{"owner":"../a","workload":"two"}', b'"' + b"\xff" * 10 + b'"'):
            head = b"POST /leases HTTP/1.1\r\nconnection: close\r\n" + auth + f"content-length: {len(body)}\r\n\r\n".encode()
            assert b"422" in raw(d, head + body), body[:40]
        socks = [socket.create_connection(("127.0.0.1", d.port)) for _ in range(300)]
        time.sleep(0.3)
        for s in socks:
            s.close()
        time.sleep(0.3)
        assert d.call("GET", "/health", fresh=True)[0] == 200


@own
def a_damaged_or_torn_journal(port):
    d = tight(port)
    with d:
        kept = reserve(d, "1GiB", ttl_s=600)[1]["reservation"]["reservation_id"]
        d.process.kill()
        d.process.wait()
        path = d.home / "state" / "journal"
        whole = path.read_bytes()
        path.write_bytes(whole + b"0123456789abcdef {\"t\":\"dr")
        d.start()
        assert [r["reservation_id"] for r in d.call("GET", "/reservations")[1]] == [kept]
        d.process.kill()
        d.process.wait()
        text = path.read_bytes()
        path.write_bytes(text[:20] + bytes([text[20] ^ 1]) + text[21:] + text.splitlines(True)[-1])
        out = subprocess.run(d.argv(), env={**os.environ, "BALLASTD_MUTATE_TOKEN": TOKEN}, capture_output=True, text=True, timeout=10)
        assert out.returncode == 2 and "damaged" in out.stderr, out


@own
def it_refuses_to_start_unsafely(port):
    d = tight(port)
    try:
        clean = {k: v for k, v in os.environ.items() if "BALLAST" not in k}
        out = subprocess.run(d.argv(), env=clean, capture_output=True, text=True, timeout=10)
        assert out.returncode == 2 and "BALLASTD_MUTATE_TOKEN" in out.stderr, out
        d.config.write_text(d.config.read_text().replace("127.0.0.1", "0.0.0.0"))
        out = subprocess.run(d.argv(), env={**clean, "BALLASTD_MUTATE_TOKEN": TOKEN}, capture_output=True, text=True, timeout=10)
        assert out.returncode == 2 and "127.0.0.1" in out.stderr, out
        d.config.write_text(d.config.read_text().replace("0.0.0.0", "127.0.0.1"))
        d.start()
        out = subprocess.run(d.argv() + ["--port", str(port + 1000)], env={**clean, "BALLASTD_MUTATE_TOKEN": TOKEN}, capture_output=True, text=True, timeout=10)
        assert out.returncode == 2 and "another daemon" in out.stderr, out
    finally:
        d.close()

def filled(mib):
    """Python code that fills memory. macOS compresses the idle pages of a process when memory is short, and they are then no
    longer resident. So there it locks them, before it fills them: memory that shows as used is then locked already."""
    lock = "import ctypes; assert ctypes.CDLL(None).mlock((ctypes.c_char * len(b)).from_buffer(b), ctypes.c_size_t(len(b))) == 0; " if MACOS else ""
    return f"import time; b = bytearray({mib} << 20); {lock}b[::4096] = b'x' * len(b[::4096]); "


def eater(mib):
    code = f"{filled(mib)}print('ready', flush=True); time.sleep(120)"
    child = subprocess.Popen([sys.executable, "-I", "-c", code], stdout=subprocess.PIPE)
    child.stdout.readline()
    return child


def group_of(pid):
    return Path(f"/proc/{pid}/cgroup").read_text().strip().partition("::")[2]


def held(d):
    return {h["reservation_id"]: h for h in d.call("GET", "/reservations", fresh=True)[1]}


def refused_as_counted_twice(answer):
    status, body = answer
    assert (status, body.get("error", {}).get("code")) == (422, "invalid_reservation"), (status, body)
    assert body["error"]["message"].startswith("its memory would be counted twice: "), body


@both
def memory_is_never_attributed_twice(port):
    job, other = eater(50), eater(50)
    try:
        with roomy(port) as d:
            status, first = reserve(d, "1GiB", pid=job.pid)
            assert status == 201, first
            first = first["reservation"]["reservation_id"]
            for size in ("1GiB", "99GiB"):
                refused_as_counted_twice(reserve(d, size, "b", pid=job.pid))
            if LINUX:
                refused_as_counted_twice(reserve(d, "1GiB", "b", cgroup=group_of(job.pid)))
                refused_as_counted_twice(reserve(d, "1GiB", "b", cgroup=os.path.dirname(group_of(job.pid))))
            for path in ((group_of(job.pid) if LINUX else "/a") + "/", "/", "/a//b", "/a/../b", "/a b"):
                status, body = reserve(d, "1GiB", "b", cgroup=path)
                assert (status, body["error"]["code"]) == (422, "validation_error"), (path, status, body)
            for target in ({"pid": 1}, {"pid": 4194303}, {"cgroup": "/no/such"}):
                status, body = reserve(d, "1GiB", "b", **target)
                assert (status, body["error"]["code"]) == (422, "invalid_reservation"), (target, status, body)
            assert acquire(d, "small")[0] == 201
            inside = max(pids_of(d))
            refused_as_counted_twice(reserve(d, "1GiB", "b", pid=inside))
            if LINUX:
                refused_as_counted_twice(reserve(d, "1GiB", "b", cgroup=group_of(inside)))
                refused_as_counted_twice(reserve(d, "1GiB", "b", cgroup=os.path.dirname(group_of(inside))))
            second = reserve(d, "1GiB", "b")[1]["reservation"]["reservation_id"]

            def attribute(rid, owner, **target):
                return d.call("POST", f"/reservations/{rid}/attribution", {"owner": owner, **target}, fresh=True)

            refused_as_counted_twice(attribute(second, "b", pid=job.pid))
            refused_as_counted_twice(attribute(second, "b", pid=inside))
            for want, answer in (
                (404, attribute("rsv-0123456789ab", "b", pid=other.pid)),
                (409, attribute(second, "z", pid=other.pid)),
                (200, attribute(second, "b", pid=other.pid)),
                (200, attribute(second, "b", pid=other.pid)),
                (409, attribute(second, "b", pid=os.getpid())),
            ):
                assert answer[0] == want, (want, answer)
            assert len(held(d)) == 2
    finally:
        for child in (job, other):
            child.kill()
            child.wait()


def move(pid, group):
    Path(f"/sys/fs/cgroup{group}/cgroup.procs").write_text(str(pid))


@contextlib.contextmanager
def groups(port, *names):
    units, children = [f"bbtest-{name}-{port}.scope" for name in names], []
    try:
        for unit in units:
            children.append(subprocess.Popen(["systemd-run", "--quiet", "--user", "--scope", "--collect", f"--unit={unit}", SLEEP, "60"]))
        for unit, child in zip(units, children):
            for _ in range(100):
                if unit in group_of(child.pid):
                    break
                time.sleep(0.05)
        yield [group_of(child.pid) for child in children]
    finally:
        subprocess.run(["systemctl", "--user", "stop", *units], capture_output=True)
        for child in children:
            child.kill()
            child.wait()


@contextlib.contextmanager
def script(code):
    child = subprocess.Popen([sys.executable, "-I", "-c", textwrap.dedent(code)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        yield child, child.stdout.readline().split()
    finally:
        child.kill()
        child.wait()


def granted(answer):
    assert answer[0] == 201, answer
    return answer[1]["reservation"]["reservation_id"]


def in_full(d, *rids):
    now = held(d)
    for rid in rids:
        assert (now[rid]["usage_bytes"], now[rid]["debt_bytes"]) == (None, 1 << 30), now


@both
@linux("a process moves to another cgroup")
def targets_that_come_to_overlap_are_held_in_full(port):
    outside = eater(200)
    try:
        with roomy(port) as d:
            rid = granted(reserve(d, "1GiB", "b", pid=outside.pid))
            assert acquire(d, "small")[0] == 201
            time.sleep(1.2)
            before = held(d)[rid]
            assert before["usage_bytes"] > 180 << 20, before
            assert before["debt_bytes"] == (1 << 30) - before["usage_bytes"], before
            move(outside.pid, group_of(max(pids_of(d))))
            time.sleep(1.2)
            in_full(d, rid)
            assert d.call("GET", "/ready", fresh=True)[0] == 200
    finally:
        outside.kill()
        outside.wait()


def rewrite(d, pids, later=0):
    path = d.home / "state" / "journal"
    records = [json.loads(line[17:]) for line in path.read_text().splitlines()]
    assert all(line[:16] == blake3(line[17:].encode())[:8].hex() for line in path.read_text().splitlines())
    with path.open("a") as journal:
        for rid, pid in pids.items():
            kept = [r for r in records if r["t"] == "hold" and f"rsv-{r['id']:012x}" == rid][-1]
            ticks = start_ticks(pid) + later
            text = json.dumps({**kept, "pid": pid, "ticks": ticks}, separators=(",", ":"))
            journal.write(f"{blake3(text.encode())[:8].hex()} {text}\n")


@both
@linux("a cgroup is the target")
def two_groups_are_both_measured(port):
    with groups(port, "a", "b") as (a, b), roomy(port) as d:
        first, second = granted(reserve(d, "1GiB", "a", cgroup=a)), granted(reserve(d, "1GiB", "b", cgroup=b))
        time.sleep(1.2)
        assert all(held(d)[rid]["usage_bytes"] is not None for rid in (first, second)), held(d)


@own
def a_reused_pid_is_another_process(port):
    job = eater(200)
    try:
        with roomy(port) as d:
            old = granted(reserve(d, "1GiB"))
            d.stop()
            rewrite(d, {old: job.pid}, later=1)
            d.start()
            new = granted(reserve(d, "1GiB", "b", pid=job.pid))
            time.sleep(1.2)
            in_full(d, old)
            assert held(d)[new]["usage_bytes"] > 190 << 20, held(d)
    finally:
        job.kill()
        job.wait()


THREADS = """
    import threading, time
    b = bytearray(b'x') * (200 << 20)
    each = [threading.Thread(target=time.sleep, args=(120,)) for _ in range(4)]
    for t in each: t.start()
    print(*(t.native_id for t in each), flush=True)
"""


@own
@linux("threads have pids of their own")
def a_thread_id_names_its_process(port):
    with script(THREADS) as (job, tids), roomy(port) as d:
        tids = [int(t) for t in tids]
        for first in (job.pid, tids[0]):
            rid = granted(reserve(d, "1GiB", pid=first))
            assert held(d)[rid]["pid"] == job.pid, held(d)
            for other in (job.pid, *tids):
                refused_as_counted_twice(reserve(d, "1GiB", "b", pid=other))
            plain = granted(reserve(d, "1GiB", "b"))
            for other in (job.pid, tids[1]):
                refused_as_counted_twice(d.call("POST", f"/reservations/{plain}/attribution", {"owner": "b", "pid": other}, fresh=True))
            again = d.call("POST", f"/reservations/{rid}/attribution", {"owner": "a", "pid": tids[2]}, fresh=True)
            assert again[0] == 200, again
            time.sleep(1.2)
            assert held(d)[rid]["usage_bytes"] > 190 << 20, held(d)
            for name, owner in ((rid, "a"), (plain, "b")):
                assert d.call("DELETE", f"/reservations/{name}", {"owner": owner}, fresh=True)[0] == 200
        assert acquire(d, "small")[0] == 201
        inside = max(pids_of(d))
        move(job.pid, group_of(inside))
        refused_as_counted_twice(reserve(d, "1GiB", pid=tids[0]))


@own
@linux("threads have pids of their own")
def a_journal_that_names_threads_is_not_believed(port):
    with script(THREADS) as (job, tids), roomy(port) as d:
        rids = [granted(reserve(d, "1GiB", owner)) for owner in "abc"]
        plain = granted(reserve(d, "1GiB", "d"))
        d.stop()
        rewrite(d, dict(zip(rids, [job.pid, int(tids[0]), int(tids[1])])))
        d.start()
        time.sleep(1.2)
        in_full(d, *rids, plain)
        assert d.call("GET", "/ready", fresh=True)[0] == 200


TWIN = """
    import ctypes, signal, time
    b = bytearray(b'x') * (200 << 20)
    libc = ctypes.CDLL(None)
    stack = ctypes.create_string_buffer(1 << 20)
    top = (ctypes.addressof(stack) + (1 << 20)) & ~15
    libc.clone.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    print(libc.clone(ctypes.cast(libc.pause, ctypes.c_void_p), top, 0x100 | signal.SIGCHLD, None), flush=True)
    time.sleep(120)
"""


@own
@linux("clone and the proportional share of a page")
def processes_that_share_their_memory_are_one_target(port):
    fork = """
        import os, time
        b = bytearray(b'x') * (200 << 20)
        child = os.fork()
        if child: print(child, flush=True)
        time.sleep(120)
    """
    for code, shared in ((TWIN, True), (fork, False)):
        with script(code) as (job, (child,)):
            try:
                with roomy(port) as d:
                    rid = granted(reserve(d, "1GiB", pid=job.pid))
                    answer = reserve(d, "1GiB", "b", pid=int(child))
                    if shared:
                        refused_as_counted_twice(answer)
                        assert acquire(d, "small")[0] == 201
                        move(int(child), group_of(max(pids_of(d))))
                        refused_as_counted_twice(reserve(d, "1GiB", "c", pid=job.pid))
                        time.sleep(1.2)
                        in_full(d, rid)
                    else:
                        both = (rid, granted(answer))
                        time.sleep(1.2)
                        total = sum(held(d)[one]["usage_bytes"] for one in both)
                        assert 190 << 20 < total < 230 << 20, held(d)
            finally:
                os.kill(int(child), signal.SIGKILL)


@own
@linux("threads have pids of their own")
def a_process_whose_leader_has_ended_is_no_target(port):
    code = """
        import ctypes, platform, threading, time
        t = threading.Thread(target=time.sleep, args=(120,))
        t.start()
        print(t.native_id, flush=True)
        time.sleep(1)
        ctypes.CDLL(None).syscall(93 if platform.machine() == 'aarch64' else 60, 0)
    """
    with script(code) as (job, (tid,)), roomy(port) as d:
        rid = granted(reserve(d, "1GiB", pid=int(tid)))
        time.sleep(2.5)
        in_full(d, rid)
        for name in (job.pid, int(tid)):
            status, body = reserve(d, "1GiB", "b", pid=name)
            assert (status, body["error"]["code"]) == (422, "invalid_reservation"), body


MOVER = """
    import os, sys, time
    kept = os.fork()
    if not kept: time.sleep(120)
    print(kept, flush=True)
    sys.stdin.readline()
    b = bytearray(b'x') * (300 << 20)
    print('ready', flush=True)
    time.sleep(120)
"""


@own
@linux("a cgroup is the target")
def a_group_and_a_process_that_left_it_are_not_both_measured(port):
    with groups(port, "a", "b") as (a, b), script(MOVER) as (job, (kept,)):
        try:
            move(job.pid, a)
            job.stdin.write("\n")
            job.stdin.flush()
            job.stdout.readline()
            with roomy(port) as d:
                rid = granted(reserve(d, "1GiB", cgroup=a))
                refused_as_counted_twice(reserve(d, "1GiB", "b", pid=job.pid))
                move(job.pid, b)
                refused_as_counted_twice(reserve(d, "1GiB", "b", pid=job.pid))
                plain = granted(reserve(d, "1GiB", "b"))
                refused_as_counted_twice(d.call("POST", f"/reservations/{plain}/attribution", {"owner": "b", "pid": job.pid}, fresh=True))
                time.sleep(1.2)
                assert held(d)[rid]["usage_bytes"] > 290 << 20, held(d)
                d.stop()
                rewrite(d, {plain: job.pid})
                d.start()
                time.sleep(1.2)
                in_full(d, rid, plain)
                assert d.call("DELETE", f"/reservations/{rid}", {"owner": "a"}, fresh=True)[0] == 200
                time.sleep(1.2)
                assert held(d)[plain]["usage_bytes"] > 290 << 20, held(d)
                refused_as_counted_twice(reserve(d, "1GiB", "c", cgroup=a))
        finally:
            os.kill(int(kept), signal.SIGKILL)


@own
@linux("a process moves to another cgroup")
def a_process_that_left_a_workload_is_not_credited_for_its_memory(port):
    with groups(port, "b") as (b,), script(MOVER) as (job, (kept,)):
        try:
            home = group_of(job.pid)
            with roomy(port, workload("wide", "1GiB")) as d:
                assert acquire(d, "wide")[0] == 201
                move(job.pid, group_of(max(pids_of(d))))
                job.stdin.write("\n")
                job.stdin.flush()
                job.stdout.readline()
                for target in (b, home):
                    move(job.pid, target)
                    rid = granted(reserve(d, "1GiB", pid=job.pid))
                    time.sleep(2.5)
                    used = d.call("GET", "/status", fresh=True)[1]["workloads"][0]["usage"]["host"]
                    assert used > 290 << 20 and held(d)[rid]["usage_bytes"] < 16 << 20, (used, held(d))
                    assert d.call("DELETE", f"/reservations/{rid}", {"owner": "a"}, fresh=True)[0] == 200
        finally:
            os.kill(int(kept), signal.SIGKILL)


NAME = "a\u043c\u043e\u0434\u0435\u043b\u044c-\u0441\u0435\u0440\u0432\u0435\u0440"
RENAME = f"import ctypes; ctypes.CDLL(None).prctl(15, {NAME.encode()!r}, 0, 0, 0)"


def not_text(pid):
    try:
        Path(f"/proc/{pid}/comm").read_bytes().decode()
    except UnicodeDecodeError:
        return
    raise AssertionError(f"the name of process {pid} is text")


def measures_beside(d, pid):
    rid = granted(reserve(d, "1GiB", "p", pid=pid))
    time.sleep(1.2)
    ready = d.call("GET", "/ready", fresh=True)
    assert ready[0] == 200, ready
    lease = acquire(d, "small")
    assert lease[0] == 201, lease
    granted(reserve(d, "64MiB", "q"))
    assert held(d)[rid]["usage_bytes"] > 290 << 20, held(d)


@own
@linux("a process name can be bytes that are not text")
def a_workload_process_with_a_name_that_is_not_text(port):
    code = f"""
        import sys, time
        {RENAME}
        print("ready", flush=True)
        time.sleep(120)
    """
    job = eater(300)
    try:
        with script(code) as (odd, _), roomy(port, workload("wide", "1GiB")) as d:
            not_text(odd.pid)
            assert acquire(d, "wide")[0] == 201
            move(odd.pid, group_of(max(pids_of(d))))
            measures_beside(d, job.pid)
    finally:
        job.kill()
        job.wait()


@own
@linux("a process name can be bytes that are not text")
def a_workload_that_names_itself_so_that_it_is_not_text(port):
    argv = json.dumps([SYSTEM_PYTHON, "-I", "-c", RENAME + "; import time; time.sleep(120)"])
    job = eater(300)
    try:
        with roomy(port, workload("odd", "1GiB", argv=argv)) as d:
            status, lease = acquire(d, "odd")
            assert status == 201, lease
            time.sleep(0.5)
            inside = max(pids_of(d))
            not_text(inside)
            measures_beside(d, job.pid)
            assert d.call("DELETE", f"/leases/{lease['lease']['lease_id']}", {"owner": "a"}, fresh=True)[0] == 200
            for _ in range(60):
                if not os.path.exists(f"/proc/{inside}"):
                    break
                time.sleep(0.1)
            assert not os.path.exists(f"/proc/{inside}")
            granted(reserve(d, "64MiB", "r"))
    finally:
        job.kill()
        job.wait()


@own
@linux("a process name can be bytes that are not text")
def a_reserved_process_that_takes_a_name_that_is_not_text(port):
    code = f"""
        import sys, time
        b = bytearray(b'x') * (300 << 20)
        print("ready", flush=True)
        sys.stdin.readline()
        {RENAME}
        print("named", flush=True)
        time.sleep(120)
    """
    other = eater(100)
    try:
        with script(code) as (job, _), script(code) as (odd, _), roomy(port) as d:
            rid = granted(reserve(d, "1GiB", "a", pid=job.pid))
            for child in (job, odd):
                child.stdin.write("\n")
                child.stdin.flush()
                child.stdout.readline()
                not_text(child.pid)
            time.sleep(1.2)
            granted(reserve(d, "1GiB", "b", pid=other.pid))
            named = granted(reserve(d, "1GiB", "c", pid=odd.pid))
            time.sleep(1.2)
            assert d.call("GET", "/ready", fresh=True)[0] == 200
            assert all(held(d)[one]["usage_bytes"] > 290 << 20 for one in (rid, named)), held(d)
    finally:
        other.kill()
        other.wait()


FORKER = """
    import os, sys, time
    print('ready', flush=True)
    sys.stdin.readline()
    b = bytearray(b'x') * (300 << 20)
    kids = []
    for _ in range({count}):
        kid = os.fork()
        if not kid: time.sleep(120); os._exit(0)
        kids.append(kid)
    print(*kids, flush=True)
    time.sleep(120)
"""


LATER = """
    import sys, time
    print('ready', flush=True)
    sys.stdin.readline()
    b = bytearray(b'x') * (300 << 20)
    print('ready', flush=True)
    time.sleep(120)
"""


def go(job):
    job.stdin.write("\n")
    job.stdin.flush()
    return job.stdout.readline().split()


def shown(d):
    return d.call("GET", "/status", fresh=True)[1]["workloads"][0]["usage"]["host"]


@own
@linux("a process moves to another cgroup")
def a_child_forked_in_a_workload_that_leaves_is_not_counted_twice(port):
    for count in (1, 4):
        kids = []
        try:
            with groups(port, "b") as (b,), script(FORKER.replace("{count}", str(count))) as (parent, _), script(LATER) as (other, _), roomy(port, workload("wide", "1GiB")) as d:
                move(other.pid, b)
                go(other)
                assert acquire(d, "wide")[0] == 201
                move(parent.pid, group_of(max(pids_of(d))))
                kids = [int(k) for k in go(parent)]
                for kid in kids:
                    move(kid, b)
                rids = [granted(reserve(d, "1GiB", f"child{i}", pid=kid)) for i, kid in enumerate(kids)]
                time.sleep(2.5)
                assert shown(d) > 290 << 20 and sum(held(d)[rid]["usage_bytes"] for rid in rids) < 16 << 20, (shown(d), held(d))
        finally:
            for kid in kids:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(kid, signal.SIGKILL)


@own
@linux("a process moves to another cgroup")
def members_that_share_or_brought_their_memory_hide_nothing(port):
    shares = FORKER.replace("{count}", "3")
    for forks in (False, True):
        kids = []
        try:
            with groups(port, "b") as (b,), script(shares if forks else LATER) as (member, _), script(LATER) as (job, _), script(LATER) as (other, _), roomy(port, workload("wide", "2GiB")) as d:
                move(other.pid, b)
                go(other)
                if not forks:
                    go(member)
                assert acquire(d, "wide")[0] == 201
                inside = group_of(max(pids_of(d)))
                move(member.pid, inside)
                if forks:
                    kids = [int(k) for k in go(member)]
                move(job.pid, inside)
                go(job)
                move(job.pid, b)
                rid = granted(reserve(d, "1GiB", pid=job.pid))
                time.sleep(2.5)
                assert shown(d) > 290 << 20 and held(d)[rid]["usage_bytes"] < 16 << 20, (forks, shown(d), held(d))
        finally:
            for kid in kids:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(kid, signal.SIGKILL)


@own
def a_process_unrelated_to_a_small_workload_keeps_its_credit(port):
    job = eater(300)
    try:
        with roomy(port) as d:
            assert acquire(d, "small")[0] == 201
            rid = granted(reserve(d, "1GiB", pid=job.pid))
            time.sleep(1.2)
            assert held(d)[rid]["usage_bytes"] > 280 << 20, held(d)
    finally:
        job.kill()
        job.wait()


@both
def a_capacity_below_the_physical_memory(port):
    argv = json.dumps([SYSTEM_PYTHON, "-I", "-c", filled(300) + "time.sleep(600)"])
    job = eater(100)
    try:
        with Daemon(KIND, port, [workload("fat", "512MiB", argv=argv)], capacity=8 << 30, floor=1 << 30) as d:
            assert acquire(d, "fat")[0] == 201
            for _ in range(40):
                time.sleep(0.25)
                used = d.call("GET", "/status", fresh=True)[1]["workloads"][0]["usage"].get("host", 0)
                if used > 290 << 20:
                    break
            assert used > 290 << 20, used
            seen = pool(d)
            assert seen["observed_available_bytes"] <= (8 << 30) - (290 << 20), seen
            assert reserve(d, "1GiB", "b")[0] == 201
            status, body = reserve(d, "1GiB", "c", pid=job.pid)
            assert status == 201, body
            time.sleep(1.2)
            assert held(d)[body["reservation"]["reservation_id"]]["debt_bytes"] == 1 << 30, (d.call("GET", "/status")[1]["workloads"], held(d))
            assert d.call("GET", "/ready", fresh=True)[0] == 200
    finally:
        job.kill()
        job.wait()


LIMIT = 1 << 20


def remembered(d):
    state = d.call("GET", "/status", fresh=True)[1]
    leases = sorted((x["lease_id"], x["owner"], x["state"], x["expires_at_ns"], x["idle_ttl_s"]) for x in state["leases"])
    holds = sorted((h["reservation_id"], h["owner"], h["bytes"], h["label"], h["expires_at_ns"], h["pid"]) for h in state["reservations"])
    return leases, holds, state["pools"][0]["headroom_bytes"]


def compaction_at(case):
    name, port = case
    d = tight(port, "[policies.two]\npriority = -1\n", capacity=100 << 30)
    try:
        d.start()
        journal = d.home / "state" / "journal"
        size = lambda: journal.stat().st_size
        filler = reserve(d, "1GiB", "filler", label="x" * 200, ttl_s=80000)[1]["reservation"]["reservation_id"]
        lease = acquire(d, "two", "victim", idle_ttl_s=4000)[1]["lease"]["lease_id"]
        soon = 9 if name == "drop, expired together" else 4000
        hold = reserve(d, "1GiB", "victim", ttl_s=soon)[1]["reservation"]["reservation_id"]
        twin = reserve(d, "1GiB", "victim", ttl_s=soon)[1]["reservation"]["reservation_id"]
        step = 0
        while LIMIT - size() > 1600:
            was = size()
            assert d.call("POST", f"/reservations/{filler}/renew", {"owner": "filler"})[0] == 200
            step = size() - was
        assert 300 < step < 600, step
        stop = 18 + len('{"t":"stop","lease":}') + len(str(int(lease[6:], 16)))
        room = 8 + (stop if name in ("end, released", "end, evicted") else 0)
        bare = step - 200 - len('"filler"') + len('"tune"')
        while (left := LIMIT - size() - room) > bare + 200:
            if left > 2 * bare + 400:
                assert reserve(d, "1GiB", "tune", label="y" * 200, ttl_s=80000)[0] == 201
            else:
                assert d.call("POST", f"/leases/{lease}/renew", {"owner": "victim"})[0] == 200
        assert left > bare, (left, bare)
        assert reserve(d, "1GiB", "tune", label="z" * (left - bare), ttl_s=80000)[0] == 201
        near = LIMIT - size() - room
        assert -4 <= near <= 6, (near, room)
        full = size()
        path = f"/leases/{lease}"
        act = {
            "grant, run": lambda: acquire(d, "two", "new")[0] == 201,
            "keep": lambda: reserve(d, "1GiB", "new", label="new")[0] == 201,
            "keep, attributed": lambda: d.call("POST", f"/reservations/{hold}/attribution", {"owner": "victim", "pid": os.getpid()})[0] == 200,
            "keep, renewed": lambda: d.call("POST", f"/reservations/{hold}/renew", {"owner": "victim", "ttl_s": 5000})[0] == 200,
            "renew": lambda: d.call("POST", path + "/renew", {"owner": "victim"})[0] == 200,
            "stop": lambda: d.call("DELETE", path, {"owner": "victim"})[0] == 200,
            "end, released": lambda: d.call("DELETE", path, {"owner": "victim"})[0] == 200,
            "end, evicted": None,
            "drop, released": lambda: d.call("DELETE", f"/reservations/{hold}", {"owner": "victim"})[0] == 200,
            "drop, drained": lambda: d.call("POST", "/drain", {})[0] == 200,
            "drop, expired together": lambda: not time.sleep(9.5),
        }[name]
        if name == "end, evicted":
            spare = pool(d)["headroom_bytes"] - (1 << 30)
            act = lambda: reserve(d, f"{(spare >> 30) + 1}GiB", "new")[1]["evicted"] != []
        assert act(), name
        assert size() < 65536 < full, (name, full, size())
        before = remembered(d)
        ids = {x[0] for part in before[:2] for x in part}
        gone = {"stop": {lease}, "end, released": {lease}, "end, evicted": {lease}, "drop, released": {hold}, "drop, expired together": {hold, twin}, "drop, drained": {lease, hold, twin, filler}}.get(name, set())
        assert not ids & gone and ({lease, hold, twin, filler} - gone) <= ids, (name, ids, gone)
        assert all("}" in line and len(line) > 40 for line in journal.read_text().splitlines())
        for number in range(3):
            d.crash()
            d.start()
            after = remembered(d)
            assert after == before, (name, number, before, after)
    finally:
        d.close()


@own
def compaction_at_every_commit_keeps_the_state(port):
    names = ["grant, run", "keep", "keep, attributed", "keep, renewed", "renew", "stop", "end, released", "end, evicted", "drop, released", "drop, drained", "drop, expired together"]
    with ThreadPoolExecutor(4) as runner:
        list(runner.map(compaction_at, [(name, port + 40 + i) for i, name in enumerate(names)]))


@own
def a_failed_compaction_loses_nothing(port):
    d = tight(port, capacity=100 << 30)
    try:
        d.start()
        state = d.home / "state"
        journal = state / "journal"
        filler = reserve(d, "1GiB", "filler", label="x" * 200, ttl_s=80000)[1]["reservation"]["reservation_id"]
        state.chmod(0o500)
        while journal.stat().st_size <= LIMIT + 2000:
            assert d.call("POST", f"/reservations/{filler}/renew", {"owner": "filler"})[0] == 200
        assert reserve(d, "1GiB", "late")[0] == 201
        before = remembered(d)
        state.chmod(0o700)
        d.crash()
        d.start()
        assert remembered(d) == before and journal.stat().st_size < 65536
    finally:
        (d.home / "state").chmod(0o700)
        d.close()



def launches(name, *argv):
    return workload(name, "64MiB", argv=json.dumps(argv))


def ending(d, lease, tries=100):
    for _ in range(tries):
        if d.call("GET", "/leases", fresh=True)[1] == []:
            break
        time.sleep(0.1)
    found = [x for x in d.call("GET", "/status", fresh=True)[1]["endings"] if x["workload_id"].endswith(lease[6:])]
    assert len(found) == 1, found
    return found[0]


ENDS = {
    "clean": ([SLEEP, "0.4"], ("completed", 0, None)),
    "broken": (["/bin/sh", "-c", "sleep 0.4; exit 7"], ("failed", 7, None)),
    "killed": (["/bin/sh", "-c", "sleep 0.4; kill -KILL $$"], ("failed", None, 9)),
    "termed": (["/bin/sh", "-c", "sleep 0.4; kill -TERM $$"], ("failed", None, 15)),
    "leaver": (["/bin/sh", "-c", "(sleep 1; exit 3) & sleep 0.4; exit 0"], ("completed", 0, None)),
}


@own
def a_workload_that_ends_by_itself_shows_how(port):
    with roomy(port, *(launches(name, *argv) for name, (argv, _) in ENDS.items())) as d:
        leases = {name: acquire(d, name)[1]["lease"]["lease_id"] for name in ENDS}
        for name, (_, (outcome, code, number)) in ENDS.items():
            x = ending(d, leases[name])
            assert (x["outcome"], x["reason"], x["exit_code"], x["signal"]) == (outcome, "exited", code, number), (name, x)
        lease = acquire(d, "small")[1]["lease"]["lease_id"]
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[1]["state"] == "stopped"
        x = ending(d, lease)
        assert (x["outcome"], x["reason"], x["exit_code"], x["signal"]) == ("stopped", "owner", None, None), x


def mcp_release(d, lease, owner="a", token=TOKEN):
    clean = {k: v for k, v in os.environ.items() if "BALLAST" not in k}
    env = {**clean, "BALLAST_URL": f"http://127.0.0.1:{d.port}", "BALLAST_TOKEN": token, "XDG_CONFIG_HOME": str(d.home)}
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "release_lease", "arguments": {"lease_id": lease, "owner": owner}}})
    out = subprocess.run([BLOOD, "mcp"], input=line + "\n", env=env, capture_output=True, text=True, timeout=30, check=True)
    result = json.loads(out.stdout)["result"]
    return result["isError"], result["structuredContent"]


@own
def releasing_a_lease_that_exited_is_a_success(port):
    with roomy(port, *(launches(name, *argv) for name, (argv, _) in ENDS.items())) as d:
        for name in ("clean", "broken", "killed"):
            lease = acquire(d, name)[1]["lease"]["lease_id"]
            ending(d, lease)
            outcome, code, number = ENDS[name][1]
            for body in ({"owner": "a"}, {"owner": "a"}, {"owner": "a", "wait": False}):
                status, seen = d.call("DELETE", f"/leases/{lease}", body)
                assert status == 200, (status, seen)
                wanted = {"lease_id": lease, "spec_name": name, "owner": "a", "state": "exited", "already_exited": True, "outcome": outcome, "reason": "exited", "exit_code": code, "signal": number}
                assert {k: seen.get(k, "absent") for k in wanted} == wanted, seen
            for _ in range(2):
                assert mcp_release(d, lease) == (False, seen)
            assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"}, token=READ, fresh=True)[0] == 403
            failed, refused = mcp_release(d, lease, token=READ)
            assert failed and refused["error"]["code"] == "forbidden", refused
            status, refused = d.call("DELETE", f"/leases/{lease}", {"owner": "b"})
            assert (status, refused["error"]["code"]) == (409, "lease_owner_mismatch"), refused
        for never in ("lease-0", "lease-00ffffffffff", "nonsense"):
            status, refused = d.call("DELETE", f"/leases/{never}", {"owner": "a"})
            assert (status, refused["error"]["code"]) == (404, "unknown_lease"), refused
            failed, refused = mcp_release(d, never)
            assert failed and refused["error"]["code"] == "unknown_lease", refused
        lease = acquire(d, "small")[1]["lease"]["lease_id"]
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[1]["state"] == "stopped"
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[0] == 404


@own
def an_exit_the_daemon_has_not_noticed_yet_is_no_stop(port):
    with roomy(port, *(launches(name, *argv) for name, (argv, _) in ENDS.items()), capacity=3 << 30) as d:
        d.stop()
        d.config.write_text(d.config.read_text().replace("sweep_interval_s = 0.5", "sweep_interval_s = 30.0"))
        d.start()
        for name in ("clean", "broken", "killed"):
            lease = acquire(d, name)[1]["lease"]["lease_id"]
            time.sleep(0.8)
            assert (lease, "running") in [(x["lease_id"], x["state"]) for x in d.call("GET", "/leases")[1]]
            status, seen = d.call("DELETE", f"/leases/{lease}", {"owner": "a"})
            assert (status, seen["state"], seen["already_exited"], seen["exit_code"], seen["signal"]) == (200, "exited", True, *ENDS[name][1][1:]), seen
        lease = acquire(d, "broken")[1]["lease"]["lease_id"]
        time.sleep(0.8)
        seen = d.call("DELETE", f"/leases/{lease}", {"owner": "a", "wait": False})[1]
        assert (seen["state"], seen.get("already_exited"), seen.get("exit_code")) == ("exited", True, 7), seen
        lease = acquire(d, "clean", ttl_s=0.7)[1]["lease"]["lease_id"]
        x = ending(d, lease)
        assert (x["outcome"], x["reason"], x["exit_code"]) == ("completed", "exited", 0), x
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[1]["exit_code"] == 0
        lease = acquire(d, "clean")[1]["lease"]["lease_id"]
        time.sleep(0.8)
        status, seen = d.call("POST", "/drain", {})
        assert (status, seen["stopped_workloads"], [r["lease_id"] for r in seen["released_leases"]]) == (200, [], [lease]), seen
        x = ending(d, lease)
        assert (x["outcome"], x["reason"], x["exit_code"], x["evicted_for"]) == ("completed", "exited", 0, None), x
        lease = acquire(d, "clean")[1]["lease"]["lease_id"]
        time.sleep(0.8)
        status, seen = reserve(d, "2000MiB")
        assert status == 201 and seen["evicted"] == [], (status, seen)
        x = ending(d, lease)
        assert (x["outcome"], x["reason"], x["exit_code"], x["retry_after_s"]) == ("completed", "exited", 0, None), x


@own
def an_adopted_workload_that_exits_is_not_called_a_success(port):
    d = roomy(port, launches("later", SLEEP, "3"))
    d.kill_mode = "process"
    d.properties = ["-p", "Restart=always", "-p", "RestartSec=0.2"]
    with d:
        lease = acquire(d, "later")[1]["lease"]["lease_id"]
        os.kill(d.pid, signal.SIGKILL)
        time.sleep(0.3)
        d.wait_ready()
        assert [x["lease_id"] for x in d.call("GET", "/leases")[1]] == [lease]
        x = ending(d, lease)
        assert (x["outcome"], x["reason"], x["exit_code"], x["signal"]) == ("failed", "exited", None, None), x
        status, seen = d.call("DELETE", f"/leases/{lease}", {"owner": "a"})
        assert (status, seen["already_exited"], seen["exit_code"]) == (200, True, None), seen


def term_directly(d):
    whole = pids_of(d) if getattr(d, "kill_mode", "") == "control-group" else ()
    started = max(i for i, x in enumerate((d.home / "log").read_text().splitlines()) if "event=daemon.start" in x)
    began = time.monotonic()
    os.kill(d.pid, signal.SIGTERM)
    for pid in whole:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    code = d.process.wait(20)
    took = time.monotonic() - began
    lines = (d.home / "log").read_text().splitlines()[started:]
    return lines, ["exited" if code >= 0 else "killed", str(abs(code))], took


def term(d):
    if not LINUX:
        return term_directly(d)
    pid = d.pid
    began = time.monotonic()
    subprocess.run(["systemctl", "--user", "stop", d.unit], check=True)
    took = time.monotonic() - began
    time.sleep(0.3)
    lines = subprocess.run(["journalctl", "--user", f"_PID={pid}", "-n", "50", "-o", "cat", "--no-pager"], capture_output=True, text=True).stdout.splitlines()
    return lines, (d.home / "left").read_text().split(), took


def sigterm_daemon(port, mode):
    d = roomy(port, launches("tree", "/bin/sh", "-c", "sleep 600 & sleep 600"), launches("deaf", "/bin/sh", "-c", 'trap "" TERM; while :; do sleep 1; done'))
    d.kill_mode = mode
    d.properties = ["-p", f"ExecStopPost=/bin/sh -c 'echo $EXIT_CODE $EXIT_STATUS > {d.home}/left'"]
    return d


def stops_cleanly(port, mode):
    d = sigterm_daemon(port, mode)
    try:
        d.start()
        lines, left, _ = term(d)
        assert left == ["exited", "0"] and "event=daemon.stop" in lines[-1], (left, lines)
        d.start()
        leases = [acquire(d, name)[1]["lease"]["lease_id"] for name in ("small", "tree", "deaf")]
        kept = reserve(d, "1GiB")[1]["reservation"]["reservation_id"]
        time.sleep(0.3)
        running = pids_of(d)
        assert len(running) >= 4, running
        lines, left, took = term(d)
        assert left == ["exited", "0"] and "event=daemon.stop" in lines[-1], (left, lines)
        assert took < 8, took
        assert not [p for p in running if alive(p)]
        for lease in leases:
            assert sum("event=workload.released" in x and lease in x for x in lines) == 1, (lease, lines)
        d.start()
        state = d.call("GET", "/status")[1]
        assert (state["leases"], state["recovery"]) == ([], []), state["recovery"]
        assert [x["reservation_id"] for x in state["reservations"]] == [kept]
    finally:
        d.close()


@own
def a_sigterm_with_active_leases_stops_them_and_is_logged(port):
    stops_cleanly(port, "process")


@own
def a_sigterm_to_the_whole_group_is_logged(port):
    stops_cleanly(port, "control-group")


@own
def a_sigterm_after_a_recovery_is_logged(port):
    d = sigterm_daemon(port, "control-group")
    try:
        d.start()
        acquire(d, "small")
        os.kill(d.pid, signal.SIGKILL)
        time.sleep(0.5)
        if LINUX:
            subprocess.run(["systemctl", "--user", "reset-failed", d.unit], capture_output=True)
        d.start()
        assert len(d.call("GET", "/status")[1]["recovery"]) == 1
        acquire(d, "small")
        time.sleep(0.7)
        for task in Path(f"/proc/{d.pid}/task").iterdir() if LINUX else ():
            held = next(x for x in (task / "status").read_text().splitlines() if x.startswith("SigBlk"))
            assert int(held.split()[1], 16) >> signal.SIGTERM - 1 & 1, (task.name, held)
        lines, left, _ = term(d)
        assert left == ["exited", "0"] and "event=daemon.stop" in lines[-1], (left, lines)
    finally:
        d.close()


@own
def nobody_is_evicted_for_memory_that_an_exit_frees(port):
    low, high, new = (workload(name, "1200MiB", argv=json.dumps(argv)) for name, argv in (("low", ENDS["clean"][0]), ("high", [SLEEP, "600"]), ("new", [SLEEP, "600"])))
    d = roomy(port, low, high, new, "[policies.low]\npriority = -1\n", capacity=3 << 30, floor=256 << 20)
    d.config.write_text(d.config.read_text().replace("sweep_interval_s = 0.5", "sweep_interval_s = 30.0"))
    with d:
        kept = acquire(d, "high")[1]["lease"]["lease_id"]
        for ask in (lambda: reserve(d, "1200MiB"), lambda: acquire(d, "new", approved_victims=[])):
            gone = acquire(d, "low")[1]["lease"]["lease_id"]
            time.sleep(0.8)
            planned = d.call("POST", "/plan", {"workload": "new"})[1]
            assert planned["feasible"] and planned["victims"] == [], planned
            gone = acquire(d, "low")[1]["lease"]["lease_id"]
            time.sleep(0.8)
            status, seen = ask()
            assert status == 201 and seen["evicted"] == [], (status, seen)
            assert kept in [x["lease_id"] for x in d.call("GET", "/leases")[1]]
            assert d.call("DELETE", f"/leases/{gone}", {"owner": "a"})[1]["exit_code"] == 0
            if "reservation" in seen:
                assert d.call("DELETE", f"/reservations/{seen['reservation']['reservation_id']}", {"owner": "a"})[0] == 200


@own
@linux("a scope keeps memory after its last process")
def an_exit_that_frees_too_little_or_too_late_does_not_stop_an_eviction(port):
    kept = Path(f"/dev/shm/bbtest-{port}")
    pins = ["/bin/sh", "-c", f"head -c 20000000 /dev/zero > {kept}; sleep 0.4"]
    specs = [workload("less", "200MiB", argv=json.dumps(pins)), workload("same", "1200MiB", argv=json.dumps(pins)), workload("victim", "1200MiB"), "[policies.victim]\npriority = -1\n"]
    try:
        for name, size, least, most in (("less", "1700MiB", 0, 3), ("same", "1200MiB", 3, 7)):
            with roomy(port, *specs, capacity=3 << 30, floor=256 << 20, daemon="admission_timeout_s = 8.0\n") as d:
                victim = acquire(d, "victim")[1]["lease"]["workload_id"]
                assert acquire(d, name)[0] == 201
                for _ in range(100):
                    if [x["state"] for x in d.call("GET", "/leases")[1]] == ["running", "stopping"]:
                        break
                    time.sleep(0.02)
                began = time.monotonic()
                status, seen = reserve(d, size)
                took = time.monotonic() - began
                assert status == 201 and seen["evicted"] == [victim] and least <= took < most, (name, took, status, seen)
            kept.unlink()
    finally:
        kept.unlink(missing_ok=True)


@contextlib.contextmanager
def an_exit_beside(port, held, victims, *more, admission=8.0, victim=(SLEEP, "600"), grace=2.0):
    kept = Path(f"/dev/shm/bbtest-{port}")
    pins = launches("gone", "/bin/sh", "-c", f"head -c 20000000 /dev/zero > {kept}; sleep 0.4").replace("64MiB", "600MiB")
    specs = [pins, workload("next", "1200MiB"), *more]
    for name in victims:
        specs += [workload(name, "800MiB", argv=json.dumps(victim)).replace("stop_grace_s = 2.0", f"stop_grace_s = {grace}"), f"[policies.{name}]\npriority = -1\n"]
    try:
        with roomy(port, *specs, capacity=3 << 30, floor=256 << 20, daemon=f"admission_timeout_s = {admission}\n") as d:
            assert reserve(d, held, "base")[0] == 201
            wids = [acquire(d, name)[1]["lease"]["workload_id"] for name in victims]
            assert acquire(d, "gone")[0] == 201
            for _ in range(200):
                if any(x["state"] == "stopping" for x in d.call("GET", "/leases")[1]):
                    break
                time.sleep(0.01)
            assert [x["state"] for x in d.call("GET", "/leases")[1]].count("stopping") == 1
            yield d, wids, kept
    finally:
        kept.unlink(missing_ok=True)


@own
@linux("a scope keeps memory after its last process")
def an_exit_that_never_frees_its_memory_is_made_up_for(port):
    with an_exit_beside(port, "600MiB", ["one", "two"]) as (d, wids, _):
        began = time.monotonic()
        status, seen = reserve(d, "1200MiB")
        took = time.monotonic() - began
        assert status == 201 and sorted(seen["evicted"]) == sorted(wids) and 3 < took < 7.5, (took, status, seen)


@own
@linux("a scope keeps memory after its last process")
def nobody_is_evicted_in_vain_on_the_strength_of_an_exit(port):
    with an_exit_beside(port, "1400MiB", ["one"]) as (d, wids, _):
        status, seen = reserve(d, "1200MiB")
        assert status == 409, (status, seen)
        assert wids[0] in [x["workload_id"] for x in d.call("GET", "/leases")[1]]


@own
@linux("a scope keeps memory after its last process")
def a_request_that_waited_for_an_exit_may_still_evict(port):
    with an_exit_beside(port, "1400MiB", ["one"]) as (d, wids, kept), ThreadPoolExecutor(1) as runner:
        waiting = runner.submit(reserve, d, "1200MiB")
        time.sleep(0.8)
        one = {x["workload_id"]: x for x in d.call("GET", "/leases")[1]}.get(wids[0])
        assert one and not waiting.done() and one["state"] == "running" and one["pid"] in pids_of(d), one
        assert f"workload_id={wids[0]} reason=" not in d.log(), d.log()
        kept.unlink()
        status, seen = waiting.result()
        assert status == 201 and seen["evicted"] == wids, (status, seen)


@own
@linux("a scope keeps memory after its last process")
def an_unapproved_victim_saves_the_approved_one(port):
    with an_exit_beside(port, "600MiB", ["one", "two"]) as (d, wids, _):
        planned = d.call("POST", "/plan", {"workload": "next"})[1]
        assert planned["feasible"] and planned["victims"] == wids[:1], planned
        status, seen = acquire(d, "next", approved_victims=planned["victims"])
        assert (status, seen["error"]["code"]) == (409, "eviction_not_approved"), (status, seen)
        assert set(wids) <= {x["workload_id"] for x in d.call("GET", "/leases")[1]}


@own
@linux("a scope keeps memory after its last process")
def a_request_is_not_refused_for_its_own_eviction(port):
    big = launches("fat", sys.executable, "-c", "import time; time.sleep(0.3); b = bytearray(350 << 20); b[::4096] = b'x' * len(b[::4096]); time.sleep(600)").replace("64MiB", "100MiB")
    with an_exit_beside(port, "400MiB", ["own", "two"], big, "[policies.fat]\npriority = 5\nevictable = false\n") as (d, wids, _):
        assert acquire(d, "fat")[0] == 201
        time.sleep(1.2)
        status, seen = acquire(d, "own")
        assert status == 201 and sorted(seen["evicted"]) == sorted(wids), (status, seen)


@own
@linux("a scope keeps memory after its last process")
def what_an_exit_frees_is_not_called_evictable(port):
    with an_exit_beside(port, "2000MiB", []) as (d, _, _):
        status, seen = d.call("POST", "/plan", {"workload": "next"})
        assert status == 200 and not seen["feasible"] and seen["victims"] == [], seen
        assert "evictable 0, already being freed 629145600" in seen["summary"], seen["summary"]


def victim_and_two_waits(port):
    return roomy(port, workload("victim", "2000MiB"), "[policies.victim]\npriority = -1\n", capacity=3 << 30, daemon="admission_timeout_s = 60.0\n")


def refused_without_eviction(d, lease, status, seen):
    assert (status, seen.get("error", {}).get("code")) == (409, "insufficient_memory"), (status, seen)
    assert [x["lease_id"] for x in d.call("GET", "/leases")[1]] == [lease]


@own
def nobody_is_evicted_after_the_wait_is_over(port):
    with victim_and_two_waits(port) as d, ThreadPoolExecutor(1) as runner:
        lease = acquire(d, "victim")[1]["lease"]["lease_id"]
        first = runner.submit(reserve, d, "1500MiB", "b", wait_s=4, evict=False)
        queued(d, "b")
        status, seen = reserve(d, "1500MiB", "c", wait_s=0.5)
        assert not first.done()
        refused_without_eviction(d, lease, status, seen)
        refused_without_eviction(d, lease, *first.result())


@own
def a_late_look_evicts_nobody(port):
    """The daemon is stopped until both waits are over, so one look finds the first request gone and the second too late."""
    with victim_and_two_waits(port) as d, ThreadPoolExecutor(2) as runner:
        lease = acquire(d, "victim")[1]["lease"]["lease_id"]
        began = time.monotonic()
        first = runner.submit(reserve, d, "1500MiB", "b", wait_s=4, evict=False)
        queued(d, "b")
        second = runner.submit(reserve, d, "1500MiB", "c", wait_s=4)
        queued(d, "c")
        os.kill(d.pid, signal.SIGSTOP)
        try:
            assert time.monotonic() - began < 4, "the machine was too slow to stop the daemon in time"
            time.sleep(4.2)
        finally:
            os.kill(d.pid, signal.SIGCONT)
        refused_without_eviction(d, lease, *first.result())
        refused_without_eviction(d, lease, *second.result())


@own
def a_shutdown_logs_an_exit_as_an_exit(port):
    d = sigterm_daemon(port, "process")
    d.config.write_text(d.config.read_text().replace("sweep_interval_s = 0.5", "sweep_interval_s = 30.0") + launches("broken", *ENDS["broken"][0]))
    try:
        d.start()
        over, live = (acquire(d, name)[1]["lease"]["lease_id"] for name in ("broken", "small"))
        time.sleep(0.8)
        lines, left, took = term(d)
        assert left == ["exited", "0"] and "event=daemon.stop" in lines[-1] and took < 4, (took, left, lines)
        ends = {lease: next(x for x in lines if "event=workload.released" in x and lease in x) for lease in (over, live)}
        assert ends[over].endswith("reason=exited exit_code=7") and ends[live].endswith("reason=shutdown"), ends
    finally:
        d.close()


@own
def an_expired_wait_is_not_revived_by_an_exit(port):
    """The workload ends while the daemon is stopped and the wait is over, so that the daemon finds both at once."""
    gone = workload("gone", "600MiB")
    with roomy(port, gone, workload("victim", "800MiB"), "[policies.gone]\nevictable = false\n", capacity=3 << 30, floor=256 << 20, daemon="admission_timeout_s = 60.0\n") as d, ThreadPoolExecutor(1) as runner:
        assert reserve(d, "1400MiB")[0] == 201
        victim = acquire(d, "victim")[1]["lease"]["lease_id"]
        ends = acquire(d, "gone")[1]["lease"]["pid"]
        began = time.monotonic()
        waiting = runner.submit(reserve, d, "1200MiB", "b", wait_s=3)
        queued(d, "b")
        os.kill(d.pid, signal.SIGSTOP)
        try:
            assert time.monotonic() - began < 3, "the machine was too slow to stop the daemon in time"
            time.sleep(3.2)
            os.kill(ends, signal.SIGKILL)
        finally:
            os.kill(d.pid, signal.SIGCONT)
        status, seen = waiting.result()
        assert (status, seen.get("error", {}).get("code")) == (409, "insufficient_memory"), (status, seen)
        assert (victim, "running") in [(x["lease_id"], x["state"]) for x in d.call("GET", "/leases")[1]]


@own
@linux("a scope keeps memory after its last process")
def a_wait_in_the_queue_is_over_when_it_says(port):
    with an_exit_beside(port, "8MiB", ["one", "two"]) as (d, wids, _), ThreadPoolExecutor(1) as runner:
        first = runner.submit(reserve, d, "1200MiB", "b")
        time.sleep(0.1)
        began = time.monotonic()
        status, seen = reserve(d, "800MiB", "c", wait_s=0.4)
        took = time.monotonic() - began
        assert (status, seen.get("error", {}).get("code")) == (409, "insufficient_memory") and took < 1, (took, status, seen)
        status, seen = first.result()
        assert status == 201 and seen["evicted"] == wids[:1], (status, seen)
        assert (wids[1], "running") in [(x["workload_id"], x["state"]) for x in d.call("GET", "/leases")[1]]


@own
@linux("a scope keeps memory after its last process")
def waiting_for_an_exit_leaves_time_to_stop_the_victims(port):
    deaf = ("/bin/sh", "-c", 'trap "" TERM; while :; do sleep 1; done')
    with an_exit_beside(port, "600MiB", ["one", "two"], admission=7.5, victim=deaf, grace=4.0) as (d, wids, _):
        status, seen = reserve(d, "1200MiB")
        assert status == 201 and sorted(seen["evicted"]) == sorted(wids), (status, seen)


@own
@linux("a scope keeps memory after its last process")
def waiting_for_an_exit_leaves_time_for_either_choice(port):
    slow = workload("slow", "700MiB", argv=json.dumps(["/bin/sh", "-c", 'trap "" TERM; while :; do sleep 1; done'])).replace("stop_grace_s = 2.0", "stop_grace_s = 5.0")
    fast = workload("fast", "1300MiB").replace("stop_grace_s = 2.0", "stop_grace_s = 0.5")
    kept = Path(f"/dev/shm/bbtest-{port}")
    pins = launches("gone", "/bin/sh", "-c", f"head -c 20000000 /dev/zero > {kept}; sleep 0.4").replace("64MiB", "600MiB")
    ranks = "[policies.slow]\npriority = -2\n[policies.fast]\npriority = -1\n"
    try:
        with roomy(port, slow, fast, pins, ranks, capacity=3 << 30, floor=256 << 20, daemon="admission_timeout_s = 7.5\n") as d, ThreadPoolExecutor(1) as runner:
            fast = [acquire(d, name)[1]["lease"]["workload_id"] for name in ("slow", "fast", "gone")][1]
            time.sleep(1.2)
            assert [x["state"] for x in d.call("GET", "/leases")[1]].count("stopping") == 1
            waiting = runner.submit(reserve, d, "1450MiB")
            time.sleep(3)
            kept.unlink()
            status, seen = waiting.result()
            assert status == 201 and seen["evicted"] == [fast], (status, seen)
    finally:
        kept.unlink(missing_ok=True)


@own
@linux("a scope keeps memory after its last process")
def waiting_for_several_exits_leaves_time_for_any_choice(port):
    kept = [Path(f"/dev/shm/bbtest-{port}-{i}") for i in range(2)]
    specs = [launches(f"gone{i}", "/bin/sh", "-c", f"head -c 20000000 /dev/zero > {path}; sleep 0.4").replace("64MiB", "550MiB") for i, path in enumerate(kept)]
    deaf = json.dumps(["/bin/sh", "-c", 'trap "" TERM; while :; do sleep 1; done'])
    for rank, (name, size, grace, how) in enumerate((("tiny", 400, 0.5, {}), ("slow", 900, 5.0, {"argv": deaf}), ("big", 1500, 0.5, {}))):
        specs += [workload(name, f"{size}MiB", **how).replace("stop_grace_s = 2.0", f"stop_grace_s = {grace}"), f"[policies.{name}]\npriority = {rank - 3}\n"]
    try:
        with roomy(port, *specs, capacity=4 << 30, floor=128 << 20, daemon="admission_timeout_s = 7.5\n") as d, ThreadPoolExecutor(1) as runner:
            wids = [acquire(d, name)[1]["lease"]["workload_id"] for name in ("tiny", "slow", "big", "gone0", "gone1")]
            time.sleep(1.2)
            assert [x["state"] for x in d.call("GET", "/leases")[1]].count("stopping") == 2
            waiting = runner.submit(reserve, d, "1480MiB")
            time.sleep(3)
            kept[0].unlink()
            status, seen = waiting.result()
            assert status == 201 and wids[1] not in seen["evicted"], (status, seen)
    finally:
        for path in kept:
            path.unlink(missing_ok=True)


@own
def nothing_is_granted_after_the_wait_is_over(port):
    """The daemon is stopped until the memory is free and the wait is over, so that it finds both at once."""
    with roomy(port, capacity=3 << 30) as d, ThreadPoolExecutor(1) as runner:
        began = time.monotonic()
        assert reserve(d, "1500MiB", ttl_s=3)[0] == 201
        waiting = runner.submit(reserve, d, "1500MiB", "b", wait_s=3)
        queued(d, "b")
        os.kill(d.pid, signal.SIGSTOP)
        try:
            assert time.monotonic() - began < 3, "the machine was too slow to stop the daemon in time"
            time.sleep(3.2)
        finally:
            os.kill(d.pid, signal.SIGCONT)
        status, seen = waiting.result()
        assert (status, seen.get("error", {}).get("code")) == (409, "insufficient_memory"), (status, seen)
        assert d.call("GET", "/reservations")[1] == []
        assert reserve(d, "1500MiB", ttl_s=0.5)[0] == 201
        assert reserve(d, "1500MiB", "b", wait_s=10)[0] == 201


@own
@linux("a scope keeps memory after its last process")
def a_forbidden_eviction_does_not_cut_the_wait_short(port):
    with an_exit_beside(port, "600MiB", ["one"], admission=4.0) as (d, wids, kept), ThreadPoolExecutor(1) as runner:
        waiting = runner.submit(acquire, d, "next", approved_victims=[])
        time.sleep(0.15)
        kept.unlink()
        status, seen = waiting.result()
        assert status == 201 and seen["evicted"] == [], (status, seen)
        assert wids[0] in [x["workload_id"] for x in d.call("GET", "/leases")[1]]


@own
def frequent_plans_do_not_hide_an_exit(port):
    with roomy(port, launches("quick", SLEEP, "0.3")) as d:
        wid = acquire(d, "quick")[1]["lease"]["workload_id"]
        for _ in range(25):
            assert d.call("POST", "/plan", {"workload": "small"}, token=READ, fresh=True)[0] == 200
            time.sleep(0.12)
        assert f"workload_id={wid} reason=exited" in d.log(), d.log()


@own
@linux("a scope keeps memory after its last process")
def a_short_admission_timeout_still_evicts(port):
    with an_exit_beside(port, "600MiB", ["one", "two"], admission=0.2) as (d, wids, _):
        status, seen = reserve(d, "1200MiB")
        log = d.log()
        assert all(f"workload_id={wid} reason=evicted" in log for wid in wids), (status, seen, log)


@own
@linux("a scope keeps memory after its last process")
def a_release_does_not_wait_for_the_memory_of_an_exit(port):
    with an_exit_beside(port, "8MiB", []) as (d, _, kept):
        lease, owed = d.call("GET", "/leases")[1][0]["lease_id"], pool(d)["debt_bytes"]
        began = time.monotonic()
        for _ in range(2):
            status, seen = d.call("DELETE", f"/leases/{lease}", {"owner": "a"})
            assert (status, seen["state"], seen["already_exited"], seen["exit_code"], seen["outcome"]) == (200, "exited", True, 0, "completed"), seen
            assert mcp_release(d, lease) == (False, seen)
        assert time.monotonic() - began < 2
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "b"})[0] == 409
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"}, token=READ, fresh=True)[0] == 403
        assert len(d.call("GET", "/leases")[1]) == 1 and pool(d)["debt_bytes"] > owed - (64 << 20)
        kept.unlink()
        assert ending(d, lease)["exit_code"] == 0
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[1] == seen


@own
def a_dry_run_changes_nothing(port):
    d = roomy(port, launches("quick", SLEEP, "0.3").replace("64MiB", "1200MiB"), capacity=3 << 30)
    d.config.write_text(d.config.read_text().replace("sweep_interval_s = 0.5", "sweep_interval_s = 30.0"))
    with d:
        lease = acquire(d, "quick")[1]["lease"]["lease_id"]
        time.sleep(0.8)
        before = (d.home / "state" / "journal").read_bytes()
        planned = d.call("POST", "/plan", {"workload": "quick"}, token=READ, fresh=True)[1]
        time.sleep(0.3)
        assert planned["feasible"] and planned["victims"] == [], planned
        assert (d.home / "state" / "journal").read_bytes() == before
        assert [(x["lease_id"], x["state"]) for x in d.call("GET", "/leases")[1]] == [(lease, "running")]


@own
def a_victim_that_ends_first_is_not_listed_as_evicted(port):
    d = roomy(port, capacity=3 << 30)
    pipe, over, told = (d.home / name for name in ("pipe", "over", "told"))
    os.mkfifo(pipe)
    specs = [launches("first", "/bin/sh", "-c", f"trap 'echo go > {pipe}; exit 0' TERM; sleep 600 & wait"),
             launches("last", "/bin/sh", "-c", f"trap 'echo > {told}; exit 0' TERM; read x < {pipe}; echo > {over}; exit 7")]
    ranks = "[policies.first]\npriority = -3\n[policies.small]\npriority = -2\n[policies.last]\npriority = -1\n"
    d.config.write_text(d.config.read_text() + "".join(specs) + ranks)
    with d:
        first, *_, last = [acquire(d, name)[1]["lease"] for name in ("first", *["small"] * 30, "last")]
        time.sleep(0.3)
        status, seen = reserve(d, "2040MiB")
        assert over.exists() and not told.exists(), "the last victim was told to stop"
        assert status == 201 and first["workload_id"] in seen["evicted"] and len(seen["evicted"]) == 31, (status, seen)
        assert last["workload_id"] not in seen["evicted"], seen
        x = ending(d, last["lease_id"])
        assert (x["outcome"], x["reason"], x["exit_code"]) == ("failed", "exited", 7), x


@own
def an_ending_adds_nothing_to_the_journal(port):
    with roomy(port, launches("broken", *ENDS["broken"][0])) as d:
        lease = acquire(d, "broken")[1]["lease"]["lease_id"]
        assert ending(d, lease)["exit_code"] == 7
        number = int(lease[6:], 16)
        records = [json.loads(line[17:]) for line in (d.home / "state" / "journal").read_text().splitlines()]
        assert records[-2:] == [{"t": "stop", "lease": number}, {"t": "end", "lease": number}], records
        d.stop()
        d.start()
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[0] == 404


@own
def other_endings_have_no_exit_code(port):
    with roomy(port, launches("none", "/nonexistent/program"), "[policies.small]\npriority = -1\n", capacity=3 << 30) as d:
        assert acquire(d, "none")[0] == 502
        time.sleep(0.5)
        gone = acquire(d, "small")[1]["lease"]["lease_id"]
        status, body = reserve(d, "2000MiB")
        assert status == 201 and body["evicted"], (status, body)
        seen = {x["spec_name"]: (x["outcome"], x["reason"], x["exit_code"], x["signal"]) for x in d.call("GET", "/status")[1]["endings"]}
        assert seen == {"none": ("failed", "start_failed", None, None), "small": ("evicted", "evicted", None, None)}, seen
        assert d.call("DELETE", f"/leases/{gone}", {"owner": "a"})[0] == 410
        d.call("DELETE", f"/reservations/{body['reservation']['reservation_id']}", {"owner": "a"})
        lease = acquire(d, "small")[1]["lease"]["lease_id"]
        assert d.call("POST", "/drain", {})[0] == 200
        x = ending(d, lease)
        assert (x["outcome"], x["reason"], x["exit_code"], x["signal"]) == ("evicted", "drain", None, None), x


@own
def old_endings_are_forgotten(port):
    with roomy(port, launches("quick", SLEEP, "0.1")) as d:
        leases = [acquire(d, "quick")[1]["lease"]["lease_id"]]
        ending(d, leases[0])
        leases += [acquire(d, "quick")[1]["lease"]["lease_id"] for _ in range(256)]
        for _ in range(100):
            if d.call("GET", "/leases")[1] == []:
                break
            time.sleep(0.1)
        seen = [d.call("DELETE", f"/leases/{x}", {"owner": "a"})[0] for x in leases]
        assert seen == [404] + [200] * 256, seen


@own
@linux("macOS keeps it on purpose; see a_wrapper_that_ended_still_holds_its_group")
def a_first_process_that_ended_is_no_zombie(port):
    with roomy(port, launches("wrapper", "/bin/sh", "-c", "sleep 600 & sleep 0.4")) as d:
        pid = acquire(d, "wrapper")[1]["lease"]["pid"]
        time.sleep(1.5)
        assert not Path(f"/proc/{pid}").exists() and len(d.call("GET", "/leases")[1]) == 1


@own
def a_shutdown_answers_who_waits_and_keeps_reservations(port):
    d = roomy(port, launches("deaf", "/bin/sh", "-c", 'trap "" TERM; while :; do sleep 1; done'), capacity=3 << 30)
    try:
        for name in (None, "deaf"):
            d.start()
            kept = [reserve(d, "1900MiB")[1]["reservation"]["reservation_id"]] if name is None else kept
            if name:
                assert acquire(d, name)[0] == 201
                time.sleep(0.3)
            with ThreadPoolExecutor(1) as runner:
                waiting = runner.submit(reserve, d, "1500MiB", "b", wait_s=30, evict=False)
                time.sleep(0.3)
                os.kill(d.pid, signal.SIGINT if name else signal.SIGTERM)
                if name:
                    time.sleep(0.3)
                    status, body = d.call("POST", "/drain", {}, fresh=True)
                    assert (status, body["error"]["code"]) == (503, "shutting_down"), body
                status, body = waiting.result()
                assert (status, body["error"]["code"]) == (503, "shutting_down"), body
            for _ in range(100):
                if not alive(d.pid):
                    break
                time.sleep(0.05)
            d.stop()
            d.start()
            assert [x["reservation_id"] for x in d.call("GET", "/reservations")[1]] == kept
            d.stop()
    finally:
        d.close()


FORKED = """
    import os, time
    b = bytearray(b'x') * (200 << 20)
    child = os.fork()
    if child: print(child, flush=True)
    time.sleep(120)
"""


@own
@macos("Linux has a proportional share of each page and measures both")
def a_process_and_its_child_are_one_target(port):
    with script(FORKED) as (job, (child,)), roomy(port) as d:
        try:
            rid = granted(reserve(d, "1GiB", pid=job.pid))
            refused_as_counted_twice(reserve(d, "1GiB", "b", pid=int(child)))
            time.sleep(1.2)
            assert held(d)[rid]["usage_bytes"] > 190 << 20, held(d)
            assert d.call("DELETE", f"/reservations/{rid}", {"owner": "a"}, fresh=True)[0] == 200
            granted(reserve(d, "1GiB", pid=int(child)))
            refused_as_counted_twice(reserve(d, "1GiB", "b", pid=job.pid))
        finally:
            os.kill(int(child), signal.SIGKILL)


@own
def a_workload_shares_no_memory_with_who_started_it(port):
    """The daemon and its parents are ancestors of each workload, but `exec` gave the workload a memory of its own."""
    with roomy(port) as d:
        assert acquire(d, "small")[0] == 201
        for number, pid in enumerate((d.pid, os.getpid())):
            granted(reserve(d, "1GiB", f"o{number}", pid=pid))
        time.sleep(1.2)
        assert all(h["usage_bytes"] is not None for h in held(d).values()), held(d)
        refused_as_counted_twice(reserve(d, "1GiB", "in", pid=max(pids_of(d))))


@own
@macos("Linux has a proportional share of each page and measures both")
def a_forked_child_in_a_workload_is_one_target_with_its_parent_there(port):
    code = f"{filled(50)}import os; os.fork(); time.sleep(600)"
    with roomy(port, launches("forks", sys.executable, "-I", "-c", code)) as d:
        assert acquire(d, "forks")[0] == 201
        for _ in range(100):
            inside = pids_of(d)
            if len(inside) == 2:
                break
            time.sleep(0.05)
        assert len(inside) == 2, inside
        for pid in inside:
            refused_as_counted_twice(reserve(d, "1GiB", "b", pid=pid))


@own
@macos("read from the cgroup of the helper on Linux")
def the_helper_says_why_it_failed(port):
    """The size of the environment moves the stack, where macOS looks for the number of the descriptor that the reason goes to."""
    for size in range(0, 240, 8):
        env = {**os.environ, "PADDING": "x" * size}
        for args, why in ((["-", "--", "/no/such"], b"exec"), (["-", "--", "/no/such", "argument"], b"exec"), (["-"], b"usage")):
            out = subprocess.run([BLOOD, "enter", *args], input=b"\1", capture_output=True, timeout=10, env=env)
            assert (out.returncode, out.stdout) == (127, why), (size, args, out)


@own
@macos("Linux has cgroups")
def a_cgroup_is_no_target_without_cgroups(port):
    with roomy(port) as d:
        status, body = reserve(d, "1GiB", cgroup="/user.slice")
        assert (status, body["error"]["code"]) == (422, "invalid_reservation") and "macOS has no cgroups" in body["error"]["message"], body
        assert held(d) == {}


@own
@macos("read from /proc on Linux")
def a_workload_starts_clean(port):
    code = """
        import fcntl, json, os, pathlib, signal, sys, time
        def there(fd):
            try: return fcntl.fcntl(fd, fcntl.F_GETFD) >= 0
            except OSError: return False
        fds = [fd for fd in range(256) if there(fd)]
        null = os.stat("/dev/null").st_rdev
        ignored = [int(n) for n in signal.valid_signals() if n not in (signal.SIGPIPE, signal.SIGXFSZ) and signal.getsignal(n) == signal.SIG_IGN]
        seen = {"fds": fds, "null": all(os.fstat(fd).st_rdev == null for fd in (0, 1, 2)), "env": dict(os.environ), "blocked": [int(n) for n in signal.pthread_sigmask(signal.SIG_BLOCK, [])], "ignored": ignored, "leads": os.getpid() == os.getpgid(0) == os.getsid(0)}
        path = pathlib.Path(sys.argv[1])
        path.with_suffix(".new").write_text(json.dumps(seen))
        path.with_suffix(".new").rename(path)
        time.sleep(600)
    """
    d = roomy(port)
    told = d.home / "told"
    d.config.write_text(d.config.read_text() + launches("teller", sys.executable, "-I", "-c", textwrap.dedent(code), str(told)))
    with d:
        assert acquire(d, "teller")[0] == 201
        for _ in range(100):
            if told.exists():
                break
            time.sleep(0.05)
        seen = json.loads(told.read_text())
        assert seen["fds"] == [0, 1, 2] and seen["null"] and seen["leads"], seen
        assert seen["blocked"] == [] and seen["ignored"] == [], seen
        assert not any("TOKEN" in name or "BALLAST" in name for name in seen["env"]) and TOKEN not in str(seen["env"]), seen


@own
@macos("on Linux the first process is reaped at once")
def a_wrapper_that_ended_still_holds_its_group(port):
    with roomy(port, launches("wrapper", "/bin/sh", "-c", "sleep 600 & sleep 0.4")) as d:
        lease = acquire(d, "wrapper")[1]["lease"]
        time.sleep(1.5)
        inside = pids_of(d)
        assert len(inside) == 1 and lease["pid"] not in inside and len(d.call("GET", "/leases")[1]) == 1, inside
        assert d.call("DELETE", f"/leases/{lease['lease_id']}", {"owner": "a"})[0] == 200
        assert not any(alive(p) for p in inside)
        left = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(lease["pid"])], capture_output=True, text=True).stdout
        assert left.strip() == "", left


@own
@macos("Linux names the cgroup before anything starts in it")
def a_helper_whose_daemon_is_gone_starts_nothing(port):
    with tempfile.TemporaryDirectory() as home:
        for said, runs in ((b"", False), (b"\1", True)):
            made = Path(home) / "made"
            out = subprocess.run([BLOOD, "enter", "-", "--", "/usr/bin/touch", str(made)], input=said, capture_output=True, timeout=10)
            assert (out.returncode == 0, made.exists()) == (runs, runs), (said, out)


@own
@macos("Linux finds what still runs in the cgroup")
def an_adopted_group_outlives_its_first_process(port):
    d = roomy(port, launches("wrapper", "/bin/sh", "-c", "sleep 600 & sleep 2"))
    d.properties = ["-p", "Restart=always"]
    with d:
        lease = acquire(d, "wrapper")[1]["lease"]["lease_id"]
        d.crash()
        d.wait_ready()
        assert [x["lease_id"] for x in d.call("GET", "/leases")[1]] == [lease]
        time.sleep(3)
        inside = pids_of(d)
        assert len(inside) == 1 and [x["state"] for x in d.call("GET", "/leases")[1]] == ["running"], inside
        assert d.call("DELETE", f"/leases/{lease}", {"owner": "a"})[0] == 200
        assert not any(alive(p) for p in inside)


@own
@macos("the journal names a cgroup on Linux")
def a_group_id_that_was_used_again_is_left_alone(port):
    d = roomy(port)
    other = subprocess.Popen([SLEEP, "60"], start_new_session=True)
    try:
        d.start()
        lease = acquire(d, "small")[1]["lease"]["lease_id"]
        inside = pids_of(d)
        d.crash()
        path = d.home / "state" / "journal"
        for kind in ("proc", "run"):
            records = [json.loads(line[17:]) for line in path.read_text().splitlines()]
            old = [r for r in records if r["t"] == kind][-1]
            text = json.dumps({**old, "pid": other.pid, "ticks": start_ticks(other.pid) - 1}, separators=(",", ":"))
            with path.open("a") as journal:
                journal.write(f"{blake3(text.encode())[:8].hex()} {text}\n")
        d.start()
        time.sleep(3)
        assert d.call("GET", "/leases")[1] == [] and other.poll() is None, lease
        for pid in inside:
            os.kill(pid, signal.SIGKILL)
    finally:
        d.close()
        other.kill()
        other.wait()


@own
@macos("Linux reads PSI")
def the_pressure_of_a_mac_is_shown_as_it_is(port):
    with roomy(port) as d:
        time.sleep(0.8)
        state = d.call("GET", "/status")[1]
        psi = state["psi"]
        assert psi["enabled"] and psi["level"] in ("normal", "warning", "critical") and 0 <= psi["available_percent"] <= 100, psi
        assert psi["some_avg10"] is None and psi["full_avg10"] is None and psi["errors"] == [], psi
        assert state["host_os"].startswith("macOS ") and state["boot_id"] == boot_id(), state["host_os"]


@own
@macos("Linux reads PSI")
def a_mac_at_normal_pressure_admits(port):
    with roomy(port) as d:
        time.sleep(0.8)
        psi = d.call("GET", "/status")[1]["psi"]
        lease, held = acquire(d, "small"), reserve(d, "64MiB")
        if psi["level"] == "normal":
            assert psi["thrashing"] is False and lease[0] == 201 and held[0] == 201, (psi, lease, held)
        else:
            for status, body in (lease, held):
                assert status == 503 and body["error"]["code"] == "memory_thrashing", (psi, body)


@own
@macos("the limits are of the guard of macOS")
def a_plan_on_a_blocked_mac_is_infeasible(port):
    limits = '[advanced]\nmacos_vm_free_bytes = "1PiB"\n'
    with roomy(port, limits) as d:
        plan = d.call("POST", "/plan", {"workload": "small"}, fresh=True)[1]
        assert plan["thrashing"] is True and plan["feasible"] is False, plan
        assert plan["summary"].startswith("infeasible: ") and "admission blocked: " in plan["summary"], plan
        for status, body in (acquire(d, "small"), reserve(d, "64MiB")):
            assert status == 503 and body["error"]["code"] == "memory_thrashing", body
    with roomy(port, limits, extra=["--advanced", "macos_vm_free_bytes=0"]) as d:
        time.sleep(0.8)
        if d.call("GET", "/status")[1]["psi"]["level"] == "normal":
            plan = d.call("POST", "/plan", {"workload": "small"}, fresh=True)[1]
            assert plan["feasible"] is True, plan
            assert acquire(d, "small")[0] == 201 and reserve(d, "64MiB")[0] == 201


def reservations(d):
    return sorted(x["reservation_id"] for x in d.call("GET", "/reservations", fresh=True)[1])


def helpers(server):
    rows = subprocess.run(["ps", "-axo", "pid=,ppid=,args="], capture_output=True, text=True, check=True).stdout.splitlines()
    return [int(x.split()[0]) for x in rows if x.split()[1] == str(server) and "mcp-session" in x]


def within(seconds, what, check):
    began = time.monotonic()
    while not check():
        assert time.monotonic() - began < seconds, what()
        time.sleep(0.05)


def disconnect(agent, stop):
    if stop is None:
        agent.process.stdin.close()
    else:
        agent.process.send_signal(stop)
    agent.process.wait(8)
    if not agent.process.stdin.closed:
        agent.process.stdin.close()
    agent.process.stdout.close()


def held_by(agent, owner="same"):
    failed, body = agent.tool("reserve_memory", owner=owner, size="64MiB", ttl_s=300)
    assert not failed, body
    return body["reservation"]["reservation_id"]


@own
def a_client_that_disconnects_releases_what_it_held(port):
    with tight(port) as d:
        plain = reserve(d, "64MiB", "same", ttl_s=300)[1]["reservation"]["reservation_id"]
        other = Agent(d)
        try:
            foreign = sorted([plain, held_by(other)])
            for stop in (None, signal.SIGTERM, signal.SIGINT, signal.SIGKILL):
                agent = Agent(d)
                held_by(agent)
                extra = held_by(agent)
                assert not agent.tool("release_reservation", owner="same", reservation_id=extra)[0]
                assert len(reservations(d)) == 3, reservations(d)
                helper = helpers(agent.process.pid)
                if stop == signal.SIGTERM and helper:
                    os.kill(helper[0], stop)
                    time.sleep(0.2)
                    assert alive(helper[0]) and len(reservations(d)) == 3, "a signal ended the helper"
                began = time.monotonic()
                disconnect(agent, stop)
                within(5, lambda: (stop, reservations(d), foreign), lambda: reservations(d) == foreign)
                assert len(helper) == 1, (stop, helper)
                within(5, lambda: (stop, "helper left", helper), lambda: not alive(helper[0]))
                assert time.monotonic() - began < 6, stop
        finally:
            disconnect(other, signal.SIGKILL)


@own
def a_client_that_disconnects_leaves_no_workload(port):
    lenient = ["--advanced", "macos_vm_free_bytes=0", "--advanced", "macos_refuse_at_warning=false"] if MACOS else []
    with roomy(port, capacity=2 << 30, floor=64 << 20, extra=lenient) as d:
        status, body = acquire(d, "small", "same")
        assert status == 201, body
        kept, kept_pid = body["lease"]["lease_id"], body["lease"]["pid"]
        for stop in (None, signal.SIGKILL):
            agent = Agent(d)
            failed, body = agent.tool("acquire_lease", workload="small", owner="same")
            assert not failed, body
            pid = body["lease"]["pid"]
            assert alive(pid)
            disconnect(agent, stop)
            left = lambda: [x["lease_id"] for x in d.call("GET", "/leases", fresh=True)[1]]
            within(5, lambda: (stop, left(), kept), lambda: left() == [kept] and not alive(pid))
            assert alive(kept_pid)


@own
def a_disconnect_gives_up_a_wait(port):
    with tight(port) as d:
        blocker = reserve(d, "3GiB", "a", ttl_s=300)[1]["reservation"]["reservation_id"]
        agent = Agent(d)
        try:
            held_by(agent)
            call = {"name": "reserve_memory", "arguments": {"owner": "parked", "size": "4GiB", "wait_s": 30}}
            agent.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": call}) + "\n")
            agent.process.stdin.flush()
            queued(d, "parked")
            began = time.monotonic()
            agent.process.stdin.close()
            assert agent.process.wait(8) == 0
            assert time.monotonic() - began < 6
            assert reservations(d) == [blocker], reservations(d)
            assert d.call("DELETE", f"/reservations/{blocker}", {"owner": "a"}, fresh=True)[0] == 200
            time.sleep(1)
            assert reservations(d) == [], reservations(d)
        finally:
            if agent.process.poll() is None:
                agent.process.kill()
                agent.process.wait(10)


def ask(agent, name, **arguments):
    call = {"name": name, "arguments": arguments}
    agent.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": call}) + "\n")
    agent.process.stdin.flush()


@own
def a_grant_that_a_killed_server_never_saw_is_released(port):
    with tight(port) as d:
        blocker = reserve(d, "3GiB", "a", ttl_s=300)[1]["reservation"]["reservation_id"]
        foreign = sorted([reserve(d, "64MiB", "same", ttl_s=300)[1]["reservation"]["reservation_id"]])
        agent = Agent(d)
        try:
            ask(agent, "reserve_memory", owner="same", size="4GiB", wait_s=30, ttl_s=300)
            queued(d, "same")
            agent.process.send_signal(signal.SIGSTOP)
            assert d.call("DELETE", f"/reservations/{blocker}", {"owner": "a"}, fresh=True)[0] == 200
            within(5, lambda: reservations(d), lambda: len(reservations(d)) == 2)
        finally:
            disconnect(agent, signal.SIGKILL)
        within(6, lambda: (reservations(d), foreign), lambda: reservations(d) == foreign)


@own
def a_slow_release_does_not_keep_the_rest_of_a_session(port):
    lenient = ["--advanced", "macos_vm_free_bytes=0", "--advanced", "macos_refuse_at_warning=false"] if MACOS else []
    stubborn = launches("stubborn", "/bin/sh", "-c", "trap '' TERM; while :; do sleep 1; done").replace("stop_grace_s = 2.0", "stop_grace_s = 12.0")
    with roomy(port, stubborn, capacity=2 << 30, floor=64 << 20, extra=lenient) as d:
        foreign = [reserve(d, "64MiB", "same", ttl_s=300)[1]["reservation"]["reservation_id"]]
        agent = Agent(d)
        try:
            held_by(agent)
            failed, body = agent.tool("acquire_lease", workload="stubborn", owner="same")
            assert not failed, body
            lease, pid = body["lease"]["lease_id"], body["lease"]["pid"]
            time.sleep(0.3)
            ask(agent, "release_lease", lease_id=lease, owner="same")
            time.sleep(0.3)
            agent.process.stdin.close()
            within(6, lambda: (reservations(d), foreign), lambda: reservations(d) == foreign)
            assert alive(pid), "the workload was not stubborn"
            within(20, lambda: "the workload is left", lambda: not alive(pid) and d.call("GET", "/leases", fresh=True)[1] == [])
            assert agent.process.wait(5) == 0
            assert '"stopped"' in agent.process.stdout.read()
        finally:
            if agent.process.poll() is None:
                agent.process.kill()
                agent.process.wait(10)


def in_session(d, method, path, body=None, session="s1"):
    conn = http.client.HTTPConnection("127.0.0.1", d.port, timeout=30)
    try:
        conn.request(method, path, None if body is None else json.dumps(body), {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json", "ballastd-session": session})
        answer = conn.getresponse()
        return answer.status, json.loads(answer.read())
    finally:
        conn.close()


@own
def closing_a_session_ends_only_what_it_was_granted(port):
    with tight(port, capacity=8 << 30) as d:
        lease, hold = {"workload": "two", "owner": "same"}, {"size": "64MiB", "owner": "same", "ttl_s": 300}
        for session in ("s1", "s2"):
            assert in_session(d, "POST", "/leases", lease, session)[0] == 201
            assert in_session(d, "POST", "/reservations", hold, session)[0] == 201
        assert reserve(d, "64MiB", "same")[0] == 201
        with ThreadPoolExecutor(1) as one:
            waits = one.submit(in_session, d, "POST", "/reservations", {**hold, "size": "4GiB", "owner": "parked", "wait_s": 30, "evict": False})
            queued(d, "parked")
            assert in_session(d, "DELETE", "/sessions/s1") == (200, {"reservations": 1, "leases": 1})
            status, body = waits.result(5)
            assert (status, body["error"]["code"]) == (409, "session_closed"), body
        within(5, lambda: d.call("GET", "/leases")[1], lambda: len(d.call("GET", "/leases")[1]) == 1)
        assert len(reservations(d)) == 2, reservations(d)
        for path, body in (("/leases", lease), ("/reservations", hold)):
            status, refused = in_session(d, "POST", path, body)
            assert (status, refused["error"]["code"]) == (409, "session_closed"), refused
        assert in_session(d, "DELETE", "/sessions/s1") == (200, {"reservations": 0, "leases": 0})
        assert in_session(d, "DELETE", "/sessions/s2") == (200, {"reservations": 1, "leases": 1})
        assert len(reservations(d)) == 1


@own
def a_closed_session_stays_closed_however_many_close_after_it(port):
    with tight(port, capacity=8 << 30) as d:
        lease, hold = {"workload": "two", "owner": "late"}, {"size": "64MiB", "owner": "late", "ttl_s": 300}
        under_way = []
        for path, body in (("/leases", lease), ("/reservations", hold)):
            text = json.dumps(body)
            conn = http.client.HTTPConnection("127.0.0.1", d.port, timeout=30)
            conn.putrequest("POST", path)
            for name, value in (("Authorization", f"Bearer {TOKEN}"), ("ballastd-session", "s1"), ("Content-Length", str(len(text)))):
                conn.putheader(name, value)
            conn.endheaders(text[:5].encode())
            under_way.append((conn, text[5:].encode()))
        assert in_session(d, "DELETE", "/sessions/s1") == (200, {"reservations": 0, "leases": 0})
        for number in range(1100):
            assert d.call("DELETE", f"/sessions/other-{number}")[0] == 200
        answers = []
        for conn, rest in under_way:
            conn.send(rest)
            answer = conn.getresponse()
            answers.append((answer.status, json.loads(answer.read()).get("error", {}).get("code")))
            conn.close()
        for path, body in (("/leases", lease), ("/reservations", hold)):
            status, body = in_session(d, "POST", path, body)
            answers.append((status, body.get("error", {}).get("code")))
        left = (len(d.call("GET", "/leases")[1]), len(reservations(d)))
        assert (answers, left) == ([(409, "session_closed")] * 4, (0, 0)), (answers, left)
        assert in_session(d, "POST", "/reservations", hold, "s2")[0] == 201
        assert reserve(d, "64MiB", "late")[0] == 201


def reads(some, full=0.0):
    """What the kernel writes to /proc/pressure/memory, with these figures."""
    return f"some avg10={some} avg60=0.00 avg300=0.00 total=1\nfull avg10={full} avg60=0.00 avg300=0.00 total=1\n"


@contextlib.contextmanager
def simulated(port, text, fake=True):
    """A daemon whose guard reads its pressure from a file that the test writes."""
    with tempfile.TemporaryDirectory(prefix="bbpsi-") as files:
        path = Path(files) / "pressure"
        if text is not None:
            path.write_text(text)
        extra = {"fake": True} if fake else {}
        with roomy(port, daemon=f'psi_path = "{path}"', **extra) as d:
            yield d, path


def set_pressure(path, text):
    new = path.with_name("next")
    new.write_text(text)
    new.replace(path)


def refuses_what_it_cannot_read(port, fake):
    for text in (None, "", "some avg10=0.00\n", reads("nan"), reads(0.0, "x")):
        with simulated(port, text, fake) as (d, path):
            for status, body in (acquire(d, "small"), reserve(d, "64MiB")):
                assert status == 503 and body["error"]["code"] == "memory_thrashing" and "cannot be read" in body["error"]["message"], (text, body)
            assert d.call("POST", "/plan", {"workload": "small"}, fresh=True)[1]["feasible"] is False
            psi = d.call("GET", "/status", fresh=True)[1]["psi"]
            assert psi["thrashing"] is True and psi["some_avg10"] is None and "cannot be read" in psi["reason"] and psi["errors"] == [psi["reason"]], psi
            set_pressure(path, reads(0.0))
            assert reserve(d, "64MiB")[0] == 201


@own
def a_simulated_pressure_that_cannot_be_read_refuses(port):
    refuses_what_it_cannot_read(port, True)


@own
@linux("macOS has no PSI")
def a_pressure_that_cannot_be_read_refuses(port):
    refuses_what_it_cannot_read(port, False)


@own
@linux("macOS has no PSI")
def an_unreadable_pressure_is_ignored_without_the_guard(port):
    with roomy(port, daemon='psi_path = "/nonexistent/pressure"\npsi_guard = false') as d:
        assert reserve(d, "64MiB")[0] == 201 and d.call("GET", "/status")[1]["psi"]["thrashing"] is False


def waits_for_the_pressure(port, fake):
    with simulated(port, reads(60.0), fake) as (d, path), ThreadPoolExecutor(1) as other:
        began = time.monotonic()
        later = other.submit(reserve, d, "64MiB", "b", wait_s=20)
        queued(d, "b")
        assert not later.done(), later.result()
        for status, body in (acquire(d, "small"), reserve(d, "64MiB")):
            assert status == 503 and body["error"]["code"] == "memory_thrashing", body
        set_pressure(path, reads(1.0))
        assert later.result()[0] == 201, later.result()
        assert time.monotonic() - began < 10


@own
def a_request_waits_until_the_simulated_pressure_ends(port):
    waits_for_the_pressure(port, True)


@own
@linux("macOS has no PSI")
def a_request_waits_until_the_pressure_ends(port):
    waits_for_the_pressure(port, False)


@own
def a_wait_for_the_pressure_ends_at_its_deadline(port):
    with simulated(port, reads(0.0, 30.0)) as (d, _):
        began = time.monotonic()
        status, body = reserve(d, "64MiB", "b", wait_s=1)
        took = time.monotonic() - began
        assert (status, body["error"]["code"]) == (503, "memory_thrashing"), body
        assert 0.9 < took < 2.5, took


@own
@macos("the limits are of the guard of macOS")
def a_request_on_a_blocked_mac_waits_for_its_time(port):
    with roomy(port, '[advanced]\nmacos_vm_free_bytes = "1PiB"\n') as d:
        began = time.monotonic()
        status, body = reserve(d, "64MiB", "b", wait_s=1)
        took = time.monotonic() - began
        assert (status, body["error"]["code"]) == (503, "memory_thrashing"), body
        assert 0.9 < took < 4, took


@own
def a_new_request_is_admitted_as_soon_as_the_pressure_ends(port):
    with simulated(port, reads(60.0)) as (d, path), ThreadPoolExecutor(1) as other:
        for turn in range(6):
            set_pressure(path, reads(60.0))
            later = other.submit(reserve, d, "64MiB", f"b{turn}", wait_s=20)
            queued(d, f"b{turn}")
            time.sleep(0.04 * turn)
            set_pressure(path, reads(1.0))
            status, body = reserve(d, "64MiB")
            assert status == 201, (turn, body)
            assert later.result()[0] == 201, later.result()


@own
@linux("macOS has no PSI")
def a_short_pressure_does_not_cut_a_longer_wait_short(port):
    """Memory is being freed for the request, so it may wait longer than its `wait_s`. The daemon is stopped from the
    pressure until `wait_s` is over, so that the look under pressure is the last one before that time."""
    deaf = workload("deaf", "1400MiB", argv=json.dumps(["/bin/sh", "-c", 'trap "" TERM; while :; do sleep 1; done'])).replace("stop_grace_s = 2.0", "stop_grace_s = 6.0")
    with tempfile.TemporaryDirectory(prefix="bbpsi-") as files:
        path = Path(files) / "pressure"
        path.write_text(reads(0.0))
        with roomy(port, deaf, capacity=3 << 30, floor=256 << 20, daemon=f'psi_path = "{path}"') as d, ThreadPoolExecutor(2) as other:
            lease = acquire(d, "deaf")[1]["lease"]["lease_id"]
            ending = other.submit(d.call, "DELETE", f"/leases/{lease}", {"owner": "a"}, fresh=True)
            for _ in range(100):
                if [x["state"] for x in d.call("GET", "/leases", fresh=True)[1]] == ["stopping"]:
                    break
                time.sleep(0.02)
            else:
                raise AssertionError("the workload is not stopping")
            began = time.monotonic()
            waiting = other.submit(reserve, d, "2000MiB", "b", wait_s=2)
            queued(d, "b")
            set_pressure(path, reads(60.0))
            time.sleep(0.7)
            assert d.call("GET", "/status", fresh=True)[1]["psi"]["thrashing"] is True
            os.kill(d.pid, signal.SIGSTOP)
            try:
                assert time.monotonic() - began < 2, "the machine was too slow to stop the daemon in time"
                set_pressure(path, reads(0.0))
                time.sleep(max(0.0, began + 2.3 - time.monotonic()))
            finally:
                os.kill(d.pid, signal.SIGCONT)
            status, seen = waiting.result()
            assert status == 201 and seen["evicted"] == [], (status, seen)
            assert time.monotonic() - began > 3, "the memory came free before the wait was over, so this shows nothing"
            assert ending.result()[0] == 200, ending.result()


@own
def requests_that_wait_for_the_pressure_keep_their_order(port):
    with simulated(port, reads(60.0)) as (d, path), ThreadPoolExecutor(2) as other:
        first = other.submit(reserve, d, "60GiB", "b", wait_s=20)
        queued(d, "b")
        second = other.submit(reserve, d, "60GiB", "c", wait_s=2)
        queued(d, "c")
        set_pressure(path, reads(0.0))
        assert first.result()[0] == 201, first.result()
        status, body = second.result()
        assert (status, body["error"]["code"]) == (409, "insufficient_memory"), body


def attempt(item):
    number, test = item
    try:
        test(PORT + number)
        return True, f"ok    {test.__name__}"
    except (AssertionError, OSError, KeyError, SystemExit, subprocess.SubprocessError, http.client.HTTPException) as exc:
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        return False, f"FAIL  {test.__name__}: line {lines[-1]}: {type(exc).__name__} {str(exc)[:1600]}"


if __name__ == "__main__":
    names = sys.argv[2:]
    known = BOTH + (OWN if KIND == "blood" else [])
    tests = [t for t in known if (not names or t.__name__ in names) and t.__name__ not in ELSEWHERE]
    for t in known:
        if (not names or t.__name__ in names) and t.__name__ in ELSEWHERE:
            print(f"skip  {t.__name__}: {ELSEWHERE[t.__name__]}")
    with ThreadPoolExecutor(6) as runner:
        results = list(runner.map(attempt, enumerate(tests)))
    for _, line in results:
        print(line)
    good = sum(ok for ok, _ in results)
    print(f"{KIND}: {good} of {len(results)} behaviour tests passed")
    sys.exit(0 if good == len(results) else 1)
