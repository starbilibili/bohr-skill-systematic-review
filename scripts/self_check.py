"""Offline package hygiene, syntax, deterministic dual replay and v2 probes."""

import argparse
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
CREDENTIAL_PATTERN = re.compile(
    r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|AKIA|AIza)[\w-]{12,}|-----BEGIN [\w ]*PRIVATE KEY|"
    r"(?:password|api[_-]?key|access[_-]?token|secret|token)[\x22']?\s*[:=]\s*[\x22']?[\w./+-]{8,}|"
    r"bearer\s+[\w.-]{10,}|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b[\w.-]+\.(?:internal|intranet|corp)\b)"
)
LOCAL = ("/" + "Users" + "/", "/" + "home" + "/", "C" + ":" + chr(92))
GITHUB_RE = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?$")
NOTICE = "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY"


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
        "SKILL.md", "README.md", "SUBMISSION.md", "LICENSE",
        "resources/appraisal_scales.json", "resources/report_template.md",
        "resources/slr_protocol_guide.md", "resources/screening_and_synthesis_guide.md",
        "schemas/review_protocol.schema.json", "schemas/review_evidence.schema.json",
        "schemas/result_fallback.schema.json", "schemas/partial_diagnostics.schema.json",
        "examples/run_minimal_demo.py",
        "examples/sample_outputs/expected_result_example.json",
        "examples/sample_outputs/expected_report_excerpt.md",
        "examples/sample_outputs/expected_brief_excerpt.md",
    ):
        if not (root / path).is_file():
            errors.append("Missing " + path)
    if len(files) > 38 + int(github.is_file()) or len(files) > 50 or total > 2000000:
        errors.append("Package limits")
    if github.is_file() and not github.is_symlink():
        lines = github.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) != 1 or not GITHUB_RE.fullmatch(lines[0].strip()):
            errors.append("Invalid GitHub URL (need a single repo line)")
    elif strict:
        errors.append("Missing GITHUB_URL.txt")
    errors += check_skill(root)
    errors += check_submission(root)
    errors += check_excerpts(root)
    return dict(files=len(files), bytes=total, errors=errors)


def check_skill(root):
    errors = []
    path = root / "SKILL.md"
    if not path.is_file():
        return ["Missing SKILL.md"]
    text = path.read_text(encoding="utf-8")
    front = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not front:
        return ["SKILL.md missing YAML frontmatter"]
    keys = re.findall(r"^([A-Za-z_]+):", front.group(1), re.M)
    if set(keys) != {"name", "description"}:
        errors.append("SKILL.md frontmatter must have exactly name and description")
    desc = re.search(r'^description:\s*"(.*)"\s*$', front.group(1), re.M)
    if not desc or ": " in desc.group(1):
        errors.append("SKILL.md description must be a single double-quoted line without ': '")
    for bad in ("16384", "$(pwd)", "set -euo pipefail", "set -e"):
        if bad in text:
            errors.append("SKILL.md forbidden token " + bad)
    if re.search(r"\bcd\s", text):
        errors.append("SKILL.md forbidden cd")
    if re.search(r"(?m)^\s*cat\s", text) or re.search(r"[|;]\s*cat\s", text):
        errors.append("SKILL.md forbidden bare cat")
    blocks = re.findall(r"```sh\n(.*?)```", text, re.S)
    if not blocks:
        errors.append("SKILL.md has no sh blocks")
    for i, block in enumerate(blocks):
        if "Invalid SKILL_DIR" not in block or "PYTHONDONTWRITEBYTECODE=1" not in block:
            errors.append(f"SKILL.md block {i} missing stateless bootstrap")
        if not re.search(r'\$\{SKILL_DIR:-/skills/weekly-skill\}', block):
            errors.append(f"SKILL.md block {i} missing SKILL_DIR guard")
    return errors


def check_submission(root):
    errors = []
    path = root / "SUBMISSION.md"
    if not path.is_file():
        return ["Missing SUBMISSION.md"]
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not 55 <= len(lines) <= 68:
        errors.append("SUBMISSION.md must be 55-68 lines")
    heads = re.findall(r"^## (.+)$", text, re.M)
    if heads != ["好任务", "好作品", "好效果"]:
        errors.append("SUBMISSION.md H2 must be 好任务/好作品/好效果")
    if "local" + "_tests/" in text or str(41) + ".33" in text:
        errors.append("SUBMISSION.md leaks local test path or official score")
    section = text.split("## 好效果", 1)[-1].strip().splitlines()
    if not section or not section[0].startswith("**") or "不代表官方" not in section[0]:
        errors.append("SUBMISSION.md 好效果 first line must be a bold non-official-score notice")
    return errors


def check_excerpts(root):
    errors = []
    for name in ("expected_report_excerpt.md", "expected_brief_excerpt.md"):
        path = root / "examples/sample_outputs" / name
        if not path.is_file():
            errors.append("Missing " + name)
        elif NOTICE not in path.read_text(encoding="utf-8"):
            errors.append(name + " missing " + NOTICE)
    example = root / "examples/sample_outputs/expected_result_example.json"
    if example.is_file():
        try:
            if json.loads(example.read_text(encoding="utf-8")).get("_example_notice") != NOTICE:
                errors.append("expected_result_example.json missing notice")
        except ValueError:
            errors.append("expected_result_example.json invalid")
    return errors


def strict_github(root):
    import urllib.request

    errors = []
    github = root / "GITHUB_URL.txt"
    if not github.is_file():
        return ["Missing GITHUB_URL.txt for --strict-github"]
    url = github.read_text(encoding="utf-8").strip().rstrip("/")
    if not GITHUB_RE.fullmatch(url):
        return ["Invalid GitHub URL"]
    owner, repo = url.split("/")[-2:]
    raw = f"https://raw.githubusercontent.com/{owner}/{repo}/main/SKILL.md"
    for target in (url, raw):
        try:
            with urllib.request.urlopen(target, timeout=30) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                if resp.status != 200:
                    errors.append("HTTP " + str(resp.status) + " " + target)
                elif target == raw and "name: systematic-literature-review" not in body:
                    errors.append("raw SKILL.md missing skill name")
        except Exception as exc:
            errors.append("Fetch failed " + target + ": " + str(exc))
    return errors


def probe_v2(tmp, stdlib):
    """Lightweight v2 regression probes run identically in both modes."""
    from common import bounded_json, dumps, has_placeholder, validate
    from inspect_corpus import char_page

    errors = []
    try:
        bounded = bounded_json({"a": "X" * 2500, "b": "Y" * 2500}, 1000)
        if len(dumps(bounded)) > 1000:
            errors.append("bounded_json overflow")
    except Exception as exc:
        errors.append("bounded_json raised " + str(exc))
    try:
        import time

        big = {
            name: [{"k": ch * 600} for _ in range(4)]
            for name, ch in (("alpha", "x"), ("beta", "y"), ("gamma", "z"))
        }
        start = time.monotonic()
        for payload, budget in ((big, 900), ({"k": "x" * 81}, 40), (big, 20)):
            shrunk = bounded_json(payload, budget)
            if len(dumps(shrunk)) > budget:
                errors.append("bounded_json fixed-point overflow budget " + str(budget))
        if time.monotonic() - start >= 1.0:
            errors.append("bounded_json fixed-point probe too slow")
    except Exception as exc:
        errors.append("bounded_json fixed-point raised " + str(exc))
    try:
        from common import contract, is_case_id_allowed

        notes = []
        bool_schema = contract(
            {"type": "object", "properties": {"a": {"type": "string"}, "b": True, "c": False},
             "required": ["a"]},
            notes,
        )
        if bool_schema.get("required") != ["a"] or bool_schema["properties"].get("b") is not True:
            errors.append("bool subschema contract projection")
        allof_schema = contract(
            {
                "$defs": {"base": {"type": "object", "additionalProperties": False,
                                   "properties": {"review": {"type": "object"}}, "required": ["review"]}},
                "allOf": [{"$ref": "#/$defs/base"},
                          {"properties": {"x": {"type": "string"}}, "required": ["x"]}],
            },
            notes,
        )
        if (
            sorted(allof_schema.get("properties") or {}) != ["review", "x"]
            or allof_schema.get("additionalProperties") is not False
            or is_case_id_allowed(allof_schema)
        ):
            errors.append("allOf projection flatten")
        if validate({"review": {}, "x": "v"}, allof_schema, [], root=allof_schema):
            errors.append("allOf projection validate")
    except Exception as exc:
        errors.append("contract projection raised " + str(exc))
    for value, expected in (
        ("TODO", True), ("TBD", True), ("placeholder", True), ("待填", True), ("占位符", True),
        ("El ensayo evaluó todo el campus.", False), ("sobre todo en verano", False),
        ("CT提示肝右叶占位性病变", False),
    ):
        if has_placeholder(value)[0] != expected:
            errors.append("placeholder precision " + value)
    schema = {
        "$defs": {"node": {
            "type": "object", "additionalProperties": False, "required": ["v"],
            "properties": {"v": {"type": "integer"},
                           "children": {"type": "array", "items": {"$ref": "#/$defs/node"}}},
        }},
        "type": "object", "required": ["tree"], "properties": {"tree": {"$ref": "#/$defs/node"}},
    }
    if validate({"tree": {"v": 1, "children": [{"v": 2, "children": [{"v": 3}]}]}}, schema, []):
        errors.append("recursive valid tree rejected")
    if not validate({"tree": {"v": 1, "children": [{"v": 2, "children": [{"v": "x"}]}]}}, schema, []):
        errors.append("recursive invalid leaf accepted")

    class Args:
        offset = 0
        max_chars = 1200

    args = Args()
    text = "Z" * 6000
    seen = []
    while True:
        page = char_page(args, text, "summary", "--summary")
        if page["next_offset"] <= args.offset and page["has_more"]:
            errors.append("char_page non-monotonic")
            break
        seen.append(page["offset"])
        if not page["has_more"]:
            break
        args.offset = page["next_offset"]
        if len(seen) > 100:
            errors.append("char_page loop")
            break

    def run(script, *extra, rc=0):
        cmd = [sys.executable, "-B"] + (["-S"] if stdlib else []) + [str(ROOT / "scripts" / script)]
        cmd += list(extra)
        env = dict(os.environ)
        if stdlib:
            env["SLR_STDLIB_ONLY"] = "1"
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=env)
        if proc.returncode != rc:
            errors.append(f"{script} rc={proc.returncode} want {rc}: {proc.stderr[:200]}")
        return proc

    import shutil

    case_src = ROOT / "examples/minimal_case"
    for label, corrupt in (("normal", False), ("corrupt", True)):
        root = Path(tmp) / ("probe_" + label)
        i, w, o = root / "input", root / "work", root / "output"
        shutil.copytree(case_src, i)
        if corrupt:
            (i / "case.json").write_text("{bad json", encoding="utf-8")
        run("corpus_digest.py", "--bootstrap", "--input", str(i), "--work", str(w),
            "--output", str(o), "--max-chars", "3500", rc=2 if corrupt else 0)
        for name in ("result.json",):
            if not (o / name).is_file():
                errors.append(f"bootstrap {label} missing output {name}")
        for name in ("partial_diagnostics.json", "review_protocol_skeleton.json", "review_evidence_skeleton.json"):
            if not (w / name).is_file():
                errors.append(f"bootstrap {label} missing work {name}")
    return errors


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--strict-github", action="store_true")
    p.add_argument("--stdlib-only", action="store_true")
    args = p.parse_args()
    result = scan(ROOT, args.strict_github)
    if args.strict_github:
        result["errors"] += strict_github(ROOT)
    if not result["errors"]:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for i, path in enumerate(ROOT.rglob("*.py")):
                    py_compile.compile(str(path), cfile=str(Path(tmp) / f"{i}.pyc"), doraise=True)
                demo = [sys.executable, "-B"] + (["-S"] if args.stdlib_only else []) + [
                    str(ROOT / "examples/run_minimal_demo.py")
                ]
                env = dict(os.environ)
                if args.stdlib_only:
                    env["SLR_STDLIB_ONLY"] = "1"
                modes = [["--stdlib-only"]] if args.stdlib_only else [[], ["--stdlib-only"]]
                runs = [
                    json.loads(subprocess.check_output(demo + mode, timeout=120, env=env))
                    for mode in modes
                ]
                out = runs[0]
                result.update(replays=len(runs), core_sha256=out["fingerprint"])
                expected = json.loads(
                    (ROOT / "examples/sample_outputs/expected_result_example.json").read_text(encoding="utf-8")
                )
                from common import fingerprint

                if (
                    expected.pop("_example_notice", None) != NOTICE
                    or fingerprint(expected) != out["fingerprint"]
                    or out["status"] != "complete"
                    or len(out["files"]) != 6
                    or len(out["gates"]) != 8
                    or not all(out["gates"].values())
                    or any(x != out for x in runs)
                ):
                    result["errors"].append("Replay / example mismatch")
                result["errors"] += probe_v2(tmp, args.stdlib_only)
        except Exception as exc:
            result["errors"].append(str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 2 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
