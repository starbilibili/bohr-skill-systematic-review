"""Eight independent publication gates. Repeat from current on-disk inputs."""

import re

from common import (
    fingerprint,
    has_placeholder,
    is_case_id_allowed,
    issues,
    obj,
    parser,
    read,
    rows,
    run,
    set_status,
    sha,
    update_diagnostics,
    validate,
    write,
)
from contract_compiler import (
    assemble,
    csv_text,
    linked,
    report_anchors,
    publish,
    trace_rows,
    valid_draft,
)
from corpus_digest import input_files
from protocol_validator import build, criteria_hash
from screening_and_appraisal import audit


def trace_ok(exported, logged, plan):
    if not exported or logged[: len(exported)] != exported:
        return False
    if any(
        r.get("tool") not in ("inspect_corpus", "tool_runner", "command", "consistency_auditor")
        for r in logged[len(exported) :]
    ):
        return False
    stages = ["corpus_digest", "protocol_validator", "screening_and_appraisal", "contract_compiler"]
    done, searches = [], set()
    for r in exported:
        if (
            not r.get("replay_cmd")
            or not r.get("tool")
            or not r.get("status")
            or not all(re.fullmatch("[a-f0-9]{64}", str(r.get(k))) for k in ("sha256", "input_sha256"))
        ):
            return False
        if r["tool"] == "corpus_digest":
            done, searches = [], set()
        if r["tool"] in stages:
            if r["status"] == "ok" and (
                not r.get("inputs") or fingerprint(r["inputs"]) != r["input_sha256"]
            ):
                return False
            index = stages.index(r["tool"])
            done = done[:index]
            if r["status"] == "ok" and len(done) == index:
                done.append(r["tool"])
        if r["tool"] == "corpus_search" and r["status"] == "ok":
            params = obj(r.get("params"))
            searches.add(
                (params.get("query"), tuple(params.get("scope") or []), r["input_sha256"], r["sha256"])
            )
    return done == stages and all(
        (s["query"], tuple(s["scope"]), plan["digest"], fingerprint(s["matches"])) in searches
        for s in plan["searches"]
    )


def main(a, log):
    data, plan, review, candidate = [
        read(a.work / name)
        for name in ("corpus_digest.json", "protocol.json", "audit.json", "candidate.json")
    ]
    result = candidate["result"]
    schema = data["schema"]
    notes, failures = list(candidate["advisory_issues"]), list(candidate["blocking_issues"])
    gates = {}

    def gate(n, fn, label):
        try:
            passed = bool(fn())
        except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError) as exc:
            passed = False
            label += " " + str(exc)
        gates[str(n)] = passed
        if not passed:
            failures.append(f"Gate {n}: " + label)

    def actual(name):
        return (a.output / name).read_bytes().decode()

    def inputs():
        task = a.input / "task.md"
        for src in list(data["sources"].values()) + data["input_fixtures"]:
            if src.get("backend") != "embedded":
                path = a.input / src["path"]
                if path.is_symlink() or sha(path.read_bytes()) != src["sha256"]:
                    return False
        if is_case_id_allowed(schema):
            identity_ok = result.get("case_id") == data["case_id"]
        else:
            identity_ok = "case_id" not in result and candidate.get(
                "case_id", result.get("case_id")
            ) == data["case_id"]
        return (
            data["input_files"] == input_files(a.input)
            and sha((a.input / "case.json").read_bytes()) == data["case_sha256"]
            and (sha(task.read_bytes()) if task.is_file() else None) == data["task_sha256"]
            and identity_ok
            and plan["digest"] == fingerprint(data)
            and candidate["audit_sha256"] == fingerprint(review)
            and review["protocol_sha256"] == fingerprint(plan)
            and build(data, read(a.work / "review_protocol.json")) == plan
        )

    gate(1, inputs, "input or stage changed")

    def locked():
        c = read(a.work / "criteria_lock.json")
        return (
            c == plan["eligibility_criteria"]
            and not plan["blocking_issues"]
            and not has_placeholder(read(a.work / "review_protocol.json"))[0]
            and not has_placeholder(read(a.work / "review_evidence.json"))[0]
            and all(
                x.get("criteria_sha256") == criteria_hash(c)
                and x.get("criteria_version") == c["criteria_version"]
                for x in (
                    plan,
                    review,
                    review["payload"],
                    read(a.work / "review_evidence.json"),
                    {**plan, **result},
                    {**plan, **read(a.output / "result.json")},
                )
            )
        )

    gate(2, locked, "criteria lock mismatch")
    gate(3, lambda: not validate(result, schema, notes), "contract mismatch")

    def repeat():
        fresh = audit(data, plan, read(a.work / "review_evidence.json"))
        return not fresh["blocking_issues"] and fresh == review

    gate(4, repeat, "screening/appraisal did not reproduce")
    gate(
        5,
        lambda: (
            actual("evidence_matrix.csv") == candidate["matrix"] == csv_text(review["matrix"])
            and actual("subquestion_trace.csv")
            == candidate["questions"]
            == csv_text(trace_rows(plan, review["payload"]))
        ),
        "CSV mismatch",
    )

    def report():
        body = actual("report.md")
        allowed = report_anchors(data, review)
        claims = rows(review["payload"].get("claims"))
        summary = result.get("main_result")
        return (
            not has_placeholder(body)[0]
            and valid_draft(
                (a.work / "draft.md").read_text(encoding="utf-8"),
                claims,
                allowed,
                require_coverage=not candidate["append"],
            )
            and (not isinstance(summary, str) or valid_draft(summary, claims, allowed, False))
            and body == candidate["report"]
            and all(linked(body, c) for c in claims)
        )

    gate(6, report, "report or sentence links changed")
    gate(
        7,
        lambda: trace_ok(read(a.output / "tool_trace.json"), log.rows(), plan),
        "stale, incomplete or altered tool trace",
    )

    def complete():
        pending = result.copy()
        set_status(pending, schema, partial=True)
        draft = (a.work / "draft.md").read_text(encoding="utf-8")
        return (
            all(
                s.get("executed") is False and "hits" in s and s["hits"] is None
                for s in plan["prospective_protocol"]
            )
            and not any("Gate 8" in x for x in plan["blocking_issues"])
            and review["payload"].get("uncertainty")
            and result.get("uncertainty", True)
            and actual("final_reply_brief.md").strip()
            and len(actual("final_reply_brief.md")) <= 1100
            and read(a.output / "result.json") in (pending, result)
            and assemble(data, plan, review, draft, candidate["append"]) == candidate
        )

    gate(8, complete, "prospective isolation, uncertainty, brief or publication state")
    summary = dict(gates=gates, **issues(failures, notes))
    write(a.work / "gate_report.json", summary)
    if failures:
        update_diagnostics(
            a.work, "audit",
            case_id=data.get("case_id", ""),
            blocking_issues=failures,
            advisory_issues=notes,
            strict_contract_omitted_case_id=not is_case_id_allowed(schema),
            next_actions=["Rerun the earliest affected step; all six output artifacts are preserved."],
        )
    if failures:
        # If the candidate itself was damaged, use the intact publication when
        # it still agrees with the original audit and current source draft.
        try:
            restored = assemble(
                data,
                plan,
                review,
                (a.work / "draft.md").read_text(encoding="utf-8"),
                candidate["append"],
            )
            snapshot = read(a.output / "result.json")
            pending = restored["result"].copy()
            set_status(pending, schema, partial=True)
            if snapshot in (restored["result"], pending):
                candidate = restored
        except (ValueError, KeyError, TypeError, AttributeError, OSError, IndexError):
            pass
    publish(a, candidate, summary["blocking_issues"], schema)
    return summary, 2 if failures else 0


if __name__ == "__main__":
    p = parser(__doc__)
    p.add_argument("--max-chars", type=int, default=3500)
    raise SystemExit(run(main, p.parse_args()))
