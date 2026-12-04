"""Local, ID-only observations linking Memlayer evidence to reply feedback."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from mcp_stdio import MemlayerBridge

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,159}")
VERDICTS = ("missed", "wrong_scope", "not_applied", "stale", "less_rework")
TERMINAL = {"committed", "aborted", "not-injected"}


def identifier(value, name):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError(f"Invalid {name}. Supply a local ID, not a path or text.")
    return value


def ids(values, prefix):
    if not isinstance(values, list) or any(
        not isinstance(value, str) or not re.fullmatch(prefix + r"_[a-f0-9]{16}", value) for value in values
    ):
        raise ValueError(f"Invalid {prefix}_ ID list.")
    return list(dict.fromkeys(values))


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("A source timestamp is required.")
    at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError("A source timestamp must include its timezone.")
    return at.astimezone(timezone.utc).isoformat()


def verdict(reason, fact_id, included, at):
    if reason not in VERDICTS:
        raise ValueError("Unknown feedback verdict.")
    if fact_id is not None:
        ids([fact_id], "f")
    if reason in {"wrong_scope", "not_applied"} and fact_id not in included:
        raise ValueError("This feedback must reference a memory included in the turn.")
    if reason == "missed" and fact_id is not None:
        raise ValueError("Missed feedback applies to the whole reply.")
    return {"verdict": reason, "fact_id": fact_id, "at": timestamp(at)}


def observation(host, project, reply, at, phase, recalled, included, candidates):
    return {
        "host": host, "project": identifier(project, "project"), "reply_id": identifier(reply, "reply ID"),
        "at": timestamp(at), "phase": phase, "recalled_ids": ids(recalled, "f") if recalled is not None else None,
        "included_ids": ids(included, "f"), "candidate_ids": ids(candidates, "c"), "feedback": [],
    }


def dsh_project(value):
    # Older audit files contain the already-resolved root from the DSH worker.
    # Match its projectKey for those rows without persisting the path.
    root = re.sub(r"/+", "/", value.strip().replace("\\", "/")).rstrip("/")
    windows_path = bool(re.match(r"^[a-z]:(/|$)", root, flags=re.IGNORECASE))
    if root.startswith("/") or windows_path:
        normalized = root.lower() if windows_path or os.name == "nt" else root
        return "p_" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
    return value


def read_dsh(audit: Path):
    """Read completed DSH audit turns. Preserve unknown lookup results as null."""
    latest = {}
    with audit.open(encoding="utf-8") as source:
        for line in source:
            if line.endswith("\n") and line.strip():
                row = json.loads(line)
                if row.get("injectionId") and row.get("phase") in TERMINAL:
                    latest[row["injectionId"]] = row
    for reply, row in latest.items():
        phase = row.get("phase")
        if phase not in TERMINAL or not row.get("project"):
            continue
        recalled = row.get("recalledIds", []) if phase == "committed" or row.get("recallCompleted") is True else None
        included = row.get("includedIds", []) if phase == "committed" else []
        yield observation("dsh", dsh_project(row["project"]), reply, row["at"], phase, recalled, included, [])


def read_studio(conversation: Path, project: str):
    """Read the existing cowriting record, including only completed visible replies."""
    messages = json.loads(conversation.read_text(encoding="utf-8"))["messages"]
    for row in messages:
        if row.get("role") != "assistant" or row.get("incomplete") or row.get("hiddenAt"):
            continue
        included = row.get("memoryEvidence")
        if not isinstance(included, list):
            continue
        candidate = (row.get("memorySuggestion") or {}).get("id")
        entry = observation("studio", project, row["id"], row["at"], "completed", row.get("memoryRecalled"),
                            included, [candidate] if candidate else [])
        entry["feedback"] = [
            verdict(item["reason"], item.get("factId"), included, item["at"])
            for item in row.get("memoryFeedback", [])
        ]
        yield entry



def read_ecommerce(export: Path):
    """Read the host's versioned ID-only export from a file or standard input."""
    text = sys.stdin.read() if export == Path("-") else export.read_text(encoding="utf-8-sig")
    document = json.loads(text)
    if (isinstance(document, dict) and document.get("ok") is True
            and document.get("app") == "ecommerce" and document.get("command") == "memory usage"):
        document = document.get("data")
    if not isinstance(document, dict) or document.get("schema") != 1 or not isinstance(document.get("rows"), list):
        raise ValueError("Invalid ecommerce usage export.")
    for row in document["rows"]:
        if not isinstance(row, dict) or type(row.get("adopted")) is not bool:
            raise ValueError("Invalid ecommerce observation.")
        entry = observation("ecommerce", row["project"], row["reply_id"], row["at"], "completed",
                            row["recalled_ids"], row["included_ids"], row["candidate_ids"])
        entry["adopted"] = row["adopted"]
        yield entry

def open_journal(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE IF NOT EXISTS usage_observations (
        host TEXT, project TEXT, reply_id TEXT, entry TEXT,
        PRIMARY KEY(host, project, reply_id)
    )""")
    return con


def lookup(con, host, project, reply):
    row = con.execute("SELECT entry FROM usage_observations WHERE host=? AND project=? AND reply_id=?",
                      (host, project, reply)).fetchone()
    return json.loads(row[0]) if row else None


def save(con, entry):
    con.execute("INSERT OR REPLACE INTO usage_observations VALUES (?,?,?,?)",
                (entry["host"], entry["project"], entry["reply_id"], json.dumps(entry)))


def merge_feedback(old, current):
    by_fact = {row["fact_id"]: row for row in old}
    for row in current:
        previous = by_fact.get(row["fact_id"])
        if not previous or row["at"] >= previous["at"]:
            by_fact[row["fact_id"]] = row
    return list(by_fact.values())


def import_rows(con, rows):
    count = 0
    for entry in rows:
        previous = lookup(con, entry["host"], entry["project"], entry["reply_id"])
        if previous:
            if entry["at"] < previous["at"]:
                continue
            entry["candidate_ids"] = ids(previous["candidate_ids"] + entry["candidate_ids"], "c")
            kept = [row for row in previous["feedback"] if row["verdict"] not in {"not_applied", "wrong_scope"}
                    or row["fact_id"] in entry["included_ids"]]
            entry["feedback"] = merge_feedback(kept, entry["feedback"])
            if previous.get("adopted") is True:
                entry["adopted"] = True
        save(con, entry)
        count += 1
    return count


def summarize(con):
    totals = {}
    for (payload,) in con.execute("SELECT entry FROM usage_observations ORDER BY host, project, reply_id"):
        row = json.loads(payload)
        key = (row["host"], row["project"])
        bucket = totals.setdefault(key, {
            "host": key[0], "project": key[1], "observed_turns": 0, "known_recalls": 0,
            "empty_recalls": 0, "with_recalled_memory": 0, "known_adoptions": 0, "adopted_replies": 0,
            "with_included_memory": 0, "with_feedback": 0, "feedback": Counter(), "candidates": set(),
        })
        bucket["observed_turns"] += 1
        bucket["known_recalls"] += row["recalled_ids"] is not None
        bucket["empty_recalls"] += row["recalled_ids"] == []
        bucket["with_recalled_memory"] += bool(row["recalled_ids"])
        bucket["known_adoptions"] += row.get("adopted") is not None
        bucket["adopted_replies"] += row.get("adopted") is True
        bucket["with_included_memory"] += bool(row["included_ids"])
        bucket["with_feedback"] += bool(row["feedback"])
        bucket["feedback"].update(item["verdict"] for item in row["feedback"])
        bucket["candidates"].update(row["candidate_ids"])
    for bucket in totals.values():
        bucket["observed_candidates"] = len(bucket.pop("candidates"))
        bucket["candidates_per_10_observed_turns"] = round(
            10 * bucket["observed_candidates"] / bucket["observed_turns"], 2)
    return list(totals.values())


def pending_age(bridge, now):
    candidates = bridge.pending()
    ages = [max(0, (now - datetime.fromisoformat(timestamp(row["created_at"]))).total_seconds())
            for row in candidates]
    return {"project": bridge.project, "subject": bridge.subject, "pending": len(ages),
            "oldest_pending_hours": round(max(ages) / 3600, 2) if ages else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    dsh = commands.add_parser("import-dsh")
    dsh.add_argument("audit", type=Path)
    studio = commands.add_parser("import-studio")
    studio.add_argument("conversation", type=Path)
    studio.add_argument("--project", required=True)
    ecommerce = commands.add_parser("import-ecommerce")
    ecommerce.add_argument("export", type=Path, help="CLI JSON export or - for standard input")
    feedback = commands.add_parser("feedback")
    feedback.add_argument("host", choices=("dsh", "studio", "ecommerce"))
    feedback.add_argument("project")
    feedback.add_argument("reply_id")
    feedback.add_argument("verdict", choices=VERDICTS)
    feedback.add_argument("--fact-id")
    feedback.add_argument("--candidate-id", action="append", default=[])
    summary = commands.add_parser("summary")
    summary.add_argument("--bridge")
    summary.add_argument("--project")
    summary.add_argument("--subject", default="author-note")
    args = parser.parse_args()
    if args.command == "summary" and bool(args.bridge) != bool(args.project):
        parser.error("--bridge and --project must be given together for pending-queue counts")
    con = open_journal(args.journal)
    try:
        with con:
            if args.command != "summary":
                con.execute("BEGIN IMMEDIATE")
            if args.command == "import-dsh":
                result = {"imported": import_rows(con, read_dsh(args.audit))}
            elif args.command == "import-studio":
                result = {"imported": import_rows(con, read_studio(args.conversation, args.project))}
            elif args.command == "import-ecommerce":
                result = {"imported": import_rows(con, read_ecommerce(args.export))}
            elif args.command == "feedback":
                row = lookup(con, args.host, args.project, args.reply_id)
                if row is None:
                    raise ValueError("Reply not found. Import its local observation first.")
                event = verdict(args.verdict, args.fact_id, row["included_ids"], datetime.now(timezone.utc).isoformat())
                row["feedback"] = merge_feedback(row["feedback"], [event])
                row["candidate_ids"] = ids(row["candidate_ids"] + args.candidate_id, "c")
                save(con, row)
                result = row
            else:
                result = {"observed": summarize(con)}
                if args.bridge:
                    bridge = MemlayerBridge(args.bridge, args.project, args.subject)
                    result["pending_queue"] = pending_age(bridge, datetime.now(timezone.utc))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, KeyError) as error:
        parser.exit(2, f"{error}\n")
    finally:
        con.close()


if __name__ == "__main__":
    main()
