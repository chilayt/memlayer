"""Portable offline public-benchmark retrieval reproduction script for Memlayer.

Reproduces the two-release x two-path (default + evidence) retrieval evaluation on
user-supplied local copies of LongMemEval-S and/or LoCoMo-10 under a fixed character budget.

Requirements:
  - Python 3.11+ (tested on Python 3.13.3), standard library only (zero external packages).
  - Local checkouts of the two Memlayer release snapshots containing `memlayer/`.
  - Local copies of `longmemeval_s_cleaned.json` and/or `locomo10.json`.

Guarantees:
  - Zero hardcoded paths, zero network access, zero LLM calls, zero secret reads.
  - Strict subprocess isolation between release A and release B (no module sharing).
  - Never prints public dataset questions, contexts, or reference answers to stdout.
  - Emits decoupled 6-key reader JSONLs (`suite, id, arm, question, date, context`),
    separate gold JSONLs, per-question retrieval metrics, `per_question_hashes.json`,
    and `summary.json`.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
from time import perf_counter

DEFAULT_BUDGET = 7500
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def normalized(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def chunk_sessions(sessions: list[tuple[str, str, list[tuple[str, str, str]]]]) -> list[dict]:
    """Standard shared.chunk segmentation (<=6 turns or <=1,250 chars per chunk, Date header)."""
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


def pack_blocks(items: list[tuple[str, str, str]], budget: int) -> list[tuple[str, str]]:
    kept: list[tuple[str, str]] = []
    remaining = budget
    for session, date, text in items:
        block = text if text.startswith("Date: ") else f"Date: {date}\n{text}"
        if len(block) + 2 <= remaining:
            kept.append((session, block))
            remaining -= len(block) + 2
    return kept


def load_longmemeval(path: Path):
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        qid = row["question_id"]
        abstain = qid.endswith("_abs")
        gold = set(row["answer_session_ids"]) if not abstain else set()
        sessions = []
        turns = []
        for sid, date, messages in zip(
            row["haystack_session_ids"], row["haystack_dates"], row["haystack_sessions"], strict=True
        ):
            sessions.append((sid, date, [(sid, item["role"], item["content"]) for item in messages]))
            if sid in gold:
                turns.extend((sid, item["content"]) for item in messages if item.get("has_answer"))
        yield qid, sessions, [{
            "id": qid,
            "category": "abstention" if abstain else row["question_type"],
            "question": row["question"],
            "date": row["question_date"],
            "gold": str(row["answer"]),
            "abstain": abstain,
            "turns": turns,
            "gold_sessions": sorted(gold),
        }]


def load_locomo(path: Path):
    docs = json.loads(path.read_text(encoding="utf-8"))
    for doc in docs:
        conv = doc["conversation"]
        keys = sorted(
            (key for key in conv if re.fullmatch(r"session_\d+", key)),
            key=lambda key: int(key.split("_")[1]),
        )
        sessions, by_ref = [], {}
        for sid in keys:
            turns = []
            for item in conv[sid]:
                text = item["text"]
                if item.get("blip_caption"):
                    text += f' [Image caption: {item["blip_caption"]}]'
                turns.append((item["dia_id"], item["speaker"], text))
                by_ref[item["dia_id"]] = (sid, item["text"])
            sessions.append((sid, conv[f"{sid}_date_time"], turns))
        cases = []
        for i, raw in enumerate(doc["qa"]):
            abstain = raw["category"] == 5
            refs = [label.strip("() ") for label in raw.get("evidence", [])]
            evidence = [] if abstain else [by_ref[label] for label in refs if label in by_ref]
            cases.append({
                "id": f"{doc['sample_id']}:{i}",
                "category": str(raw["category"]),
                "question": raw["question"],
                "date": "",
                "abstain": abstain,
                "gold": "Not mentioned" if abstain else str(raw.get("answer", "")),
                "turns": evidence,
                "gold_sessions": sorted({sid for sid, _ in evidence}),
            })
        yield doc["sample_id"], sessions, cases


def evaluate_packet(case: dict, packet: list[tuple[str, str]], budget: int) -> tuple[str, dict]:
    sources = sorted({session for session, _ in packet})
    sources_set = set(sources)
    annotated = set(case["gold_sessions"])
    originals = [(session, normalized(text)) for session, text in case["turns"] if text.strip()]
    norm_packet = [(session, normalized(text)) for session, text in packet]
    found = [
        i for i, (session, quote) in enumerate(originals)
        if quote and any(session == seen and quote in text for seen, text in norm_packet)
    ]
    body = "\n\n".join(text for _, text in packet)
    assert len(body) <= budget, f"Budget exceeded ({len(body)} > {budget}) on {case['id']}"
    return body, {
        "sources": sources,
        "context_sha256": sha256_text(body),
        "source_any": bool(sources_set & annotated),
        "source_complete": bool(annotated) and annotated <= sources_set,
        "original_complete": bool(originals) and len(originals) == len(found),
        "originals_found": found,
        "original_count": len(originals),
        "annotated_original": bool(originals),
        "has_source_labels": bool(annotated),
        "outside_annotated_sessions": len(sources_set - annotated) if annotated else len(sources_set),
        "stated_unknown_excerpts": len(packet) if case["abstain"] else None,
        "abstention_brought_in": bool(packet) if case["abstain"] else None,
        "excerpts": len(packet),
        "characters": len(body),
    }


# ---------------- Isolated Subprocess Worker Mode ----------------

class _InMemoryReadOnlyStore:
    def __init__(self, facts: list[dict], fact_valid_at_fn):
        self._facts = facts
        self._by_id = {f["id"]: f for f in facts}
        self._fact_valid_at = fact_valid_at_fn

    def on_retract(self, _cb) -> None:
        return None

    def get_fact(self, fact_id: str) -> dict | None:
        row = self._by_id.get(fact_id)
        return dict(row) if row is not None else None

    def has_approved_candidate(self, _fact_id: str) -> bool:
        return False

    def query(
        self,
        project: str,
        subject: str | None = None,
        mode: str = "current",
        include_inferred: bool = False,
        confirmed_only: bool = True,
        *,
        as_of: datetime | None = None,
    ) -> list[dict]:
        out = []
        for f in self._facts:
            if f["project"] != project:
                continue
            if subject is not None and f["subject"] != subject:
                continue
            if confirmed_only and not f["confirmed"]:
                continue
            if not include_inferred and f["perspective"] == "inferred":
                continue
            if mode == "current":
                if f["status"] != "current":
                    continue
                if as_of is not None and not self._fact_valid_at(f, as_of):
                    continue
            elif f["status"] == "retracted":
                continue
            out.append(dict(f))
        return out


def _run_worker(version_dir: Path, budget: int) -> None:
    mem_dir = (version_dir / "memlayer").resolve() if (version_dir / "memlayer").is_dir() else version_dir.resolve()
    os.environ["MEMLAYER_SEMANTIC"] = "0"
    os.environ["MEMLAYER_SUBQUERY"] = "1"
    os.environ.pop("MEMLAYER_LOCAL_EMBEDDING", None)
    sys.path.insert(0, str(mem_dir))

    import bridge as bridge_mod
    import evidence_search as es_mod
    import mcp_stdio as mcp_mod
    import memlayer as memlayer_mod

    for mod in (bridge_mod, es_mod, mcp_mod, memlayer_mod):
        mpath = Path(mod.__file__).resolve()
        assert str(mpath).startswith(str(mem_dir)), f"Module leak: {mpath} not under {mem_dir}"

    svc = object.__new__(bridge_mod.BridgeService)
    svc.lock = threading.RLock()
    svc.store = _InMemoryReadOnlyStore([], memlayer_mod.fact_valid_at)
    svc._evidence_indexes = bridge_mod.EvidenceIndexCache()
    if hasattr(bridge_mod, "LexicalIndexCache"):
        svc._lexical_indexes = bridge_mod.LexicalIndexCache()
    svc._recall_local = threading.local()
    svc.semantic_backend = "disabled"
    svc.semantic_enabled = False
    svc.semantic_mode = "shadow"
    svc.semantic = None
    svc.local_reranker = None
    svc.local_reranker_status = "unconfigured"
    svc.emb_cache = None
    svc.semantic_status = "disabled"
    svc.semantic_reconcile_warning = None

    state = {"records": [], "ev_index": None, "ev_index_ms": 0.0, "meta_by_fid": {}, "project": "", "subject": "public-history"}
    sys.stdout.write(json.dumps({
        "ok": True,
        "bridge_sha256": sha256_file(mem_dir / "bridge.py"),
        "evidence_search_sha256": sha256_file(mem_dir / "evidence_search.py"),
        "has_recall_ranker": (mem_dir / "recall_ranker.py").is_file(),
    }) + "\n")
    sys.stdout.flush()

    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        op = req["op"]
        if op == "quit":
            sys.stdout.write(json.dumps({"ok": True}) + "\n")
            sys.stdout.flush()
            break
        if op == "load_corpus":
            project = req["project"]
            records = req["records"]
            facts = []
            meta_by_fid = {}
            for i, rec in enumerate(records):
                fid = f"f_{i:06d}"
                rec_ts = f"2026-01-01T{(i // 3600) % 24:02d}:{(i // 60) % 60:02d}:{i % 60:02d}+00:00"
                facts.append({
                    "id": fid, "project": project, "subject": state["subject"],
                    "perspective": "self", "status": "current", "confirmed": True,
                    "valid_from": "2026-01-01T00:00:00+00:00", "valid_to": None,
                    "recorded_at": rec_ts, "source_ids": [f"chunk_{i:06d}"],
                    "tags": [], "text": rec["text"],
                })
                first_line = rec["text"].splitlines()[0] if rec["text"] else ""
                date_str = first_line[6:] if first_line.startswith("Date: ") else ""
                meta_by_fid[fid] = (rec["session"], date_str)
            svc.store = _InMemoryReadOnlyStore(facts, memlayer_mod.fact_valid_at)
            if hasattr(svc, "_lexical_indexes"):
                svc._lexical_indexes.clear()
            svc._evidence_indexes.clear()
            t0 = perf_counter()
            ev_index = es_mod.EvidenceIndex(records)
            ev_index_ms = (perf_counter() - t0) * 1000.0
            state.update({"records": records, "ev_index": ev_index, "ev_index_ms": ev_index_ms, "meta_by_fid": meta_by_fid, "project": project})
            sys.stdout.write(json.dumps({"ok": True, "ev_index_ms": round(ev_index_ms, 4)}) + "\n")
            sys.stdout.flush()
            continue
        if op == "query_default":
            q = req["query"]
            t0 = perf_counter()
            raw_rows = svc.recall(state["project"], state["subject"], q, limit=5, include_inferred=False, confirmed_only=True, mode="current")
            short_rows = [mcp_mod.short_fact(r, focused=True) for r in raw_rows[:5]]
            blocks_in = [(*state["meta_by_fid"][sf["id"]], sf["text"]) for sf in short_rows]
            packet = pack_blocks(blocks_in, budget)
            dt_ms = (perf_counter() - t0) * 1000.0
            sys.stdout.write(json.dumps({"ok": True, "lookup_ms": round(dt_ms, 4), "index_ms": 0.0, "packet": packet}, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        if op == "query_evidence":
            q = req["query"]
            t0 = perf_counter()
            hits = es_mod.candidate_passages(state["records"], [q], budget, prepared=state["ev_index"])
            blocks_in = []
            for rec_idx, text in hits:
                rec = state["records"][rec_idx]
                first_line = rec["text"].splitlines()[0] if rec["text"] else ""
                date_str = first_line[6:] if first_line.startswith("Date: ") else ""
                blocks_in.append((rec["session"], date_str, text))
            packet = pack_blocks(blocks_in, budget)
            dt_ms = (perf_counter() - t0) * 1000.0
            sys.stdout.write(json.dumps({"ok": True, "lookup_ms": round(dt_ms, 4), "index_ms": round(state["ev_index_ms"], 4), "packet": packet}, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        raise ValueError(f"Unknown worker op: {op}")


# ---------------- Orchestrator Mode ----------------

class _WorkerClient:
    def __init__(self, script_path: Path, ver_dir: Path, budget: int):
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(script_path), "--worker", str(ver_dir), "--budget-chars", str(budget)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", bufsize=1, creationflags=CREATE_NO_WINDOW,
        )
        assert self.proc.stdout is not None and self.proc.stdin is not None
        hello = self.proc.stdout.readline()
        if not hello:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            self.proc.kill()
            raise RuntimeError(f"Worker startup failed: {err}")
        self.hello = json.loads(hello)
        assert self.hello.get("ok") is True, self.hello

    def call(self, payload: dict) -> dict:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"Worker crashed: {err}")
        resp = json.loads(line)
        assert resp.get("ok") is True, resp
        return resp

    def close(self) -> None:
        try:
            self.call({"op": "quit"})
        except Exception:
            pass
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _timing_stats(vals: list[float]) -> dict | None:
    if not vals:
        return None
    s = sorted(vals)
    return {
        "n": len(s),
        "p50_ms": round(statistics.median(s), 3),
        "p95_ms": round(s[max(0, min(len(s) - 1, math.ceil(0.95 * len(s)) - 1))], 3),
        "max_ms": round(s[-1], 3),
    }


def _summarize_rows(rows: list[dict]) -> dict:
    ans = [r for r in rows if not r["abstain"]]
    abstain = [r for r in rows if r["abstain"]]
    labeled = [r for r in rows if r["has_source_labels"]]
    annotated = [r for r in rows if r["annotated_original"]]
    cold = [r["lookup_ms"] for r in rows if r["first_in_corpus"]]
    warm = [r["lookup_ms"] for r in rows if not r["first_in_corpus"]]
    return {
        "n_total": len(rows),
        "n_answerable": len(ans),
        "n_abstention": len(abstain),
        "n_with_source_labels": len(labeled),
        "n_with_annotated_original": len(annotated),
        "source_any": sum(1 for r in labeled if r["source_any"]),
        "source_complete": sum(1 for r in labeled if r["source_complete"]),
        "original_complete": sum(1 for r in annotated if r["original_complete"]),
        "abstention_brought_in_queries": sum(1 for r in abstain if r["abstention_brought_in"]),
        "abstention_brought_in_excerpts": sum(r["stated_unknown_excerpts"] or 0 for r in abstain),
        "outside_annotated_sessions_on_labeled": sum(r["outside_annotated_sessions"] for r in labeled),
        "mean_characters": round(sum(r["characters"] for r in rows) / max(1, len(rows)), 1),
        "cold_lookup": _timing_stats(cold),
        "warm_lookup": _timing_stats(warm),
    }


def _run_suite(
    suite: str,
    dataset_path: Path,
    out_dir: Path,
    workers: dict[str, _WorkerClient],
    label_a: str,
    label_b: str,
    budget: int,
    max_questions: int | None,
) -> tuple[dict, dict]:
    arms = (f"{label_a}_default", f"{label_b}_default", f"{label_a}_evidence", f"{label_b}_evidence")
    ret_dir = out_dir / "retrieval"
    rdr_dir = out_dir / "reader_inputs"
    gold_dir = out_dir / "gold"
    for d in (ret_dir, rdr_dir, gold_dir):
        d.mkdir(parents=True, exist_ok=True)

    loader = load_longmemeval if suite == "longmemeval" else load_locomo
    ret_fhs = {a: (ret_dir / f"{suite}_{a}.jsonl").open("w", encoding="utf-8", newline="\n") for a in arms}
    rdr_fhs = {a: (rdr_dir / f"{suite}_{a}.jsonl").open("w", encoding="utf-8", newline="\n") for a in arms}
    gold_fh = (gold_dir / f"{suite}_gold.jsonl").open("w", encoding="utf-8", newline="\n")

    per_arm_rows: dict[str, list[dict]] = {a: [] for a in arms}
    per_arm_hashes: dict[str, dict[str, str]] = {a: {} for a in arms}
    q_count = 0

    try:
        for corpus_id, sessions, cases in loader(dataset_path):
            if max_questions is not None and q_count >= max_questions:
                break
            records = chunk_sessions(sessions)
            proj = f"repro_{suite[:3]}_{re.sub(r'[^A-Za-z0-9._-]', '_', corpus_id)}"
            for lbl in (label_a, label_b):
                workers[lbl].call({"op": "load_corpus", "project": proj, "records": records})

            for idx_in_corpus, c in enumerate(cases):
                if max_questions is not None and q_count >= max_questions:
                    break
                gold_fh.write(json.dumps({
                    "suite": suite, "corpus": corpus_id, "id": c["id"],
                    "category": c["category"], "abstain": c["abstain"],
                    "gold": c["gold"], "gold_sessions": c["gold_sessions"],
                    "original_count": len([t for _, t in c["turns"] if t.strip()]),
                    "turns": c["turns"],
                }, ensure_ascii=False) + "\n")

                # Alternate 4 arms per question
                shift = q_count % 4
                order = arms[shift:] + arms[:shift]
                for arm in order:
                    lbl, kind = arm.rsplit("_", 1)
                    resp = workers[lbl].call({"op": f"query_{kind}", "query": c["question"]})
                    packet = [tuple(x) for x in resp["packet"]]
                    context, stats = evaluate_packet(c, packet, budget)
                    ret_row = {
                        "suite": suite, "id": c["id"], "arm": arm,
                        "category": c["category"], "abstain": c["abstain"],
                        "first_in_corpus": idx_in_corpus == 0,
                        "lookup_ms": resp["lookup_ms"], "index_ms": resp["index_ms"],
                        **stats,
                    }
                    ret_fhs[arm].write(json.dumps(ret_row, ensure_ascii=False) + "\n")
                    rdr_fhs[arm].write(json.dumps({
                        "suite": suite, "id": c["id"], "arm": arm,
                        "question": c["question"], "date": c["date"], "context": context,
                    }, ensure_ascii=False) + "\n")
                    per_arm_rows[arm].append(ret_row)
                    per_arm_hashes[arm][c["id"]] = stats["context_sha256"]
                q_count += 1
    finally:
        gold_fh.close()
        for fh in (*ret_fhs.values(), *rdr_fhs.values()):
            fh.close()

    suite_summary = {
        "dataset_sha256": sha256_file(dataset_path),
        "questions_evaluated": q_count,
        "arms": {a: _summarize_rows(per_arm_rows[a]) for a in arms},
    }
    return suite_summary, per_arm_hashes


def main() -> None:
    parser = argparse.ArgumentParser(description="Portable offline retrieval reproduction for two Memlayer releases.")
    parser.add_argument("--worker", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--beta7-dir", type=Path, help="Path to baseline release checkout (contains memlayer/)")
    parser.add_argument("--beta8-dir", type=Path, help="Path to candidate release checkout (contains memlayer/)")
    parser.add_argument("--label-a", default="beta7", help="Arm prefix for first release (default: beta7)")
    parser.add_argument("--label-b", default="beta8", help="Arm prefix for second release (default: beta8)")
    parser.add_argument("--longmemeval-json", type=Path, default=None, help="Path to local longmemeval_s_cleaned.json")
    parser.add_argument("--locomo-json", type=Path, default=None, help="Path to local locomo10.json")
    parser.add_argument("--out-dir", type=Path, default=None, help="Output directory for reproduced artifacts")
    parser.add_argument("--budget-chars", type=int, default=DEFAULT_BUDGET, help="Context char budget (default: 7500)")
    parser.add_argument("--max-questions", type=int, default=None, help="Optional limit per suite for smoke checks")
    parser.add_argument("--verify-hashes", type=Path, default=None, help="Optional reference per_question_hashes.json to check parity")
    parser.add_argument("--verify-report", type=Path, help="Check complete datasets and aggregate context hashes against the published report")
    args = parser.parse_args()

    if args.worker is not None:
        _run_worker(args.worker, args.budget_chars)
        return

    if not args.beta7_dir or not args.beta8_dir or not args.out_dir:
        parser.error("--beta7-dir, --beta8-dir, and --out-dir are required")
    if not args.longmemeval_json and not args.locomo_json:
        parser.error("Provide at least one of --longmemeval-json or --locomo-json")

    if args.label_a == args.label_b or not all(re.fullmatch(r"[A-Za-z0-9_-]+", label) for label in (args.label_a, args.label_b)):
        parser.error("Use distinct labels containing letters, digits, hyphens or underscores.")
    if args.budget_chars <= 0 or (args.max_questions is not None and args.max_questions <= 0):
        parser.error("The budget and question limit must be positive.")
    if args.verify_report and args.max_questions:
        parser.error("Report verification requires complete datasets.")
    if args.out_dir.exists() and (not args.out_dir.is_dir() or any(args.out_dir.iterdir())):
        parser.error("Choose a new or empty output directory.")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    script_path = Path(__file__).resolve()
    workers = {}
    try:
        for label, path in ((args.label_a, args.beta7_dir), (args.label_b, args.beta8_dir)):
            workers[label] = _WorkerClient(script_path, path, args.budget_chars)
    except BaseException:
        for worker in workers.values():
            worker.close()
        raise

    summary = {
        "protocol_budget_chars": args.budget_chars,
        "timing_scope": "in_process_kernel_only_no_sqlite_http_ipc",
        "reader_scoring_completed": False,
        "releases": {
            args.label_a: workers[args.label_a].hello,
            args.label_b: workers[args.label_b].hello,
        },
        "suites": {},
    }
    hashes_out = {}

    try:
        if args.longmemeval_json:
            s_sum, s_hash = _run_suite(
                "longmemeval", args.longmemeval_json, args.out_dir, workers,
                args.label_a, args.label_b, args.budget_chars, args.max_questions,
            )
            summary["suites"]["longmemeval"] = s_sum
            hashes_out["longmemeval"] = s_hash
        if args.locomo_json:
            s_sum, s_hash = _run_suite(
                "locomo", args.locomo_json, args.out_dir, workers,
                args.label_a, args.label_b, args.budget_chars, args.max_questions,
            )
            summary["suites"]["locomo"] = s_sum
            hashes_out["locomo"] = s_hash
    finally:
        for w in workers.values():
            w.close()

    summary["context_manifest"] = {
        suite: {
            arm: hashlib.sha256("".join(f"{qid} {digest}\n" for qid, digest in sorted(qmap.items())).encode("utf-8")).hexdigest()
            for arm, qmap in arms.items()
        } for suite, arms in hashes_out.items()
    }
    if args.verify_report:
        reference = json.loads(args.verify_report.read_text(encoding="utf-8"))
        summary["report_match"] = (
            args.budget_chars == reference["protocol"]["budget_chars"]
            and all(
                reference["datasets"][suite]["sha256"] == runs["dataset_sha256"]
                and reference["datasets"][suite]["count"] == runs["questions_evaluated"]
                and reference["context_manifest"][suite] == summary["context_manifest"][suite]
                for suite, runs in summary["suites"].items()
            )
        )
    if args.verify_hashes is not None:
        ref = json.loads(args.verify_hashes.read_text(encoding="utf-8"))
        parity = {}
        all_ok = True
        for suite, arm_map in hashes_out.items():
            parity[suite] = {}
            for arm, qmap in arm_map.items():
                checked = 0
                matched = 0
                for qid, sha in qmap.items():
                    checked += 1
                    if ref.get(suite, {}).get(arm, {}).get(qid) == sha:
                        matched += 1
                    else:
                        all_ok = False
                parity[suite][arm] = {"checked": checked, "matched": matched, "all_match": checked == matched}
        summary["hash_parity_verification"] = {"all_match": all_ok, "details": parity}

    (args.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.out_dir / "per_question_hashes.json").write_text(json.dumps(hashes_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if not summary.get("report_match", True) or not summary.get("hash_parity_verification", {}).get("all_match", True):
        raise SystemExit("Verification mismatch. See summary.json.")


if __name__ == "__main__":
    main()
