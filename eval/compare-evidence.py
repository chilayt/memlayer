"""Pair two Memlayer evidence search versions on public corpora, without a model API."""

import argparse
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path
import re
from statistics import median
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
ARM_NAMES = ("published", "candidate")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # Keep the calendar helper from the same checkout as the engine under test.
    prior_calendar = sys.modules.pop("evidence_calendar", None)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
        sys.modules.pop("evidence_calendar", None)
        if prior_calendar is not None:
            sys.modules["evidence_calendar"] = prior_calendar
    return module


def chunk(sessions):
    records = []
    for session, date, turns in sessions:
        lines, refs, size = [], [], 0
        for ref, speaker, text in turns:
            if not text.strip():
                continue
            line = f"{speaker}: {text.strip()}"
            if lines and (len(lines) == 6 or size + len(line) > 1250):
                records.append({"text": f"Date: {date}\n" + "\n".join(lines), "session": session, "refs": refs})
                lines, refs, size = [], [], 0
            lines.append(line)
            refs.append(ref)
            size += len(line) + 1
        if lines:
            records.append({"text": f"Date: {date}\n" + "\n".join(lines), "session": session, "refs": refs})
    return records


def longmemeval(path):
    for row in read(path):
        qid = row["question_id"]
        abstains = qid.endswith("_abs")
        gold = [] if abstains else row["answer_session_ids"]
        turns = [item["content"].strip() for sid, items in zip(row["haystack_session_ids"], row["haystack_sessions"])
                 if sid in gold for item in items if item.get("has_answer") and item["content"].strip()]
        sessions = [(sid, date, [(sid, turn["role"], turn["content"]) for turn in items])
                    for sid, date, items in zip(row["haystack_session_ids"], row["haystack_dates"],
                                                row["haystack_sessions"], strict=True)]
        yield {"id": qid, "question": row["question"], "date": row["question_date"], "answer": str(row["answer"]),
               "category": "abstention" if abstains else row["question_type"],
               "refs": gold, "turns": turns}, chunk(sessions)


def locomo(path):
    for doc in read(path):
        conversation = doc["conversation"]
        keys = sorted((key for key in conversation if re.fullmatch(r"session_\d+", key)),
                      key=lambda key: int(key.split("_")[1]))
        turns_by_ref = {row["dia_id"]: row["text"] for key in keys for row in conversation[key]}
        sessions = [(key, conversation[f"{key}_date_time"],
                     [(row["dia_id"], row["speaker"], row["text"] +
                       (f' [Image caption: {row["blip_caption"]}]' if row.get("blip_caption") else ""))
                      for row in conversation[key]]) for key in keys]
        records = chunk(sessions)
        for i, row in enumerate(doc["qa"]):
            category = str(row["category"])
            refs = [value.strip("() ") for value in row.get("evidence", []) if value.strip("() ") in turns_by_ref]
            yield {"id": f"{doc['sample_id']}:{i}", "question": row["question"], "date": "",
                   "answer": str(row.get("answer", "")), "category": category,
                   "refs": [] if category == "5" else refs,
                   "turns": [] if category == "5" else [turns_by_ref[val] for val in refs]}, records


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def examine(case, records, snippets, ms, tokens):
    indices = {index for index, _ in snippets}
    found = {ref for index in indices for ref in records[index]["refs"]}
    gold = set(case["refs"])
    context = [normalized(text) for _, text in snippets]
    annotated = [normalized(text) for text in case["turns"] if normalized(text)]
    all_terms = {token for _, text in snippets for token in tokens(text)}
    return {"sources_complete": bool(gold) and gold <= found, "sources_any": bool(gold & found),
            "originals_complete": bool(annotated) and all(any(turn in text for text in context) for turn in annotated),
            "other_refs": len(found - gold), "excerpts": len(snippets), "characters": sum(len(text) for _, text in snippets),
            "unique_terms": len(all_terms), "ms": round(ms, 3),
            "found": sorted(found), "originals_available": bool(annotated), "labels_available": bool(gold)}


def summary(rows):
    result = {}
    for arm in ARM_NAMES:
        groups = defaultdict(list)
        for row in rows:
            groups["all"].append(row[arm])
            groups[row["category"]].append(row[arm])
        result[arm] = {}
        for category, items in groups.items():
            ordered = sorted(item["ms"] for item in items)
            result[arm][category] = {"n": len(items),
                **{key: sum(item[key] for item in items) for key in
                   ("sources_complete", "sources_any", "originals_complete", "originals_available",
                    "labels_available", "other_refs", "excerpts", "characters")},
                "median_ms": round(median(ordered), 3), "p95_ms": ordered[(95 * len(items) + 99) // 100 - 1]}
    return result


def run(args):
    engines = {"published": args.baseline / "memlayer/evidence_search.py",
               "candidate": ROOT / "memlayer/evidence_search.py"}
    modules = {name: load(name, file) for name, file in engines.items()}
    dataset = longmemeval if args.suite == "longmemeval" else locomo
    sample = set(read(args.capture)) if args.capture else set()
    examples, rows = [], []
    counts = Counter()
    for n, (case, records) in enumerate(dataset(args.dataset)):
        category = case["category"]
        if args.per_category and counts[category] >= args.per_category and case["id"] not in sample:
            continue
        counts[category] += 1
        question = case["question"]
        facets = [part.strip() for part in re.split(r"[?？；;]+", question) if part.strip()]
        queries = list(dict.fromkeys([question, *facets[:4]])) if len(facets) > 1 else [question]
        pair = {"id": case["id"], "category": category}
        shown = {}
        for arm in ARM_NAMES[::(1 if n % 2 else -1)]:
            engine = modules[arm]
            start = perf_counter()
            snippets = engine.candidate_passages(records, queries, args.budget)
            elapsed = (perf_counter() - start) * 1000
            pair[arm] = examine(case, records, snippets, elapsed, engine.terms)
            if case["id"] in sample:
                shown[arm] = "\n\n".join(
                    f"[Record {index + 1}]\n" + (text if text.startswith("Date: ") else
                      records[index]["text"].partition("\n")[0] + "\n" + text)
                    for index, text in snippets)
        if shown:
            examples.append({**case, "contexts": shown, "suite": args.suite})
        rows.append(pair)
        if len(rows) % 100 == 0:
            print(args.suite, len(rows), flush=True)
    result = {"suite": args.suite, "dataset_sha256": digest(args.dataset), "budget": args.budget,
              "source_sha256": {name: digest(file) for name, file in engines.items()},
              "summary": summary(rows), "per_question": rows}
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.capture:
        assert {case["id"] for case in examples} == sample
        args.output.with_name(args.output.stem + "-contexts.json").write_text(
            json.dumps(examples, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({arm: value["all"] for arm, value in result["summary"].items()}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--suite", choices=("longmemeval", "locomo"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--budget", type=int, default=7500)
    parser.add_argument("--per-category", type=int)
    run(parser.parse_args())
