import json
import os
import subprocess
import sys
import time
from pathlib import Path

top = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().strip().partition("::")[2].lstrip("/")
(top / "harness").mkdir()
(top / "harness" / "cgroup.procs").write_text("0")
(top / "cgroup.subtree_control").write_text("+memory")


def field(path, name):
    return next(int(r.split()[1]) for r in path.read_text().splitlines() if r.split()[0] == name)


for held in (0.02, 0.02, 0.02, 0.02, 3.0, 3.0, 3.0, 3.0):
    group = top / "job"
    group.mkdir()
    job = subprocess.Popen(["/usr/bin/sleep", "600"], preexec_fn=lambda: (group / "cgroup.procs").write_text("0"))
    time.sleep(held)
    job.kill()
    job.wait()
    began = time.perf_counter()
    while field(group / "cgroup.events", "populated"):
        pass
    empty = time.perf_counter()
    current = int((group / "memory.current").read_text())
    first = field(group / "memory.stat", "anon")
    while field(group / "memory.stat", "anon"):
        time.sleep(0.001)
    print(json.dumps({"held_s": held, "empty_after_ms": round((empty - began) * 1e3, 3), "anon_at_empty": first, "current_at_empty": current, "stat_clear_after_ms": round((time.perf_counter() - began) * 1e3, 3)}), flush=True)
    group.rmdir()
