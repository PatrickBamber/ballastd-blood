"""A short run of one real daemon: a lease from start to end over HTTP and over MCP, refused strangers and a clean stop.

    python3 tests/smoke.py [PORT]
"""

import json
import os
import signal
import subprocess
import sys
import time

from harness import BLOOD, READ, TOKEN, Daemon, workload
from host import LINUX, alive

SPECS = [workload("steady", "64MiB"), workload("brief", "64MiB", argv=json.dumps(["/bin/sh", "-c", "sleep 0.3; exit 7"]))]
SEEN = []


def check(name, good, detail=""):
    SEEN.append(bool(good))
    print(f"{'ok  ' if good else 'FAIL'}  {name}{'' if good else f': {detail}'}", flush=True)


def ending(d, lease):
    for _ in range(100):
        for x in d.call("GET", "/status")[1]["endings"]:
            if x["workload_id"].endswith(lease[6:]):
                return x
        time.sleep(0.05)
    return {}


class Agent:
    """A coding agent's side of MCP over stdio."""

    def __init__(self, d, token=TOKEN):
        clean = {k: v for k, v in os.environ.items() if "BALLAST" not in k}
        env = {**clean, "BALLAST_URL": f"http://127.0.0.1:{d.port}", "BALLAST_TOKEN": token, "XDG_CONFIG_HOME": str(d.home)}
        self.process = subprocess.Popen([BLOOD, "mcp"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.number = 0

    def send(self, method, params=None, answered=True):
        self.number += answered
        message = {"jsonrpc": "2.0", "method": method, **({"id": self.number} if answered else {}), **({"params": params} if params is not None else {})}
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())["result"] if answered else None

    def tool(self, name, **arguments):
        result = self.send("tools/call", {"name": name, "arguments": arguments})
        return result["isError"], result["structuredContent"]

    def close(self):
        self.process.stdin.close()
        return self.process.wait(10)


def over_http(d):
    status, body = d.call("POST", "/leases", {"workload": "steady", "owner": "http"})
    lease, pid = body["lease"]["lease_id"], body["lease"]["pid"]
    check("acquire a lease", status == 201 and body["lease"]["state"] == "running", body)
    check("start a workload", alive(pid), pid)
    status, body = d.call("DELETE", f"/leases/{lease}", {"owner": "http"})
    check("release a lease", status == 200 and body["state"] == "stopped", body)
    check("stop a workload", not alive(pid) and d.call("GET", "/leases")[1] == [], pid)
    lease = d.call("POST", "/leases", {"workload": "brief", "owner": "http"})[1]["lease"]["lease_id"]
    x = ending(d, lease)
    check("exit reporting", (x.get("outcome"), x.get("reason"), x.get("exit_code")) == ("failed", "exited", 7), x)
    answers = [d.call("DELETE", f"/leases/{lease}", {"owner": "http"}) for _ in range(3)]
    check("idempotent release", all(a == answers[0] and a[0] == 200 and a[1]["already_exited"] for a in answers), answers)


def strangers(d):
    routes = [("POST", "/leases"), ("DELETE", "/leases/x"), ("POST", "/leases/x/renew"), ("POST", "/reservations"), ("DELETE", "/reservations/x"), ("POST", "/reservations/x/renew"), ("POST", "/reservations/x/attribution"), ("POST", "/drain"), ("DELETE", "/sessions/x")]
    for name, token, want in (("no token", None, 401), ("a wrong token", "x" * 32, 401), ("a read token", READ, 403)):
        got = [d.call(method, path, {"owner": "x"}, token=token, fresh=True)[0] for method, path in routes]
        check(f"{name}: {len(routes)} mutating routes answer {want}", got == [want] * len(routes), got)
    check("no token: /health 200, /ready 401", [d.call("GET", p, token=None, fresh=True)[0] for p in ("/health", "/ready")] == [200, 401])


def over_mcp(d):
    agent = Agent(d)
    hello = agent.send("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "1"}})
    agent.send("notifications/initialized", answered=False)
    listed = agent.send("tools/list")["tools"]
    tools = {t["name"] for t in listed}
    marked = {t["name"] for t in listed if t["annotations"]["destructiveHint"]}
    check("MCP: only release_lease and drain are destructive", marked == {"release_lease", "drain"}, marked)
    check("MCP: initialize and list tools", hello["serverInfo"]["name"] == "ballastd" and {"plan_workload", "acquire_lease", "release_lease"} <= tools, (hello, tools))
    failed, plan = agent.tool("plan_workload", workload="steady")
    check("MCP: plan a workload", not failed and plan["feasible"], plan)
    failed, body = agent.tool("acquire_lease", workload="steady", owner="agent")
    lease, pid = body["lease"]["lease_id"], body["lease"]["pid"]
    check("MCP: acquire a lease and start its workload", not failed and alive(pid), body)
    failed, state = agent.tool("get_status")
    check("MCP: status shows the lease", not failed and [x["lease_id"] for x in state["leases"]] == [lease], state["leases"])
    failed, body = agent.tool("release_lease", lease_id=lease, owner="agent")
    check("MCP: release the lease and stop its workload", not failed and body["state"] == "stopped" and not alive(pid), body)
    lease = agent.tool("acquire_lease", workload="brief", owner="agent")[1]["lease"]["lease_id"]
    ending(d, lease)
    answers = [agent.tool("release_lease", lease_id=lease, owner="agent") for _ in range(2)]
    check("MCP: exit reporting and idempotent release", answers[0] == answers[1] and not answers[0][0] and answers[0][1]["exit_code"] == 7, answers)
    failed, body = agent.tool("reserve_memory", owner="agent", size="64MiB")
    failed_too, _ = agent.tool("release_reservation", owner="agent", reservation_id=body["reservation"]["reservation_id"])
    check("MCP: reserve and release memory", not failed and not failed_too, body)
    check("MCP: the server ends with its input", agent.close() == 0)
    leaver = Agent(d)
    failed, body = leaver.tool("reserve_memory", owner="agent", size="64MiB", ttl_s=300)
    leaver.close()
    left = d.call("GET", "/reservations", fresh=True)[1]
    check("MCP: a disconnect releases what the session held", not failed and left == [], (body, left))
    stranger = Agent(d, token="x" * 32)
    failed, body = stranger.tool("acquire_lease", workload="steady", owner="agent")
    check("MCP: a wrong token is refused", failed and d.call("GET", "/leases")[1] == [], body)
    stranger.close()


def goes_down(d):
    pid = d.call("POST", "/leases", {"workload": "steady", "owner": "last"})[1]["lease"]["pid"]
    if LINUX:
        d.stop()
        check("clean stop with a workload running", not alive(pid) and "event=daemon.stop" in d.log())
        return
    os.kill(d.pid, signal.SIGTERM)
    code = d.process.wait(15)
    check("clean SIGTERM shutdown with a workload running", code == 0 and not alive(pid) and "event=daemon.stop" in d.log(), (code, d.log()))


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18099
    with Daemon("blood", port, SPECS, capacity=8 << 30, floor=256 << 20) as daemon:
        state = daemon.call("GET", "/status")[1]
        print(f"ballastd-blood {state['version']}, driver {state['driver']}, {state['host_os']}, port {port}")
        over_http(daemon)
        strangers(daemon)
        over_mcp(daemon)
        goes_down(daemon)
    print(f"{sum(SEEN)} of {len(SEEN)} live checks passed")
    sys.exit(0 if all(SEEN) else 1)
