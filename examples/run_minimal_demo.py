"""Replay synthetic inputs in an isolated directory, never consult example outputs."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
from common import dumps, fingerprint, read, write


def replay(root, stdlib=False):
    w, o = root / "work", root / "output"

    def stage(name, *extra):
        cmd = [
            sys.executable,
            "-B",
            str(HERE.parent / "scripts" / (name + ".py")),
            "--input",
            str(HERE / "minimal_case"),
            "--work",
            str(w),
            "--output",
            str(o),
            *extra,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode:
            raise RuntimeError(name + " " + proc.stdout + proc.stderr)

    payload = read(HERE / "minimal_case_replay.json")
    stage("corpus_digest", *(["--stdlib-only"] if stdlib else []))
    write(w / "review_protocol.json", payload["protocol"])
    stage("protocol_validator")
    write(w / "review_evidence.json", payload["evidence"])
    stage("screening_and_appraisal")
    write(w / "draft.md", payload["draft"])
    stage("contract_compiler", "--append-missing-claims")
    stage("consistency_auditor")
    result = read(o / "result.json")
    return dict(
        status=result["status"],
        fingerprint=fingerprint(result),
        prisma_flow=result["prisma_flow"],
        gates=read(w / "gate_report.json")["gates"],
        files=sorted(x.name for x in o.iterdir()),
        brief_preview=(o / "final_reply_brief.md").read_text(encoding="utf-8")[:300],
        notice="ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY",
    )


def make_writable(root):
    for path in [root, *root.rglob("*")]:
        remover = getattr(os, "removexattr", None)
        if remover is not None:
            for attr in ("system.posix_acl_default", "system.posix_acl_access"):
                try:
                    remover(str(path), attr)
                except OSError:
                    pass
        try:
            mode = path.stat().st_mode
            os.chmod(path, mode | 0o700 if path.is_dir() else mode | 0o600)
        except OSError:
            pass


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stdlib-only", action="store_true")
    p.add_argument("--keep-out", type=Path, default=None)
    p.add_argument("--pretty", action="store_true")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        out = replay(Path(tmp), args.stdlib_only)
        if args.keep_out is not None:
            kept = args.keep_out.resolve()
            kept.mkdir(parents=True, exist_ok=True)
            for name in ("work", "output"):
                dest = kept / name
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(Path(tmp) / name, dest, copy_function=shutil.copyfile)
                make_writable(dest)
            out["kept_dir"] = str(kept)
        text = dumps(out)
        if args.pretty:
            import json

            text = json.dumps(out, ensure_ascii=False, indent=2)
        print(text)
