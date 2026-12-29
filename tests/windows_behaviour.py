import http.client
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from windows_harness import BLOOD, READ, TOKEN, Daemon, Watch, free_port, memory, workload

WORKLOAD = str(Path(__file__).resolve().parent / "windows_workload.py")
MIB = 1 << 20

PROTECTED = [
    ("GET", "/ready", False),
    ("GET", "/status", False),
    ("GET", "/leases", False),
    ("GET", "/reservations", False),
    ("POST", "/plan", False),
    ("POST", "/leases", True),
    ("POST", "/reservations", True),
    ("POST", "/drain", True),
    ("DELETE", "/leases/lease-000000000000", True),
    ("DELETE", "/reservations/rsv-000000000000", True),
    ("POST", "/leases/lease-000000000000/renew", True),
    ("POST", "/reservations/rsv-000000000000/renew", True),
    ("POST", "/reservations/rsv-000000000000/attribution", True),
]


def program(*args, name="small", **more):
    return workload(name, [sys.executable, WORKLOAD, *args], **more)


@contextmanager
def scratch():
    path = Path(tempfile.mkdtemp(prefix="bbwin-files-", dir=os.environ.get("BBTEST_DIR")))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def until(what, check, wait=15.0):
    deadline = time.monotonic() + wait
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


def read_json(path):
    until(path.name, path.exists)
    return json.loads(path.read_text(encoding="utf-8"))


def expect(d, status, method, path, body=None, **more):
    got = d.call(method, path, body, **more)
    assert got[0] == status, (method, path, got, d.log())
    return got[1]


def acquire(d, name="small", owner="a"):
    return expect(d, 201, "POST", "/leases", {"workload": name, "owner": owner})


def release(d, got, owner="a"):
    return expect(d, 200, "DELETE", f"/leases/{got['lease']['lease_id']}", {"owner": owner})


def reserve(d, size="64MiB", owner="a"):
    return expect(d, 201, "POST", "/reservations", {"size": size, "owner": owner})["reservation"]["reservation_id"]


def status(d):
    return expect(d, 200, "GET", "/status")


def ending(d, wid):
    return until(f"the ending of {wid}", lambda: next((e for e in status(d)["endings"] if e["workload_id"] == wid), None))


@contextmanager
def tree(pids_file):
    watched = []
    try:
        for pid in read_json(pids_file):
            watched.append(Watch(pid))
        assert len(watched) == 3 and all(w.alive() for w in watched), [(w.pid, w.alive()) for w in watched]
        yield watched
    finally:
        for w in watched:
            w.close()


def all_gone(watched):
    left = [w.pid for w in watched if not w.gone()]
    assert not left, f"processes still alive: {left}"


def health_open():
    with Daemon() as d:
        got = expect(d, 200, "GET", "/health", token=None)
        assert got["status"] == "ok", got


def auth_required():
    with Daemon() as d:
        for method, path, mutates in PROTECTED:
            body = None if method == "GET" else {"owner": "a"}
            expect(d, 401, method, path, body, token=None)
            expect(d, 401, method, path, body, token=os.urandom(16).hex())
            if mutates:
                expect(d, 403, method, path, body, token=READ)
        expect(d, 200, "GET", "/status", token=READ)


def bad_origin():
    with Daemon() as d:
        body = {"size": "1MiB", "owner": "a"}
        expect(d, 403, "POST", "/reservations", body, headers={"Origin": "http://evil.invalid"})
        assert status(d)["reservations"] == []
        expect(d, 201, "POST", "/reservations", body, headers={"Origin": f"http://127.0.0.1:{d.port}"})


def loopback_only():
    with Daemon() as d:
        listening = []
        for protocol in ("TCP", "TCPv6"):
            out = subprocess.run(["netstat", "-ano", "-p", protocol], capture_output=True, text=True, errors="replace", timeout=30, check=True)
            for line in out.stdout.splitlines():
                part = line.split()
                if len(part) == 5 and part[4] == str(d.pid) and part[2] in ("0.0.0.0:0", "[::]:0"):
                    listening.append(part[1])
        assert listening == [f"127.0.0.1:{d.port}"], listening


def refused_start(d, **env):
    try:
        d.spawn(**env)
        code = d.process.wait(20)
        assert code == 2, (code, d.log())
        return d.log()
    finally:
        d.crash()
        d.close()


def non_loopback_host_refused():
    said = refused_start(Daemon(host="0.0.0.0"))
    assert "api.host" in said, said


def missing_token_refused():
    said = refused_start(Daemon(), BALLASTD_MUTATE_TOKEN=None)
    assert "BALLASTD_MUTATE_TOKEN" in said, said


def memory_totals():
    total = memory().total
    with Daemon() as d:
        pool = status(d)["pools"][0]
        available = pool["observed_available_bytes"]
        assert 64 * MIB < available <= total, (available, total)
        assert abs(available - memory().available) < total // 4, (available, memory().available, total)
        got = d.call("POST", "/reservations", {"bytes": total + (1 << 30), "owner": "a", "evict": False})
        assert got[0] == 409 and got[1]["error"]["code"] == "insufficient_memory", got


def pressure_is_null():
    with Daemon([program()]) as d:
        reserve(d)
        psi = status(d)["psi"]
        assert psi["enabled"] is False and "Windows" in psi["reason"], psi
        assert all(psi[k] is None for k in ("thrashing", "some_avg10", "full_avg10", "some_limit", "full_limit", "level", "available_percent")), psi
        plan = expect(d, 200, "POST", "/plan", {"workload": "small"})
        assert plan["thrashing"] is None, plan
        got = cli(d, "status")
        assert got.returncode == 0 and "psi: guard disabled" in got.stdout and "avg10" not in got.stdout, got


def http_reserve_status_release():
    with Daemon() as d:
        hold = reserve(d)
        rows = status(d)["reservations"]
        assert [(r["reservation_id"], r["bytes"], r["owner"]) for r in rows] == [(hold, 64 * MIB, "a")], rows
        expect(d, 200, "DELETE", f"/reservations/{hold}", {"owner": "a"})
        assert status(d)["reservations"] == []


def client_env(d, home, token=TOKEN):
    clean = {k: v for k, v in os.environ.items() if "BALLAST" not in k.upper()}
    return {**clean, "BALLAST_URL": f"http://127.0.0.1:{d.port}", "BALLAST_TOKEN": token, "APPDATA": str(home), "XDG_CONFIG_HOME": str(home)}


def cli(d, *args, token=TOKEN):
    return subprocess.run([BLOOD, *args], env=client_env(d, d.home, token), cwd=d.home, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40)


def cli_commands():
    with Daemon([program()]) as d:
        script = "import os, sys; print(os.environ['BALLAST_RESERVATION_ID']); sys.exit(3)"
        out = cli(d, "reserve", "64MiB", "--", sys.executable, "-c", script)
        assert out.returncode == 3 and out.stdout.startswith("rsv-") and "released rsv-" in out.stderr, out
        out = cli(d, "status", "--json")
        assert out.returncode == 0 and json.loads(out.stdout)["ready"] is True, out
        script = "import os, sys; print(os.environ['BALLAST_LEASE_ID']); sys.exit(9)"
        out = cli(d, "run", "small", "--", sys.executable, "-c", script)
        assert out.returncode == 9 and out.stdout.startswith("lease-") and "released lease-" in out.stderr, out
        state = status(d)
        assert state["leases"] == [] and state["reservations"] == [], state


def cli_wrong_token():
    with Daemon() as d:
        out = cli(d, "status", token=os.urandom(16).hex())
        assert out.returncode == 5, out


def mcp_session():
    with Daemon([program()]) as d:
        p = subprocess.Popen([BLOOD, "mcp"], env=client_env(d, d.home), cwd=d.home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        replies = queue.Queue()
        reader = threading.Thread(target=lambda: [replies.put(line) for line in p.stdout], daemon=True)
        reader.start()
        number = 0

        def ask(method, params):
            nonlocal number
            number += 1
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params}) + "\n")
            p.stdin.flush()
            try:
                reply = json.loads(replies.get(timeout=20))
            except queue.Empty:
                raise AssertionError(f"no reply to {method} {params}")
            assert reply["id"] == number and "result" in reply, reply
            return reply["result"]

        def tool(name, **arguments):
            got = ask("tools/call", {"name": name, "arguments": arguments})
            assert got["isError"] is False, (name, got)
            return got["structuredContent"]

        try:
            got = ask("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
            assert got["serverInfo"]["name"] == "ballastd", got
            p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            tools = ask("tools/list", {})["tools"]
            names = {t["name"] for t in tools}
            assert_hints(tools)
            assert {"reserve_memory", "get_status", "release_reservation", "acquire_lease", "release_lease"} <= names, names
            hold = tool("reserve_memory", owner="a", size="64MiB")["reservation"]["reservation_id"]
            assert [r["reservation_id"] for r in tool("get_status")["reservations"]] == [hold]
            tool("release_reservation", reservation_id=hold, owner="a")
            lease = tool("acquire_lease", workload="small", owner="a")["lease"]["lease_id"]
            tool("release_lease", lease_id=lease, owner="a")
            state = tool("get_status")
            assert state["leases"] == [] and state["reservations"] == [], state
            p.stdin.close()
            assert p.wait(10) == 0, p.returncode
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(10)


def reads(some, full=0.0):
    """What the kernel writes to /proc/pressure/memory, with these figures."""
    return f"some avg10={some} avg60=0.00 avg300=0.00 total=1\nfull avg10={full} avg60=0.00 avg300=0.00 total=1\n"


@contextmanager
def simulated(text):
    """A fake daemon whose guard reads its pressure from a file that the test writes."""
    with scratch() as files:
        path = files / "pressure"
        if text is not None:
            path.write_text(text, newline="\n")
        with Daemon([program()], fake=True, daemon=f"psi_path = '{path}'\n", capacity=6 << 30, floor=1 << 30) as d:
            yield d, path


def set_pressure(path, text):
    new = path.with_name("next")
    new.write_text(text, newline="\n")
    for _ in range(100):
        try:
            os.replace(new, path)
            return
        except PermissionError:
            time.sleep(0.01)
    raise AssertionError("the pressure file stays in use")


def unreadable_pressure_refuses():
    for text in (None, "", "some avg10=0.00\n", reads("nan"), reads(0.0, "x")):
        with simulated(text) as (d, path):
            for where, body in (("/reservations", {"size": "64MiB", "owner": "a"}), ("/leases", {"workload": "small", "owner": "a"})):
                status_code, got = d.call("POST", where, body)
                assert status_code == 503 and got["error"]["code"] == "memory_thrashing" and "cannot be read" in got["error"]["message"], (text, got)
            assert d.call("POST", "/plan", {"workload": "small"})[1]["feasible"] is False
            psi = status(d)["psi"]
            assert psi["thrashing"] is True and psi["some_avg10"] is None and "cannot be read" in psi["reason"] and psi["errors"] == [psi["reason"]], psi
            set_pressure(path, reads(0.0))
            assert d.call("POST", "/reservations", {"size": "64MiB", "owner": "a"})[0] == 201


def a_request_waits_until_the_pressure_ends():
    with simulated(reads(60.0)) as (d, path), ThreadPoolExecutor(1) as other:
        began = time.monotonic()
        later = other.submit(d.call, "POST", "/reservations", {"size": "64MiB", "owner": "b", "wait_s": 20})
        time.sleep(0.8)
        assert not later.done(), later.result()
        for where, body in (("/reservations", {"size": "64MiB", "owner": "a"}), ("/leases", {"workload": "small", "owner": "a"})):
            asked = time.monotonic()
            code, got = d.call("POST", where, body)
            assert code == 503 and got["error"]["code"] == "memory_thrashing" and time.monotonic() - asked < 0.5, got
        set_pressure(path, reads(1.0))
        assert later.result()[0] == 201, later.result()
        assert 0.8 < time.monotonic() - began < 5


def a_wait_for_the_pressure_ends_at_its_deadline():
    with simulated(reads(0.0, 30.0)) as (d, _):
        began = time.monotonic()
        code, got = d.call("POST", "/reservations", {"size": "64MiB", "owner": "b", "wait_s": 1})
        took = time.monotonic() - began
        assert code == 503 and got["error"]["code"] == "memory_thrashing", got
        assert 0.9 < took < 2.5, took


def a_new_request_is_admitted_as_soon_as_the_pressure_ends():
    with simulated(reads(60.0)) as (d, path), ThreadPoolExecutor(1) as other:
        for turn in range(6):
            set_pressure(path, reads(60.0))
            later = other.submit(d.call, "POST", "/reservations", {"size": "64MiB", "owner": f"b{turn}", "wait_s": 20})
            until("the request to wait", lambda: f"event=request.queued owner=b{turn} " in (d.home / "log").read_text())
            time.sleep(0.04 * turn)
            set_pressure(path, reads(1.0))
            code, got = d.call("POST", "/reservations", {"size": "64MiB", "owner": "a"})
            assert code == 201, (turn, got)
            assert later.result()[0] == 201, later.result()


def a_bad_target_is_refused_under_pressure():
    with simulated(reads(1.0)) as (d, path):
        body = {"size": "64MiB", "owner": "a", "pid": os.getpid()}
        assert d.call("POST", "/reservations", body)[0] == 201
        set_pressure(path, reads(60.0))
        began = time.monotonic()
        code, got = d.call("POST", "/reservations", {**body, "owner": "b", "wait_s": 5})
        assert code == 422 and time.monotonic() - began < 2, got


def assert_hints(tools):
    """Only a release that stops workloads is destructive. A tool that only reads never is."""
    assert {t["name"] for t in tools if t["annotations"]["destructiveHint"]} == {"release_lease", "drain"}, tools
    assert {t["name"] for t in tools if t["annotations"]["readOnlyHint"]} == {"get_status", "plan_workload", "list_reservations"}, tools


def release_kills_tree():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"))]) as d:
        got = acquire(d)
        with tree(files / "pids") as watched:
            release(d, got)
            all_gone(watched)


def stop_sends_ctrl_break():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"), "--marker", str(files / "marker"), grace=20.0)]) as d:
        got = acquire(d)
        with tree(files / "pids") as watched:
            began = time.monotonic()
            release(d, got)
            took = time.monotonic() - began
            all_gone(watched)
        assert read_json(files / "marker") == "break"
        assert took < 15.0, f"release took {took:.1f}s of a 20s grace period"


def ignored_ctrl_break_is_killed():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"), "--ignore-break", grace=2.0)]) as d:
        got = acquire(d)
        with tree(files / "pids") as watched:
            began = time.monotonic()
            release(d, got)
            took = time.monotonic() - began
            all_gone(watched)
        assert took >= 1.8, f"killed after {took:.2f}s, before the grace period ended"


def crash_kills_tree():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"), "--ignore-break")]) as d:
        acquire(d)
        with tree(files / "pids") as watched:
            d.crash()
            all_gone(watched)


def clean_stop_kills_tree():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"), "--ignore-break")]) as d:
        acquire(d)
        with tree(files / "pids") as watched:
            code = d.stop()
            assert code == 0, (code, d.log())
            all_gone(watched)


def unrelated_process_survives():
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with scratch() as files, Daemon([program("--pids", str(files / "pids"), "--ignore-break", grace=1.0)]) as d:
            got = acquire(d)
            with tree(files / "pids") as watched:
                release(d, got)
                all_gone(watched)
            assert other.poll() is None, "died on a lease release"
            (files / "pids").unlink()
            acquire(d)
            with tree(files / "pids") as watched:
                d.crash()
                all_gone(watched)
            assert other.poll() is None, "died with a crashed daemon"
            (files / "pids").unlink()
            d.start()
            acquire(d)
            with tree(files / "pids") as watched:
                assert d.stop() == 0, d.log()
                all_gone(watched)
            assert other.poll() is None, "died on a clean daemon stop"
    finally:
        other.kill()
        other.wait(10)


def restart_recovers():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"))]) as d:
        got = acquire(d)
        hold = reserve(d)
        with tree(files / "pids") as watched:
            d.crash()
            all_gone(watched)
        d.start()
        state = until("the dead lease to end", lambda: (s := status(d))["leases"] == [] and s)
        assert [r["reservation_id"] for r in state["reservations"]] == [hold], state
        found = ending(d, got["workload_id"])
        assert found["reason"] == "recovered", found


def exit_code_reported():
    with Daemon([program("--exit", "7")]) as d:
        got = acquire(d)
        found = ending(d, got["workload_id"])
        assert (found["reason"], found["exit_code"], found["outcome"]) == ("exited", 7, "failed"), found


def env_has_no_tokens():
    with scratch() as files:
        d = Daemon([program("--keys", str(files / "keys"))])
        try:
            d.spawn(BALLASTD_TOKEN=TOKEN, BALLAST_TOKEN=TOKEN)
            d.wait_ready()
            got = acquire(d)
            keys = read_json(files / "keys")
            leaked = [k for k in keys if "BALLAST" in k.upper() and "TOKEN" in k.upper()]
            assert keys and not leaked, leaked
            release(d, got)
        finally:
            d.close()


def memory_measured():
    with Daemon([program("--allocate", "200", charge="300MiB")]) as d:
        got = acquire(d)

        def used():
            row = next((w for w in status(d)["workloads"] if w["workload_id"] == got["workload_id"]), None)
            n = row["usage"].get("host", 0) if row else 0
            return n if n >= 200 * MIB else 0

        n = until("200MiB in workloads[].usage.host", used)
        assert n < 600 * MIB, n
        release(d, got)


def batch_files_refused():
    with scratch() as files:
        specs = []
        for suffix in ("bat", "cmd"):
            script = files / f"run.{suffix}"
            script.write_text(f"@echo ran> \"%~dp0ran-{suffix}\"\r\n", encoding="utf-8")
            specs.append(workload(suffix, [str(script)]))
        with Daemon(specs) as d:
            for suffix in ("bat", "cmd"):
                got = d.call("POST", "/leases", {"workload": suffix, "owner": "a"})
                assert got[0] >= 400 and got[1]["error"]["code"] == "start_failed", (suffix, got)
                assert not (files / f"ran-{suffix}").exists(), f".{suffix} file ran"
            until("no lease", lambda: status(d)["leases"] == [])


def cgroup_target_refused():
    with Daemon() as d:
        got = d.call("POST", "/reservations", {"size": "64MiB", "owner": "a", "cgroup": "/user.slice/a.scope"})
        assert got[0] == 422, got
        hold = reserve(d)
        got = d.call("POST", f"/reservations/{hold}/attribution", {"owner": "a", "cgroup": "/user.slice/a.scope"})
        assert got[0] == 422, got


def breakaway_refused():
    with scratch() as files, Daemon([program("--breakaway", str(files / "said"))]) as d:
        acquire(d)
        said = read_json(files / "said")
        assert said == 5, said


def console_bystander_survives():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"), "--marker", str(files / "marker"), grace=20.0)]) as d:
        got = acquire(d)
        with tree(files / "pids") as watched:
            code = f"import ctypes, time; k = ctypes.windll.kernel32; k.FreeConsole(); print(k.AttachConsole({watched[0].pid}), flush=True); time.sleep(600)"
            other = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, creationflags=subprocess.DETACHED_PROCESS)
            try:
                assert other.stdout.readline().strip() == b"1"
                release(d, got)
                all_gone(watched)
                assert read_json(files / "marker") == "break"
                time.sleep(0.5)
                assert other.poll() is None, f"a bystander on the console ended with {other.returncode}"
            finally:
                other.kill()
                other.communicate()


def relative_search_path_refused():
    for path in (".", "C:.", "", f"{os.environ['SystemRoot']};."):
        d = Daemon([workload("small", ["local-copy.exe", "--version"], env={"PATH": path})])
        try:
            shutil.copyfile(BLOOD, d.home / "local-copy.exe")
            d.start()
            got = d.call("POST", "/leases", {"workload": "small", "owner": "a"})
            assert got[0] == 502 and got[1]["error"]["code"] == "start_failed", (path, got)
        finally:
            d.close()


def journal_compacts():
    with Daemon() as d:
        hold = expect(d, 201, "POST", "/reservations", {"size": "64MiB", "owner": "a", "label": "x" * 200})["reservation"]["reservation_id"]
        journal = d.home / "state" / "journal"
        conn = http.client.HTTPConnection("127.0.0.1", d.port, timeout=30)
        most, after = 0, None
        for _ in range(6000):
            conn.request("POST", f"/reservations/{hold}/renew", body='{"owner":"a"}', headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
            answer = conn.getresponse()
            assert answer.status == 200, (answer.status, answer.read())
            answer.read()
            size = journal.stat().st_size
            if size < most:
                after = size
                break
            most = size
        conn.close()
        assert after is not None and most > 1000000 and after < 10000, (most, after)
        expect(d, 200, "POST", f"/reservations/{hold}/renew", {"owner": "a"})
        d.crash()
        d.start()
        assert [r["reservation_id"] for r in status(d)["reservations"]] == [hold]


def pid_attribution():
    with scratch() as files, Daemon([program("--pids", str(files / "pids"))]) as d:
        other = subprocess.Popen([sys.executable, "-c", "import time; held = bytearray(b'x' * (100 << 20)); time.sleep(600)"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        try:
            hold = reserve(d, "300MiB")
            row = expect(d, 200, "POST", f"/reservations/{hold}/attribution", {"owner": "a", "pid": other.pid})
            assert "pid" in json.dumps(row), row

            def used():
                n = status(d)["reservations"][0]["usage_bytes"] or 0
                return n if n >= 100 * MIB else 0

            assert until("100MiB used by the process", used) < 300 * MIB
            acquire(d)
            inside = read_json(files / "pids")[0]
            second = reserve(d)
            got = d.call("POST", f"/reservations/{second}/attribution", {"owner": "a", "pid": inside})
            assert got[0] == 422 and "workload scope" in got[1]["error"]["message"], got
        finally:
            other.kill()
            other.wait(10)
        until("no figure for a dead process", lambda: status(d)["reservations"][0]["usage_bytes"] is None)


def mcp_does_not_block():
    with Daemon(capacity=memory().total) as d:
        p = subprocess.Popen([BLOOD, "mcp"], env=client_env(d, d.home), cwd=d.home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        try:
            slow = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "reserve_memory", "arguments": {"owner": "b", "bytes": memory().total - (1 << 20), "wait_s": 3}}}
            p.stdin.write(json.dumps(slow) + "\n")
            p.stdin.flush()
            time.sleep(0.5)
            p.stdin.write('{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
            p.stdin.flush()
            assert json.loads(p.stdout.readline())["id"] == 2
            first = json.loads(p.stdout.readline())
            assert first["id"] == 1 and first["result"]["isError"] is True, first
            p.stdin.close()
            assert p.wait(10) == 0
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(10)


def second_daemon_refused():
    with Daemon() as d:
        other = subprocess.Popen([*d.argv(), "--port", str(free_port())], env=d.env(), cwd=d.home, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            _, err = other.communicate(timeout=20)
        finally:
            if other.poll() is None:
                other.kill()
                other.communicate()
        assert other.returncode == 2 and b"another daemon" in err, (other.returncode, err)
        expect(d, 200, "GET", "/ready")


TESTS = [
    health_open,
    auth_required,
    bad_origin,
    loopback_only,
    non_loopback_host_refused,
    missing_token_refused,
    memory_totals,
    pressure_is_null,
    http_reserve_status_release,
    cli_commands,
    cli_wrong_token,
    mcp_session,
    release_kills_tree,
    stop_sends_ctrl_break,
    ignored_ctrl_break_is_killed,
    crash_kills_tree,
    clean_stop_kills_tree,
    unrelated_process_survives,
    restart_recovers,
    exit_code_reported,
    env_has_no_tokens,
    memory_measured,
    batch_files_refused,
    cgroup_target_refused,
    second_daemon_refused,
    breakaway_refused,
    console_bystander_survives,
    relative_search_path_refused,
    journal_compacts,
    pid_attribution,
    mcp_does_not_block,
    unreadable_pressure_refuses,
    a_request_waits_until_the_pressure_ends,
    a_wait_for_the_pressure_ends_at_its_deadline,
    a_new_request_is_admitted_as_soon_as_the_pressure_ends,
    a_bad_target_is_refused_under_pressure,
]


def attempt(test):
    try:
        test()
        return True, f"ok {test.__name__}"
    except Exception as exc:
        return False, f"FAIL {test.__name__}: {type(exc).__name__} {str(exc)[:2200]}"


def main(names):
    known = {t.__name__: t for t in TESTS}
    unknown = [n for n in names if n not in known]
    if unknown:
        print(f"unknown tests: {', '.join(unknown)}; known: {', '.join(known)}")
        return 2
    chosen = [known[n] for n in names] or TESTS
    good = 0
    with ThreadPoolExecutor(4) as pool:
        for ok, line in pool.map(attempt, chosen):
            good += ok
            print(line, flush=True)
    print(f"{good} of {len(chosen)} windows tests passed")
    return 0 if good == len(chosen) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
