"""Replay synthetic inputs in an isolated directory, never consult example outputs."""

import argparse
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
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stdlib-only", action="store_true")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(dumps(replay(Path(tmp), args.stdlib_only)))
