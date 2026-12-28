import argparse
import json
import os
import signal
import subprocess
import sys
import time


def publish(path, value):
    with open(path + ".tmp", "w", encoding="utf-8") as out:
        json.dump(value, out)
    os.replace(path + ".tmp", path)


def sleep():
    end = time.monotonic() + 600
    while time.monotonic() < end:
        time.sleep(0.05)


def parse():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pids")
    parser.add_argument("--keys")
    parser.add_argument("--marker")
    parser.add_argument("--ignore-break", action="store_true")
    parser.add_argument("--allocate", type=int, default=0)
    parser.add_argument("--exit", type=int)
    parser.add_argument("--breakaway")
    parser.add_argument("--role", choices=["child", "grandchild"])
    return parser.parse_args()


def main():
    args = parse()
    if args.role == "grandchild":
        sleep()
        return 0
    if args.role == "child":
        grandchild = subprocess.Popen([sys.executable, __file__, "--role", "grandchild"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(grandchild.pid, flush=True)
        sleep()
        return 0

    def leave(*_):
        publish(args.marker, "break")
        sys.exit(0)

    if args.ignore_break:
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    elif args.marker:
        signal.signal(signal.SIGBREAK, leave)
    held = bytearray(args.allocate << 20)
    for at in range(0, len(held), 4096):
        held[at] = 1
    if args.keys:
        publish(args.keys, sorted(os.environ))
    if args.pids:
        child = subprocess.Popen([sys.executable, __file__, "--role", "child"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        grandchild = int(child.stdout.readline())
        publish(args.pids, [os.getpid(), child.pid, grandchild])
    if args.breakaway:
        try:
            subprocess.Popen([sys.executable, __file__, "--role", "grandchild"], creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)
            publish(args.breakaway, "left the job")
        except OSError as exc:
            publish(args.breakaway, exc.winerror)
    if args.exit is not None:
        time.sleep(1)
        return args.exit
    sleep()
    return 0


if __name__ == "__main__":
    sys.exit(main())
