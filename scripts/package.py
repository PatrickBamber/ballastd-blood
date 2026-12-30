"""Packs a built binary with every licence text that must travel with it.

usage: python3 scripts/package.py BINARY OUTPUT_DIRECTORY
"""
import io
import platform
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXTS = {
    "LICENSE": "Apache License",
    "NOTICE": "ballastd-blood",
    "licenses/blood-MIT.txt": "The above copyright notice and this permission notice shall be included",
}
SYSTEMS = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}
MACHINES = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}


def version_of(binary):
    said = subprocess.run([binary, "--version"], capture_output=True, text=True, check=True, timeout=20).stdout.strip()
    declared = re.search(r'^\s*version: "([^"]+)"', (ROOT / "package.blood").read_text(encoding="utf-8"), re.M).group(1)
    if said != f"ballastd-blood {declared}":
        raise SystemExit(f"the binary says {said!r}, package.blood says {declared}")
    return declared


def write(archive, files):
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as out:
            for name, (data, _) in files.items():
                out.writestr(name, data)
        return
    with tarfile.open(archive, "w:gz") as out:
        for name, (data, mode) in files.items():
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), mode
            out.addfile(entry, io.BytesIO(data))


def read(archive):
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as packed:
            return {name: packed.read(name) for name in packed.namelist()}
    with tarfile.open(archive) as packed:
        return {entry.name: packed.extractfile(entry).read() for entry in packed.getmembers()}


def main(binary, output):
    binary, output = Path(binary).resolve(), Path(output)
    system = platform.system()
    stem = f"ballastd-blood-{version_of(binary)}-{SYSTEMS[system]}-{MACHINES[platform.machine().lower()]}"
    files = {f"{stem}/{binary.name}": (binary.read_bytes(), 0o755)}
    for name, phrase in TEXTS.items():
        data = (ROOT / name).read_bytes()
        if phrase.encode() not in data:
            raise SystemExit(f"{name} is not the expected licence text")
        files[f"{stem}/{name}"] = (data, 0o644)
    output.mkdir(parents=True, exist_ok=True)
    archive = output / (stem + (".zip" if system == "Windows" else ".tar.gz"))
    write(archive, files)
    if read(archive) != {name: data for name, (data, _) in files.items()}:
        raise SystemExit(f"{archive} does not hold what was packed")
    print(f"PASS: {archive.name} holds {', '.join([binary.name, *TEXTS])}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
