"""Shared I/O, provenance, contract dialect and reading-order extraction."""

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def obj(x):
    return x if isinstance(x, dict) else {}


def seq(x):
    return x if isinstance(x, list) else []


def rows(x):
    return [obj(v) for v in seq(x)]


def present(x):
    return bool(x.strip()) if isinstance(x, str) else bool(x)


def read(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)


def write(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (
        obj if isinstance(obj, bytes) else (obj if isinstance(obj, str) else dumps(obj) + "\n").encode()
    )
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    try:
        os.chmod(f.name, 0o644)
    except OSError:
        pass
    os.replace(f.name, path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj):
    return sha(dumps(obj).encode())


def parser(description):
    p = argparse.ArgumentParser(description=description)
    for key, default in (("input", "/input"), ("work", "/app/work"), ("output", "/app/output")):
        p.add_argument("--" + key, type=Path, default=Path(default))
    return p


def unique(values):
    return list(dict.fromkeys(values))


def issues(blocking=(), advisory=()):
    return dict(blocking_issues=unique(blocking), advisory_issues=unique(advisory))


PLACEHOLDER_RE = re.compile(
    r"^\s*(?:todo|tbd|placeholder|待填|待补充|待完善|占位符|请填写|请替换)\s*$"
    r"|\b(?:TODO|TBD)\b"
    r"|(?i:\bplaceholder\b)"
    r"|待填|待补充|待完善|占位符|这里填写|请填写|请替换|\[Sxx:pY:lZ\]|源ID:"
)


def has_placeholder(value, path="$"):
    """Return (matched, hit_path). Skip `_`-prefixed skeleton guide keys."""
    if isinstance(value, str):
        hit = PLACEHOLDER_RE.search(value)
        return (True, path + " (" + hit.group(0).strip() + ")") if hit else (False, "")
    if isinstance(value, list):
        for i, item in enumerate(value):
            matched, hit_path = has_placeholder(item, f"{path}[{i}]")
            if matched:
                return True, hit_path
        return False, ""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key.startswith("_"):
                continue
            matched, hit_path = has_placeholder(item, path + "." + str(key))
            if matched:
                return True, hit_path
    return False, ""


def strip_guides(mapping):
    return {k: v for k, v in obj(mapping).items() if not str(k).startswith("_")}


def _blank(value):
    if value is None or value == "" or value == [] or value == {}:
        return True
    if isinstance(value, dict):
        return all(_blank(v) for k, v in value.items() if not str(k).startswith("_"))
    if isinstance(value, list):
        return all(_blank(v) for v in value)
    return False


def is_empty_skeleton(row, fields):
    return isinstance(row, dict) and all(_blank(row.get(k)) for k in fields)


def clean_optional_empties(row, optional_keys):
    out = dict(obj(row))
    for key in optional_keys:
        if key in out and out[key] in (None, "", []):
            out[key] = [] if isinstance(out[key], list) else ""
    return out


def oneline(value, cap=None):
    text = re.sub(r"\s+", " ", "" if value is None else str(value)).strip()
    if cap is not None and len(text) > cap:
        cut = text[:cap]
        while cut and (cut[-1].isdigit() or cut[-1] == ".") and len(cut) < len(text) and (
            text[len(cut)].isdigit() or text[len(cut)] == "."
        ):
            cut = cut[:-1]
        text = cut.rstrip(" ,;:.，；：。") + "…"
    return text


def bounded_json(value, max_chars=3500, priority_trim=()):
    """Shrink a JSON payload to a printable budget without ever raising TypeError."""
    if max_chars <= 0 or len(dumps(value)) <= max_chars:
        return value
    out = json.loads(dumps(value))
    if isinstance(out, list):
        lo, hi = 0, len(out)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(dumps(out[:mid])) <= max_chars:
                lo = mid
            else:
                hi = mid - 1
        return out[:lo]
    if not isinstance(out, dict):
        if isinstance(out, str):
            for _ in range(512):
                if len(dumps(out)) <= max_chars or not out:
                    break
                out = out[: len(out) // 2]
        return out
    out["truncated"] = True
    order = unique(
        list(priority_trim)
        + ["advisory_issues", "hits", "matches", "conflicts", "input_fixtures", "blocking_issues"]
    )
    for key in order:
        if len(dumps(out)) <= max_chars:
            break
        items = out.get(key)
        if not isinstance(items, list) or not items:
            continue
        if key == "blocking_issues":
            out.setdefault("blocking_count", len(items))
            items = items[:10]
            out[key] = items
        if key == "advisory_issues":
            out.setdefault("advisory_count", len(items))
        while items and len(dumps(out)) > max_chars:
            items = items[: len(items) // 2]
            out[key] = items
    for _ in range(512):
        if len(dumps(out)) <= max_chars:
            break
        candidates = []

        def walk(node, holder, key):
            if isinstance(node, str) and len(node) > 64:
                candidates.append((len(node), len(candidates), holder, key))
            elif isinstance(node, dict):
                for k, v in node.items():
                    walk(v, node, k)
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, node, i)

        walk(out, None, None)
        candidates = [c for c in candidates if c[2] is not None]
        if not candidates:
            break
        length, _, holder, key = max(candidates, key=lambda item: (item[0], -item[1]))
        cut = min(length - 2, max(64, length // 2))
        new_val = holder[key][:cut] + "…"
        if len(new_val) >= length:
            break
        holder[key] = new_val
    for _ in range(512):
        if len(dumps(out)) <= max_chars:
            break
        lists = []

        def find_lists(node, holder, key):
            if isinstance(node, list):
                if node:
                    lists.append((len(dumps(node)), len(lists), holder, key))
                for i, v in enumerate(node):
                    find_lists(v, node, i)
            elif isinstance(node, dict):
                for k, v in node.items():
                    find_lists(v, node, k)

        find_lists(out, None, None)
        lists = [c for c in lists if c[2] is not None]
        if not lists:
            break
        _, _, holder, key = max(lists, key=lambda item: (item[0], -item[1]))
        items = holder[key]
        holder[key] = items[: len(items) // 2]
    if len(dumps(out)) > max_chars:
        core = {"truncated": True}
        for key in (
            "case_id", "status", "gates", "criteria_sha256", "criteria_version",
            "next_offset", "next_char_offset", "blocking_count", "advisory_count",
        ):
            if key in out:
                core[key] = out[key]
        if isinstance(out.get("blocking_issues"), list):
            core["blocking_issues"] = [oneline(x, 160) for x in out["blocking_issues"][:3]]
        if len(dumps(core)) > max_chars:
            core = {"truncated": True}
        if len(dumps(core)) > max_chars:
            core = {}
        out = core
    return out


def update_diagnostics(work, stage, **extra):
    """Merge-safe writer for $W/partial_diagnostics.json."""
    path = Path(work) / "partial_diagnostics.json"
    try:
        current = obj(read(path))
    except (OSError, ValueError):
        current = {}
    data = {
        "case_id": "",
        "stage": stage,
        "internal_status": "partial",
        "strict_contract_omitted_case_id": False,
        "strict_contract_omitted_status": False,
        "case_json_status": "unknown",
        "task_md_status": "unknown",
        "sources_count": 0,
        "records_count": 0,
        "pending_records": [],
        "partial_skeleton": False,
        "blocking_issues": [],
        "advisory_issues": [],
        "next_actions": [],
    }
    for key in list(data):
        if key in current and key not in ("stage", "internal_status"):
            data[key] = current[key]
    data.update(extra)
    data["blocking_issues"] = unique(str(x) for x in seq(data.get("blocking_issues")))
    data["advisory_issues"] = unique(str(x) for x in seq(data.get("advisory_issues")))
    data["pending_records"] = [str(x) for x in seq(data.get("pending_records"))]
    data["next_actions"] = [str(x) for x in seq(data.get("next_actions"))]
    write(path, data)
    return data


class TraceLogger:
    def __init__(self, work):
        self.path = work / "tool_trace.jsonl"
        work.mkdir(parents=True, exist_ok=True)

    def log(self, tool, data, status="ok", attempt=1, params=None, **extra):
        argv = [sys.executable, "-B", str(Path(sys.argv[0]).resolve()), *sys.argv[1:]]
        extra.setdefault("input_sha256", fingerprint(argv if params is None else params))
        row = dict(
            tool=tool,
            params=sys.argv[1:] if params is None else params,
            status=status,
            attempt=attempt,
            retries=attempt - 1,
            timestamp=time.time(),
            cwd=os.getcwd(),
            replay_cmd=shlex.join(argv),
            sha256=sha(data),
            bytes=len(data),
            **extra,
        )
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rows(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]


def run(main, args):
    log = TraceLogger(args.work)
    name = Path(sys.argv[0]).stem
    stage_files = {
        "corpus_digest": [args.input / "case.json", args.input / "task.md"],
        "protocol_validator": [
            args.work / x for x in ("corpus_digest.json", "review_protocol.json", "criteria_lock.json")
        ],
        "screening_and_appraisal": [
            args.work / x
            for x in (
                "corpus_digest.json",
                "protocol.json",
                "review_evidence.json",
                "criteria_lock.json",
            )
        ],
        "contract_compiler": [
            args.work / x for x in ("corpus_digest.json", "protocol.json", "audit.json", "draft.md")
        ],
        "consistency_auditor": [args.work / "candidate.json", args.output / "result.json"],
        "inspect_corpus": [args.work / "corpus_digest.json"],
    }
    try:
        inputs = {p.name: sha(p.read_bytes()) for p in stage_files.get(name, []) if p.is_file()}
        result, code = main(args, log)
        body = result if isinstance(result, str) else dumps(result)
        log.log(
            name,
            body.encode(),
            "ok" if code == 0 else "failed",
            summary=body[:300],
            inputs=inputs,
            input_sha256=fingerprint(inputs or sys.argv),
        )
    except Exception as exc:
        body, code = f"{name}: {type(exc).__name__}: {exc}", 2
        log.log(name, body.encode(), "error", error=body)
        if name in ("contract_compiler", "consistency_auditor"):
            recover(args, body)
    if (
        code
        and name in ("corpus_digest", "protocol_validator", "screening_and_appraisal")
        and (args.work / "candidate.json").exists()
    ):
        recover(args, body[:1600])
    if name in ("contract_compiler", "consistency_auditor"):
        try:
            write(args.output / "tool_trace.json", log.rows())
        except ValueError:
            code = 2
    shown = body
    limit = getattr(args, "max_chars", 3500)
    if isinstance(limit, int) and limit > 0 and len(body) > limit:
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            shown = dumps(bounded_json(parsed, limit))
        else:
            shown = body[:limit] + "\n…(truncated)"
    print(shown)
    return code


def recover(args, reason):
    """On interrupted compilation keep the most recent meaningful snapshot."""
    try:
        schema = read(args.work / "corpus_digest.json")["schema"]
    except (OSError, ValueError, KeyError, TypeError):
        schema = {}
    for path in [args.work / "candidate.json", args.output / "result.json"]:
        try:
            data = read(path)
            if not isinstance(data, dict) or not data:
                continue
            obj = data["result"] if path.name == "candidate.json" else data
            if not isinstance(obj, dict) or not obj:
                continue
            downgrade(obj, [reason], schema)
            write(args.output / "result.json", obj)
            break
        except (ValueError, KeyError, TypeError):
            continue
    write(args.work / "gate_report.json", issues([reason]))
    update_diagnostics(
        args.work,
        "recover",
        blocking_issues=[reason],
        next_actions=["Inspect blocking reason, rerun the earliest affected step, keep partial artifacts."],
    )
    brief = (
        "# partial\n"
        + "门禁未过: " + oneline(reason, 300) + "\n"
        + "产物: result.json · report.md · evidence_matrix.csv · subquestion_trace.csv · "
        + "tool_trace.json · final_reply_brief.md | 诊断: $W/partial_diagnostics.json\n"
    )
    write(args.output / "final_reply_brief.md", brief[:1100])


def set_status(obj, schema, partial=False):
    """Use the contract's spelling for each publication stage."""
    props = schema.get("properties") or {}
    if schema.get("additionalProperties") is False and "status" not in props:
        obj.pop("status", None)
        return
    resolved = resolve_spec(props.get("status") or {}, schema)
    spec = resolved if isinstance(resolved, dict) else {}
    choices = spec.get("enum")
    if choices is None and "const" in spec:
        choices = [spec["const"]]
    if choices is None:
        for op in ("anyOf", "oneOf"):
            for branch in seq(spec.get(op)):
                branch = resolve_spec(branch, schema)
                branch = branch if isinstance(branch, dict) else {}
                if isinstance(branch.get("enum"), list):
                    choices = (choices or []) + branch["enum"]
                elif "const" in branch:
                    choices = (choices or []) + [branch["const"]]
    aliases = (
        ("partial", "incomplete", "degraded", "partial_success", "warning", "needs_review", "pending", "failed", "error")
        if partial
        else ("complete", "completed", "ok", "success", "done", "passed")
    )
    if choices is not None:
        spellings = {v.lower(): v for v in choices if isinstance(v, str)}
        for alias in aliases:
            if alias in spellings:
                obj["status"] = spellings[alias]
                return
        if partial:
            # Never publish a success value when no pending state is representable.
            obj.pop("status", None)
            return
    obj["status"] = aliases[0]


def is_case_id_allowed(schema):
    props = schema.get("properties") or {}
    return schema.get("additionalProperties") is not False or not props or "case_id" in props


def downgrade(obj, failures, schema):
    set_status(obj, schema, partial=True)
    if not is_case_id_allowed(schema):
        obj.pop("case_id", None)
    if schema.get("additionalProperties") is not False or "blocking_issues" in (schema.get("properties") or {}):
        obj["blocking_issues"] = unique(list(obj.get("blocking_issues") or []) + failures)


def normalize(s, join=False):
    s = unicodedata.normalize("NFKC", s).replace("\u00ad", "")
    s = re.sub("[‐‑‒–—―−]", "-", s)
    s = s.translate(str.maketrans("‘’“”", "''\"\""))
    if join:
        s = re.sub(r"(?<=\w)-[ \t]*\n\s*(?=\w)", "", s)
    return re.sub(r"\s+", " ", re.sub(r"-\s*\n\s*", "-", s)).strip()


def quote_in_text(quote, text):
    if not isinstance(quote, str) or not isinstance(text, str):
        return False
    parts = re.split(r"(?:\.{3,}|…+)", quote)
    if len(parts) == 1:
        return exact(quote, text)
    for part in parts:
        if len(re.findall("[a-zA-Z]", part)) < 8 and len(re.findall("[一-鿿]", part)) < 4:
            return False
    # Match ordered segments on one stream, allowing hyphens only at observed breaks.
    marker = "\ue000"
    stream = normalize(re.sub(r"(?<=\w)[-‐‑]\s*\n\s*(?=\w)", marker, text))
    for part in parts:
        pattern = (marker + "?").join(
            "[-" + marker + "]" if c == "-" else re.escape(c) for c in normalize(part)
        )
        hit = re.search(pattern, stream)
        if not hit:
            return False
        stream = stream[hit.end() :]
    return True


def exact(quote, text):
    if not normalize(quote):
        return False
    # A discretionary break can join a word or preserve a real hyphen in
    # the same sentence. Only allow this choice at observed line breaks.
    if normalize(quote) in normalize(text):
        return True
    marker = "\ue000"
    marked = normalize(re.sub(r"(?<=\w)[-‐‑]\s*\n\s*(?=\w)", marker, text))
    for join in (False, True):
        needle = normalize(quote, join)
        if marker not in marked:
            if needle in marked:
                return True
            continue
        pattern = (marker + "?").join("[-" + marker + "]" if c == "-" else re.escape(c) for c in needle)
        if re.search(pattern, marked):
            return True
    return False


ANCHOR = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z0-9_.-]+:p\d+:l\d+(?![A-Za-z0-9_])")


def compact(text):
    def cap(line):
        found = list(ANCHOR.finditer(line))
        if len(found) <= 12:
            return line
        rest = ANCHOR.sub("", line[found[12].start() :])
        return (
            line[: found[12].start()].rstrip(" ,|[]–-")
            + f"…(+{len(found) - 12})"
            + rest.strip(" ,|[]–-")
        )

    return "\n".join(cap(line) for line in text.split("\n"))


PDF_BACKENDS = {
    "pymupdf": "import fitz; doc=fitz.open(p);doc.needs_pass and doc.authenticate(''); pages=[x.get_text('text') for x in doc]",
    "pdftotext": None,
    "pypdf": "import pypdf; d=pypdf.PdfReader(p);d.is_encrypted and d.decrypt('');pages=[x.extract_text() or '' for x in d.pages]",
    "pdfminer": "from pdfminer.high_level import extract_text; pages=[extract_text(p)]",
    "pdfplumber": "import pdfplumber; pages=[x.extract_text() or '' for x in pdfplumber.open(p).pages]",
}


def extract(path, log, stdlib_only=False):
    raw = path.read_bytes()
    use_stdlib = bool(stdlib_only or os.environ.get("SLR_STDLIB_ONLY") == "1")
    if path.suffix.lower() != ".pdf":
        if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            body = raw.decode("utf-16")
            if "\0" in body:
                raise ValueError("NUL in text")
            return body, "utf-16"
        if b"\0" in raw:
            raise ValueError("binary or damaged text")
        for encoding in ("utf-8-sig", "gb18030", "cp1252"):
            try:
                return raw.decode(encoding), encoding
            except UnicodeError:
                pass
        raise ValueError("undecodable text")
    encrypted = b"/Encrypt" in raw
    for i, (engine, script) in enumerate([] if use_stdlib else PDF_BACKENDS.items(), 1):
        cmd = ["pdftotext", "-enc", "UTF-8", str(path), "-"]
        if script:
            cmd = [
                sys.executable,
                "-B",
                "-c",
                "import sys;p=sys.argv[1];"
                + script
                + ";sys.stdout.buffer.write('\\f'.join(pages).encode())",
                str(path),
            ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=30, check=True)
            text = proc.stdout.decode("utf-8", errors="replace")
            if not text.strip():
                raise ValueError("empty text layer")
            log.log(engine, proc.stdout, params=cmd, attempt=i, input_sha256=sha(raw))
            return text, engine
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            log.log(engine, str(exc).encode(), "failed", i, cmd, error=str(exc))
    text = pdf_text(raw)
    if text.strip():
        log.log("stdlib_pdf", text.encode(), input_sha256=sha(raw), encrypted=encrypted)
        return text, "stdlib_pdf"
    raise ValueError(("encrypted; " if encrypted else "") + "no usable PDF text layer or extractor")


# Whole heading candidates. body_structure disambiguates unnumbered subtitles
# from inline abstract fields using the content below them.
BODY_HEADING = re.compile(
    r"[#*\s]*(?P<number>(?:\d+(?:\.\d+)*|[IVXLCDM]+|第?[零〇一二三四五六七八九十百\d]+[章节篇]?)"
    r"(?:[.、．)）:：-]\s*|\s+|(?=[\u4e00-\u9fff])))?"
    r"(?:(?:(?P<intro>Introduction|Intro|Background|引言|绪论|前言|背景)"
    r"|(?P<methods>(?:(?:Materials?|Patients?|Subjects?)\s+(?:and|&)\s+)?Methods?|Methodology|"
    r"Methods?\s+(?:and|&)\s+Materials?|Study Design|Experimental (?:Setup|Design)|"
    r"(?:研究|实验|材料与|对象与|资料与)?方法|研究设计)"
    r"|(?P<results>Results?(?: and Discussion)?|Findings|(?:Empirical )?Evaluation|"
    r"(?:研究|实验与?|试验)?结果(?:与讨论)?)"
    r"|(?P<discussion>Discussion(?: and Conclusions?)?|Conclusions?(?: and Future Work)?|讨论|结论))"
    r"(?:\s*[:：–—-]\s*\S.{0,119})?"
    r"|(?P<appendix>Appendix|Supplementary|Supporting Information|Extended Data|Tables|Figures|附录|补充材料)"
    r"(?:\s*(?:[A-Z]\d*|\d+|Materials?|Information|Methods|Tables|Figures))?(?:\s*[:：–—-].*)?"
    r"|(?P<full>Full Text|正文))[\s*#:：]*", re.I
)


ABSTRACT_LABEL = re.compile(r"^[#*\s]*(?:abstract|摘要|AB\s+-)(?:\s|[:：*]|$)", re.I)
SUMMARY_FIELD = re.compile(
    r"^[#*\s]*(?:(?P<opening>background|objectives?|背景|目的)|methods?|results?|conclusions?|"
    r"方法|结果|结论)\s*[:：]", re.I
)


def _section_prose(lines, heading):
    """Allow a paragraph to wrap over several PDF lines, stopping at the next field."""
    size = 0
    for i in range(heading + 1, len(lines)):
        text = lines[i]["text"].strip()
        if (lines[i]["in_references"] or ABSTRACT_LABEL.match(text)
                or SUMMARY_FIELD.match(text) or BODY_HEADING.fullmatch(text)):
            break
        size += len(text)
        if size >= 120:
            return True
    return False


def body_structure(lines):
    """Return evidence boundary, inferred full text and confidence to override a label."""
    sections = []
    abstract = False
    structured = False
    for i, line in enumerate(lines):
        if line["in_references"]:
            continue
        text = line["text"].strip()
        if ABSTRACT_LABEL.match(text):
            abstract = True
            structured = False
            continue
        # Background/Objectives followed by labelled fields is a structured
        # summary even when each field wraps onto many PDF lines.
        field = SUMMARY_FIELD.match(text)
        if field and ((abstract and structured) or (field["opening"] and (abstract or not sections))):
            abstract = True
            structured = True
            continue
        match = BODY_HEADING.fullmatch(text)
        if not match:
            continue
        numbered = bool(match["number"])
        kind = match.lastgroup
        if not numbered and kind in ("intro", "methods", "results", "discussion"):
            tail = text[match.end(kind):].strip("*# ")
            # Bare labels may have their entire abstract field on the next line.
            if abstract and tail in (":", "："):
                continue
            if tail.strip(":：") and not _section_prose(lines, i):
                continue
        if (numbered or kind == "full"
                or (kind == "intro" and match[kind].lower() not in ("background", "背景"))):
            abstract = False
        sections.append((i, kind, numbered))

    # Later introductory sections supersede any subheadings inside the abstract.
    start = max((i for i, k, _ in sections if k in ("intro", "full")), default=0)
    core = [(i, k, n) for i, k, n in sections if i >= start and k in ("methods", "results", "discussion")]
    numbered = [i for i, _, n in core if n]
    if len(numbered) >= 2:
        core = [entry for entry in core if entry[0] >= numbered[0]]
    first = next((i for i, k, _ in core if k == "methods"), None)
    # An unrecognised methods section may lie between the intro and the first
    # recognised outcome heading. Include the first line after the intro in R2.
    if first is None:
        if core and any(i == start and k == "intro" for i, k, _ in sections):
            first = start + 1
        else:
            first = next((i for i, _, _ in core), next((i for i, k, _ in sections if k == "full"), None))
    if first is None:
        return next((i for i, k, _ in sections if k == "intro"), None), False, False
    second = next((i for i, k, _ in core if i > first and k in ("results", "discussion")), None)
    if second is None:
        return first, False, False

    # Count actual section content, excluding the abstract, headings and bibliography.
    headings = {i for i, _, _ in sections}
    content = [(i, x["text"].strip()) for i, x in enumerate(lines)
               if i >= first and i not in headings and not x["in_references"]]
    if not any(i < second for i, _ in content) or not any(i > second for i, _ in content):
        return first, False, False
    size = sum(len(text) for _, text in content)
    substantial = size >= 1600 or sum(len(text) >= 25 for _, text in content) >= 30
    numbered_body = len(numbered) >= 2
    introduction = any(k in ("intro", "full") for _, k, _ in sections) and not abstract
    inferred = substantial or numbered_body or (introduction and size >= 500)
    return first, inferred, substantial


def segments(sid, text):
    refs = False
    for pg, page in enumerate(text.split("\f"), 1):
        for line, raw in enumerate(page.split("\n"), 1):
            if not raw.strip():
                continue
            if re.fullmatch(
                r"[#\s\d.IVX-]*(?:references|bibliography|works cited|literature cited|参考文献|引用文献)\s*[:：]?",
                raw.strip(),
                re.I,
            ):
                refs = True
            elif (
                refs
                and BODY_HEADING.fullmatch(raw.strip())
                and len(raw.strip()) <= 80
                and not re.search(
                    r"(?:[.。!?]$|https?://|www\.|doi|10\.\d{4,9}/|(?:19|20)\d{2})", raw.strip(), re.I
                )
            ):
                refs = False
            yield dict(anchor=f"{sid}:p{pg}:l{line}", text=raw, in_references=refs)


TYPES = {
    "array": list,
    "object": dict,
    "string": str,
    "integer": int,
    "number": (float, int),
    "boolean": bool,
    "null": type(None),
}
ANNOTATIONS = {
    "type",
    "description",
    "title",
    "nullable",
    "required",
    "properties",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "default",
    "examples",
    "$schema",
    "$id",
    "minItems",
    "minLength",
    "minimum",
    "maximum",
}
WRAPS = (
    "output_contract",
    "result.json",
    "schema",
    "json_schema",
    "result_schema",
    "output_schema",
    "contract",
    "result",
    "output",
    "response_format",
    "structure",
    "result_json",
    "response_schema",
    "result_json_schema",
)


ANNOTATIONS.update(
    [
        "$defs",
        "definitions",
        "$ref",
        "anyOf",
        "oneOf",
        "allOf",
        "pattern",
        "maxItems",
        "maxLength",
        "uniqueItems",
    ]
)


def resolve_spec(spec, root, active=()):
    """Lazy same-level `$ref` resolution. Children/items are resolved on demand."""
    while isinstance(spec, dict) and "$ref" in spec:
        ref = spec.get("$ref")
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in active:
            return False
        target = root
        try:
            for bit in ref[2:].split("/"):
                target = target[bit.replace("~1", "/").replace("~0", "~")]
        except (KeyError, IndexError, TypeError):
            return False
        if isinstance(target, bool):
            return target
        if not isinstance(target, dict):
            return False
        spec = {**target, **{k: v for k, v in spec.items() if k != "$ref"}}
        active = active + (ref,)
    return spec


def unwrap_contract(wrapped, outer):
    """Merge enclosing `$defs`/`definitions` into a wrapped contract body."""
    if isinstance(wrapped, str):
        try:
            wrapped = json.loads(wrapped)
        except ValueError:
            pass
    if isinstance(wrapped, dict):
        wrapped = wrapped.copy()
        for name in ("$defs", "definitions"):
            if name in outer:
                wrapped[name] = {**obj(outer[name]), **obj(wrapped.get(name))}
    return wrapped


def contract(raw, notes):
    """Return a normalized object schema. Preserve prose for human review."""
    if not raw:
        notes.append("No contract supplied. Using fallback.")
        return {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, (dict, list)):
                return contract(parsed, notes)
        except ValueError:
            pass
        notes.append("text_spec (manual review): " + raw)
        return {"text_spec": raw}
    if isinstance(raw, list):
        props = {
            x if isinstance(x, str) else x.get("name", x.get("key")): {} if isinstance(x, str) else x
            for x in raw
            if isinstance(x, (str, dict))
        }
        props.pop(None, None)
        return contract({"properties": props}, notes)
    if not isinstance(raw, dict):
        notes.append("Unknown contract format")
        return {}
    if not any(k in raw for k in ("properties", "fields", "required_fields")):
        for key in WRAPS:
            if key in ("result", "output", "structure") and (
                set(raw) - ANNOTATIONS - {key, "name", "format", "version"}
            ):
                continue
            if key in raw and (
                isinstance(raw[key], (dict, list))
                or (
                    isinstance(raw[key], str)
                    and not re.fullmatch(r"[\w.-]+\.json", raw[key])
                    and raw[key] not in TYPES
                )
            ):
                wrapped = unwrap_contract(raw[key], raw)
                inner = contract(wrapped, notes)
                if "required" in raw:
                    inner["required"] = unique(seq(inner.get("required")) + seq(raw["required"]))
                if "additionalProperties" in raw:
                    inner["additionalProperties"] = raw["additionalProperties"]
                return inner
        if "text_spec" in raw:
            return contract(str(raw["text_spec"]), notes)
    resolved = resolve_spec(raw, raw)
    if resolved is False:
        notes.append("Unsupported reference " + str(raw.get("$ref")))
        raw = {k: v for k, v in raw.items() if k != "$ref"}
    elif isinstance(resolved, dict):
        raw = resolved
    if isinstance(raw.get("allOf"), list) and raw["allOf"]:
        merged_props, merged_required, merged_closed = {}, [], False

        def flatten(node, depth=0):
            nonlocal merged_closed
            node = resolve_spec(node, raw)
            if not isinstance(node, dict) or depth > 16:
                return
            for branch in seq(node.get("allOf")):
                flatten(branch, depth + 1)
            for key, value in obj(node.get("properties")).items():
                merged_props.setdefault(key, value)
            merged_required.extend(seq(node.get("required")))
            if node.get("additionalProperties") is False:
                merged_closed = True

        flatten(raw)
        raw = dict(raw)
        raw["properties"] = {**merged_props, **obj(raw.get("properties"))}
        raw["required"] = unique(merged_required + seq(raw.get("required")))
        if merged_closed:
            raw["additionalProperties"] = False
    props = raw.get("properties") or raw.get("fields") or raw.get("required_fields")
    if "properties" in raw:
        props = obj(raw["properties"])
    if isinstance(props, list):
        props = contract(props, notes).get("properties", {})
    if props is None:
        props = {
            k: v for k, v in raw.items() if k not in ANNOTATIONS and not k.startswith(("$", "x-", "x_"))
        }
        if raw.get("type") == "object" and not raw.get("required"):
            props = {}
    if not isinstance(props, dict):
        return contract(str(props), notes)
    for k in sorted(raw.keys() - ANNOTATIONS - {"fields", "required_fields"} - props.keys()):
        notes.append("Unverified annotation: " + k)
    props = {k: shape(v, notes, k) for k, v in props.items()}
    required = seq(raw.get("required")) + [
        k for k, v in props.items() if isinstance(v, dict) and v.get("required") is True
    ]
    if "required_fields" in raw:
        required += list(props)
    return dict(
        {k: v for k, v in raw.items() if k in ANNOTATIONS},
        type="object",
        properties=props,
        required=unique(required),
    )


def shape(spec, notes, key):
    if isinstance(spec, str) and spec in TYPES:
        return {"type": spec}
    if isinstance(spec, bool):
        return spec
    if not isinstance(spec, dict):
        notes.append(f"{key}: descriptive field, check manually")
        return {}
    for k in sorted(spec.keys() - ANNOTATIONS):
        notes.append(f"{key}: unverified annotation {k}")
    out = dict(spec)
    if "properties" in spec:
        out["properties"] = {
            k: shape(v, notes, key + "." + k) for k, v in obj(spec["properties"]).items()
        }
    for op in ("anyOf", "oneOf", "allOf"):
        if op in spec:
            out[op] = [shape(b, notes, key + "." + op) for b in seq(spec[op])]
    if "items" in spec:
        out["items"] = shape(spec["items"], notes, key + "[]")
    return out


def validate(value, spec, notes, path="$", root=None, active=()):
    if root is None:
        root = spec if isinstance(spec, dict) else {}
    while isinstance(spec, dict) and "$ref" in spec:
        ref = spec.get("$ref")
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in active:
            return [path + ": unsupported reference " + str(ref)]
        target = root
        try:
            for bit in ref[2:].split("/"):
                target = target[bit.replace("~1", "/").replace("~0", "~")]
        except (KeyError, IndexError, TypeError):
            return [path + ": unsupported reference " + str(ref)]
        if isinstance(target, bool):
            spec = target
            break
        if not isinstance(target, dict):
            return [path + ": unsupported reference " + str(ref)]
        spec = {**target, **{k: v for k, v in spec.items() if k != "$ref"}}
        active = active + (ref,)
    if isinstance(spec, bool):
        return [] if spec else [path + ": disallowed"]
    spec = obj(spec)
    if value is None and spec.get("nullable") is True:
        return []
    types = spec.get("type", [])
    types = types if isinstance(types, list) else [types]
    known = [t for t in types if isinstance(t, str) and t in TYPES]
    if len(known) != len(types):
        notes.append(f"{path}: unknown type {types}")
    if known and not any(
        isinstance(value, TYPES[t]) and not (type(value) is bool and t in ("number", "integer"))
        for t in known
    ):
        return [f"{path}: expected {types}"]
    def bound(key, default):
        v = spec.get(key)
        return v if type(v) in (int, float) else default

    errors = []
    for op in ("anyOf", "oneOf", "allOf"):
        if op in spec:
            branches = seq(spec[op])
            if op == "allOf" and isinstance(value, dict) and obj(spec.get("properties")):
                sibling = obj(spec.get("properties"))
                adjusted = []
                for branch in branches:
                    resolved_branch = resolve_spec(branch, root)
                    if (
                        isinstance(resolved_branch, dict)
                        and resolved_branch.get("additionalProperties") is False
                    ):
                        resolved_branch = {
                            **resolved_branch,
                            "properties": {**obj(resolved_branch.get("properties")), **sibling},
                        }
                    adjusted.append(resolved_branch)
                branches = adjusted
            n = sum(not validate(value, b, notes, path, root, active) for b in branches)
            if not {"oneOf": n == 1, "anyOf": n > 0, "allOf": n == len(branches)}[op]:
                errors.append(path + ": " + op)
    if isinstance(value, str):
        if len(value) > bound("maxLength", len(value)) or not re.search(
            spec.get("pattern") or "", value
        ):
            errors.append(path + ": length/pattern")
    if isinstance(value, list):
        if len(value) > bound("maxItems", len(value)) or (
            spec.get("uniqueItems") and len(set(map(fingerprint, value))) != len(value)
        ):
            errors.append(path + ": size/uniqueness")
    if ("enum" in spec and value not in spec["enum"]) or ("const" in spec and value != spec["const"]):
        errors.append(path + ": enum/const mismatch")
    if isinstance(value, dict):
        props = spec.get("properties") or {}
        req = spec.get("required", [])
        for k in req if isinstance(req, list) else []:
            if k not in value:
                errors.append(f"{path}.{k}: missing")
        for k, v in value.items():
            if k in props:
                errors.extend(validate(v, props[k], notes, path + "." + k, root))
            elif spec.get("additionalProperties") is False:
                errors.append(f"{path}.{k}: unexpected")
    if isinstance(value, list):
        if len(value) < bound("minItems", 0):
            errors.append(path + ": minItems")
        for i, v in enumerate(value):
            errors.extend(validate(v, spec.get("items", {}), notes, f"{path}[{i}]", root))
    if isinstance(value, str) and len(value) < bound("minLength", 0):
        errors.append(path + ": minLength")
    if type(value) in (int, float) and not bound("minimum", value) <= value <= bound(
        "maximum", value
    ):
        errors.append(path + ": range")
    return errors


def pdf_text(raw):
    """Best effort for simple text streams. Never infer text from image bytes."""

    def unhex(h):
        h = re.sub(rb"\s", b"", h)
        return bytes.fromhex((h + b"0" * (len(h) % 2)).decode())

    streams, cmap = [], {}
    for m in re.finditer(rb"\bstream\r?\n(.*?)\r?\n?endstream", raw, re.S):
        data = m[1]
        if b"FlateDecode" in raw[max(0, m.start() - 250) : m.start()].split(b"endobj")[-1]:
            try:
                data = zlib.decompressobj().decompress(data, 16000000)
            except zlib.error:
                continue
        streams.append(data)
        for kind, block in re.findall(rb"begin(bfchar|bfrange)(.*?)end\1", data, re.S):
            for line in block.splitlines():
                try:
                    vals = [unhex(v) for v in re.findall(rb"<([a-fA-F\d]+)>", line)]
                    start = int.from_bytes(vals[0], "big")
                    if kind == b"bfchar":
                        cmap[vals[0]] = vals[1].decode("utf-16-be")
                        continue
                    for i in range(min(65536, int.from_bytes(vals[1], "big") - start + 1)):
                        dest = (
                            vals[2 + i]
                            if b"[" in line
                            else (int.from_bytes(vals[2], "big") + i).to_bytes(len(vals[2]), "big")
                        )
                        cmap[(start + i).to_bytes(len(vals[0]), "big")] = dest.decode("utf-16-be")
                except (ValueError, IndexError, OverflowError):
                    continue

    widths = sorted({len(k) for k in cmap if k}, reverse=True)

    def decode(t):
        if t.startswith(b"<"):
            data = unhex(t[1:-1])
        else:
            data = re.sub(
                rb"\\([0-7]{1,3}|.)",
                lambda m: (
                    bytes([int(m[1], 8) % 256])
                    if m[1][:1] in b"01234567"
                    else {b"n": b"\n", b"t": b"\t"}.get(m[1], m[1])
                ),
                t[1:-1],
            )
        if not cmap:
            return data.decode("utf-16" if data.startswith(b"\xfe\xff") else "cp1252", "replace")
        out, pos = [], 0
        while pos < len(data):
            width = next((w for w in widths if data[pos : pos + w] in cmap), 1)
            token = data[pos : pos + width]
            out.append(cmap.get(token, token.decode("cp1252", "replace")))
            pos += width
        return "".join(out)

    atom = rb"\((?:\\.|[^()\\])*\)|<[0-9a-fA-F\s]+>"
    pages = []
    for stream in streams:
        lines = []
        for block in re.findall(rb"\bBT\b(.*?)\bET\b", stream, re.S):
            for arg in re.findall(rb"(" + atom + rb"|\[.*?\])\s*(?:Tj|TJ|'|\x22)", block, re.S):
                lines.append("".join(decode(t) for t in re.findall(atom, arg, re.S)))
        if lines:
            pages.append("\n".join(lines))
    return "\f".join(pages)
