"""Freeze eligibility before screening and run the local question DAG."""

import json
import re

from common import (
    dumps,
    fingerprint,
    has_placeholder,
    is_empty_skeleton,
    issues,
    obj,
    parser,
    present,
    read,
    rows,
    run,
    seq,
    sha,
    strip_guides,
    unique,
    update_diagnostics,
    write,
)
from inspect_corpus import select


def criteria_hash(criteria):
    content = {
        k: criteria.get(k)
        for k in (
            "criteria_version",
            "inclusion_clauses",
            "exclusion_clauses",
            "precedence_and_conflict_rules",
        )
    }
    return sha(json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())


def clauses(c):
    return {r.get("id"): r for k in ("inclusion_clauses", "exclusion_clauses") for r in rows(c.get(k))}


def version_check(c, old, errors):
    version = c.get("criteria_version")
    if (
        not isinstance(version, str)
        or not version.strip()
        or not present(c.get("precedence_and_conflict_rules"))
    ):
        errors.append("Missing criteria_version / precedence_and_conflict_rules")
    ids, priorities = set(), set()
    for key, prefix in [("inclusion_clauses", "I"), ("exclusion_clauses", "E")]:
        if not seq(c.get(key)):
            errors.append("Missing " + key)
        for r in rows(c.get(key)):
            cid = str(r.get("id"))
            if (
                not re.fullmatch(prefix + r"\d+", cid)
                or cid in ids
                or not all(present(r.get(k)) for k in ("dimension", "rule", "operational_test"))
            ):
                errors.append("Invalid or duplicate clause " + cid)
            ids.add(cid)
            if prefix == "E":
                priority = r.get("priority")
                if type(priority) != int or priority in priorities:
                    errors.append(cid + ": need distinct integer priority")
                else:
                    priorities.add(priority)
    changed = set()
    for r in rows(c.get("criteria_changelog")):
        if (
            not all(
                present(r.get(k))
                for k in ("from_version", "to_version", "clause_id", "change_type", "reason")
            )
            or type(r.get("re_screen_required")) != bool
        ):
            errors.append("Incomplete criteria_changelog")
        if old and r.get("from_version") == old["criteria_version"] and r.get("to_version") == version:
            changed.add(str(r.get("clause_id")))
    if old and criteria_hash(old) != criteria_hash(c):
        before, after = clauses(old), clauses(c)
        diff = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
        if old.get("precedence_and_conflict_rules") != c.get("precedence_and_conflict_rules"):
            diff.add("precedence")

        def numbers(v):
            return tuple(map(int, re.findall(r"\d+", str(v))))

        if numbers(version) <= numbers(old["criteria_version"]) or not changed or diff - changed:
            errors.append(
                "Gate 2: criteria drift; increment version and log " + str(sorted(diff, key=str))
            )


def lint(item, errors):
    sid = str(item.get("strategy_id"))
    if not re.fullmatch(r"DB\d+", sid) or not all(
        present(item.get(k))
        for k in (
            "database",
            "fields",
            "query_string",
            "boolean_blocks",
            "time_window",
            "languages",
            "execution_note",
        )
    ):
        errors.append(sid + ": missing database strategy fields")
    if item.get("executed") is not False or "hits" not in item or item["hits"] is not None:
        errors.append("Gate 8: prospective must have executed=false, hits=null")
    item.update(executed=False, hits=None)
    query = str(item.get("query_string") or "")
    depth, quoted = 0, False
    for char in query:
        if char == '"':
            quoted = not quoted
        if not quoted:
            depth += (char == "(") - (char == ")")
            if depth < 0:
                break
    if depth or quoted:
        errors.append(sid + ": unbalanced parentheses or quotes")
    clean = re.sub(r'"[^"]*"', "TERM", query)
    if not re.search(r"\b(AND|OR|NOT)\b", clean, re.I) or re.search(
        r"(?i)(?:^|\()\s*(?:AND|OR)\b|\b(?:AND|OR|NOT)\s*(?:$|\)|AND\b|OR\b)|\(\s*\)", clean
    ):
        errors.append(sid + ": Query degenerated into a single keyword string or dangling operator")
    blocks = rows(item.get("boolean_blocks"))
    if len(blocks) < 2:
        errors.append(sid + ": need two concepts")
    for b in blocks:
        terms = seq(b.get("controlled_terms")) + seq(b.get("synonyms"))
        if not all(present(b.get(k)) for k in ("concept", "intent", "field_tag")) or not any(
            isinstance(t, str) and t.strip() and t.lower() in query.lower() for t in terms
        ):
            errors.append(sid + ": incomplete or disconnected boolean block")


def waves(nodes):
    graph = {n["id"]: set(n.get("depends_on") or []) for n in nodes}
    if len(graph) != len(nodes) or not nodes:
        raise ValueError("Need unique nonempty question IDs")
    for k, deps in graph.items():
        if deps - graph.keys():
            raise ValueError(f"{k}: unknown dependencies {sorted(deps - graph.keys())}")
    result, done = [], set()
    while graph:
        ready = sorted(k for k, deps in graph.items() if deps <= done)
        if not ready:
            raise ValueError("DAG cycle: " + ", ".join(graph))
        result.append(ready)
        done.update(ready)
        for k in ready:
            del graph[k]
    return result


def build(data, raw, old=None, log=None):
    digest = fingerprint(data)
    notes, errors = [], []
    if not isinstance(raw, dict):
        errors.append("Gate 2: review_protocol.json missing or not a JSON object")
        raw = {}
    raw = strip_guides(raw)
    matched, hit_path = has_placeholder(raw)
    if matched:
        errors.append("Gate 2: placeholder text rejected at " + hit_path)
    nodes = [
        n for n in rows(raw.get("local_search_subquestions"))
        if not is_empty_skeleton(n, ("question", "target", "queries", "stop"))
    ]
    dec = obj(raw.get("question_decomposition"))
    elements = obj(dec.get("elements")) or {k: v for k, v in dec.items() if k != "framework"}
    if (
        not raw.get("question")
        or dec.get("framework") not in ("PICO", "SPIDER", "PCC", "PEO", "CUSTOM")
        or sum(present(x) for x in elements.values()) < 2
    ):
        errors.append("Need question and at least two framework elements")
    strategies = [
        s for s in rows(raw.get("prospective_protocol"))
        if not is_empty_skeleton(
            s, ("database", "fields", "query_string", "boolean_blocks", "time_window", "languages", "execution_note")
        )
    ]
    if len({str(s.get("database")).strip().lower() for s in strategies}) < 2 or len(
        {str(s.get("strategy_id")) for s in strategies}
    ) != len(strategies):
        errors.append("Need multiple databases and unique strategy IDs")
    vocabulary = set()
    for s in strategies:
        s["boolean_blocks"] = [
            b for b in rows(s.get("boolean_blocks"))
            if not is_empty_skeleton(b, ("concept", "intent", "field_tag", "controlled_terms", "synonyms"))
        ]
        lint(s, errors)
        blocks = rows(s.get("boolean_blocks"))
        concepts = {str(b.get("concept") or "").casefold() for b in blocks}
        if len(concepts) < 2:
            errors.append("Boolean blocks must represent distinct concepts")
        for b in blocks:
            vocabulary.update(
                t.strip().casefold()
                for t in seq(b.get("controlled_terms")) + seq(b.get("synonyms"))
                if isinstance(t, str) and t.strip()
            )
    # Explicit ties allow translations not present in the English search string.
    for node in nodes:
        terms = [
            t.strip().casefold() for t in seq(node.get("queries")) if isinstance(t, str) and t.strip()
        ]
        if not node.get("concept_mapping") and not any(
            x in y or y in x for x in terms for y in vocabulary
        ):
            errors.append(
                str(node.get("id")) + ": map local queries to boolean blocks via concept_mapping"
            )
    c = obj(raw.get("eligibility_criteria"))
    for key in ("inclusion_clauses", "exclusion_clauses"):
        if isinstance(c.get(key), list):
            c[key] = [
                r for r in rows(c.get(key))
                if not is_empty_skeleton(r, ("dimension", "rule", "operational_test"))
            ]
    version_check(c, old, errors)
    try:
        order = waves(nodes)
    except (ValueError, KeyError, TypeError) as exc:
        order = []
        errors.append("DAG: " + str(exc))
    by_id = {str(n.get("id")): n for n in nodes}
    cache, hits, requests = {}, {}, 0
    for wave, group in enumerate(order, 1):
        for q in group:
            q = str(q)
            n = by_id[q]
            n["wave"] = wave
            if (
                not re.fullmatch(r"Q\d+", q)
                or not all(present(n.get(k)) for k in ("question", "target", "stop"))
                or not seq(n.get("queries"))
            ):
                errors.append(q + ": incomplete local node")
            n["depends_on"] = seq(n.get("depends_on"))
            scope = sorted(set(seq(n.get("sources")) or data["sources"]))
            if set(scope) - data["sources"].keys():
                errors.append(q + ": unknown source scope")
            hits[q] = []
            for term in seq(n.get("queries")):
                if not isinstance(term, str) or not term.strip():
                    errors.append(q + ": empty query")
                    continue
                term = term.strip()
                requests += 1
                key = term.lower(), tuple(scope)
                if key not in cache:
                    found = select(data, term, sources=scope)
                    item = dict(
                        query=term,
                        scope=scope,
                        executed=True,
                        consumers=[],
                        matches=[r["anchor"] for r in found],
                        sources=unique(r["source_id"] for r in found),
                    )
                    cache[key] = item
                    if log:
                        log.log(
                            "corpus_search",
                            dumps(item["matches"]).encode(),
                            params=dict(query=term, scope=scope, wave=wave),
                            count=len(found),
                            input_sha256=digest,
                        )
                cache[key]["consumers"].append(q)
                hits[q] = unique(hits[q] + cache[key]["sources"])
            if not hits[q]:
                notes.append(q + ": zero local hits, check scope and synonyms")
    return dict(
        raw,
        prospective_protocol=strategies,
        local_search_subquestions=nodes,
        criteria_sha256=criteria_hash(c),
        criteria_version=c.get("criteria_version"),
        digest=digest,
        waves=order,
        searches=list(cache.values()),
        requested=requests,
        executed=len(cache),
        deduplicated=requests - len(cache),
        hits=hits,
        **issues(errors, notes),
    )


def skeleton_unfilled(skeleton):
    from screening_and_appraisal import APP_FILL, CLAIM_FILL, CONFLICT_FILL, GAP_FILL, SCREEN_FILL

    sections = (
        ("screening", SCREEN_FILL),
        ("quality_appraisals", APP_FILL),
        ("claims", CLAIM_FILL),
        ("conflicts", CONFLICT_FILL),
        ("gaps", GAP_FILL),
    )
    for key, fields in sections:
        for row in seq(skeleton.get(key)):
            if isinstance(row, dict) and not is_empty_skeleton(row, fields):
                return False
    return True


def main(a, log):
    lock = a.work / "criteria_lock.json"
    try:
        raw = read(a.work / "review_protocol.json")
    except (OSError, ValueError) as exc:
        raw = None
    try:
        data = read(a.work / "corpus_digest.json")
    except (OSError, ValueError):
        data = None
    try:
        old = read(lock)
    except (OSError, ValueError):
        old = None
    plan = build(obj(data), raw, old, log)
    if not plan["blocking_issues"]:
        write(lock, plan["eligibility_criteria"])
        for path in [a.work / "review_evidence_skeleton.json", *sorted(a.work.glob("evidence.part-*.json"))]:
            try:
                skeleton = read(path)
            except (OSError, ValueError):
                continue
            if not isinstance(skeleton, dict):
                continue
            if skeleton.get("criteria_sha256") == plan["criteria_sha256"]:
                continue
            if skeleton.get("criteria_sha256") and not skeleton_unfilled(skeleton):
                continue
            skeleton["criteria_version"] = plan["criteria_version"]
            skeleton["criteria_sha256"] = plan["criteria_sha256"]
            write(path, skeleton)
    write(a.work / "protocol.json", plan)
    update_diagnostics(
        a.work, "protocol",
        blocking_issues=plan["blocking_issues"],
        advisory_issues=plan["advisory_issues"],
        next_actions=["Fill review_evidence_skeleton.json and save as $W/review_evidence.json."],
    )
    return {
        k: plan[k]
        for k in (
            "criteria_sha256",
            "criteria_version",
            "waves",
            "requested",
            "executed",
            "deduplicated",
            "hits",
            "blocking_issues",
            "advisory_issues",
        )
    }, 2 if plan["blocking_issues"] else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
