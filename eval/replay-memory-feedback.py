"""Compare two rankings of past Memlayer recall results using earlier explicit feedback."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from usage import identifier, ids, lookup, merge_feedback, timestamp


def load_cases(con, cases, seen):
    for case in cases:
        host = identifier(case["host"], "host")
        project = identifier(case["project"], "project")
        reply = identifier(case["reply_id"], "reply ID")
        topic = identifier(case["topic"], "topic")
        key = (host, project, reply)
        if key in seen:
            raise ValueError("A reply may occur only once across both splits.")
        seen.add(key)
        row = lookup(con, *key)
        if row is None:
            raise ValueError("A replay case has no matching journal observation.")
        yield (host, project, topic), row, case


def fit_preferences(rows, cutoff):
    votes = defaultdict(Counter)
    used = 0
    for scope, row, _ in rows:
        if row["at"] >= cutoff:
            raise ValueError("Training replies must precede the cutoff.")
        if row["phase"] == "aborted":
            continue
        # A reply-level outcome cannot attribute success or failure to a fact.
        eligible = [note for note in row["feedback"] if note["fact_id"] in row["included_ids"]
                    and row["at"] <= note["at"] < cutoff]
        for note in merge_feedback([], eligible):
            if note["verdict"] in {"wrong_scope", "less_rework"}:
                votes[scope, note["fact_id"]][note["verdict"]] += 1
                used += 1
    preferences = {}
    for key, counts in votes.items():
        positive, negative = counts["less_rework"], counts["wrong_scope"]
        if positive >= 2 and not negative:
            preferences[key] = 1
        elif negative >= 2 and not positive:
            preferences[key] = -1
    return preferences, used


def rerank(pool, scope, preferences):
    def score(row):
        index, fact = row
        position_bias = preferences.get((scope, fact), 0)
        return index - position_bias, -position_bias, index

    return [fact for _, fact in sorted(enumerate(pool), key=score)]


def evaluate(con, spec):
    if spec.get("version") != 1:
        raise ValueError("Unsupported replay case format.")
    cutoff = timestamp(spec["cutoff"])
    seen = set()
    training = list(load_cases(con, spec["fit"], seen))
    preferences, feedback_used = fit_preferences(training, cutoff)
    evaluated = []
    skipped = 0
    for scope, row, case in load_cases(con, spec["holdout"], seen):
        if row["at"] < cutoff:
            raise ValueError("Held-out replies must be at or after the cutoff.")
        limit = case["limit"]
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("The replay limit must be in the range 1–20.")
        wanted = set(ids(case["wanted_ids"], "f"))
        unwanted = set(ids(case["unwanted_ids"], "f"))
        if not (wanted or unwanted) or wanted & unwanted:
            raise ValueError("A held-out case needs explicit, non-conflicting labels.")
        pool = row["recalled_ids"]
        if pool is None or row["phase"] == "aborted":
            skipped += 1
            continue
        baseline = pool[:limit]
        proposed = rerank(pool, scope, preferences)[:limit]
        before, after = set(baseline), set(proposed)
        evaluated.append({
            "host": scope[0], "project": scope[1], "topic": scope[2], "reply_id": row["reply_id"],
            "baseline_ids": baseline, "proposed_ids": proposed, "outside_pool": sorted(wanted - set(pool)),
            "recovered": sorted(wanted & (after - before)), "lost": sorted(wanted & (before - after)),
            "new_unwanted": sorted(unwanted & (after - before)),
            "removed_unwanted": sorted(unwanted & (before - after)),
            "baseline_missed": len(wanted - before), "proposed_missed": len(wanted - after),
            "baseline_unwanted": len(unwanted & before), "proposed_unwanted": len(unwanted & after),
            "new_unjudged": sorted((after - before) - wanted - unwanted),
        })
    total = {key: sum(len(row[key]) for row in evaluated) for key in (
        "outside_pool", "recovered", "lost", "new_unwanted", "removed_unwanted", "new_unjudged",
    )}
    for key in ("baseline_missed", "proposed_missed", "baseline_unwanted", "proposed_unwanted"):
        total[key] = sum(row[key] for row in evaluated)
    return {"fit_turns": len(training), "fit_feedback_used": feedback_used, "active_preferences": len(preferences),
            "evaluated_turns": len(evaluated), "unknown_or_aborted_turns": skipped, "total": total, "cases": evaluated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    args = parser.parse_args()
    try:
        spec = json.loads(args.cases.read_text(encoding="utf-8-sig"))
        con = sqlite3.connect(args.journal.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
        try:
            with con:
                con.execute("BEGIN")
                report = evaluate(con, spec)
        finally:
            con.close()
    except (ValueError, KeyError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
