"""Return exact reading-order segments with stable anchors and monotonic paging."""

import re
import shlex

from common import dumps, fingerprint, issues, parser, read, run


def select(data, search="", regex=False, sources=None, refs=False):
    matcher = re.compile(search if regex else re.escape(search), re.I)
    return [
        dict(row, source_id=k)
        for k, src in data["sources"].items()
        if sources is None or k in sources
        for row in src["segments"]
        if (refs or not row["in_references"]) and matcher.search(row["text"])
    ]


def char_page(a, text, mode, flag):
    """Character paging that always advances while off < len(text)."""
    off = max(0, a.offset)
    total = len(text)
    budget = max(120, a.max_chars - 320) if a.max_chars > 0 else total
    raw_slice = text[off : off + budget]
    if off + len(raw_slice) < total:
        break_at = raw_slice.rfind("\n")
        if break_at >= len(raw_slice) // 2:
            raw_slice = raw_slice[: break_at + 1]
    taken = max(1, len(raw_slice)) if off < total else 0
    chunk = text[off : off + taken]

    def payload(body, size):
        more = off + size < total
        out = dict(
            mode=mode,
            offset=off,
            total_chars=total,
            text=body,
            has_more=more,
            next_offset=off + size,
        )
        if more:
            out["next_cmd"] = (
                f'python3 -B "$S/scripts/inspect_corpus.py" --work "$W" {flag} '
                f"--offset {off + size} --max-chars {a.max_chars}"
            )
        return out

    out = payload(chunk, taken)
    if a.max_chars > 0:
        while len(dumps(out)) > a.max_chars and taken > 1:
            taken = max(1, taken * 3 // 4)
            out = payload(text[off : off + taken], taken)
        if len(dumps(out)) > a.max_chars:
            out.pop("next_cmd", None)
    return out


def _slice_item(item, coff, max_chars, envelope):
    field, text = None, dumps(item)
    if isinstance(item, dict):
        best = None
        for key, value in item.items():
            size = (
                len(value)
                if isinstance(value, str)
                else len(dumps(value))
                if isinstance(value, (list, dict))
                else 0
            )
            if size and (best is None or size > best[0]):
                best = (size, key)
        if best is not None:
            field = best[1]
            text = item[field] if isinstance(item[field], str) else dumps(item[field])
    shell = dict(item) if isinstance(item, dict) else {}
    key = field if field is not None else "text"
    shell[key] = ""
    remaining = max(0, len(text) - coff)
    overhead = len(dumps(envelope([shell], True, 0, coff + 1, True)))
    floor = min(80, remaining)
    taken = min(remaining, max(floor, max_chars - overhead - 24))
    shell[key] = text[coff : coff + taken]
    while taken > floor and len(dumps(envelope([shell], True, 0, coff + taken, True))) > max_chars:
        taken = max(floor, taken * 3 // 4)
        shell[key] = text[coff : coff + taken]
    return shell, taken, coff + taken < len(text)


def item_page(a, items, mode, flag, base=None):
    """Entry paging measuring the full envelope before fixing next offsets."""
    off = max(0, a.offset)
    coff = max(0, a.char_offset)
    total = len(items)
    limit = max(1, a.limit)

    def envelope(kept, more, next_offset, next_char_offset, truncated=False):
        out = dict(base or {})
        out.update(
            mode=mode,
            total=total,
            offset=off,
            char_offset=coff,
            matches=kept,
            has_more=more,
            next_offset=next_offset,
            next_char_offset=next_char_offset,
        )
        if truncated:
            out["item_truncated"] = True
        if more:
            out["next_cmd"] = (
                f'python3 -B "$S/scripts/inspect_corpus.py" --work "$W" {flag} '
                f"--offset {next_offset} --char-offset {next_char_offset} --max-chars {a.max_chars}"
                + (f" --limit {a.limit}" if a.limit != 60 else "")
            )
        if a.max_chars > 0 and len(dumps(out)) > a.max_chars:
            out.pop("next_cmd", None)
        return out

    if a.max_chars <= 0:
        kept = items[off : off + limit]
        return envelope(kept, off + len(kept) < total, off + len(kept), 0)
    kept, idx = [], off
    if coff == 0:
        while idx < total and len(kept) < limit:
            candidate = kept + [items[idx]]
            if len(dumps(envelope(candidate, True, idx + 1, 0))) <= a.max_chars:
                kept, idx = candidate, idx + 1
            else:
                break
    if kept:
        return envelope(kept, idx < total, idx, 0)
    if off >= total:
        return envelope([], False, off, 0)
    sliced, taken, remaining = _slice_item(items[off], coff, a.max_chars, envelope)
    if remaining:
        return envelope([sliced], True, off, coff + taken, True)
    return envelope([sliced], off + 1 < total, off + 1, 0, True)


def main(a, log):
    if a.summary or a.case:
        path = a.work / "corpus_summary.md" if a.summary else a.input / "case.json"
        if not path.is_file():
            return issues([f"Missing {path.name}; run corpus_digest.py first"]), 2
        text = path.read_text(encoding="utf-8", errors="replace")
        flag = "--summary" if a.summary else "--case"
        return char_page(a, text, "summary" if a.summary else "case", flag), 0
    data = read(a.work / "corpus_digest.json")
    if a.fixtures:
        return item_page(a, data["input_fixtures"], "fixtures", "--fixtures"), 0
    if a.conflicts:
        return item_page(a, data["conflicts"], "conflicts", "--conflicts"), 0
    ids = set(data["sources"])
    if a.source:
        ids &= set(a.source)
    if a.record:
        ids &= {r["source_id"] for r in data["records"] if r["record_id"] in a.record}
    if a.cluster:
        ids &= {r["source_id"] for r in data["records"] if r["study_cluster_id"] in a.cluster}
    if a.subquestion:
        plan = read(a.work / "protocol.json")
        ids &= set(plan["hits"][a.subquestion])
    rows = select(data, a.search, a.regex, ids, a.references)
    if a.record or a.cluster:
        allowed = set()
        for r in data["records"]:
            if (a.record and r["record_id"] not in a.record) or (
                a.cluster and r["study_cluster_id"] not in a.cluster
            ):
                continue
            source = data["sources"].get(r["source_id"], {}).get("segments") or []
            lo, hi = r.get("record_span") or (0, len(source))
            allowed.update(x["anchor"] for x in source[lo:hi])
        rows = [r for r in rows if r["anchor"] in allowed]
    parts = ["--search", shlex.quote(a.search or "")]
    for name, values in (("source", a.source), ("record", a.record), ("cluster", a.cluster)):
        for value in values or []:
            parts.extend(["--" + name, shlex.quote(value)])
    if a.regex:
        parts.append("--regex")
    if a.references:
        parts.append("--references")
    if a.subquestion:
        parts.extend(["--subquestion", shlex.quote(a.subquestion)])
    flag = " ".join(parts)
    return item_page(a, rows, "matches", flag, base=dict(digest=fingerprint(data))), 0


if __name__ == "__main__":
    p = parser(__doc__)
    for key in ("source", "record", "cluster"):
        p.add_argument("--" + key, action="append")
    for key in ("regex", "references", "conflicts", "fixtures", "summary", "case"):
        p.add_argument("--" + key, action="store_true")
    p.add_argument("--subquestion")
    p.add_argument("--search", default="")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--char-offset", type=int, default=0)
    p.add_argument("--limit", type=int, default=60)
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
