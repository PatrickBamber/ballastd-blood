# Security

| Surface | Protection |
|---|---|
| HTTP port | Binds 127.0.0.1 only, other hosts are refused at the start. At most 256 connections, 10 s for a request, 75 s idle. |
| Routes | Every route but `GET /health` needs a bearer token, checked before the body is read. A read token cannot change anything. |
| Tokens | From the environment, at least 16 characters. Compared as BLAKE3 digests in constant time, each known token every time. Never logged, never passed to a workload. |
| Request parsing | Head up to 16 KiB, body up to 64 KiB, JSON depth 16. Two lengths, chunked bodies and other HTTP versions are refused. Unknown fields are refused. |
| Browser requests | A request that changes something and has an `Origin` must come from the daemon's own address or `api.allowed_origins`. |
| Launching | Only programs in the configuration start. A request names a workload, never a command. Each gets its own cgroup, or on macOS its own session and process group, `/dev/null` as standard streams and no other descriptor of the daemon. |
| State directory | Mode 0700 when the daemon makes it, locked against a second daemon. The journal is flushed before an answer says that something was granted. |
| MCP over stdio | Runs with the token of whoever starts it. Identifiers are checked before they become part of a path. |
| Native code | `dlopen` of `libnvidia-ml.so.1`, on Linux only, and calls to nine libc functions, listed under `ffi` in `package.blood`. `syscall` is used for `kcmp` alone, which compares two processes and changes nothing. On macOS four more functions are looked up by name: `proc_pidinfo`, `proc_listpgrppids`, `proc_pid_rusage` and `statvfs`. They only read. NVML is only read, and only once a cgroup or process has to be measured. |
| Tools on macOS | `/usr/sbin/sysctl` and `/usr/bin/vm_stat` by absolute path, with fixed arguments and a fixed environment that holds no token, for at most 5 s. No shell. Output that is not as expected is an error, and no memory is granted on it. |
| Signals on macOS | Sent with `killpg`, and only to a group that is proven to be the workload's: see [differences.md](differences.md#macos). A group id that somebody else uses by now is left alone. |
| Start on macOS | The daemon writes the process into its journal before the program of the workload may run. If the daemon dies in between, the helper ends without starting it. |

There is no cryptography here but the standard library's BLAKE3 and its constant-time comparison, and no TLS.
To reach the daemon from another machine, put Tailscale in front of it.

## Known limits

- On macOS a workload can leave its process group with `setsid` or `setpgid`. It is then neither measured nor stopped. A cgroup has no such way out.
- On macOS a workload that was adopted after a crash is checked and then signalled in two steps. Its group id could be used again in between, within microseconds.
  For a workload that this daemon started that cannot happen, since its first process stays unreaped.
- Whoever runs as the same user can read the daemon's environment, and so its tokens.
- A valid token can hold a connection for each waiting request, up to the queue limit.
- `--token` on a command line is visible to other users of the machine. Prefer the environment.
- The journal's checksum finds damage. It does not stop someone who can write the file.
- Blood 0.0.25 is pre-alpha: its compiler and standard library have had no independent audit.
