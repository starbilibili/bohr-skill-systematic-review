"""Build a full candidate, export editable artifacts and publish pending review."""

import csv
import io
import json
import re

from common import (
    ANCHOR,
    compact,
    downgrade,
    fingerprint,
    issues,
    obj,
    parser,
    read,
    rows,
    run,
    seq,
    set_status,
    unique,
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


def render(plan, audit, body, notes):
    p = audit["payload"]
    lines = [
        body,
        "",
        "## Review protocol · 综述方案",
        plan.get("question") or "",
        cell(plan.get("question_decomposition")),
    ]

    def grid(title, keys, items):
        fields = keys.split()
        lines.extend(table(title, fields, [[r.get(k) for k in fields] for r in rows(items)]))

    grid(
        "Prospective only · 前瞻检索，未执行",
        "strategy_id database fields query_string boolean_blocks time_window languages executed hits execution_note",
        plan.get("prospective_protocol"),
    )
    grid("Local searches · 本地实查", "query scope consumers sources matches", plan["searches"])
    grid("Question coverage · 覆盖", "id wave question queries stop hits claims", trace_rows(plan, p))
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
    lines.extend(table("PRISMA 2020", ["Stage", "Count / reasons"], f.items()))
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
    )
    grid(
        "Quality · 质量域",
        "record_id appraisal_tool overall_quality domain_id rating justification anchor quote",
        [dict(app, **d) for app in rows(p.get("quality_appraisals")) for d in rows(app.get("domains"))],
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
    grid("Gaps · 空白", "id subquestion query exclusion missing boundary next_test", p.get("gaps"))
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
            and (k not in props or not validate(defaults[k], props[k], []))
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
    result["case_id"] = data["case_id"]
    set_status(result, schema)
    if "status" in overrides and ("status" not in result or overrides["status"] != result["status"]):
        failures.append("Protected field status")
    for k in required:
        if (
            k not in result
            and k in props
            and not validate(None, props[k], [])
            and any(key in props[k] for key in ("nullable", "type", "oneOf", "anyOf", "enum", "const"))
        ):
            result[k] = None
            notes.append(k + ": explicitly nullable")
    for k in list(result):
        if (
            k not in required
            and k in props
            and k not in overrides
            and k not in ("status", "case_id")
            and validate(result[k], props[k], [], k)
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
    failures += validate(result, schema, notes)
    report = render(plan, audit, body, unique(notes))
    brief = [
        cell(result.get("main_result") or defaults["main_result"])[:450],
        "PRISMA " + cell(audit["prisma_flow"]),
        *[
            claim_line(c) + " · " + cell(c.get("quality_impact"))
            for c in claims
            if c.get("id") in audit["verified"]
        ][:5],
        "Sensitivity · " + cell(obj(p.get("sensitivity_analysis")).get("impact_summary")),
        *map(cell, seq(p.get("uncertainty"))),
    ]
    return dict(
        result=result,
        brief=brief,
        report=report,
        matrix=csv_text(audit["matrix"]),
        questions=csv_text(trace_rows(plan, p)),
        audit_sha256=fingerprint(audit),
        append=append,
        draft_sha256=original_draft,
        **issues(failures, notes),
    )


def publish(a, candidate, failures, schema, pending=False):
    obj = candidate["result"].copy()
    if failures:
        downgrade(obj, failures, schema)
    elif pending:
        set_status(obj, schema, partial=True)
    write(a.output / "result.json", obj)
    status = "partial" if failures or pending else "complete"
    summary = [
        f"# {obj['case_id']} · {status}",
        *candidate["brief"],
        *failures,
        *candidate["advisory_issues"],
        "report.md · evidence_matrix.csv · subquestion_trace.csv · tool_trace.json",
    ]
    write(a.output / "final_reply_brief.md", compact("\n\n".join(summary) + "\n"))


def main(a, log):
    data, plan, audit = [read(a.work / f) for f in ("corpus_digest.json", "protocol.json", "audit.json")]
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
    raise SystemExit(run(main, p.parse_args()))
