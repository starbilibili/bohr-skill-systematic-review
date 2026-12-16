"""Offline package hygiene, syntax and deterministic dual replay."""

import argparse
import json
import py_compile
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CREDENTIAL_PATTERN = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|AKIA|AIza)[\w-]{12,}|-----BEGIN [\w ]*PRIVATE KEY|"
    r"(?:password|api[_-]?key|access[_-]?token|secret|token)[\x22']?\s*[:=]\s*[\x22']?[\w./+-]{8,}|"
    r"bearer\s+[\w.-]{10,}|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[\w.-]+\.(?:internal|intranet|corp)\b)"
)
LOCAL = ("/" + "Users" + "/", "/" + "home" + "/", "C" + ":" + chr(92))


def scan(root, strict=False):
    errors, files, total = [], [], 0
    github = root / "GITHUB_URL.txt"
    for path in root.rglob("*"):
        name = str(path.relative_to(root))
        if (
            path.is_symlink()
            or path.name in (".git", ".DS_Store", "__pycache__")
            or path.suffix == ".pyc"
        ):
            errors.append("Forbidden path " + name)
            continue
        if path.is_dir():
            continue
        files.append(path)
        raw = path.read_bytes()
        total += len(raw)
        if (
            len(raw) > 500000
            or path.suffix.lower() not in (".md", ".json", ".py", ".txt", ".bib", ".csv")
            and name != "LICENSE"
        ):
            errors.append("Size or extension " + name)
        try:
            text = raw.decode("utf-8")
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", text) or raw.startswith(b"%PDF-"):
                errors.append("Binary " + name)
            if any(x.lower() in text.lower() for x in LOCAL) or CREDENTIAL_PATTERN.search(text):
                errors.append("Local path or credential " + name)
            if path.suffix == ".json":
                json.loads(text)
        except ValueError:
            errors.append("Invalid UTF-8 or JSON " + name)
    for path in (
        "SKILL.md",
        "README.md",
        "SUBMISSION.md",
        "LICENSE",
        "resources/appraisal_scales.json",
        "resources/report_template.md",
        "resources/slr_protocol_guide.md",
        "resources/screening_and_synthesis_guide.md",
        "schemas/review_protocol.schema.json",
        "schemas/review_evidence.schema.json",
        "schemas/result_fallback.schema.json",
        "examples/run_minimal_demo.py",
    ):
        if not (root / path).is_file():
            errors.append("Missing " + path)
    if len(files) > 35 + int(github.is_file()) or total > 2000000:
        errors.append("Package limits")
    if github.is_file() and not github.is_symlink():
        lines = github.read_text(encoding="utf-8", errors="replace").splitlines()
        if (
            len(lines) != 2
            or not re.fullmatch(
                r"https://github\.com/[a-zA-Z0-9-]+/[\w.-]+(?:/(?:tree|blob)/[\w./%+-]+)?/?", lines[0]
            )
            or ".." in lines[0].split("/")
        ):
            errors.append("Invalid GitHub URL or missing target")
        else:
            target = root / lines[1]
            if (
                Path(lines[1]).is_absolute()
                or ".." in Path(lines[1]).parts
                or root.resolve() not in target.resolve().parents
                or not target.is_file()
            ):
                errors.append("GitHub target must be a local file")
    elif strict:
        errors.append("Missing GITHUB_URL.txt")
    return dict(files=len(files), bytes=total, errors=errors)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--strict-github", action="store_true")
    p.add_argument("--stdlib-only", action="store_true")
    args = p.parse_args()
    result = scan(ROOT, args.strict_github)
    if not result["errors"]:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for i, path in enumerate(ROOT.rglob("*.py")):
                    py_compile.compile(str(path), cfile=str(Path(tmp) / f"{i}.pyc"), doraise=True)
            demo = [sys.executable, "-B", str(ROOT / "examples/run_minimal_demo.py")]
            modes = [["--stdlib-only"]] if args.stdlib_only else [[], ["--stdlib-only"]]
            runs = [json.loads(subprocess.check_output(demo + mode, timeout=90)) for mode in modes]
            out = runs[0]
            result.update(replays=len(runs), core_sha256=out["fingerprint"])
            expected = json.loads(
                (ROOT / "examples/sample_outputs/expected_result_example.json").read_text(
                    encoding="utf-8"
                )
            )
            from common import fingerprint

            if (
                expected.pop("_example_notice", None) != "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY"
                or fingerprint(expected) != out["fingerprint"]
                or out["status"] != "complete"
                or len(out["files"]) != 6
                or len(out["gates"]) != 8
                or not all(out["gates"].values())
                or any(x != out for x in runs)
            ):
                result["errors"].append("Replay / example mismatch")
        except Exception as exc:
            result["errors"].append(str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 2 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
