"""Recompute screening flow, reviewer agreement, appraisal and evidence links."""

import re
from collections import Counter, defaultdict

from common import (
    ROOT,
    body_structure,
    compact,
    fingerprint,
    has_placeholder,
    is_empty_skeleton,
    issues,
    obj,
    parser,
    present,
    quote_in_text,
    read,
    rows,
    run,
    seq,
    update_diagnostics,
    write,
)
from protocol_validator import clauses, criteria_hash

LIB = read(ROOT / "resources/appraisal_scales.json")
FIELDS = "design population intervention_or_exposure comparator outcome finding time_window sample_size".split()
ADVANCE = {"advance_to_fulltext", "uncertain_r1"}
R1 = ADVANCE | {"exclude_r1", "duplicate_r1"}
R2 = {"include", "exclude_r2", "duplicate_r2", "fulltext_unavailable", "uncertain_r2"}
QUALITY = ("high", "moderate", "low")
SCREEN_FILL = (
    "r1_decision r1_clauses r1_reason r1_anchor r1_quote r2_decision r2_reason r2_anchor "
    "r2_quote adjudicator_decision adjudication_rationale"
).split()
APP_FILL = ("appraisal_tool", "domains", "overall_quality")
CLAIM_FILL = ("text", "rationale", "boundary", "quality_impact", "citations")
CONFLICT_FILL = ("left", "right", "difference", "explanation", "adjudication", "residual")
GAP_FILL = ("subquestion", "query", "exclusion", "missing", "boundary", "next_test")


def filled(items, fields):
    return [r for r in rows(items) if not is_empty_skeleton(r, fields)]


def merge_parts(work):
    """Merge evidence.part-*.json into review_evidence.json; filled rows win."""
    try:
        base = read(work / "review_evidence.json")
    except (OSError, ValueError):
        base = None
    base = dict(base) if isinstance(base, dict) else {}
    screening, order = {}, []

    def add_screen(row):
        rid = str(row.get("record_id") or "")
        if not rid:
            return
        if rid not in screening:
            screening[rid] = row
            order.append(rid)
            return
        old = screening[rid]
        if is_empty_skeleton(row, SCREEN_FILL) and not is_empty_skeleton(old, SCREEN_FILL):
            return
        screening[rid] = row

    lists = {
        "quality_appraisals": ("record_id", APP_FILL),
        "claims": ("id", CLAIM_FILL),
        "conflicts": ("id", CONFLICT_FILL),
        "gaps": ("id", GAP_FILL),
    }
    merged = {key: {} for key in lists}
    texts = {"uncertainty": [], "change_records": []}

    def add_other(key, item):
        if key in lists:
            ident, fields = lists[key]
            if not isinstance(item, dict) or is_empty_skeleton(item, fields):
                return
            ident_value = str(item.get(ident) or "")
            if not ident_value:
                return
            old = merged[key].get(ident_value)
            if old is not None and is_empty_skeleton(item, fields) and not is_empty_skeleton(old, fields):
                return
            merged[key][ident_value] = item
        elif key in texts:
            if isinstance(item, str) and item.strip() and item not in texts[key]:
                texts[key].append(item)

    sources = [base]
    for path in sorted(work.glob("evidence.part-*.json")):
        try:
            part = read(path)
        except (OSError, ValueError):
            continue
        if isinstance(part, dict):
            sources.append(part)
    for source in sources:
        for row in rows(source.get("screening")):
            add_screen(row)
        for key in list(lists) + list(texts):
            for item in seq(source.get(key)):
                add_other(key, item)
        for key in ("criteria_version", "criteria_sha256"):
            if not base.get(key) and source.get(key):
                base[key] = source[key]
    if order:
        base["screening"] = [screening[rid] for rid in order]
    for key in lists:
        if merged[key]:
            base[key] = list(merged[key].values())
    for key in texts:
        if texts[key]:
            base[key] = texts[key]
    write(work / "review_evidence.json", base)
    return base


def required(row, keys):
    return all(present(row.get(k)) for k in keys.split())


def flow(matrix, total):
    counts = Counter(r["final_decision"] for r in matrix)
    sought = sum(r.get("r1_decision") in ADVANCE for r in matrix)
    result = dict(
        records_identified_total=total,
        records_removed_before_screening_duplicates=counts["duplicate_r1"],
        records_excluded_r1=counts["exclude_r1"],
        reports_sought_for_retrieval_r2=sought,
        reports_not_retrieved_fulltext_unavailable=counts["fulltext_unavailable"],
        reports_excluded_r2=counts["exclude_r2"],
        reports_excluded_r2_duplicate=counts["duplicate_r2"],
        reports_uncertain_r2=counts["uncertain_r2"],
        studies_included_records=counts["include"],
        studies_included_unique_clusters=len(
            {r["study_cluster_id"] for r in matrix if r["final_decision"] == "include"}
        ),
    )
    for stage in ("r1", "r2"):
        result[stage + "_exclusion_reasons"] = dict(
            Counter(r["primary_exclusion"] for r in matrix if r["final_decision"] == "exclude_" + stage)
        )
    return result, total == counts["duplicate_r1"] + counts["exclude_r1"] + sought and sought == sum(
        counts[k] for k in R2
    )


def agreement(pairs, disagreements):
    n = len(pairs)
    left, right = Counter(a for a, b in pairs), Counter(b for a, b in pairs)
    same = sum(a == b for a, b in pairs)
    observed = same / n if n else None
    chance = sum(left[k] * right[k] for k in left) / (n * n) if n else 1
    return dict(
        total_double_screened=n,
        agreements=n - disagreements,
        disagreements=disagreements,
        agreement_rate=(n - disagreements) / n if n else None,
        paired_decision_agreement=observed,
        cohens_kappa=(observed - chance) / (1 - chance) if chance < 1 else None,
    )


def alias_pattern(scale, definition):
    variants = [scale, *definition["aliases"]]
    return re.compile(
        r"(?<![A-Za-z0-9_])(?:"
        + "|".join(r"[\s_–—-]*".join(map(re.escape, re.split("[ _-]", v))) for v in variants)
        + r")(?![A-Za-z0-9_]|\.\d)", re.I
    )


ALIASES = {k: alias_pattern(k, v) for k, v in LIB["scales"].items()}


def normalize_tool(value, notes=None):
    if not value:
        return None
    if isinstance(value, dict):
        domains = rows(value.get("domains"))
        ids = [d.get("domain_id") for d in domains]
        if ids and all(isinstance(k, str) and k.strip() for k in ids) and len(ids) == len(set(ids)):
            return value
        value = value.get("name") or "unnamed"
    text = str(value)
    matches = [k for k, pattern in ALIASES.items() if pattern.search(text)]
    if len(matches) == 1 and not re.search(
        r"\b(?:not|never|avoid|without|don't|no|JBI)\b|勿|不要|不适用|不得|禁止|不使用|不采用", text, re.I
    ):
        return matches[0]
    if notes is not None:
        notes.append("No single defined appraisal_tool, choosing by study design: " + text[:160])
    return None


def choose(design, custom, notes=None):
    tool = normalize_tool(custom, notes)
    if isinstance(tool, dict):
        return str(tool.get("name") or "case"), tool
    scales = LIB["scales"]
    name = tool or next(
        (n for n, s in scales.items() if re.search(s["design_pattern"], str(design), re.I)),
        "Empirical_Benchmark",
    )
    return name, scales[name]


def metadata_exclusion(rule):
    text = " ".join(str(rule.get(k, "")) for k in ("dimension", "rule", "operational_test"))
    text = re.sub(r"[_-]+", " ", text)
    return re.search(
        r"\b(?:metadata|publication (?:year|date|type)|published|year|sample size|sample count|"
        r"language|doi)\b|\bn\s*[<>=≤≥]\s*\d|元信息|元数据|题录|出版|发表|年份|语种|样本量|样本数", text, re.I
    )


def claim_line(c):
    links = " ".join(str(x.get("anchor") or "") for x in rows(c.get("citations")))
    return compact(f"- {c.get('text')} [{c.get('id')}] {links}")


def audit(data, plan, p, allow_partial=False):
    errors, notes = list(plan.get("blocking_issues") or []), []
    blocking_details = []
    matched, hit_path = has_placeholder(p)
    if matched:
        errors.append("Placeholder text rejected at " + hit_path)
        blocking_details.append(
            dict(path=hit_path, fix_hint="Replace the placeholder with verified content and rerun this step.")
        )

    def check(ok, message):
        if not ok:
            errors.append(message)
        return bool(ok)

    criteria = obj(plan.get("eligibility_criteria"))
    rules = clauses(criteria)
    check(
        p.get("criteria_version") == plan.get("criteria_version") == criteria.get("criteria_version")
        and p.get("criteria_sha256") == plan.get("criteria_sha256") == criteria_hash(criteria),
        "Gate 2: criteria lock mismatch",
    )
    records = {r["record_id"]: r for r in data["records"]}
    positions = {
        x["anchor"]: (sid, i) for sid, s in data["sources"].items() for i, x in enumerate(s["segments"])
    }

    verified_anchors = set()

    def cite(row, rid, context, prefix=""):
        anchor = row.get(prefix + "anchor")
        end = row.get(prefix + "end_anchor") or anchor
        sid, i = positions.get(str(anchor), (None, -1))
        other, j = positions.get(str(end), (None, -1))
        ok = sid and sid == other == records.get(rid, {}).get("source_id") and i <= j
        if ok and records[rid].get("record_span"):
            lo, hi = records[rid]["record_span"]
            ok = lo <= i <= j < hi
        if ok:
            span = data["sources"][sid]["segments"][i : j + 1]
            ok = not any(x["in_references"] for x in span) and quote_in_text(
                row.get(prefix + "quote"), "\n".join(x["text"] for x in span)
            )
        if ok:
            verified_anchors.update((anchor, end))
        return check(ok, f"{context}: invalid anchor/quote {rid} {anchor}")

    fixtures = defaultdict(list)
    for fixture in rows(data.get("input_fixtures")):
        for f in rows(fixture.get("opinions")):
            rid = str(f.get("record_id") or "")
            check(rid in records, "Unknown fixture record " + rid)
            fixtures[rid].append(f)

    def index(key, ident="record_id", pattern=None):
        items = rows(p.get(key))
        fill_fields = {
            "quality_appraisals": APP_FILL, "claims": CLAIM_FILL,
            "conflicts": CONFLICT_FILL, "gaps": GAP_FILL,
        }.get(key)
        if fill_fields:
            items = [r for r in items if not is_empty_skeleton(r, fill_fields)]
        result = {str(r.get(ident) or ""): r for r in items}
        check(
            len(items) == len(result)
            and "" not in result
            and (not pattern or all(re.fullmatch(pattern, i) for i in result)),
            key + ": duplicate or invalid IDs",
        )
        return result

    screens = index("screening")
    check(
        set(screens) == set(records),
        "Need 100% screening coverage " + str(sorted(set(records) ^ set(screens))),
    )
    matrix, pairs, disagreements = [], [], 0
    included, excluded = {}, set()
    seen_included = {}
    pending = []
    for rid, record in records.items():
        s = screens.get(rid, {})
        if is_empty_skeleton(s, SCREEN_FILL):
            if allow_partial:
                pending.append(rid)
            else:
                errors.append(rid + ": unscreened skeleton row (r1_decision empty)")
            continue
        d1, d2 = str(s.get("r1_decision") or ""), str(s.get("r2_decision") or "")
        status = s.get("r2_status")
        advanced = d1 in ADVANCE
        final = d2 if advanced else d1
        check(d1 in R1, rid + ": R1 decision")
        if advanced:
            check(
                d2 in R2
                and status in ("assessed", "fulltext_unavailable", "not_applicable_abstract_only"),
                rid + ": missing R2",
            )
            full = record.get("availability") in ("fulltext", "full_text", "available")
            check(
                (status == "assessed") == full
                and (d2 == "fulltext_unavailable") == (status == "fulltext_unavailable")
                and (full or d2 in ("fulltext_unavailable", "uncertain_r2")),
                rid + ": inconsistent fulltext availability",
            )
        else:
            check(not d2 and status in (None, "", "not_applicable"), rid + ": R1 resurrection")
        if final.startswith("duplicate"):
            other = str(s.get("duplicate_of") or "")
            master = screens.get(other, {})
            check(
                other in records
                and other != rid
                and master
                and master.get("r1_decision") != "duplicate_r1"
                and master.get("r2_decision") != "duplicate_r2"
                and (
                    records[other]["study_cluster_id"] == record["study_cluster_id"]
                    or (
                        present(s.get("duplicate_rationale"))
                        and not any(x[0] == "source" for x in record.get("cluster_links") or [])
                    )
                ),
                rid + ": duplicate_of",
            )
        primary = ""
        for phase, decision in [("r1", d1)] + ([("r2", d2)] if advanced else []):
            codes = [str(k) for k in seq(s.get(phase + "_clauses"))]
            check(
                codes and all(k in rules for k in codes) and present(s.get(phase + "_reason")),
                rid + ": invalid " + phase + " clauses/reason",
            )
            cite(s, rid, rid + " " + phase, phase + "_")
            hard = [k for k in codes if k.startswith("E") and k in rules]
            if decision in ("include", "advance_to_fulltext"):
                check(not hard, rid + ": exclusion takes precedence")
            if decision.startswith("exclude"):
                check(
                    hard or present(s.get(phase + "_failed_inclusion")),
                    rid + ": need exclusion or explicit failed inclusion",
                )
                excluded.add(rid)
                primary = (
                    max(hard, key=lambda k: rules[k]["priority"]) if hard else next(iter(codes), "")
                )
                check(
                    not s.get("primary_exclusion") or s["primary_exclusion"] == primary,
                    rid + ": wrong priority",
                )
        if status == "assessed" and final in ("exclude_r2", "include", "duplicate_r2"):
            source = data["sources"].get(record["source_id"], {})
            lines = source.get("segments") or []
            lo, hi = record.get("record_span", (0, len(lines)))
            first_body, _, _ = body_structure(lines[lo:hi])
            # Compact, explicitly supplied full reports may have only inline labels.
            if first_body is None and hi - lo <= 12 and obj(record.get("metadata")).get("availability") in (
                "fulltext", "full_text", "available"
            ):
                first_body = next(
                    (i for i, x in enumerate(lines[lo:hi]) if not x["in_references"]
                     and re.match(r"(?i)^#*\s*(?:methods|方法|full text)\s*[:：]", x["text"])), None
                )
            exempt = final == "exclude_r2" and metadata_exclusion(rules.get(primary, {}))
            if first_body is not None and not exempt:
                check(
                    positions.get(str(s.get("r2_anchor")), (None, -1))[1] >= lo + first_body,
                    rid + ": R2 needs body evidence",
                )
        if final == "include":
            check(all(present(s.get(k)) for k in FIELDS), rid + ": incomplete comparable fields")
            identity = record.get("row_sha256") or data["sources"].get(record["source_id"], {}).get(
                "sha256"
            )
            if identity:
                check(
                    identity not in seen_included,
                    rid + ": exact duplicate of " + str(seen_included.get(identity)),
                )
                seen_included[identity] = rid
            included[rid] = s
        mode = s.get("screening_mode")
        fs = fixtures[rid]
        check(
            mode == "dual_perspective_agent"
            or (mode == "human_dual_reviewer" and any(f.get("human") is True for f in fs)),
            rid + ": unauthenticated reviewer mode",
        )
        a, b = obj(s.get("reviewer_a")), obj(s.get("reviewer_b"))
        for vote in (a, b):
            check(
                required(vote, "perspective decision clause_id note")
                and str(vote.get("clause_id")) in rules
                and str(vote.get("decision"))
                in R1 | R2 | {"exclude", "uncertain", "advance", "duplicate"},
                rid + ": invalid reviewer",
            )
        pair = (str(a.get("decision")), str(b.get("decision")))
        pairs.append(pair)

        def opinion(v):
            return obj(v).get("decision") if isinstance(v, dict) else v

        conflict = any(
            f.get("disagreement") is True or opinion(f.get("reviewer_a")) != opinion(f.get("reviewer_b"))
            for f in fs
        )
        if mode == "human_dual_reviewer":
            check(
                any(
                    f.get("human") is True
                    and pair == (opinion(f.get("reviewer_a")), opinion(f.get("reviewer_b")))
                    for f in fs
                ),
                rid + ": fixture decision mismatch",
            )
        compatible = {d1, final, final.split("_")[0]}
        if advanced:
            compatible.add("advance")
        changed_vote = pair[0] == pair[1] and pair[0] not in compatible
        disagrees = conflict or pair[0] != pair[1]
        if "disagreement" in s:
            check(s["disagreement"] is disagrees, rid + ": disagreement flag")
        if disagrees or changed_vote:
            disagreements += int(disagrees)
            check(
                s.get("adjudicator_decision") == final and present(s.get("adjudication_rationale")),
                rid + ": adjudication required",
            )
            if final != "uncertain_r2":
                cite(s, rid, rid + " adjudication", "adjudication_")
        last = "r2_" if advanced else "r1_"
        matrix.append(
            dict(
                s,
                record_id=rid,
                source_id=record["source_id"],
                study_cluster_id=record["study_cluster_id"],
                final_decision=final,
                primary_exclusion=primary,
                disagreement=disagrees,
                fixture_opinions=fs,
                adjudication=s.get("adjudication_rationale") or "",
                anchor=s.get(last + "anchor"),
                quote=s.get(last + "quote"),
            )
        )

    prisma, conserved = flow(matrix, len(records))
    if not pending:
        check(conserved, "PRISMA conservation")
    if p.get("prisma_summary") is not None:
        check(
            isinstance(p["prisma_summary"], dict)
            and all(k in prisma and prisma[k] == v for k, v in obj(p["prisma_summary"]).items()),
            "PRISMA summary mismatch",
        )
    check(included, "Zero included records. No synthesis possible")
    stats = agreement(pairs, disagreements)
    if p.get("dual_screening_stats") is not None:
        check(
            isinstance(p["dual_screening_stats"], dict)
            and all(k in stats and stats[k] == v for k, v in obj(p["dual_screening_stats"]).items()),
            "Reviewer statistics mismatch",
        )
    appraisals = index("quality_appraisals")
    check(set(appraisals) == set(included), "Need exactly one appraisal per included record")
    quality, bias = {}, set()
    for rid, s in included.items():
        app = appraisals.get(rid, {})
        tool, scale = choose(s.get("design"), data.get("appraisal_tool"), notes)
        check(
            (app.get("appraisal_tool") == tool
             or tool in ALIASES and ALIASES[tool].fullmatch(str(app.get("appraisal_tool"))))
            and app.get("study_cluster_id") == records[rid]["study_cluster_id"],
            rid + ": expected " + tool + " and matching cluster",
        )
        domains = rows(app.get("domains"))
        expected = {d.get("domain_id"): d.get("critical") for d in rows(scale.get("domains"))}
        check(
            expected
            and len(domains) == len(expected)
            and {str(d.get("domain_id")) for d in domains} == set(expected),
            rid + ": quality domain coverage",
        )
        ratings, critical = [], False
        for d in domains:
            key = str(d.get("domain_id"))
            rating = str(d.get("rating"))
            rating = {
                "low": "low_risk",
                "high": "high_risk",
                "moderate": "some_concerns",
                "unknown": "unclear",
            }.get(rating, rating)
            check(
                rating in ("low_risk", "some_concerns", "high_risk", "unclear")
                and present(d.get("justification")),
                rid + ": domain " + key,
            )
            cite(d, rid, rid + " " + key)
            ratings.append(rating)
            critical |= bool(expected.get(key) and rating == "high_risk")
        if "high_risk" in ratings:
            bias.add(rid)
        policy = scale.get("rules") or LIB["rules"]
        grade = (
            policy["critical_high"]
            if critical
            else "low"
            if ratings.count("high_risk") >= policy["high_risk_count_for_low"]
            else policy["all_low_risk"]
            if set(ratings) == {"low_risk"}
            else policy["otherwise"]
        )
        quality[rid] = str(app.get("overall_quality"))
        check(
            quality[rid] in QUALITY
            and (grade == quality[rid] or present(app.get("override_rationale"))),
            rid + ": expected quality " + grade,
        )
        if grade != quality[rid]:
            notes.append(rid + ": override of " + grade + " · " + str(app.get("override_rationale")))

    sensitivity = obj(p.get("sensitivity_analysis"))
    removed = bias | {k for k, v in quality.items() if v == "low"}
    kept = included.keys() - removed
    check(
        type(sensitivity.get("direction_robust")) == bool
        and present(sensitivity.get("impact_summary"))
        and all(
            isinstance(sensitivity.get(k), list)
            for k in ("retained_records", "excluded_low_quality_records", "downgraded_claims")
        )
        and set(map(str, seq(sensitivity.get("retained_records")))) == kept
        and set(map(str, seq(sensitivity.get("excluded_low_quality_records")))) == removed,
        "Invalid sensitivity_analysis partition",
    )
    claims = index("claims", "id", r"C\d+")
    links, profiles, verified, support = defaultdict(list), {}, [], {}
    questions = set(plan["hits"])
    downgraded = set(map(str, seq(sensitivity.get("downgraded_claims"))))
    check(downgraded <= claims.keys(), "Unknown downgraded claims")
    fragile = set()
    for cid, c in claims.items():
        start = len(errors)
        kind, strength = c.get("kind"), c.get("strength")
        check(
            isinstance(c.get("text"), str)
            and "\n" not in c["text"]
            and required(c, "text rationale boundary quality_impact")
            and str(c.get("subquestion")) in questions
            and kind in ("fact", "inference", "unknown")
            and strength in QUALITY
            and (kind != "unknown" or strength == "low"),
            cid + ": claim metadata/strength",
        )
        ids = set()
        for ref in rows(c.get("citations")):
            rid = str(ref.get("record_id"))
            if check(rid in included, cid + ": citation outside inclusion") and cite(ref, rid, cid):
                ids.add(rid)
        check(ids, cid + ": no eligible evidence")
        support[cid] = ids
        clusters = {records[r]["study_cluster_id"] for r in ids}
        retained = {records[r]["study_cluster_id"] for r in ids - removed}
        profiles[cid] = dict(Counter(quality[r] for r in sorted(ids)))
        if len(retained) < 2:
            fragile.add(cid)
        if strength == "high":
            check(
                len(clusters) >= 2
                and present(c.get("independence"))
                and len(retained) >= 2
                and cid not in downgraded
                and (
                    not ids & bias
                    or (
                        sensitivity.get("direction_robust")
                        and len(retained) >= 2
                        and cid not in downgraded
                    )
                ),
                cid + ": high strength lacks independent robust support",
            )
        if len(errors) == start:
            verified.append(cid)
            for rid in sorted(ids):
                links[rid].append(cid)
    check(
        not fragile or not sensitivity.get("direction_robust") or fragile <= downgraded,
        "Sensitivity ignores fragile claims",
    )
    check(
        set(links) == set(included),
        "Uncited included records " + str(sorted(included.keys() - links.keys())),
    )
    check({claims[c]["subquestion"] for c in verified} == questions, "Uncovered subquestion")
    conflicts = index("conflicts", "id", r"CF\d+")
    check(
        conflicts
        or (
            present(p.get("no_conflict_reason"))
            and not re.search(
                "尚存争议|存在分歧|controversial",
                str([claims, p.get("synthesis"), p.get("no_conflict_reason")]),
                re.I,
            )
        ),
        "Unpaired conflict",
    )
    for key, x in conflicts.items():
        l, r = str(x.get("left")), str(x.get("right"))
        check(
            l in verified
            and r in verified
            and support[l] != support[r]
            and required(x, "difference explanation adjudication residual"),
            key + ": need two distinct lines of evidence",
        )
    gaps = index("gaps", "id", r"G\d+")
    check(gaps or present(p.get("no_gap_reason")), "Explain gap review")
    for key, g in gaps.items():
        ref = obj(g.get("exclusion"))
        rid = str(ref.get("record_id"))
        check(
            required(g, "missing boundary next_test")
            and any(
                g.get("subquestion") in s["consumers"]
                and str(g.get("query")).lower() == s["query"].lower()
                and s["executed"]
                for s in plan["searches"]
            )
            and rid in excluded,
            key + ": need executed search and exclusion",
        )
        cite(ref, rid, key)
    for r in matrix:
        rid = r["record_id"]
        r.update(
            overall_quality=quality.get(rid, ""),
            appraisal_tool=appraisals.get(rid, {}).get("appraisal_tool", ""),
            bias=[d.get("rating") for d in rows(appraisals.get(rid, {}).get("domains"))],
            linked_claims=links[rid],
        )
    check(any(present(x) for x in seq(p.get("uncertainty"))), "Missing uncertainty")
    if pending:
        errors.append("Incomplete partial screening: pending records " + str(sorted(pending)))
    return dict(
        payload=p,
        criteria_version=p.get("criteria_version"),
        criteria_sha256=p.get("criteria_sha256"),
        protocol_sha256=fingerprint(plan),
        matrix=matrix,
        dual_screening_stats=stats,
        prisma_flow=prisma,
        quality_profile=profiles,
        verified=verified,
        verified_anchors=sorted(verified_anchors),
        fragile_claims=sorted(fragile),
        pending_records=sorted(pending),
        partial_skeleton=bool(pending),
        blocking_details=blocking_details,
        **issues(errors, notes),
    )


def main(a, log):
    if a.merge_parts:
        merge_parts(a.work)
    data, plan, p = [
        read(a.work / name) for name in ("corpus_digest.json", "protocol.json", "review_evidence.json")
    ]
    result = audit(data, plan, obj(p), allow_partial=a.allow_partial_skeleton)
    if read(a.work / "criteria_lock.json") != plan.get("eligibility_criteria"):
        result["blocking_issues"].append("Gate 2: frozen criteria changed")
    write(a.work / "audit.json", result)
    write(
        a.work / "verified_claims_snippet.md",
        "\n".join(claim_line(c) for c in rows(obj(p).get("claims")) if c.get("id") in result["verified"])
        + "\n",
    )
    update_diagnostics(
        a.work, "screening",
        blocking_issues=result["blocking_issues"],
        advisory_issues=result["advisory_issues"],
        pending_records=result["pending_records"],
        partial_skeleton=result["partial_skeleton"],
        next_actions=["Write $W/draft.md, then run contract_compiler.py --scaffold-draft --append-missing-claims."],
    )
    return {
        k: result[k]
        for k in (
            "prisma_flow",
            "dual_screening_stats",
            "verified",
            "blocking_issues",
            "advisory_issues",
        )
    }, 2 if result["blocking_issues"] else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--merge-parts", action="store_true")
    p.add_argument("--allow-partial-skeleton", action="store_true")
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
