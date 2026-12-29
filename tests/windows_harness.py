import ctypes
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BLOOD = str(Path(os.environ.get("BALLASTD_BLOOD", str(ROOT / "build" / "ballastd-blood.exe"))).resolve())
TOKEN = os.urandom(16).hex()
READ = os.urandom(16).hex()

SYNCHRONIZE = 0x00100000
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [(name, ctypes.c_ulonglong) for name in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]


def memory():
    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError(ctypes.get_last_error())
    return status


class Watch:
    def __init__(self, pid):
        self.pid = pid
        self.handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
        if not self.handle:
            raise AssertionError(f"cannot open process {pid}: error {ctypes.get_last_error()}")

    def alive(self):
        return kernel32.WaitForSingleObject(self.handle, 0) == 0x102

    def gone(self, wait=10.0):
        return kernel32.WaitForSingleObject(self.handle, int(wait * 1000)) == 0

    def close(self):
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def literal(text):
    if "'" in str(text) or "\n" in str(text):
        raise ValueError(f"cannot write as a literal TOML string: {text!r}")
    return f"'{text}'"


def workload(name, argv, charge="64MiB", grace=2.0, env=None, cwd=None):
    text = f"[[workloads]]\nname = {literal(name)}\ncharges = {{ host = {literal(charge)} }}\nstop_grace_s = {grace}\n[workloads.launch]\nargv = [{', '.join(literal(a) for a in argv)}]\n"
    if cwd:
        text += f"cwd = {literal(cwd)}\n"
    if env:
        text += "[workloads.launch.env]\n" + "".join(f"{k} = {literal(v)}\n" for k, v in env.items())
    return text


HEAD = """state_dir = 'state'
[api]
host = {host}
port = {port}
[daemon]
driver = 'process'
{daemon}sweep_interval_s = 0.5
reap_interval_s = 1.0
[[topology.pools]]
id = 'unified'
kind = 'unified'
capacity_bytes = {capacity}
floor_bytes = {floor}
[[topology.domains]]
id = 'host'
kind = 'host'
pool = 'unified'
"""


class Daemon:
    def __init__(self, workloads=(), capacity=1 << 50, floor=0, host="127.0.0.1", daemon="", fake=False):
        self.port = free_port()
        self.fake = fake
        self.home = Path(tempfile.mkdtemp(prefix="bbwin-", dir=os.environ.get("BBTEST_DIR")))
        self.config = self.home / "ballastd.toml"
        head = HEAD.format(host=literal(host), port=self.port, capacity=capacity, floor=floor, daemon=daemon)
        self.config.write_text(head + "".join(workloads), encoding="utf-8")
        self.process = None
        self.pid = None

    def argv(self):
        return [BLOOD, "serve", "--config", str(self.config)] + (["--fake"] if self.fake else [])

    def env(self, **more):
        clean = {k: v for k, v in os.environ.items() if "BALLAST" not in k.upper()}
        merged = {**clean, "BALLASTD_MUTATE_TOKEN": TOKEN, "BALLASTD_READ_TOKEN": READ, **more}
        return {k: v for k, v in merged.items() if v is not None}

    def spawn(self, **more):
        with open(self.home / "log", "ab") as log:
            self.process = subprocess.Popen(self.argv(), env=self.env(**more), cwd=self.home, stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self.pid = self.process.pid
        return self.process

    def start(self, wait=20.0):
        self.spawn()
        return self.wait_ready(wait)

    def wait_ready(self, wait=20.0):
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise AssertionError(f"daemon exited with {self.process.returncode}: {self.log()}")
            try:
                if self.call("GET", "/ready", timeout=5.0)[0] == 200:
                    return self
            except OSError:
                pass
            time.sleep(0.05)
        raise AssertionError(f"daemon did not become ready: {self.log()}")

    def log(self):
        path = self.home / "log"
        return path.read_text(errors="replace")[-2000:] if path.exists() else ""

    def call(self, method, path, body=None, token=TOKEN, timeout=30.0, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        sent = {"Authorization": f"Bearer {token}"} if token else {}
        sent.update(headers or {})
        payload = None if body is None else json.dumps(body)
        if payload is not None:
            sent["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=payload, headers=sent)
            answer = conn.getresponse()
            raw = answer.read()
        except http.client.HTTPException as exc:
            raise OSError(str(exc)) from exc
        finally:
            conn.close()
        return answer.status, json.loads(raw) if raw and method != "HEAD" else None

    def stop(self, wait=15.0):
        if not self.process or self.process.poll() is not None:
            return self.process.returncode if self.process else None
        self.process.send_signal(signal.CTRL_BREAK_EVENT)
        try:
            return self.process.wait(wait)
        except subprocess.TimeoutExpired:
            self.crash()
            raise AssertionError(f"daemon ignored CTRL_BREAK for {wait}s: {self.log()}")

    def crash(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait(10)

    def close(self):
        try:
            self.stop()
        except (AssertionError, OSError):
            self.crash()
        for _ in range(50):
            shutil.rmtree(self.home, ignore_errors=True)
            if not self.home.exists():
                break
            time.sleep(0.1)

    def __enter__(self):
        try:
            return self.start()
        except BaseException:
            self.close()
            raise

    def __exit__(self, *_):
        self.close()
