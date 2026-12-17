"""Run a trusted, non-interactive command without a shell. Only retry safe reads."""

import argparse
import subprocess
import time
import uuid

from common import parser, run, sha, write


def main(a, log):
    cmd = a.command
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    if not cmd or not 0 <= a.retries <= 5 or not 0 < a.timeout <= 600:
        raise ValueError("Need command, 0..5 retries and 0 < timeout <= 600")
    base = a.work / "tools" / uuid.uuid4().hex
    for i in range(1, a.retries + 2):
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=a.timeout, stdin=subprocess.DEVNULL)
            out, err, code = proc.stdout, proc.stderr, proc.returncode
            status = "ok" if not code else "failed"
        except subprocess.TimeoutExpired as exc:
            out, err, code, status = exc.stdout or b"", exc.stderr or b"", 124, "timeout"
        except OSError as exc:
            out, err, code, status = b"", str(exc).encode(), 127, "error"
        path = base / f"{i}.stdout"
        write(path, out)
        write(path.with_suffix(".stderr"), err)
        log.log(
            "command",
            out,
            status,
            i,
            cmd,
            stdout=str(path),
            returncode=code,
            timeout=a.timeout,
            stderr_sha256=sha(err),
            stderr=err.decode(errors="replace")[:300],
        )
        if not code:
            break
        if i <= a.retries:
            time.sleep(min(2 ** (i - 1), 4))
    result = dict(stdout=str(path), status=status, returncode=code, attempts=i)
    if a.summary:
        result["summary"] = out.decode(errors="replace")[:300]
    return result, 2 if code else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--timeout", type=float, default=30)
    p.add_argument("--retries", type=int, default=0)
    p.add_argument("--summary", action="store_true")
    p.add_argument("--max-chars", type=int, default=3500)
    p.add_argument("command", nargs=argparse.REMAINDER)
    raise SystemExit(run(main, p.parse_args()))
