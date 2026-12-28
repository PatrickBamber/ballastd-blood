"""What the tests ask the system about processes: /proc and cgroups on Linux, ps and libproc on macOS."""

import ctypes
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

LINUX = sys.platform.startswith("linux")
MACOS = sys.platform == "darwin"
SLEEP = "/usr/bin/sleep" if LINUX else shutil.which("sleep", path="/bin:/usr/bin")
SYSTEM_PYTHON = "/usr/bin/python3" if LINUX else sys.executable


def alive(pid):
    if LINUX:
        return Path(f"/proc/{pid}").exists()
    state = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def boot_id():
    if LINUX:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    return subprocess.run(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True, check=True).stdout.strip().lower()


def start_ticks(pid):
    if LINUX:
        return int(Path(f"/proc/{pid}/stat").read_text().rpartition(") ")[2].split()[19])
    out = ctypes.create_string_buffer(136)
    if ctypes.CDLL(None).proc_pidinfo(pid, 3, ctypes.c_uint64(1), out, 136) != 136:
        raise ProcessLookupError(pid)
    seconds, micros = struct.unpack_from("<QQ", out, 120)
    return seconds * 1000000 + micros


def group_members(leaders):
    """The live processes of the given process groups, on macOS."""
    rows = subprocess.run(["/bin/ps", "-axo", "pid=,pgid=,stat="], capture_output=True, text=True, check=True).stdout.splitlines()
    parts = [row.split() for row in rows]
    return {int(pid) for pid, group, state in parts if int(group) in leaders and not state.startswith("Z")}
