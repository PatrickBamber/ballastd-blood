import json
import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from harness import BLOOD, PYTHON, READ, TOKEN, Daemon, workload

CLIENTS = {"blood": BLOOD, "python": PYTHON}


def env(d, token=TOKEN):
    clean = {k: v for k, v in os.environ.items() if "BALLAST" not in k}
    return {**clean, "BALLAST_URL": f"http://127.0.0.1:{d.port}", "BALLAST_TOKEN": token, "XDG_CONFIG_HOME": str(d.home)}


def cli(client, d, *args, token=TOKEN, **more):
    return subprocess.run([CLIENTS[client], *args], env={**env(d, token), **more}, capture_output=True, text=True, timeout=40)


def spawn(client, d, *args):
    return subprocess.Popen([CLIENTS[client], *args], env=env(d), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def held(d):
    state = d.call("GET", "/status", fresh=True)[1]
    return len(state["leases"]), len(state["reservations"])


def until(d, want):
    for _ in range(200):
        if held(d) == want:
            return
        time.sleep(0.05)
    raise AssertionError(f"wanted {want}, have {held(d)}")


def commands(client, d):
    out = cli(client, d, "run", "small", "--", "sh", "-c", "echo $BALLAST_LEASE_ID $BALLAST_WORKLOAD_ID; exit 9")
    assert out.returncode == 9 and re.match(r"lease-\w+ small-\w+", out.stdout), out
    assert re.search(r"acquired lease-\w+ for small-\w+", out.stderr) and "released lease-" in out.stderr, out
    out = cli(client, d, "reserve", "1GiB", "--label", "x", "--", "sh", "-c", "echo $BALLAST_RESERVATION_ID $BALLAST_RESERVATION_POOL $BALLAST_RESERVATION_BYTES; sleep 0.5; exit 3")
    assert out.returncode == 3 and re.match(r"rsv-\w+ unified 1073741824", out.stdout), out
    assert "reserved 1.00GiB on unified as rsv-" in out.stderr and "released rsv-" in out.stderr, out
    assert held(d) == (0, 0)


def exits(client, d):
    wanted = {
        4: ["reserve", "1000GiB", "--", "true"],
        2: ["reserve", "12GB"],
        127: ["reserve", "1GiB", "--", "nonesuch"],
        143: ["reserve", "1GiB", "--", "sh", "-c", "kill -TERM $$"],
    }
    for code, args in wanted.items():
        assert cli(client, d, *args).returncode == code, (args, cli(client, d, *args))
    assert cli(client, d, "status", token=os.urandom(16).hex()).returncode == 5
    assert cli(client, d, "status", BALLAST_URL="http://127.0.0.1:9").returncode == 3
    out = cli(client, d, "reserve", "1GiB", token=READ)
    assert out.returncode == 5, out
    out = cli(client, d, "run", "nonesuch", "--json")
    assert out.returncode == 4 and json.loads(out.stdout)["error"]["code"] == "unknown_spec", out
    assert cli(client, d, "reserve", "1GiB", "--ttl", "10", "--renew-every", "11").returncode == 2
    assert held(d) == (0, 0)


def signals(client, d):
    p = spawn(client, d, "reserve", "1GiB", "--", "sleep", "30")
    until(d, (0, 1))
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    _, err = p.communicate(timeout=10)
    assert p.returncode == 143 and "released rsv-" in err, (p.returncode, err)
    p = spawn(client, d, "run", "small")
    until(d, (1, 0))
    time.sleep(0.3)
    p.send_signal(signal.SIGINT)
    _, err = p.communicate(timeout=10)
    assert p.returncode == 130 and held(d) == (0, 0), (p.returncode, err)


def lost(client, d):
    p = spawn(client, d, "reserve", "1GiB", "--renew-every", "0.3", "--", "sleep", "30")
    until(d, (0, 1))
    one = d.call("GET", "/reservations", fresh=True)[1][0]
    d.call("DELETE", f"/reservations/{one['reservation_id']}", {"owner": one["owner"]}, fresh=True)
    _, err = p.communicate(timeout=15)
    assert p.returncode == 7 and "reservation lost: unknown_reservation" in err, (p.returncode, err)


def flat(value, blank=("last_sweep_age_s", "last_sweep_at", "age_s", "generation", "expires_in_s", "observed_available_bytes", "headroom_bytes", "admissible_bytes", "observed_headroom_bytes", "used_bytes", "in_bytes_per_s", "out_bytes_per_s", "some_avg10", "full_avg10", "available_percent", "uptime_s")):
    if isinstance(value, dict):
        return {k: "-" if k in blank else flat(v, blank) for k, v in value.items()}
    if isinstance(value, list):
        return [flat(v, blank) for v in value]
    return value


def status(d):
    lease = d.call("POST", "/leases", {"workload": "small", "owner": "a"}, fresh=True)[1]["lease"]["lease_id"]
    hold = d.call("POST", "/reservations", {"size": "1GiB", "owner": "b", "label": "a label"}, fresh=True)[1]["reservation"]["reservation_id"]
    try:
        both = [cli(c, d, "status", "--json") for c in CLIENTS]
        assert flat(json.loads(both[0].stdout)) == flat(json.loads(both[1].stdout)), both
        text = [re.sub(r"[\d.]+(GiB|s\b|%| MiB/s)|avg10=[\d.]+|generation=\d+|level=\w+", "N", cli(c, d, "status").stdout) for c in CLIENTS]
        assert text[0] == text[1], "\n".join(text)
    finally:
        d.call("DELETE", f"/leases/{lease}", {"owner": "a"}, fresh=True)
        d.call("DELETE", f"/reservations/{hold}", {"owner": "b"}, fresh=True)


def mcp(d):
    def call(number, tool, **arguments):
        return {"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}

    script = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": "p", "method": "ping"},
        [{"jsonrpc": "2.0", "id": 2, "method": "ping"}, {"jsonrpc": "2.0", "id": 3, "method": "nope"}, 5],
        [],
        {"jsonrpc": "2.0", "id": 4},
        {"jsonrpc": "1.0", "id": 5, "method": "ping"},
        {"jsonrpc": "2.0", "id": True, "method": "ping"},
        {"jsonrpc": "2.0", "id": 6, "method": "ping", "extra": 1},
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "nope"}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"nome": "get_status"}},
        {"jsonrpc": "2.0", "id": 9, "result": {}},
        call(10, "get_status"),
        call(11, "list_reservations", x=1),
        call(12, "release_lease", lease_id="../../drain", owner="a"),
        call(13, "release_lease", lease_id="lease-0", owner="a"),
        call(14, "release_reservation", owner="a"),
        call(15, "acquire_lease", workload="nonesuch", owner="a"),
        call(16, "reserve_memory", owner="a", bytes=1, size="1GiB"),
        call(17, "reserve_memory", owner="a", size="999GiB"),
        call(18, "plan_workload", workload="small"),
        call(19, "renew_reservation", owner="a", reservation_id="rsv-0", ttl_s=5),
        call(20, "acquire_lease", workload="small", owner="a", ttl_s="soon"),
        call(21, "drain", close=False),
    ]
    lines = "".join(json.dumps(m) + "\n" for m in script) + "{broken\n"
    seen = []
    for client in CLIENTS:
        out = subprocess.run([CLIENTS[client], "mcp"], input=lines, env=env(d), capture_output=True, text=True, timeout=40)
        assert out.returncode == 0, out
        replies = {}
        for row in out.stdout.splitlines():
            reply = json.loads(row)
            for one in reply if isinstance(reply, list) else [reply]:
                replies.setdefault(json.dumps(one["id"]) + ("[" if isinstance(reply, list) else ""), []).append(one)
        seen.append(replies)
    assert seen[0].keys() == seen[1].keys(), (seen[0].keys(), seen[1].keys())
    ids = re.compile(r"\b(rsv|small|lease)-[0-9a-f]{12}\b")
    for key in seen[0]:
        pair = []
        for replies in seen:
            row = []
            for one in replies[key]:
                if "serverInfo" in one.get("result", {}):
                    one["result"]["serverInfo"]["version"] = "-"
                one.get("result", {}).pop("content", None)
                if one.get("error", {}).get("message") == "Parse error":
                    one["error"].pop("data")
                row.append(json.loads(ids.sub("ID", json.dumps(flat(one), sort_keys=True))))
            pair.append(sorted(row, key=json.dumps))
        assert pair[0] == pair[1], f"reply {key} differs:\n{json.dumps(pair[0])[:900]}\n{json.dumps(pair[1])[:900]}"


def mcp_tools(d):
    out = []
    for client in CLIENTS:
        got = subprocess.run([CLIENTS[client], "mcp"], input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', env=env(d), capture_output=True, text=True, timeout=20)
        out.append({t["name"]: t for t in json.loads(got.stdout)["result"]["tools"]})
    assert len(out[0]) == 9
    theirs = out[1]
    assert theirs["release_reservation"]["annotations"]["destructiveHint"] is True
    theirs["release_reservation"]["annotations"]["destructiveHint"] = False
    waits = "it first waits that long for room"
    assert waits + "." in theirs["reserve_memory"]["description"]
    theirs["reserve_memory"]["description"] = theirs["reserve_memory"]["description"].replace(waits, waits + " or for the memory pressure to end")
    for name, tool in out[0].items():
        assert tool == out[1][name], name


def links_in_a_new_directory(d):
    for name, more, args in (("xdg", {"XDG_CONFIG_HOME": str(d.home / "new" / "deep")}, []), ("given", {}, ["--directory", str(d.home / "other" / "deep" / "links")])):
        out = cli("blood", d, "link", "connect", "127.0.0.1", str(d.port), "--name", name, *args, **more)
        assert out.returncode == 0, out
        out = cli("blood", d, "link", "list", "--json", *args, **more)
        assert [x["name"] for x in json.loads(out.stdout)["links"]] == [name], out
    made = d.home / "new" / "deep" / "ballastd-blood"
    assert made.stat().st_mode & 0o777 == 0o700, oct(made.stat().st_mode)


def mcp_does_not_block(d):
    hold = d.call("POST", "/reservations", {"size": "90GiB", "owner": "a", "evict": False})[1]["reservation"]["reservation_id"]
    p = spawn("blood", d, "mcp")
    pipe = subprocess.Popen([BLOOD, "mcp"], env=env(d), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    p.kill()
    p.communicate()
    slow = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "reserve_memory", "arguments": {"owner": "b", "size": "20GiB", "wait_s": 10}}}
    pipe.stdin.write(json.dumps(slow) + "\n" + '{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    pipe.stdin.flush()
    assert json.loads(pipe.stdout.readline())["id"] == 2
    d.call("DELETE", f"/reservations/{hold}", {"owner": "a"})
    first = json.loads(pipe.stdout.readline())
    assert first["id"] == 1 and first["result"]["isError"] is False, first
    pipe.stdin.close()
    assert pipe.wait(5) == 0
    d.call("POST", "/drain", {})


def group(kind, port):
    results = []
    fake = dict(capacity=100 << 30, fake=True)
    with Daemon(kind, port, [workload("small", "64MiB")], **fake) as d:
        for client in CLIENTS:
            for test in (commands, exits, signals, lost):
                results.append(attempt(f"{client} client, {kind} daemon: {test.__name__}", test, client, d))
        for test in (status, mcp, mcp_tools) + ((links_in_a_new_directory, mcp_does_not_block) if kind == "blood" else ()):
            results.append(attempt(f"both clients, {kind} daemon: {test.__name__}", test, d))
    return results


def attempt(name, test, *args):
    try:
        test(*args)
        return True, f"ok    {name}"
    except (AssertionError, OSError, KeyError, subprocess.SubprocessError, ValueError) as exc:
        return False, f"FAIL  {name}: {type(exc).__name__} {str(exc)[:2200]}"


if __name__ == "__main__":
    with ThreadPoolExecutor(2) as pool:
        results = [r for part in pool.map(group, ("blood", "python"), (18161, 18162)) for r in part]
    for _, line in results:
        print(line)
    good = sum(ok for ok, _ in results)
    print(f"{good} of {len(results)} client tests passed")
    sys.exit(0 if good == len(results) else 1)
