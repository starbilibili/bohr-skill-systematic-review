"""Build a full candidate, export editable artifacts and publish pending review."""

import csv
import io
import json
import re
from collections import Counter

from common import (
    ANCHOR,
    compact,
    downgrade,
    fingerprint,
    is_case_id_allowed,
    issues,
    obj,
    oneline,
    parser,
    read,
    resolve_spec,
    rows,
    run,
    seq,
    set_status,
    unique,
    update_diagnostics,
    validate,
    write,
)
from screening_and_appraisal import claim_line


def cell(v):
    return (
        "" if v is None else json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
    )


def csv_text(rows):
    buf = io.StringIO(newline="")
    fields = unique(k for r in rows for k in r)
    if "record_id" in fields:
        required = (
            "record_id source_id study_cluster_id r1_decision r1_clauses r1_reason r1_anchor r1_quote "
            "r2_status r2_decision r2_clauses r2_reason r2_anchor r2_quote final_decision reviewer_a "
            "reviewer_b disagreement adjudication overall_quality appraisal_tool design population "
            "intervention_or_exposure comparator outcome finding time_window sample_size bias anchor quote linked_claims"
        )
        fields = unique(required.split() + fields)
    writer = csv.DictWriter(buf, fieldnames=fields)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: compact(cell(v).replace("\n", " ")) for k, v in row.items()})
    return buf.getvalue()


def trace_rows(plan, payload):
    return [
        dict(
            id=q.get("id"),
            question=q.get("question"),
            wave=q.get("wave"),
            depends_on=q.get("depends_on") or [],
            target=q.get("target"),
            queries=q.get("queries"),
            hits=plan["hits"].get(str(q.get("id"))),
            stop=q.get("stop"),
            claims=[
                c.get("id") for c in rows(payload.get("claims")) if c.get("subquestion") == q.get("id")
            ],
        )
        for q in plan["local_search_subquestions"]
    ]


def report_anchors(data, audit):
    verified = set(audit["verified_anchors"])
    return {
        x["anchor"] for src in data["sources"].values() for x in src["segments"]
        if not x["in_references"] and x["anchor"] in verified
    }


def linked(body, c):
    own = {r.get("anchor") for r in rows(c.get("citations"))}
    return isinstance(c.get("text"), str) and any(
        f"[{c.get('id')}]" in line and c["text"] in line and own.intersection(ANCHOR.findall(line))
        for line in body.splitlines()
    )


def valid_draft(body, claims, allowed, require_coverage=True):
    known = {str(c.get("id")): c for c in claims}
    covered = set()
    for line in body.splitlines():
        anchors = ANCHOR.findall(line)
        if len(anchors) > 12 or not allowed.issuperset(anchors):
            return False
        for cid in re.findall(r"\[(C\d+)\]", line):
            if cid not in known or not linked(line, known[cid]):
                return False
            covered.add(cid)
    return not require_coverage or covered == set(known)


def table(title, fields, rows):
    def line(values):
        return "| " + " | ".join(cell(v).replace("|", "\\|").replace("\n", " ") for v in values) + " |"

    return ["", "### " + title, line(fields), line(["---"] * len(fields)), *map(line, rows)]


def readable(key, value):
    if key == "question_decomposition":
        decomposition = obj(value)
        elements = obj(decomposition.get("elements")) or {
            k: v for k, v in decomposition.items() if k != "framework"
        }
        body = ", ".join(f"{k}={v}" for k, v in elements.items())
        return (str(decomposition.get("framework") or "PICO") + ": " + body) if body else body
    if key == "boolean_blocks":
        return "; ".join(
            "[{}] {} ({})".format(
                b.get("concept"), "/".join(seq(b.get("synonyms")) + seq(b.get("controlled_terms"))),
                b.get("field_tag"),
            )
            for b in rows(value)
        )
    if key in ("r1_exclusion_reasons", "r2_exclusion_reasons", "quality_profile"):
        return ", ".join(f"{k}:{v}" for k, v in obj(value).items()) or "none"
    if key in ("reviewer_a", "reviewer_b"):
        vote = obj(value)
        return "{}: {} ({})".format(vote.get("perspective"), vote.get("decision"), vote.get("clause_id"))
    if key == "exclusion":
        ref = obj(value)
        return '{} [{}] "{}"'.format(ref.get("record_id"), ref.get("anchor"), ref.get("quote"))
    if key == "queries":
        return "/".join(str(x) for x in seq(value))
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return "/".join(value) if value else "none"
    return value


def render(plan, audit, body, notes):
    p = audit["payload"]
    lines = [
        body,
        "",
        "## Review protocol · 综述方案",
        plan.get("question") or "",
        readable("question_decomposition", plan.get("question_decomposition")),
    ]

    def grid(title, keys, items, humanize=()):
        fields = keys.split()
        lines.extend(
            table(
                title, fields,
                [[readable(k, r.get(k)) if k in humanize else r.get(k) for k in fields] for r in rows(items)],
            )
        )

    grid(
        "Prospective only · 前瞻检索，未执行",
        "strategy_id database fields query_string boolean_blocks time_window languages executed hits execution_note",
        plan.get("prospective_protocol"),
        humanize=("boolean_blocks", "fields", "languages"),
    )
    grid("Local searches · 本地实查", "query scope consumers sources matches", plan["searches"])
    grid("Question coverage · 覆盖", "id wave question queries stop hits claims", trace_rows(plan, p),
         humanize=("queries",))
    c = obj(plan.get("eligibility_criteria"))
    lines.extend(
        [
            "",
            "## Eligibility · " + str(plan["criteria_version"]),
            str(plan["criteria_sha256"]),
            cell(c.get("precedence_and_conflict_rules")),
        ]
    )
    grid(
        "Criteria · 条款",
        "id dimension rule operational_test priority",
        rows(c.get("inclusion_clauses")) + rows(c.get("exclusion_clauses")),
    )
    grid(
        "Amendments · 修订",
        "from_version to_version clause_id change_type reason re_screen_required",
        c.get("criteria_changelog"),
    )
    f = audit["prisma_flow"]
    lines.extend(
        table(
            "PRISMA 2020", ["Stage", "Count / reasons"],
            [[k, readable(k, v) if isinstance(v, dict) else v] for k, v in f.items()],
        )
    )
    values = list(f.values())
    lines += [
        "",
        "\x60\x60\x60mermaid",
        "flowchart TD",
        f'A["Identified {values[0]}"] --> B["Duplicates {values[1]}"]',
        f'A --> C["Screened {values[0] - values[1]}"]',
        f'C --> D["R1 excluded {values[2]}"]',
        f'C --> E["Sought {values[3]}"]',
        f'E --> F["Unavailable {values[4]}"]',
        f'E --> H["Assessed / pending {values[3] - values[4]}"]',
        f'H --> I["Excluded {values[5]} / duplicate {values[6]} / uncertain {values[7]}"]',
        f'H --> J["Records {values[8]} / studies {values[9]}"]',
        "\x60\x60\x60",
    ]
    lines.extend(
        table("Dual screening · 双视角", ["Measure", "Value"], audit["dual_screening_stats"].items())
    )
    grid(
        "Adjudication · 分歧",
        "record_id reviewer_a reviewer_b adjudication adjudication_anchor adjudication_quote",
        [r for r in audit["matrix"] if r["disagreement"]],
        humanize=("reviewer_a", "reviewer_b"),
    )
    grid(
        "Quality · 质量域",
        "record_id appraisal_tool overall_quality domain_id rating justification anchor quote",
        [dict(app, **d) for app in rows(p.get("quality_appraisals")) for d in rows(app.get("domains"))],
    )
    grid(
        "Included comparable evidence · 纳入可比证据",
        "record_id study_cluster_id design population intervention_or_exposure comparator outcome "
        "finding time_window sample_size overall_quality",
        [r for r in audit["matrix"] if r.get("final_decision") == "include"],
    )
    lines.extend(
        table("Sensitivity · 敏感性", ["Measure", "Result"], obj(p.get("sensitivity_analysis")).items())
    )
    grid(
        "Claims · 证据权重",
        "id subquestion kind strength rationale quality_profile quality_impact boundary",
        [
            dict(x, quality_profile=audit["quality_profile"].get(str(x.get("id"))))
            for x in rows(p.get("claims"))
        ],
        humanize=("quality_profile",),
    )
    grid(
        "Citations · 回链",
        "claim record_id anchor end_anchor quote",
        [
            dict(ref, claim=x.get("id"))
            for x in rows(p.get("claims"))
            for ref in rows(x.get("citations"))
        ],
    )
    grid(
        "Conflicts · 冲突",
        "id left right difference explanation adjudication residual",
        p.get("conflicts"),
    )
    if not p.get("conflicts"):
        lines.append(cell(p.get("no_conflict_reason")))
    grid("Gaps · 空白", "id subquestion query exclusion missing boundary next_test", p.get("gaps"),
         humanize=("exclusion",))
    if not p.get("gaps"):
        lines.append(cell(p.get("no_gap_reason")))
    lines.extend(
        ["", "## Change records · 修改记录", *["- " + cell(x) for x in seq(p.get("change_records"))]]
    )
    lines.extend(
        [
            "",
            "## Uncertainty · 局限",
            *["- " + cell(x) for x in seq(p.get("uncertainty")) + notes],
            "",
            "## Search DAG · 依赖",
            "\x60\x60\x60mermaid",
            "flowchart TD",
        ]
    )
    for group in plan["waves"]:
        for q in group:
            lines.append(f'{q}["{q}"]')
    for q in plan["local_search_subquestions"]:
        lines.extend(str(d) + " --> " + str(q.get("id")) for d in seq(q.get("depends_on")))
    return compact("\n".join(lines + ["\x60\x60\x60", ""]))


def assemble(data, plan, audit, body, append):
    p = audit["payload"]
    failures = [e for stage in (data, plan, audit) for e in stage["blocking_issues"]]
    notes = unique(n for stage in (data, plan, audit) for n in stage["advisory_issues"])
    if not body.strip():
        failures.append("Missing report draft")
    if not p.get("conflicts") and re.search("尚存争议|存在分歧|controversial", body, re.I):
        failures.append("Unpaired controversy in draft")
    original_draft = fingerprint(body)
    claims = [
        dict(c, quality_profile=audit["quality_profile"].get(str(c.get("id"))))
        for c in rows(p.get("claims"))
    ]
    allowed = report_anchors(data, audit)
    if append:
        missing = [
            claim_line(c) for c in claims if c.get("id") in audit["verified"] and not linked(body, c)
        ]
        if missing:
            body += "\n\n## Verified claims · 核验句链\n" + "\n".join(missing)
    # Unappended drafts remain editable candidates. Gate 6 requires complete coverage.
    if not valid_draft(body, claims, allowed, require_coverage=append):
        failures.append("Gate 6: missing claim or unknown or mismatched draft citation")
    schema = data["schema"]
    defaults = dict(
        case_id=data["case_id"],
        question=plan.get("question"),
        main_result=p.get("synthesis") or body,
        sources=[{k: v for k, v in s.items() if k != "segments"} for s in data["sources"].values()],
        protocol=plan,
        criteria_version=plan["criteria_version"],
        criteria_sha256=plan["criteria_sha256"],
        eligibility_criteria=plan.get("eligibility_criteria"),
        prospective_protocol=plan["prospective_protocol"],
        prisma_flow=audit["prisma_flow"],
        dual_screening_stats=audit["dual_screening_stats"],
        evidence_matrix=audit["matrix"],
        quality_appraisals=rows(p.get("quality_appraisals")),
        sensitivity_analysis=obj(p.get("sensitivity_analysis")),
        claims=claims,
        conflicts=rows(p.get("conflicts")),
        gaps=rows(p.get("gaps")),
        uncertainty=seq(p.get("uncertainty")) + notes,
        change_records=seq(p.get("change_records"))
        or ["Inventory", "Criteria freeze", "Screening", "Compilation"],
    )
    props, required = obj(schema.get("properties")), seq(schema.get("required"))
    closed = schema.get("additionalProperties") is False
    result = {k: v for k, v in defaults.items() if not closed or k in props}
    overrides = obj(p.get("contract_values"))
    for k, v in overrides.items():
        if k == "status":
            continue
        # A different contract shape can require a projection, but a compatible
        # audited value must not be replaced by inconsistent hand-written data.
        if (
            k
            in (
                "claims",
                "quality_appraisals",
                "sensitivity_analysis",
                "evidence_matrix",
                "sources",
                "conflicts",
                "gaps",
                "uncertainty",
                "change_records",
            )
            and v != defaults[k]
            and (k not in props or not validate(defaults[k], props[k], [], k, schema))
        ):
            failures.append("Protected field " + k)
            continue
        if k in (
            "case_id",
            "criteria_version",
            "criteria_sha256",
            "protocol",
            "eligibility_criteria",
            "prisma_flow",
            "dual_screening_stats",
            "prospective_protocol",
        ) and v != defaults.get(k):
            failures.append("Protected field " + k)
        else:
            result[k] = v
    allow_case_id = (not closed) or (not props) or ("case_id" in props)
    if allow_case_id:
        result["case_id"] = data["case_id"]
    else:
        notes.append("Closed contract omits case_id; identity stored in partial_diagnostics.json")
    set_status(result, schema)
    if "status" in overrides and ("status" not in result or overrides["status"] != result["status"]):
        failures.append("Protected field status")
    for k in required:
        resolved_prop = resolve_spec(props[k], schema) if k in props else None
        if (
            k not in result
            and k in props
            and not validate(None, props[k], [], k, schema)
            and isinstance(resolved_prop, dict)
            and any(key in resolved_prop for key in ("nullable", "type", "oneOf", "anyOf", "enum", "const"))
        ):
            result[k] = None
            notes.append(k + ": explicitly nullable")
    if "summary" in props and "summary" not in overrides and "summary" not in result:
        summary_spec = resolve_spec(props["summary"], schema)
        summary_types = summary_spec.get("type") if isinstance(summary_spec, dict) else None
        summary_types = summary_types if isinstance(summary_types, list) else [summary_types]
        if "object" in summary_types:
            result["summary"] = {
                "included": audit["prisma_flow"].get("studies_included_records"),
                "claims": len(claims),
            }
        elif "string" in summary_types:
            result["summary"] = oneline(p.get("synthesis") or defaults["main_result"], 200)
    for k in list(result):
        if (
            k not in required
            and k in props
            and k not in overrides
            and k not in ("status", "case_id")
            and validate(result[k], props[k], [], k, schema)
        ):
            notes.append(k + ": omitted incompatible optional default")
            del result[k]
    if isinstance(result.get("main_result"), str) and not valid_draft(
        result["main_result"], claims, allowed, require_coverage=False
    ):
        failures.append("Gate 6: invalid main_result citation")
    if isinstance(result.get("uncertainty"), list):
        result["uncertainty"] = unique_strings = list(result["uncertainty"])
        for n in notes:
            if n not in unique_strings:
                unique_strings.append(n)
    failures += validate(result, schema, notes, "$", schema)
    report = render(plan, audit, body, unique(notes))
    verified_claims = [c for c in claims if c.get("id") in audit["verified"]]
    sensitivity = obj(p.get("sensitivity_analysis"))
    brief_context = dict(
        case_id=data["case_id"],
        question=plan.get("question"),
        main_result=oneline(
            result.get("main_result") if isinstance(result.get("main_result"), str) else defaults["main_result"],
            200,
        ),
        prisma_flow=audit["prisma_flow"],
        dual_screening_stats=audit["dual_screening_stats"],
        claims=[
            dict(
                id=c.get("id"), text=c.get("text"), strength=c.get("strength"),
                anchor=(rows(c.get("citations"))[0].get("anchor") if rows(c.get("citations")) else ""),
            )
            for c in verified_claims
        ],
        quality_dist=dict(Counter(
            r.get("overall_quality") for r in audit["matrix"] if r.get("final_decision") == "include"
        )),
        direction_robust=sensitivity.get("direction_robust"),
        impact_summary=sensitivity.get("impact_summary"),
        conflicts=[c.get("id") for c in rows(p.get("conflicts"))],
        no_conflict_reason=p.get("no_conflict_reason"),
        gaps=[g.get("id") for g in rows(p.get("gaps"))],
        no_gap_reason=p.get("no_gap_reason"),
        uncertainty=seq(p.get("uncertainty")),
    )
    return dict(
        result=result,
        brief_context=brief_context,
        case_id=data["case_id"],
        report=report,
        matrix=csv_text(audit["matrix"]),
        questions=csv_text(trace_rows(plan, p)),
        audit_sha256=fingerprint(audit),
        append=append,
        draft_sha256=original_draft,
        **issues(failures, notes),
    )


def make_brief(ctx, failures, schema, pending=False):
    """Head + gate + artifacts always survive within a strict 1100-char budget."""
    marker = {}
    set_status(marker, schema, partial=bool(failures) or pending)
    status = marker.get("status", "partial" if (failures or pending) else "complete")
    closed = schema.get("additionalProperties") is False
    props = schema.get("properties") or {}
    cid = ctx.get("case_id", "")
    id_note = " (case_id omitted by closed contract)" if closed and props and "case_id" not in props else ""
    flow = ctx.get("prisma_flow") or {}
    stats = ctx.get("dual_screening_stats") or {}
    head = [
        f"# {cid} · {status}{id_note}",
        "问题: " + oneline(ctx.get("question"), 110),
        "PRISMA: 识别{} / 重复{} / R1排{} / R2排{} / 不可得{} / 纳入{}(簇{}) | 一致率{} κ={}".format(
            flow.get("records_identified_total"),
            flow.get("records_removed_before_screening_duplicates"),
            flow.get("records_excluded_r1"),
            flow.get("reports_excluded_r2"),
            flow.get("reports_not_retrieved_fulltext_unavailable"),
            flow.get("studies_included_records"),
            flow.get("studies_included_unique_clusters"),
            stats.get("agreement_rate"),
            stats.get("cohens_kappa"),
        ),
    ]
    gate_ids = unique(re.findall(r"Gate (\d+)", " ".join(failures)))
    if failures:
        label = ",".join("Gate " + n for n in gate_ids) or "compile"
        gate_line = "门禁未过(" + label + "): " + oneline(failures[0], 110)
    else:
        gate_line = "门禁: 待门禁签发" if pending else "门禁: 8/8"
    artifacts = (
        "产物: result.json · report.md · evidence_matrix.csv · subquestion_trace.csv · "
        "tool_trace.json · final_reply_brief.md"
    )
    if status != "complete":
        artifacts += " | 诊断: $W/partial_diagnostics.json"
    tail = [gate_line, artifacts]
    mid = ["结论: " + oneline(ctx.get("main_result"), 170)]
    for claim in (ctx.get("claims") or [])[:3]:
        mid.append(
            "论断: [{}] {} [{}] ({})".format(
                claim.get("id"), oneline(claim.get("text"), 85), claim.get("anchor"), claim.get("strength")
            )
        )
    quality = ", ".join(f"{k}:{v}" for k, v in (ctx.get("quality_dist") or {}).items()) or "none"
    mid.append(
        "质量与敏感性: {} | 稳健={} ({})".format(
            quality, ctx.get("direction_robust"), oneline(ctx.get("impact_summary"), 90)
        )
    )
    conflict = ", ".join(str(x) for x in ctx.get("conflicts") or []) or oneline(ctx.get("no_conflict_reason"), 60)
    gap = ", ".join(str(x) for x in ctx.get("gaps") or []) or oneline(ctx.get("no_gap_reason"), 60)
    mid.append("冲突/空白: {} | {}".format(conflict or "none", gap or "none"))
    if ctx.get("uncertainty"):
        mid.append("局限: " + oneline(ctx["uncertainty"][0], 95))
    head_text, tail_text = "\n".join(head), "\n".join(tail)
    budget = 1100 - len(head_text) - len(tail_text) - 2
    body = []
    for line in mid:
        if len("\n".join(body + [line])) + 1 <= budget:
            body.append(line)
        else:
            break
    text = "\n".join(head + body + tail)
    if len(text) > 1099:
        text = text[:1099]
    return text.rstrip("\n") + "\n"


def publish(a, candidate, failures, schema, pending=False):
    result = candidate["result"].copy()
    if failures:
        downgrade(result, failures, schema)
    elif pending:
        set_status(result, schema, partial=True)
    write(a.output / "result.json", result)
    ctx = dict(candidate.get("brief_context") or {})
    ctx.setdefault("case_id", candidate.get("case_id", result.get("case_id", "")))
    write(a.output / "final_reply_brief.md", make_brief(ctx, failures, schema, pending))
    if failures:
        update_diagnostics(
            a.work, "compile",
            case_id=candidate.get("case_id", result.get("case_id", "")),
            blocking_issues=failures,
            advisory_issues=candidate.get("advisory_issues", []),
            strict_contract_omitted_case_id=not is_case_id_allowed(schema),
            next_actions=["Fix the earliest blocking issue and rerun the affected step; keep partial artifacts."],
        )


def scaffold_draft(a, plan, audit):
    """Generate a 6-section starter only when draft.md is missing or blank."""
    path = a.work / "draft.md"
    if path.exists() and path.read_text(encoding="utf-8").strip():
        return
    payload = obj(audit.get("payload"))
    flow = obj(audit.get("prisma_flow"))
    question = plan.get("question") or "系统性文献综述"
    lines = [
        "# " + question,
        "",
        "## 1. 问题与主结论",
        oneline(payload.get("synthesis") or question, 300),
        "",
        "## 2. 检索与规则",
        "本地实查覆盖 {} 条记录；数据库前瞻计划尚未执行。纳排条款版本 {}。".format(
            flow.get("records_identified_total"), plan.get("criteria_version")
        ),
        "",
        "## 3. 两轮筛选",
        "识别 {} / 重复 {} / R1排除 {} / R2排除 {} / 不可得 {} / 纳入 {}（独立簇 {}）。".format(
            flow.get("records_identified_total"),
            flow.get("records_removed_before_screening_duplicates"),
            flow.get("records_excluded_r1"),
            flow.get("reports_excluded_r2"),
            flow.get("reports_not_retrieved_fulltext_unavailable"),
            flow.get("studies_included_records"),
            flow.get("studies_included_unique_clusters"),
        ),
        "",
        "## 4. 可比证据与偏倚",
        "按结局比较方向、量级与测量条件，关键偏倚见质量评价表；剔除高偏倚与低质量证据后复核方向。",
        "",
        "## 5. 综合与冲突",
        "逐问题句链见下方核验论断；冲突双方证据与裁决见冲突表。",
        "",
        "## 6. 空白与下一步",
        "研究空白与后续可证伪方案见空白表；仍不可判断项见局限。",
        "",
    ]
    write(path, "\n".join(lines))


def main(a, log):
    data, plan, audit = [read(a.work / f) for f in ("corpus_digest.json", "protocol.json", "audit.json")]
    if a.scaffold_draft:
        scaffold_draft(a, obj(plan), obj(audit))
    path = a.work / "draft.md"
    body = path.read_text(encoding="utf-8") if path.exists() else ""
    candidate = assemble(data, plan, audit, body, a.append_missing_claims)
    write(a.work / "candidate.json", candidate)
    for name, key in (
        ("report.md", "report"),
        ("evidence_matrix.csv", "matrix"),
        ("subquestion_trace.csv", "questions"),
    ):
        write(a.output / name, candidate[key])
    failures = candidate["blocking_issues"]
    publish(a, candidate, failures, data["schema"], pending=True)
    return issues(failures, candidate["advisory_issues"]), 2 if failures else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--append-missing-claims", action="store_true")
    p.add_argument("--scaffold-draft", action="store_true")
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
