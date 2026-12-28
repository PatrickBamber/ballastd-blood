import http.client
import json
import os
import shutil
import signal
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from host import LINUX, SLEEP, start_ticks

ROOT = Path(__file__).resolve().parent.parent
BLOOD = os.environ.get("BALLASTD_BLOOD", str(ROOT / "build" / "ballastd-blood"))
PYTHON = os.environ.get("BALLASTD_PYTHON", shutil.which("ballast") or "ballast")
TOKEN = os.urandom(16).hex()
READ = os.urandom(16).hex()

HEAD = """state_dir = "state"
[api]
host = "127.0.0.1"
port = {port}
{links}
[daemon]
driver = "process"
cgroup_parent = "auto"
sweep_interval_s = 0.5
reap_interval_s = 1.0
{daemon}
[[topology.pools]]
id = "unified"
kind = "unified"
capacity_bytes = {capacity}
floor_bytes = {floor}
[[topology.domains]]
id = "host"
kind = "host"
pool = "unified"
"""


def blake3(data):
    if len(data) > 1024:
        raise ValueError("one chunk at most")
    start = [0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A, 0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19]
    order = [2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8]
    lanes = [(0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14), (3, 7, 11, 15), (0, 5, 10, 15), (1, 6, 11, 12), (2, 7, 8, 13), (3, 4, 9, 14)]
    blocks = [data[i:i + 64] for i in range(0, len(data), 64)] or [b""]
    chain = start
    for number, block in enumerate(blocks):
        words = list(struct.unpack("<16I", block.ljust(64, b"\0")))
        flags = (number == 0) | (10 if number == len(blocks) - 1 else 0)
        v = [*chain, *start[:4], 0, 0, len(block), flags]
        for _ in range(7):
            for i, (a, b, c, d) in enumerate(lanes):
                for word, left, right in ((words[2 * i], 16, 12), (words[2 * i + 1], 8, 7)):
                    v[a] = (v[a] + v[b] + word) & 0xFFFFFFFF
                    v[d] = (v[d] ^ v[a]) >> left | (v[d] ^ v[a]) << 32 - left & 0xFFFFFFFF
                    v[c] = (v[c] + v[d]) & 0xFFFFFFFF
                    v[b] = (v[b] ^ v[c]) >> right | (v[b] ^ v[c]) << 32 - right & 0xFFFFFFFF
            words = [words[i] for i in order]
        chain = [v[i] ^ v[i + 8] for i in range(8)]
    return struct.pack("<8I", *chain)


def workload(name, charge, extra="", argv=f'["{SLEEP}", "600"]'):
    return f'[[workloads]]\nname = "{name}"\ncharges = {{ host = "{charge}" }}\nstop_grace_s = 2.0\n{extra}\n[workloads.launch]\nargv = {argv}\n'


class Daemon:
    def __init__(self, kind, port, workloads, capacity=6 << 30, floor=1 << 30, fake=False, daemon="", api="", extra=()):
        self.kind, self.port, self.fake, self.extra = kind, port, fake, list(extra)
        self.home = Path(tempfile.mkdtemp(prefix="bbtest-", dir=os.environ.get("BBTEST_DIR")))
        self.config = self.home / "ballastd.toml"
        links = ("links = false\n" if kind == "python" else "") + api
        self.config.write_text(HEAD.format(port=port, capacity=capacity, floor=floor, links=links, daemon=daemon) + "".join(workloads))
        self.unit = f"bbtest-{kind}-{port}"
        self.direct = fake or not LINUX
        self.process = None
        self.pid = None
        self.conn = None

    def argv(self):
        base = [BLOOD if self.kind == "blood" else PYTHON, "serve", "--config", str(self.config)]
        return base + (["--fake"] if self.fake else []) + self.extra

    def spawn(self, tokens):
        env = {**os.environ, **tokens}
        with open(self.home / "log", "ab") as log:
            self.process = subprocess.Popen(self.argv(), env=env, stdout=subprocess.DEVNULL, stderr=log)
        self.pid = self.process.pid

    def start(self, wait=20.0):
        tokens = {"BALLASTD_MUTATE_TOKEN": TOKEN, "BALLASTD_READ_TOKEN": READ}
        if self.direct:
            self.spawn(tokens)
        else:
            subprocess.run(["systemctl", "--user", "reset-failed", self.unit], capture_output=True)
            env = [part for k, v in tokens.items() for part in ("-E", f"{k}={v}")]
            subprocess.run(["systemd-run", "--quiet", "--user", f"--unit={self.unit}", "-p", "Delegate=yes", "-p", "DelegateSubgroup=supervisor", "-p", f"KillMode={getattr(self, 'kill_mode', 'control-group')}", *getattr(self, "properties", []), *env, *self.argv()], check=True)
        return self.wait_ready(wait)

    def wait_ready(self, wait=20.0):
        self.conn = None
        if self.direct and self.process.poll() is not None and "Restart=always" in getattr(self, "properties", []):
            return self.start(wait)
        began = time.monotonic()
        while time.monotonic() - began < wait:
            try:
                if self.call("GET", "/ready")[0] == 200:
                    break
            except OSError:
                self.conn = None
                if self.direct and self.process.poll() is not None:
                    raise SystemExit(f"{self.unit} exited: {self.log()}")
                time.sleep(0.02)
        else:
            raise SystemExit(f"{self.unit} did not start: {self.log()}")
        if not self.direct:
            shown = subprocess.run(["systemctl", "--user", "show", "-p", "MainPID", "--value", self.unit], capture_output=True, text=True)
            self.pid = int(shown.stdout)
        return self

    def log(self):
        if self.direct:
            return (self.home / "log").read_text()[-2000:]
        return subprocess.run(["journalctl", "--user", "-u", self.unit, "-n", "30", "-o", "cat", "--no-pager"], capture_output=True, text=True).stdout

    def said(self):
        """The log of this process alone: the journal still has what an earlier unit of the same name wrote."""
        if self.direct:
            return (self.home / "log").read_text()
        return subprocess.run(["journalctl", "--user", f"_PID={self.pid}", "-o", "cat", "--no-pager"], capture_output=True, text=True).stdout

    def call(self, method, path, body=None, token=TOKEN, timeout=60.0, fresh=False):
        conn = None if fresh else self.conn
        if conn is None:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
            if not fresh:
                self.conn = conn
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        payload = None if body is None else json.dumps(body)
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=payload, headers=headers)
            answer = conn.getresponse()
            raw = answer.read()
        except (http.client.HTTPException, OSError) as exc:
            self.conn = None
            raise OSError(str(exc)) from exc
        if answer.will_close or fresh:
            conn.close()
            if not fresh:
                self.conn = None
        return answer.status, json.loads(raw) if raw else None

    def stop(self):
        self.conn = None
        if self.direct:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(20)
                except subprocess.TimeoutExpired:
                    self.crash()
            self.sweep_up()
        else:
            subprocess.run(["systemctl", "--user", "stop", self.unit], capture_output=True)
            subprocess.run(["systemctl", "--user", "kill", "--kill-whom=all", "-s", "KILL", self.unit], capture_output=True)
            for _ in range(50):
                if subprocess.run(["systemctl", "--user", "show", "-p", "ActiveState", "--value", self.unit], capture_output=True, text=True).stdout.strip() in ("inactive", "failed", ""):
                    break
                time.sleep(0.1)
            subprocess.run(["systemctl", "--user", "reset-failed", self.unit], capture_output=True)

    def sweep_up(self):
        """Without a unit nobody ends the workloads of a daemon that was killed, except on its next start."""
        journal = self.home / "state" / "journal"
        if self.fake or self.kind != "blood" or not journal.exists():
            return
        left = {}
        for line in journal.read_text(errors="replace").splitlines():
            try:
                record = json.loads(line[17:])
            except ValueError:
                continue
            if record["t"] == "proc":
                left[record["lease"]] = record
            elif record["t"] == "end":
                left.pop(record["lease"], None)
        for record in left.values():
            try:
                if start_ticks(record["pid"]) == record["ticks"]:
                    os.killpg(record["pid"], signal.SIGKILL)
            except OSError:
                pass

    def crash(self):
        self.conn = None
        self.process.kill()
        self.process.wait(10)

    def close(self):
        self.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()
