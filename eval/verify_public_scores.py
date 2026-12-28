"""Recompute the published Helium comparison from per-question measurements.

Uses the Python standard library. No model, network access or dataset download.
"""
from pathlib import Path
import csv
import json
import math
from statistics import mean

ROOT = Path(__file__).resolve().parents[1] / "docs" / "evaluation"


def check(label, observed, expected):
    if not math.isclose(observed, expected, abs_tol=1e-8):
        raise ValueError(f"{label}: expected {expected}, observed {observed}")


def main():
    report = json.loads((ROOT / "public-beta8.json").read_text(encoding="utf-8"))
    with (ROOT / "public-beta8-paired.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    total = report["results"]["matched_questions"]
    check("rows", len(rows), total)
    check("unique questions", len({(r["dataset"], r["question_id"]) for r in rows}), total)
    arms = [key.removesuffix("_score") for key in rows[0] if key.endswith("_score")]
    check("scored positions", total * len(arms), report["protocol"]["scored_positions"])
    for dataset, meta in report["datasets"].items():
        subset = [r for r in rows if r["dataset"] == dataset]
        check(dataset, len(subset), meta["count"])
        for arm in arms:
            ref = report["results"][dataset][arm]
            ret = report["retrieval"][dataset][arm]
            score = arm + "_score"
            complete = arm + "_originals_complete"
            abstain = "5" if dataset == "locomo" else "abstention"
            answerable = [r for r in subset if r["category"] != abstain]
            unknown = [r for r in subset if r["category"] == abstain]
            eligible = [r for r in subset if r[complete] != ""]
            check("annotated", len(eligible), meta["annotated"])
            check("coverage", sum(int(r[complete]) for r in eligible), ret["original_complete"])
            check("abstentions", sum(float(r[score]) for r in unknown), ref["correct_abstentions"])
            check("unknown markers", sum(int(r[arm + "_unknown_marker"]) for r in answerable),
                  ref["unnecessary_refusals"])
            for category, result in ref["categories"].items():
                values = [float(r[score]) for r in subset if r["category"] == category]
                check(category, len(values), result["n"])
                check(category, mean(values), result["mean"])
            metric = mean(float(r[score]) for r in (answerable if dataset == "locomo" else subset))
            check("score", metric, ref["answerable_score" if dataset == "locomo" else "mean"])
            size = sum(int(r[arm + "_context_chars"]) for r in subset)
            check("evidence length", size, ret["characters"])
            print(f"{dataset:12} {arm:30} score {metric:.4f}   mean evidence {size / len(subset):,.0f} chars")
        if dataset == "longmemeval":
            changes = [float(r["beta8_default_score"]) - float(r["beta7_default_score"]) for r in subset]
            paired = report["results"][dataset]["paired"]["beta7_default->beta8_default"]
            check("newly correct", changes.count(1), paired["gain"])
            check("newly incorrect", changes.count(-1), paired["loss"])
            print(f"Default recall: +{changes.count(1)} / -{changes.count(-1)}")
    print(f"Verified {len(rows):,} questions across {len(arms)} configurations.")


if __name__ == "__main__":
    main()
