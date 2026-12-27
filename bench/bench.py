import argparse
import http.client
import json
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = os.urandom(16).hex()
PORTS = {"blood": 18091, "python": 18092}
CGROUP = Path("/sys/fs/cgroup")
WATCHED = {8000: "vLLM", 8188: "ComfyUI", 8880: "TTS", 8890: "STT", 8090: "example-service", 8091: "ballastd"}


def own_group():
    return CGROUP / Path("/proc/self/cgroup").read_text().strip().partition("::")[2].lstrip("/")


class Bench:
    def __init__(self, out, work):
        self.out, self.work = Path(out), Path(work)
        self.out.mkdir(parents=True, exist_ok=True)
        self.work.mkdir(parents=True, exist_ok=True)
        self.top = own_group()
        leaf = self.top / "harness"
        leaf.mkdir()
        for pid in (self.top / "cgroup.procs").read_text().split():
            (leaf / "cgroup.procs").write_text(pid)
        (self.top / "cgroup.subtree_control").write_text("+memory")
        self.argv = {"blood": [str(ROOT / "build" / "ballastd-blood")], "python": [os.environ.get("BALLASTD_PYTHON", shutil.which("ballast"))]}
        self.count = 0

    def start(self, kind):
        self.count += 1
        home = self.work / f"{kind}-{self.count}"
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir()
        text = (ROOT / "bench" / "bench.toml").read_text()
        (home / "ballastd.toml").write_text(text.replace("port = 18092", f"port = {PORTS[kind]}"))
        group = self.top / f"run-{self.count}"
        (group / "supervisor").mkdir(parents=True)
        gate = str(group / "supervisor" / "cgroup.procs")

        def enter():
            fd = os.open(gate, os.O_WRONLY)
            os.write(fd, b"0")
            os.close(fd)

        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "LANG": "C.UTF-8", "BALLASTD_MUTATE_TOKEN": TOKEN}
        log = open(home / "log", "wb")
        argv = [*self.argv[kind], "serve", "--config", str(home / "ballastd.toml")]
        began = time.perf_counter_ns()
        process = subprocess.Popen(argv, env=env, cwd=home, stdin=subprocess.DEVNULL, stdout=log, stderr=log, preexec_fn=enter)
        while True:
            conn = http.client.HTTPConnection("127.0.0.1", PORTS[kind], timeout=10)
            try:
                conn.request("GET", "/health")
                answer = conn.getresponse()
                answer.read()
                if answer.status == 200:
                    ready = time.perf_counter_ns()
                    break
            except OSError:
                pass
            finally:
                conn.close()
            if process.poll() is not None or time.perf_counter_ns() - began > 30e9:
                raise SystemExit(f"{kind} did not start: {(home / 'log').read_text()[-1500:]}")
            time.sleep(0.0002)
        return {"kind": kind, "home": home, "group": group, "process": process, "cold_ns": ready - began}

    def stop(self, d):
        d["process"].terminate()
        code = d["process"].wait(20)
        for f in sorted(d["group"].glob("workloads/*/cgroup.kill")):
            f.write_text("1")
        time.sleep(0.05)
        for sub in sorted((p for p in d["group"].rglob("*") if p.is_dir()), reverse=True):
            sub.rmdir()
        d["group"].rmdir()
        log = (d["home"] / "log").read_text()
        shutil.rmtree(d["home"])
        return code, log

    def memory(self, d):
        rows = []
        for pid in (d["group"] / "supervisor" / "cgroup.procs").read_text().split():
            status = dict(r.split(":", 1) for r in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in r)
            pss = dict(r.split(":", 1) for r in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()[1:])
            kib = lambda text: int(text.split()[0])
            rows.append({"name": status["Name"].strip(), "threads": int(status["Threads"]), "VmRSS_kib": kib(status["VmRSS"]), "VmHWM_kib": kib(status["VmHWM"]), "RssAnon_kib": kib(status["RssAnon"]), "Pss_kib": kib(pss["Pss"]), "Pss_Anon_kib": kib(pss["Pss_Anon"]), "Private_Dirty_kib": kib(pss["Private_Dirty"])})
        return rows


class Client:
    def __init__(self, port, keep=False):
        self.port, self.keep, self.conn = port, keep, None
        self.head = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}

    def timed(self, method, path, body, want):
        text = None if body is None else json.dumps(body)
        began = time.perf_counter_ns()
        conn = self.conn or http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        conn.request(method, path, body=text, headers=self.head)
        answer = conn.getresponse()
        raw = answer.read()
        took = time.perf_counter_ns() - began
        if self.keep:
            self.conn = conn
        else:
            conn.close()
        if answer.status != want:
            raise SystemExit(f"{method} {path}: {answer.status} {raw[:400]}")
        return took, json.loads(raw)

    def acquire(self):
        took, body = self.timed("POST", "/leases", {"workload": "tiny", "owner": "bench"}, 201)
        return took, "/leases/" + body["lease"]["lease_id"]

    def reserve(self):
        took, body = self.timed("POST", "/reservations", {"bytes": 16 << 20, "owner": "bench", "evict": False}, 201)
        return took, "/reservations/" + body["reservation"]["reservation_id"]

    def drop(self, path):
        return self.timed("DELETE", path, {"owner": "bench"}, 200)[0]


def surroundings():
    mem = dict(r.split(":", 1) for r in Path("/proc/meminfo").read_text().splitlines())
    return {
        "at": time.time(),
        "loadavg": Path("/proc/loadavg").read_text().split()[:3],
        "mem_available_kib": int(mem["MemAvailable"].split()[0]),
        "swap_free_kib": int(mem["SwapFree"].split()[0]),
        "psi_memory": Path("/proc/pressure/memory").read_text().splitlines()[0],
        "psi_io": Path("/proc/pressure/io").read_text().splitlines()[0],
    }


def sync_probe(folder, count=200):
    path = folder / "probe"
    out = []
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    for _ in range(count):
        began = time.perf_counter_ns()
        os.write(fd, b"x" * 200)
        os.fdatasync(fd)
        out.append(time.perf_counter_ns() - began)
    os.close(fd)
    path.unlink()
    return out


def cold(b, rounds):
    with open(b.out / "cold_start.jsonl", "a") as f:
        for n in range(rounds):
            for kind in ("blood", "python") if n % 2 == 0 else ("python", "blood"):
                d = b.start(kind)
                code, _ = b.stop(d)
                f.write(json.dumps({"round": n, "kind": kind, "cold_ns": d["cold_ns"], "exit": code, "load1": surroundings()["loadavg"][0]}) + "\n")


def measure(b, n, kind, pairs, holds, leases):
    before = surroundings()
    d = b.start(kind)
    row = {"round": n, "kind": kind, "before": before, "cold_ns": d["cold_ns"]}
    time.sleep(3)
    row["idle"] = b.memory(d)
    c = Client(PORTS[kind])
    for _ in range(5):
        c.drop(c.acquire()[1])
        c.drop(c.reserve()[1])
    names = ("health", "lease_acquire", "lease_release", "reserve", "unreserve")
    took = {name: [] for name in names}
    for _ in range(holds):
        took["health"].append(c.timed("GET", "/health", None, 200)[0])
        ns, path = c.reserve()
        took["reserve"].append(ns)
        took["unreserve"].append(c.drop(path))
    for _ in range(pairs):
        ns, path = c.acquire()
        took["lease_acquire"].append(ns)
        took["lease_release"].append(c.drop(path))
    kept = Client(PORTS[kind], keep=True)
    took["health_keepalive"] = [kept.timed("GET", "/health", None, 200)[0] for _ in range(20)]
    kept.conn.close()
    row["ns"] = took
    row["after_latency"] = b.memory(d)
    aged = [c.acquire()[1] for _ in range(2)]
    time.sleep(3)
    took["release_after_3s"] = [c.drop(path) for path in aged]
    paths = [c.acquire()[1] for _ in range(leases)] + [c.reserve()[1] for _ in range(leases)]
    time.sleep(3)
    status = c.timed("GET", "/status", None, 200)[1]
    row["held"] = [len(status["leases"]), len(status["reservations"])]
    row["loaded"] = b.memory(d)
    c.timed("POST", "/drain", {}, 200)
    status = c.timed("GET", "/status", None, 200)[1]
    row["left"] = [len(status["leases"]), len(status["reservations"])]
    code, log = b.stop(d)
    row["exit"] = code
    row["syncs"] = next((r.split("journal_syncs=")[1].split()[0] for r in log.splitlines() if "journal_syncs=" in r), None)
    row["after"] = surroundings()
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--rounds", type=int, default=10)
    p.add_argument("--cold", type=int, default=30)
    p.add_argument("--pairs", type=int, default=100)
    p.add_argument("--holds", type=int, default=200)
    p.add_argument("--leases", type=int, default=20)
    a = p.parse_args()
    b = Bench(a.out, a.work)
    listening = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True).stdout
    ports = {int(r.split()[3].rsplit(":", 1)[1]) for r in listening.splitlines()}
    facts = {
        "kernel": platform.release(), "machine": platform.machine(), "cpus": os.cpu_count(), "client_python": platform.python_version(),
        "governor": Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip(),
        "filesystem": subprocess.run(["stat", "-f", "-c", "%T", a.work], capture_output=True, text=True).stdout.strip(),
        "python_version": subprocess.run([*b.argv["python"], "--version"], capture_output=True, text=True).stdout.strip(),
        "blood_version": subprocess.run([*b.argv["blood"], "--version"], capture_output=True, text=True).stdout.strip(),
        "blood_binary_bytes": Path(b.argv["blood"][0]).stat().st_size,
        "services_listening": {name: port in ports for port, name in WATCHED.items()},
        "arguments": {k: v for k, v in vars(a).items() if isinstance(v, int)},
        "start": surroundings(),
    }
    (b.out / "environment.json").write_text(json.dumps(facts, indent=1))
    cold(b, a.cold)
    with open(b.out / "rounds.jsonl", "a") as f, open(b.out / "fdatasync.jsonl", "a") as g:
        for n in range(a.rounds):
            for kind in ("blood", "python") if n % 2 == 0 else ("python", "blood"):
                f.write(json.dumps(measure(b, n, kind, a.pairs, a.holds, a.leases)) + "\n")
                f.flush()
            g.write(json.dumps({"round": n, "ns": sync_probe(b.work)}) + "\n")
    facts["end"] = surroundings()
    (b.out / "environment.json").write_text(json.dumps(facts, indent=1))


if __name__ == "__main__":
    main()
