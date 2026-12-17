"""Inventory real files first. Keep source identity distinct from screening units."""

import csv
import io
import json
import re

from common import (
    ABSTRACT_LABEL,
    ROOT,
    SUMMARY_FIELD,
    body_structure,
    contract,
    dumps,
    extract,
    fingerprint,
    is_case_id_allowed,
    issues,
    normalize,
    obj,
    oneline,
    parser,
    read,
    run,
    segments,
    seq,
    set_status,
    sha,
    unique,
    update_diagnostics,
    write,
)

from screening_and_appraisal import choose, normalize_tool

FIXTURE_KEYS = {
    "reviewer_opinions", "reviewer_opinions_file", "reviewer_opinions_path",
    "disagreements", "disagreement_file", "reviewer_disagreements", "review_fixtures",
    "reviewer_files", "input_fixtures",
}

SUPPORTED = ".pdf .md .txt .json .jsonl .yaml .yml .csv .tsv .html .xml .bib .ris .rst .tex".split()


def material_path(row):
    name = next(
        (row[k] for k in ("path", "file", "file_path", "filename", "source_path") if row.get(k)), ""
    )
    return str(name).removeprefix("/input/").removeprefix("./")


def project_early(fields, schema):
    if schema.get("additionalProperties") is not False:
        return fields
    props = schema.get("properties") or {}
    return {
        k: v
        for k, v in fields.items()
        if k in props or (k == "case_id" and is_case_id_allowed(schema))
    }


def protocol_skeleton(question, source_ids, record_ids):
    strategy = dict(
        database="", fields="", query_string="", boolean_blocks=[], time_window="",
        languages="", executed=False, hits=None, execution_note="",
    )
    clause = dict(dimension="", rule="", operational_test="")
    return {
        "_skeleton_guide": {
            "fill": "Copy to $W/review_protocol.json and fill every empty slot with real judgments; keep prospective executed=false and hits=null.",
            "source_ids": list(source_ids),
            "record_ids": list(record_ids),
            "frameworks": ["PICO", "SPIDER", "PCC", "PEO", "CUSTOM"],
        },
        "question": question,
        "question_decomposition": {"framework": "", "elements": {}},
        "prospective_protocol": [dict(strategy, strategy_id="DB01"), dict(strategy, strategy_id="DB02")],
        "eligibility_criteria": {
            "criteria_version": "",
            "inclusion_clauses": [dict(clause, id="I1")],
            "exclusion_clauses": [dict(clause, id="E1", priority="")],
            "precedence_and_conflict_rules": "",
            "criteria_changelog": [],
        },
        "local_search_subquestions": [
            dict(id="Q01", question="", target="", depends_on=[], queries=[], stop="", sources=[])
        ],
    }


def screening_skeleton_row(rid):
    return {
        "record_id": rid,
        "screening_mode": "dual_perspective_agent",
        "r1_decision": "", "r1_clauses": [], "r1_reason": "", "r1_anchor": "", "r1_quote": "",
        "r1_end_anchor": "", "duplicate_of": "",
        "r2_status": "", "r2_decision": "", "r2_clauses": [], "r2_reason": "",
        "r2_anchor": "", "r2_quote": "",
        "adjudicator_decision": "", "adjudication_rationale": "",
        "primary_exclusion": "", "override_rationale": "",
        "reviewer_a": {"perspective": "recall_sensitive", "decision": "", "clause_id": "", "note": ""},
        "reviewer_b": {"perspective": "precision_strict", "decision": "", "clause_id": "", "note": ""},
    }


def evidence_skeleton(records, fixtures=(), conflicts=()):
    record_map = []
    for r in records:
        meta = obj(r.get("metadata"))
        design = meta.get("design") or meta.get("type") or ""
        record_map.append(
            dict(
                record_id=r["record_id"],
                source_id=r.get("source_id", ""),
                study_cluster_id=r.get("study_cluster_id", ""),
                availability=r.get("availability", ""),
                suggested_appraisal_scale=choose(design, None)[0],
            )
        )
    return {
        "_skeleton_guide": {
            "fill": "Copy to $W/review_evidence.json (or fill evidence.part-*.json then --merge-parts); every included record needs one quality appraisal; criteria_sha256 is auto-synced after protocol validation.",
            "record_map": record_map,
            "fixture_records": sorted(
                {str(f.get("record_id")) for fx in fixtures for f in seq(fx.get("opinions")) if isinstance(f, dict)}
            ),
            "metadata_conflicts": list(conflicts),
            "enums": {
                "r1_decision": ["advance_to_fulltext", "uncertain_r1", "exclude_r1", "duplicate_r1"],
                "r2_decision": ["include", "exclude_r2", "duplicate_r2", "fulltext_unavailable", "uncertain_r2"],
                "r2_status": ["assessed", "fulltext_unavailable", "not_applicable_abstract_only"],
                "quality": ["high", "moderate", "low"],
            },
        },
        "criteria_version": "",
        "criteria_sha256": "",
        "screening": [screening_skeleton_row(r["record_id"]) for r in records],
        "quality_appraisals": [],
        "sensitivity_analysis": {
            "direction_robust": None, "retained_records": [], "excluded_low_quality_records": [],
            "downgraded_claims": [], "impact_summary": "",
        },
        "claims": [
            dict(id="C01", subquestion="", text="", kind="", strength="", rationale="",
                 boundary="", quality_impact="", citations=[])
        ],
        "conflicts": [],
        "gaps": [],
        "uncertainty": [],
        "change_records": [],
        "contract_values": {},
    }


def write_skeletons(work, question, records, sources, fixtures=(), conflicts=(), refresh=False):
    written = []
    protocol_path = work / "review_protocol_skeleton.json"
    evidence_path = work / "review_evidence_skeleton.json"
    record_ids = [r["record_id"] for r in records]
    if refresh or not protocol_path.exists():
        write(protocol_path, protocol_skeleton(question, list(sources), record_ids))
    written.append(str(protocol_path))
    if refresh or not evidence_path.exists():
        write(evidence_path, evidence_skeleton(records, fixtures, conflicts))
    written.append(str(evidence_path))
    parts = sorted(work.glob("evidence.part-*.json"))
    if len(records) > 25:
        chunks = [record_ids[i : i + 20] for i in range(0, len(record_ids), 20)]
        for n, chunk in enumerate(chunks, 1):
            path = work / f"evidence.part-{n:02d}.json"
            if refresh or not path.exists():
                write(path, {
                    "_skeleton_guide": {"fill": "Fill screening rows, then run screening_and_appraisal.py --merge-parts."},
                    "screening": [screening_skeleton_row(rid) for rid in chunk],
                })
            written.append(str(path))
        for path in parts[len(chunks):]:
            path.unlink()
    else:
        for path in parts:
            path.unlink()
    return written


def bootstrap(a, log):
    """Write the full safety net before deciding the exit code."""
    root = a.input
    errors, notes = [], []
    case, case_status = {}, "ok"
    try:
        raw = read(root / "case.json")
        if raw is None:
            case_status = "missing"
            errors.append("case.json missing")
        elif not isinstance(raw, dict):
            case_status = "invalid"
            errors.append("case.json is not a JSON object")
        else:
            case = raw
    except (OSError, ValueError) as exc:
        case_status = "corrupt"
        errors.append("case.json unreadable: " + str(exc))
    cid = str(case.get("case_id", case.get("id", root.name)))
    try:
        schema = contract(
            case.get("output_contract") or read(ROOT / "schemas/result_fallback.schema.json"), notes
        )
    except (OSError, ValueError, TypeError, KeyError):
        schema = {}
        errors.append("Fallback schema unreadable")
    task = root / "task.md"
    task_text, task_status = "", "missing"
    if task.is_file():
        try:
            task_text = task.read_text(encoding="utf-8", errors="replace")
            task_status = "ok"
        except OSError as exc:
            task_status = "unreadable"
            notes.append("task.md unreadable: " + str(exc))
    question = ""
    for key in ("question", "research_question"):
        if isinstance(case.get(key), str) and case[key].strip():
            question = case[key].strip()
            break
    declared = inventory(
        case,
        {"sources", "materials", "documents", "papers", "files", "studies", "articles", "items", "corpus"},
    )
    entries = inventory(case, {"records", "literature_records", "screening_records"}) or declared
    records = []
    for i, row in enumerate(entries, 1):
        rid = str(row.get("record_id") or row.get("id") or row.get("_key") or f"R{i:02d}")
        sid = str(
            row.get("source_id") or row.get("_key") or row.get("id")
            or (material_path(row) or rid).rsplit("/", 1)[-1].rsplit(".", 1)[0]
        )
        records.append(
            dict(record_id=rid, source_id=sid, metadata=row,
                 study_cluster_id=row.get("study_cluster_id", ""), availability=row.get("availability", ""))
        )
    early = dict(case_id=cid, sources=[], uncertainty=["Bootstrap pending"], change_records=["Bootstrap"])
    set_status(early, schema, partial=True)
    target = a.output / "result.json"
    if not target.exists():
        write(target, project_early(early, schema))
    props = obj(schema.get("properties"))
    closed = schema.get("additionalProperties") is False
    stage = "bootstrap_error" if errors else "bootstrap"
    update_diagnostics(
        a.work, stage,
        case_id=cid,
        case_json_status=case_status,
        task_md_status=task_status,
        sources_count=len(declared),
        records_count=len(records),
        strict_contract_omitted_case_id=bool(closed and props and "case_id" not in props),
        strict_contract_omitted_status=bool(closed and "status" not in props),
        blocking_issues=errors,
        advisory_issues=notes,
        next_actions=[
            "Run corpus_digest.py for the full inventory, then fill review_protocol_skeleton.json."
        ],
    )
    skeletons = write_skeletons(a.work, question, records, sorted({r["source_id"] for r in records}))
    return dict(
        case_id=cid,
        stage=stage,
        case_json_status=case_status,
        task_md_status=task_status,
        task_excerpt=oneline(task_text, 400),
        output_contract_summary={
            "closed": closed,
            "required": seq(schema.get("required"))[:20],
            "properties": list(props)[:20],
        },
        declared_sources_count=len(declared),
        declared_records_count=len(records),
        skeletons=skeletons,
        next_step="python3 -B \"$S/scripts/corpus_digest.py\" --input \"$I\" --work \"$W\" --output \"$O\" --max-chars 3500",
        **issues(errors, notes),
    ), 2 if errors else 0


def inventory(case, names):
    found = []
    skip = {
        "rubric",
        "criteria",
        "weights",
        "output_contract",
        "eligibility_criteria",
        *FIXTURE_KEYS,
    }

    def walk(v, active=False, key=None):
        if isinstance(v, list):
            for item in v:
                walk(item, active)
        elif isinstance(v, dict):
            if (
                active
                and not (
                    set(v)
                    & {
                        "entries",
                        "declared",
                        "records",
                        "documents",
                        "papers",
                        "sources",
                        "items",
                        "files",
                        "materials",
                        "studies",
                        "articles",
                    }
                )
                and set(v)
                & set(
                    "path file file_path filename source_path title record_id abstract full_text content text source_id".split()
                )
                and not any(k in v for k in names)
            ):
                found.append(dict(v, _key=key) if key else v)
                return
            for k, x in v.items():
                if k not in skip and not (k == "declared" and v.get("entries")):
                    walk(x, active or k in names, k if active and k not in names else None)
        elif active and isinstance(v, str) and any(v.lower().endswith(ext) for ext in SUPPORTED):
            found.append(dict(path=v, _key=key))

    walk(case)
    return found


def metadata(rows):
    head = "\n".join(x["text"].strip("# ") for x in rows if not x["in_references"])

    def labels(keys, pattern):
        return unique(
            re.findall(r"(?im)^\s*(?:" + keys + r")\s*[:=：]\s*[{\x22]?(" + pattern + r")", head)
        )

    return dict(
        years=labels("year|published|年份|出版年", r"(?:19|20)\d{2}"),
        dois=labels("doi", r"10\.\d{4,9}/[-._;()/:\w]+"),
        types=labels("type|study type|design|类型", r"[^\n,}]+"),
        titles=labels("title|标题", r"[^\n}]+"),
    )


def cluster(records, sources):
    # Union on manifest study, identical source, DOI and normalized title.
    parent, seen = {}, {}

    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, r in enumerate(records):
        parent[i] = i
        m, src = r["metadata"], sources.get(r["source_id"], {})
        if r.get("record_span"):
            src = {"sha256": r["row_sha256"]}
        title = str((src.get("titles") or [m.get("title") or ""])[0])
        doi = str((src.get("dois") or [m.get("doi") or ""])[0])
        keys = {
            "study": m.get("study_cluster_id") or m.get("study_id"),
            "source": src.get("sha256"),
            "doi": re.sub(r"^https?://(dx\.)?doi.org/", "", doi.lower()),
            "title": re.sub(r"\W|preprint|versionofrecord", "", normalize(title).lower()),
        }
        r["cluster_links"] = []
        for k, v in keys.items():
            if v:
                j = seen.setdefault((k, str(v)), i)
                if j != i:
                    parent[root(i)] = root(j)
                    r["cluster_links"].append([k, records[j]["record_id"]])
    ids = {}
    for i, r in enumerate(records):
        if r["metadata"].get("study_cluster_id"):
            ids[root(i)] = str(r["metadata"]["study_cluster_id"])
    for i, r in enumerate(records):
        r["study_cluster_id"] = ids.setdefault(root(i), "ST_" + records[root(i)]["record_id"])


def tabular_records(source):
    """Split unambiguous bibliographic exports without treating data tables as papers."""
    path = source["path"].lower()
    lines = source["segments"]
    if not lines or not path.endswith((".csv", ".tsv", ".jsonl", ".bib", ".ris")):
        return []
    spans = []
    if path.endswith((".csv", ".tsv")):
        table = csv.DictReader(
            [x["text"] + "\n" for x in lines], delimiter="\t" if path.endswith(".tsv") else ","
        )
        if not {"title", "record_id", "标题", "题名"} & {
            k.strip().lower() for k in table.fieldnames or []
        }:
            return []
        start = table.line_num
        for row in table:
            spans.append((start, table.line_num, {str(k).lower(): v for k, v in row.items()}))
            start = table.line_num
    elif path.endswith(".jsonl"):
        for i, line in enumerate(lines):
            try:
                row = json.loads(line["text"])
            except ValueError:
                return []
            if not isinstance(row, dict):
                return []
            row = {k.strip().lower(): v for k, v in row.items()}
            if not set(row) & {"record_id", "title", "abstract", "doi"}:
                return []
            spans.append((i, i + 1, row))
    else:
        starts = [
            i for i, x in enumerate(lines) if re.match(r"(?i)^\s*(?:@\w+\s*[{(]|TY\s*-)", "" + x["text"])
        ]
        for i, j in zip(starts, starts[1:] + [len(lines)]):
            label = metadata(lines[i:j])
            row = {k[:-1]: v[0] for k, v in label.items() if v}
            for x in lines[i:j]:
                hit = re.match(r"^(TI|AB|DO)\s*-\s*(.+)", x["text"])
                if hit:
                    row[{"TI": "title", "AB": "abstract", "DO": "doi"}[hit[1]]] = hit[2]
                if re.match(r"(?i)^\s*abstract\s*=", x["text"]):
                    row["abstract"] = x["text"]
            spans.append((i, j, row))
    return spans


def opinions(body, name):
    if name.lower().endswith((".csv", ".tsv")):
        return list(csv.DictReader(io.StringIO(body), delimiter="\t" if name.lower().endswith(".tsv") else ","))
    try:
        raw = json.loads(body)
        if isinstance(raw, dict):
            if {k.strip().lower() for k in raw} & {"title", "abstract", "doi", "标题", "题名", "摘要"}:
                return [raw]
            return next(
                (
                    raw[k]
                    for k in ("opinions", "disagreements", "records", "reviews")
                    if isinstance(raw.get(k), list)
                ),
                [raw],
            )
        return seq(raw)
    except ValueError:
        return []


def review_table(items):
    def is_vote(row):
        keys = set(row)
        return (
            not keys.intersection({"title", "abstract", "doi", "标题", "题名", "摘要"})
            and ({"reviewer_a", "reviewer_b"} <= keys
                 or "record_id" in keys and bool(keys & {"reviewer", "decision", "adjudicator"}))
        )

    return bool(items) and all(is_vote(row) for row in items)


def _body_volume(lines, abstract, first, require_pages):
    """Count prose outside summary fields. Segment anchors preserve PDF form feeds."""
    summary = normalize(abstract) if isinstance(abstract, str) else ""
    pages = set()
    size = paragraphs = 0
    wrapped = False
    for i, line in enumerate(lines):
        value = line["text"].strip()
        if ABSTRACT_LABEL.match(value) or SUMMARY_FIELD.match(value):
            # Lines between abstract fields belong to the preceding field.
            if first is None or i < first:
                pages.clear()
                size = paragraphs = 0
            wrapped = value.strip("*# ").endswith((":", "："))
            continue
        if wrapped:
            wrapped = False
            continue
        if len(value) < 25 or (summary and normalize(value) in summary):
            continue
        size += len(value)
        paragraphs += 1
        pages.add(line.get("anchor", "").rpartition(":l")[0])
    return (size >= 1600 and paragraphs >= 2
            and (len(pages) >= 2 or not require_pages))


def availability(source, row, notes):
    declared = row.get("availability") or row.get("fulltext_status")
    for key in ("abstract_only", "metadata_only"):
        if row.get(key) is True:
            declared = key
            break
    lines = [x for x in source["segments"] if not x["in_references"]]
    text = "\n".join(x["text"] for x in lines)
    if source["backend"] == "embedded" and not any(row.get(k) for k in ("full_text", "text", "content")):
        return declared or ("abstract_only" if row.get("abstract") else "metadata_only")
    first, full, substantial = body_structure(lines)
    has_abstract = row.get("abstract") or any(ABSTRACT_LABEL.match(x["text"]) for x in lines)
    if (not substantial and (declared == "abstract_only" or (not declared and has_abstract))
            and len(text) >= 1600 and not source["path"].lower().endswith((".ris", ".bib", ".json", ".jsonl"))):
        # Volume alone can overturn an explicit label only with multiple prose pages.
        substantial = _body_volume(lines, row.get("abstract"), first, bool(declared) or len(text) < 4000)
    if declared in ("abstract_only", "metadata_only") and substantial:
        notes.append(f"{source['source_id']}: {declared} corrected to fulltext from substantial body sections")
        return "fulltext"
    if declared:
        return declared
    if row.get("full_text") or full or substantial:
        return "fulltext"
    if has_abstract:
        return "abstract_only"
    if source["path"].lower().endswith((".ris", ".bib")):
        return "metadata_only"
    if source["path"].lower().endswith(".json"):
        try:
            raw = json.loads(text)
        except ValueError:
            raw = None
        if isinstance(raw, dict):
            fields = {k.lower(): v for k, v in raw.items()}
            if fields.get("abstract") and not fields.get("full_text"):
                return "abstract_only"
            if set(fields) & {"title", "doi"} and not set(fields) & {"content", "text", "full_text"}:
                return "metadata_only"
    if lines and all(re.match(
        r"(?i)^[#*\s]*(?:title|authors?|doi|year|published|type|journal|标题|作者|年份)\s*[:：=]", x["text"]
    ) for x in lines):
        return "metadata_only"
    if len(text) < 1600 and (first is not None or re.search(
        r"(?im)^[#*\s]*(?:methods|results|background|conclusions?|方法|结果)\s*[:：]", text
    )):
        return "abstract_only"
    return "fulltext" if text else "unavailable"


def appraisal_directive(case, task_text, notes):
    chosen = case.get("appraisal_tool") or case.get("appraisal_scale") or case.get("quality_scale")
    if not chosen:
        directives = [
            line for line in task_text.splitlines()
            if re.search(r"(?i)(?:appraisal[ _](?:tool|scale)|指定量表|评价量表|质量量表)\s*[:：]"
                         r"|\b(?:use|apply|avoid)\b|采用|使用|指定|勿|不适用", line)
        ]
        chosen = "\n".join(directives)
    return normalize_tool(chosen, notes)


def input_files(root):
    return sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if not path.is_symlink()
        and path.is_file()
        and not path.name.startswith(".")
        and path.suffix.lower() in SUPPORTED
    )


def main(a, log):
    if a.bootstrap:
        return bootstrap(a, log)
    root = a.input.resolve()
    case = read(root / "case.json", {})
    cid = case.get("case_id", case.get("id", root.name))
    notes, errors, sources, records, conflicts = [], [], {}, [], []
    fixtures = []
    schema = contract(
        case.get("output_contract") or read(ROOT / "schemas/result_fallback.schema.json"), notes
    )
    task = root / "task.md"
    task_text = task.read_text(encoding="utf-8", errors="replace") if task.is_file() else ""
    chosen = appraisal_directive(case, task_text, notes)

    def early_fields(obj):
        if schema.get("additionalProperties") is not False:
            return obj
        return project_early(obj, schema)

    early = dict(
        case_id=cid, sources=[], uncertainty=["Inventory pending"], change_records=["Started inventory"]
    )
    set_status(early, schema, partial=True)
    target = a.output / "result.json"
    if not target.exists():
        write(target, early_fields(early))
    declared = inventory(
        case,
        {
            "sources",
            "materials",
            "documents",
            "papers",
            "files",
            "studies",
            "articles",
            "items",
            "corpus",
        },
    )
    entries = inventory(case, {"records", "literature_records", "screening_records"})

    fixture_paths, inline = set(), []
    for key in sorted(FIXTURE_KEYS):
        value = case.get(key)
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str):
                fixture_paths.add(material_path({"path": item}))
            elif isinstance(item, dict):
                if material_path(item):
                    fixture_paths.add(material_path(item))
                else:
                    inline.extend(opinions(dumps(item), "case.json"))

    paths = {}
    for row in declared + entries:
        name = material_path(row)
        if name:
            paths.setdefault(name, row)

    def add(sid, name, body, backend, digest):
        sid = re.sub(r"[^\w.-]", "_", str(sid))
        if sid in sources:
            original = sid
            base = f"{sid}_{digest[:8]}"
            sid = base
            suffix = 2
            while sid in sources:
                sid = f"{base}_{suffix}"
                suffix += 1
            notes.append(f"Ambiguous source ID {original} for {name}, assigned {sid}")
        rows = list(segments(sid, body))
        if not rows:
            errors.append(f"{name}: material unavailable or unreadable")
        sources[sid] = dict(
            source_id=sid, path=name, backend=backend, sha256=digest, segments=rows, **metadata(rows)
        )
        return sid

    for path in sorted(root.rglob("*")):
        name = str(path.relative_to(root))
        if name in ("case.json", "task.md") or path.is_dir():
            continue
        if path.is_symlink() or root not in path.resolve().parents:
            notes.append("Skipped link " + name)
            continue
        if path.suffix.lower() not in SUPPORTED or path.name.startswith("."):
            (errors if name in paths else notes).append("Skipped attachment " + name)
            continue
        row = paths.get(name, paths.get(path.name, {}))
        sid = row.get("source_id") or row.get("_key") or row.get("id") or path.stem
        digest = ""
        try:
            digest = sha(path.read_bytes())
            body, backend = extract(path, log, a.stdlib_only)
            explicit = row.get("source_role") == "input_fixture" or name in fixture_paths
            items = []
            if explicit or path.suffix.lower() in (".json", ".csv", ".tsv"):
                items = [
                    {str(k).strip().lower(): v for k, v in item.items()}
                    for item in opinions(body, name) if isinstance(item, dict)
                ]
            if explicit or review_table(items):
                fixture = dict(
                    source_role="input_fixture",
                    path=name,
                    sha256=digest,
                    opinions=items,
                )
                fixtures.append(fixture)
                if not fixture["opinions"]:
                    errors.append("Unmapped review fixture " + name)
                continue
            if backend in ("gb18030", "cp1252"):
                notes.append(name + ": decoded " + backend + ", visually verify")
        except (OSError, ValueError) as exc:
            errors.append(f"{name}: {exc}")
            body, backend = "", "failed"
        add(sid, name, body, backend, digest)

    for group in (declared, entries):
        group[:] = [r for r in group if material_path(r) not in {f["path"] for f in fixtures}]
    if inline:
        fixtures.append(
            dict(
                source_role="input_fixture",
                path="case.json",
                sha256=sha((root / "case.json").read_bytes()),
                opinions=inline,
            )
        )
    paths_by_name = {src["path"]: sid for sid, src in sources.items()}

    def resolve(row):
        sid = str(row.get("source_id") or row.get("source") or row.get("_key") or row.get("id") or "")
        name = material_path(row)
        if name in paths_by_name:
            return paths_by_name[name]
        if sid in sources:
            return sid
        candidates = [
            k for k, src in sources.items() if name and name in (src["path"], src["path"].split("/")[-1])
        ]
        return candidates[0] if len(candidates) == 1 else sid

    embedded = {}
    for i, row in enumerate(declared + entries, 1):
        sid = resolve(row) or row.get("record_id") or f"embedded{i}"
        body = (
            row.get("full_text")
            or row.get("text")
            or row.get("content")
            or row.get("abstract")
            or (row.get("title") if not material_path(row) else None)
        )
        if body and sid not in sources:
            embedded[id(row)] = add(
                sid, "case.json#" + str(sid), str(body), "embedded", fingerprint(row)
            )
        elif row in declared and sid not in sources and not body:
            errors.append("Missing declared material " + str(sid))

    # In a single-list manifest each declaration is also a screening record.
    source_labels = {resolve(r): r for r in declared}
    entries = entries or declared
    for i, row in enumerate(entries, 1):
        sid = embedded.get(id(row)) or resolve(row)
        rid = str(row.get("record_id") or row.get("id") or row.get("_key") or f"R{i:02d}")
        records.append(dict(record_id=rid, source_id=sid, metadata=row))
        if sid not in sources:
            errors.append(f"{rid}: unresolved source {sid}")
            continue
        source = sources[sid]
        labels = {**source_labels.get(sid, {}), **row}
        records[-1]["availability"] = availability(source, labels, notes)
        for field in ("year", "doi", "type"):
            values = source[field + "s"]
            label = row.get(field)
            if label and values and str(label).lower() not in [v.lower() for v in values]:
                conflicts.append(dict(record_id=rid, field=field, label=label, body_candidates=values))
    seen = {r["source_id"] for r in records}
    for sid in sources.keys():
        if sid not in seen:
            src = sources[sid]
            kind = availability(src, source_labels.get(sid, {}), notes)
            records.append(dict(record_id="R_" + sid, source_id=sid, metadata={}, availability=kind))
    expanded = []
    for r in records:
        sid = r["source_id"]
        src = sources.get(sid, {})
        if (
            not src
            or r["metadata"].get("record_id")
            or entries
            and r["metadata"]
            and r["metadata"] not in declared
        ):
            expanded.append(r)
            continue
        spans = tabular_records(src)
        if not spans:
            expanded.append(r)
            continue
        for n, (lo, hi, m) in enumerate(spans, 1):
            body = src["segments"][lo:hi]
            rid = m.get("record_id") or (
                r["record_id"] if len(spans) == 1 else r["record_id"] + "_" + str(n)
            )
            kind = (
                "fulltext"
                if m.get("full_text")
                else "abstract_only"
                if m.get("abstract") or m.get("摘要")
                else "metadata_only"
            )
            expanded.append(
                dict(
                    record_id=str(rid),
                    source_id=sid,
                    metadata=m,
                    availability=kind,
                    record_span=[lo, hi],
                    row_sha256=fingerprint([x["text"] for x in body]),
                )
            )
    records = expanded
    cluster(records, sources)
    if not sources:
        errors.append("No source material")
    if len({r["record_id"] for r in records}) != len(records):
        errors.append("Duplicate record IDs")
    notes.extend("Verify metadata against body: " + str(x) for x in conflicts)
    task = root / "task.md"
    data = dict(
        case_id=cid,
        input_files=input_files(root),
        case_sha256=sha((root / "case.json").read_bytes()),
        input_fixtures=fixtures,
        appraisal_tool=chosen,
        schema=schema,
        sources=sources,
        task_sha256=sha(task.read_bytes()) if task.is_file() else None,
        records=records,
        conflicts=conflicts,
        **issues(errors, notes),
    )
    write(a.work / "corpus_digest.json", data)
    summary = [
        f"# {cid} · {len(sources)} sources / {len(records)} records",
        *[
            f"- {k} {v['path']} ({len(v['segments'])} lines) {v['years']} {v['dois']}"
            for k, v in sources.items()
        ],
        *[
            r["record_id"]
            + " → "
            + r["source_id"]
            + " · "
            + r["study_cluster_id"]
            + " · "
            + str(r.get("availability"))
            for r in records
        ],
        "## Fixtures",
        dumps(fixtures),
        "## Excerpts",
        *[
            x["anchor"] + " " + x["text"][:240]
            for src in sources.values()
            for x in [z for z in src["segments"] if not z["in_references"]][:6]
        ],
        "## Blocking",
        *errors,
        "## Review",
        *notes,
        "## Contract",
        dumps(schema),
    ]
    write(a.work / "corpus_summary.md", "\n".join(summary) + "\n")
    question = ""
    for key in ("question", "research_question"):
        if isinstance(case.get(key), str) and case[key].strip():
            question = case[key].strip()
            break
    write_skeletons(
        a.work, question, records, sources, fixtures, conflicts, refresh=a.emit_skeleton
    )
    props = obj(schema.get("properties"))
    closed = schema.get("additionalProperties") is False
    update_diagnostics(
        a.work, "digest",
        case_id=cid,
        case_json_status="ok",
        task_md_status="ok" if task.is_file() else "missing",
        sources_count=len(sources),
        records_count=len(records),
        strict_contract_omitted_case_id=bool(closed and props and "case_id" not in props),
        strict_contract_omitted_status=bool(closed and "status" not in props),
        blocking_issues=errors,
        advisory_issues=notes,
        next_actions=["Fill review_protocol_skeleton.json and save as $W/review_protocol.json."],
    )
    if read(target) == early_fields(early):
        early.update(
            sources=list(sources),
            uncertainty=errors + notes + ["Synthesis pending"],
            change_records=["Inventory complete"],
            **issues(errors, notes),
        )
        write(target, early_fields(early))
    return dict(
        sources=len(sources), records=len(records), digest=fingerprint(data), **issues(errors, notes)
    ), 2 if errors else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--stdlib-only", action="store_true")
    p.add_argument("--bootstrap", action="store_true")
    p.add_argument("--emit-skeleton", action="store_true")
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
