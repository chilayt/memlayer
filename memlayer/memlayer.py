"""memlayer: Markdown-first shared memory layer.

Design rules:
- Markdown files are the source of truth; SQLite is a rebuildable index.
- Facts are append-only. Changes close old validity; retractions add tombstones.
- Event IDs are idempotency keys scoped by project. The complete event payload is
  stored beside each fact, so the idempotency ledger survives index loss.
- Candidate review is recoverable: rejecting a pending candidate also retracts
  any fact left by an interrupted approval.

Standard library only. Single-user oriented; see PROGRESS.md for maturity and boundaries.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
import warnings
from datetime import date, datetime, timezone
from pathlib import Path

from correction_equivalence import equivalent_wording, once_only, source_constraints

FRONT_KEYS = ("id", "project", "subject", "perspective", "status", "confirmed",
              "valid_from", "valid_to", "recorded_at", "source_ids", "tags", "tombstone",
              "event_id", "event_payload", "supersedes", "superseded_by", "group_review")
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
QUERY_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
                           r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", re.ASCII)
ISO_DAY_GLOB = "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]"
PERSPECTIVES = {"self", "relayed", "inferred"}
CANDIDATE_KEYS = ("id", "project", "subject", "perspective", "status", "source_event_id",
                  "content_hash", "created_at", "reviewed_at", "review_note", "fact_id", "suggested_fact_id", "suggested_action",
                  "source_quote", "scope_note")
CANDIDATE_DETAILS = {"source_quote": 2000, "scope_note": 256}
RETRACTION_KEYS = ("id", "project", "target_fact_id", "target_source_ids", "retracted_at",
                   "cascade_candidate_ids", "cascade_fact_ids", "reason")


class ReviewConflict(RuntimeError):
    """Raised when a review references stale candidate content or state."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_query_time(value: str, name: str = "as_of") -> datetime:
    message = f"{name} must be an ISO 8601 timestamp with a time zone."
    if not isinstance(value, str) or not QUERY_TIME_RE.fullmatch(value):
        raise ValueError(message)
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError(message) from exc


def _read_bound(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    # Older records may use date-only or naive UTC bounds.
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def fact_valid_at(fact: dict, instant: datetime) -> bool:
    if fact.get("status") not in {"current", "superseded"}:
        return False
    try:
        end = fact["valid_to"]
        return _read_bound(fact["valid_from"]) <= instant and (end is None or instant < _read_bound(end))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def current_instant() -> datetime:
    return _read_bound(now_iso())


def validate_event(event: dict) -> None:
    if not isinstance(event, dict):
        raise ValueError("event must be an object")
    for key in ("event_id", "project", "subject", "text"):
        if not isinstance(event.get(key), str) or not event[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if len(event["event_id"]) > 512 or len(event["text"]) > 100_000:
        raise ValueError("event_id or text is too large")
    if not PROJECT_RE.fullmatch(event["project"]):
        raise ValueError("project must be a safe storage key (hash external paths first)")
    if len(event["subject"]) > 256 or re.search(r"[\r\n\x00]", event["subject"]):
        raise ValueError("invalid subject")
    if event.get("perspective", "self") not in PERSPECTIVES:
        raise ValueError("perspective must be self, relayed or inferred")
    if not isinstance(event.get("tags", []), list):
        raise ValueError("tags must be an array")
    if event.get("supersedes") is not None and not isinstance(event["supersedes"], str):
        raise ValueError("supersedes must be a fact id")


def parse_md(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n(.*)$", raw, re.S)
    if not m:
        raise ValueError(f"bad fact file: {path}")
    rec = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            rec[key.strip()] = value.strip()
    rec["text"] = m.group(2).strip()
    for key in ("source_ids", "tags"):
        rec[key] = json.loads(rec.get(key) or "[]")
    for key in (*CANDIDATE_DETAILS, "group_review"):
        if key in rec:
            rec[key] = json.loads(rec[key])
    rec["confirmed"] = str(rec.get("confirmed", "true")).lower() == "true"
    for key in ("valid_from", "valid_to", "recorded_at", "tombstone",
                "event_id", "event_payload", "supersedes", "reviewed_at",
                "review_note", "fact_id", "suggested_fact_id", "suggested_action"):
        if rec.get(key) in ("", "null", "None"):
            rec[key] = None
    return rec


def render_md(fact: dict) -> str:
    lines = ["---"]
    for key in FRONT_KEYS:
        value = fact.get(key)
        if key in ("source_ids", "tags", "event_payload"):
            value = json.dumps(value if value is not None else ([] if key != "event_payload" else None),
                               ensure_ascii=False)
        elif key == "group_review":
            value = json.dumps(value, ensure_ascii=False)
        elif key == "confirmed":
            value = "true" if value else "false"
        elif value is None:
            value = "null"
        lines.append(f"{key}: {value}")
    lines.extend(("---", fact["text"], ""))
    return "\n".join(lines)


def review_note(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("review note must be a string")
    return value.replace("\r", " ").replace("\n", " ")[:1000]


def fact_review_hash(fact: dict) -> str:
    snapshot = {key: fact[key] for key in
                ("id", "project", "subject", "text", "source_ids", "status", "confirmed", "perspective")}
    # The Markdown reader uses universal newlines and strips surrounding whitespace.
    snapshot["text"] = snapshot["text"].replace("\r\n", "\n").replace("\r", "\n").strip()
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


class Store:
    def __init__(self, root: str | Path, *, retraction_mirror: str | Path | None = None):
        self.root = Path(root)
        # Mirror lives OUTSIDE the store root: rolling back the whole root
        # (memory + retractions) cannot lose a forget request.
        self.mirror = Path(retraction_mirror).resolve() if retraction_mirror else None
        if self.mirror:
            root_resolved = self.root.resolve()
            if self.mirror == root_resolved or root_resolved in self.mirror.parents:
                raise ValueError("retraction mirror must live outside the store root")
            (self.mirror / "retractions").mkdir(parents=True, exist_ok=True)
        self.read_failure: str | None = None
        self.memory = self.root / "memory"
        self.candidates_dir = self.root / "candidates"
        self.staging = self.root / "staging"
        self.retractions = self.root / "retractions"
        self.memory.mkdir(parents=True, exist_ok=True)
        self.candidates_dir.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir(parents=True, exist_ok=True)
        self.retractions.mkdir(parents=True, exist_ok=True)
        self._retracted_sources: set[tuple[str, str]] = set()
        self._retract_hooks: list = []
        self._retract_hook_errors: list = []
        self.db_path = self.root / "index.db"
        self.db = sqlite3.connect(self.db_path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()
        self.recovery = self._recover_pending()
        self._reconcile_all()
        self.retraction_replay = self._replay_retractions()
        self.staging_recovery = self._recover_staging()

    def on_retract(self, callback) -> None:
        """Register callback(fact_id) fired after a fact is closed as retracted.
        Covers direct retract, cascade, replay, retry (all via _close_fact)."""
        self._retract_hooks.append(callback)

    def _init_schema(self) -> None:
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            event_id TEXT PRIMARY KEY,
            fact_id TEXT,
            payload TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS queue (
            event_id TEXT PRIMARY KEY,
            fact_id TEXT,
            status TEXT,
            updated_at TEXT,
            payload TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS facts (
            id TEXT PRIMARY KEY,
            project TEXT, subject TEXT, perspective TEXT,
            status TEXT, confirmed INTEGER,
            valid_from TEXT, valid_to TEXT, recorded_at TEXT,
            source_ids TEXT, tags TEXT, text TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_facts_scope ON facts(project, subject, status);
        CREATE TABLE IF NOT EXISTS candidates (
            id TEXT PRIMARY KEY,
            project TEXT, subject TEXT, perspective TEXT,
            status TEXT, source_event_id TEXT, content_hash TEXT,
            created_at TEXT, reviewed_at TEXT, review_note TEXT,
            fact_id TEXT, text TEXT, suggested_fact_id TEXT, suggested_action TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_candidates_status ON candidates(status, project);
        CREATE TABLE IF NOT EXISTS candidate_details (
            id TEXT PRIMARY KEY,
            source_quote TEXT,
            scope_note TEXT
        );
        """)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(queue)")}
        if "payload" not in columns:
            self.db.execute("ALTER TABLE queue ADD COLUMN payload TEXT NOT NULL DEFAULT ''")
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(candidates)")}
        if "suggested_fact_id" not in columns:
            self.db.execute("ALTER TABLE candidates ADD COLUMN suggested_fact_id TEXT")
        if "suggested_action" not in columns:
            self.db.execute("ALTER TABLE candidates ADD COLUMN suggested_action TEXT")
        self.db.commit()

    @staticmethod
    def _event_key(project: str, event_id: str) -> str:
        return project + "\x00" + event_id

    @staticmethod
    def _event_fact_id(project: str, event_id: str) -> str:
        return "f_" + uuid.uuid5(uuid.NAMESPACE_URL,
                                project + "\x00" + event_id).hex[:16]

    @classmethod
    def _fact_from_event(cls, event: dict, fact_id: str | None = None) -> dict:
        eid = event["event_id"]
        perspective = event.get("perspective", "self")
        stamp = now_iso()
        return {
            "id": fact_id or cls._event_fact_id(event["project"], eid),
            "project": event["project"],
            "subject": event["subject"],
            "perspective": perspective,
            "status": "current",
            "confirmed": bool(event.get("confirmed", perspective != "inferred")),
            "valid_from": event.get("valid_from") or stamp,
            "valid_to": event.get("valid_to"),
            "recorded_at": event.get("at") or stamp,
            "source_ids": [event.get("source_msg") or eid],
            "tags": event.get("tags", []),
            "tombstone": None,
            "event_id": eid,
            "event_payload": dict(event),
            "supersedes": event.get("supersedes"),
            "text": event["text"],
        }

    def _path(self, fact: dict) -> Path:
        if not PROJECT_RE.fullmatch(fact["project"]):
            raise ValueError("unsafe project in fact")
        return self.memory / fact["project"] / f"{fact['id']}.md"

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
        try:
            tmp.write_text(text, encoding="utf-8", newline="\n")
            fd = os.open(tmp, os.O_RDWR)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, path)
            try:  # best-effort directory durability; Windows may refuse dir fds
                dir_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
        finally:
            if tmp.exists():
                tmp.unlink()

    def _write_fact(self, fact: dict) -> None:
        self._atomic_write(self._path(fact), render_md(fact))

    def _index(self, fact: dict) -> None:
        self.db.execute("INSERT OR REPLACE INTO facts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (fact["id"], fact["project"], fact["subject"], fact["perspective"],
                         fact["status"], 1 if fact["confirmed"] else 0,
                         fact["valid_from"], fact["valid_to"], fact["recorded_at"],
                         json.dumps(fact["source_ids"], ensure_ascii=False),
                         json.dumps(fact["tags"], ensure_ascii=False), fact["text"]))
        self.db.commit()

    @staticmethod
    def _payload_from_fact(fact: dict) -> dict:
        payload = fact.get("event_payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = None
        if isinstance(payload, dict):
            return payload
        event_id = fact.get("event_id") or (fact.get("source_ids") or ["legacy"])[0]
        return {
            "event_id": event_id,
            "project": fact["project"],
            "subject": fact["subject"],
            "text": fact["text"],
            "perspective": fact.get("perspective", "self"),
            "confirmed": fact.get("confirmed", False),
            "at": fact.get("recorded_at"),
            "source_msg": (fact.get("source_ids") or [event_id])[0],
            "tags": fact.get("tags", []),
            **({"supersedes": fact["supersedes"]} if fact.get("supersedes") else {}),
        }

    def _record_event(self, fact: dict, payload: dict | None = None) -> None:
        event = payload or self._payload_from_fact(fact)
        event_id = event["event_id"]
        key = self._event_key(fact["project"], event_id)
        self.db.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?)",
                        (key, fact["id"], json.dumps(event, ensure_ascii=False),
                         fact.get("recorded_at") or now_iso()))
        self.db.commit()

    def append(self, event: dict) -> dict:
        validate_event(event)
        project = event["project"]
        _src = event.get("source_msg")
        if _src and (project, _src) in self._retracted_sources:
            return {"blocked": True, "fact_id": None,
                    "reason": "source retracted; requires re-approval"}
        key = self._event_key(project, event["event_id"])
        row = self.db.execute("SELECT fact_id FROM events WHERE event_id=?", (key,)).fetchone()
        if row:
            return {"fact_id": row[0], "duplicate": True}
        fact = self._fact_from_event(event)
        path = self._path(fact)
        if path.exists():
            # A crash may have committed Markdown before the SQLite event row.
            # Re-index and return it without resetting a tombstone.
            existing = parse_md(path)
            if existing.get("supersedes") and existing["status"] != "retracted":
                self._close_predecessor(existing, legacy_retry=True)
            self._index(existing)
            self._record_event(existing, event)
            self.db.execute("UPDATE queue SET status='done',updated_at=? WHERE event_id=?",
                            (now_iso(), key))
            self.db.commit()
            return {"fact_id": existing["id"], "duplicate": True}
        if fact["supersedes"]:
            self._replacement_deadline(fact, self._open_predecessor(fact))
        payload = json.dumps(event, ensure_ascii=False)
        self.db.execute(
            "INSERT INTO queue(event_id,fact_id,status,updated_at,payload) VALUES (?,?,?,?,?)",
            (key, fact["id"], "pending", now_iso(), payload))
        self.db.commit()
        self._write_fact(fact)
        self._index(fact)
        if fact["supersedes"]:
            self._close_predecessor(fact)
        self._record_event(fact, event)
        self.db.execute("UPDATE queue SET status='done', updated_at=? WHERE event_id=?",
                        (now_iso(), key))
        self.db.commit()
        return {"fact_id": fact["id"], "duplicate": False}

    def _recover_pending(self) -> dict:
        recovered = 0
        unresolved = []
        rows = self.db.execute(
            "SELECT event_id,fact_id,payload FROM queue WHERE status='pending'").fetchall()
        for key, fact_id, raw_payload in rows:
            try:
                if not raw_payload:
                    old = self.db.execute("SELECT payload FROM events WHERE event_id=?", (key,)).fetchone()
                    raw_payload = old[0] if old else ""
                if not raw_payload:
                    unresolved.append(key)
                    continue
                event = json.loads(raw_payload)
                validate_event(event)
                path = self.memory / event["project"] / f"{fact_id}.md"
                fact = parse_md(path) if path.exists() else self._fact_from_event(event, fact_id)
                if not path.exists():
                    self._write_fact(fact)
                self._index(fact)
                if fact.get("supersedes") and fact["status"] != "retracted":
                    self._close_predecessor(fact, legacy_retry=True)
                self._record_event(fact, event)
                self.db.execute("UPDATE queue SET status='done',updated_at=? WHERE event_id=?",
                                (now_iso(), key))
                self.db.commit()
                recovered += 1
            except Exception as exc:
                self.db.rollback()
                unresolved.append(key)
                warnings.warn(f"memlayer: cannot recover {key}: {exc}")
        return {"recovered": recovered, "unresolved": unresolved}

    def _reconcile_all(self) -> int:
        self.db.execute("DELETE FROM facts")
        self.db.execute("DELETE FROM candidates")
        self.db.execute("DELETE FROM candidate_details")
        self.db.execute("DELETE FROM events")
        self.db.commit()
        count = 0
        grouped = []
        for path in self.memory.rglob("*.md"):
            try:
                fact = parse_md(path)
                self._index(fact)
                self._record_event(fact)
                if fact.get("group_review"):
                    grouped.append(fact)
                count += 1
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                warnings.warn(f"memlayer: skipping unreadable fact {path}: {exc}")
        for path in self.candidates_dir.rglob("*.md"):
            try:
                candidate = parse_md(path)
                self._index_candidate(candidate)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                warnings.warn(f"memlayer: skipping unreadable candidate {path}: {exc}")
        for fact in grouped:
            self._complete_group_members(fact)
        self.db.commit()
        return count

    def get_fact(self, fact_id: str) -> dict | None:
        cursor = self.db.execute("SELECT * FROM facts WHERE id=?", (fact_id,))
        row = cursor.fetchone()
        if not row:
            return None
        cols = [column[0] for column in cursor.description]
        item = dict(zip(cols, row))
        item["source_ids"] = json.loads(item["source_ids"])
        item["tags"] = json.loads(item["tags"])
        item["confirmed"] = bool(item["confirmed"])
        return item

    def _close_fact(self, fact_id: str, status: str, at: str,
                    tombstone: str | None = None, expected_project: str | None = None,
                    superseded_by: str | None = None) -> bool:
        row = self.db.execute("SELECT project FROM facts WHERE id=?", (fact_id,)).fetchone()
        if not row:
            return False
        if expected_project is not None and row[0] != expected_project:
            raise ValueError("cannot change a fact from another project")
        path = self.memory / row[0] / f"{fact_id}.md"
        if not path.exists():
            return False
        fact = parse_md(path)
        fact["status"] = status
        fact["valid_to"] = at
        if tombstone is not None:
            fact["tombstone"] = tombstone
        if superseded_by is not None:
            fact["superseded_by"] = superseded_by
        self._write_fact(fact)
        self._index(fact)
        if status in ("retracted", "superseded"):
            for hook in self._retract_hooks:
                try:
                    hook(fact_id)
                except Exception as exc:
                    self._retract_hook_errors.append({"fact_id": fact_id, "error": str(exc)})
        return True

    def supersede(self, old_fact_id: str, new_event: dict) -> dict:
        old = self.get_fact(old_fact_id)
        if not old:
            raise KeyError(f"unknown fact: {old_fact_id}")
        if new_event.get("project") != old["project"]:
            raise ValueError("cannot supersede a fact from another project")
        event = dict(new_event)
        event["supersedes"] = old_fact_id
        return self.append(event)

    def _predecessor(self, fact: dict) -> dict:
        old = self.get_fact(fact["supersedes"])
        if old is None or old["project"] != fact["project"] or old["subject"] != fact["subject"]:
            raise ReviewConflict("替换目标须位于同一项目和主题")
        return old

    def _open_predecessor(self, fact: dict) -> dict:
        old = self._predecessor(fact)
        if old["status"] != "current":
            raise ReviewConflict("旧记忆已有替换安排或已停用，请重新核对")
        return old

    @staticmethod
    def _replacement_deadline(fact: dict, old: dict) -> str:
        activation = _read_bound(fact["valid_from"])
        if activation < _read_bound(old["valid_from"]):
            raise ValueError("replacement starts before the predecessor first became valid")
        if old["valid_to"] is not None:
            activation = min(activation, _read_bound(old["valid_to"]))
        return activation.astimezone(timezone.utc).isoformat()

    def _close_predecessor(self, fact: dict, *, legacy_retry: bool = False) -> None:
        old = self._predecessor(fact)
        if old["status"] == "superseded":
            successor = parse_md(self._path(old)).get("superseded_by")
            if successor == fact["id"] or (legacy_retry and not successor):
                return
        if old["status"] != "current":
            raise ReviewConflict("旧记忆已有替换安排或已停用，请重新核对")
        if not self._close_fact(old["id"], "superseded", self._replacement_deadline(fact, old),
                                expected_project=fact["project"], superseded_by=fact["id"]):
            raise ReviewConflict("无法关闭待替换的旧记忆")

    # ---------- retraction ledger and cascade ----------
    def _retraction_path(self, project: str, retraction_id: str) -> Path:
        if not PROJECT_RE.fullmatch(project):
            raise ValueError("unsafe project in retraction")
        return self.retractions / project / f"{retraction_id}.md"

    @staticmethod
    def _render_retraction(record: dict) -> str:
        lines = ["---"]
        for key in RETRACTION_KEYS:
            value = record.get(key)
            if key in ("target_source_ids", "cascade_candidate_ids", "cascade_fact_ids"):
                value = json.dumps(value or [], ensure_ascii=False)
            elif value is None:
                value = "null"
            lines.append(f"{key}: {value}")
        lines.extend(("---", record.get("reason") or "", ""))
        return "\n".join(lines)

    @staticmethod
    def _json_list(value: object) -> list:
        if isinstance(value, list):
            return value
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, list) else []
            except json.JSONDecodeError:
                return []
        return []

    @staticmethod
    def _validate_retraction_record(record: dict, path: Path) -> dict:
        """A ledger record with missing/invalid safety fields is corruption.

        Silently treating it as 'no targets' would disable replay, so fail hard.
        """
        project = record.get("project")
        target = record.get("target_fact_id")
        if not isinstance(project, str) or not PROJECT_RE.fullmatch(project):
            raise ValueError(f"corrupt retraction ledger (project): {path}")
        if not isinstance(target, str) or not target:
            raise ValueError(f"corrupt retraction ledger (target_fact_id): {path}")
        for key in ("target_source_ids", "cascade_candidate_ids", "cascade_fact_ids"):
            if key not in record:
                raise ValueError(f"corrupt retraction ledger (missing {key}): {path}")
            raw = record.get(key)
            if isinstance(raw, str):
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"corrupt retraction ledger ({key}): {path}") from exc
            elif isinstance(raw, list):
                parsed = raw
            else:
                raise ValueError(f"corrupt retraction ledger ({key}): {path}")
            if not isinstance(parsed, list):
                raise ValueError(f"corrupt retraction ledger ({key} not a list): {path}")
            if not all(isinstance(item, str) and item for item in parsed):
                raise ValueError(f"corrupt retraction ledger ({key} elements): {path}")
            record[key] = parsed
        return record

    def _ledger_paths(self) -> list[Path]:
        paths = sorted(self.retractions.rglob("*.md"))
        if self.mirror:
            paths += sorted((self.mirror / "retractions").rglob("*.md"))
        return paths

    def _load_retraction_index(self) -> None:
        self._retracted_sources = set()
        for path in self._ledger_paths():
            record = self._validate_retraction_record(parse_md(path), path)
            for source in record["target_source_ids"]:
                self._retracted_sources.add((record["project"], source))

    def _replay_retractions(self, strict: bool = True) -> dict:
        """Re-apply tombstones after an old Markdown backup is restored.

        The ledger lives outside memory/, so restoring memory/ alone cannot
        resurrect a retracted fact: startup replays every ledger record.
        """
        self._load_retraction_index()
        replayed = 0
        for path in self._ledger_paths():
            record = self._validate_retraction_record(parse_md(path), path)
            targets = [record["target_fact_id"]] + record["cascade_fact_ids"]
            for target in targets:
                if not target:
                    continue
                row = self.db.execute("SELECT status, project FROM facts WHERE id=?", (target,)).fetchone()
                if row and row[1] != record["project"]:
                    raise ValueError(f"corrupt retraction ledger (cross-project target): {path}")
                if row and row[0] != "retracted":
                    try:
                        closed = self._close_fact(target, "retracted", record.get("retracted_at") or now_iso(),
                                                  f"[RETRACTED: {record.get('reason') or 'ledger replay'}]")
                    except Exception:
                        if strict:
                            raise
                        closed = False
                    if not closed and strict:
                        raise RuntimeError(f"retraction replay incomplete for {target}; ledger durable")
                    if closed:
                        replayed += 1
        return {"replayed": replayed, "ledger": len(list(self.retractions.rglob("*.md")))}

    def _ledger_for(self, fact_id: str) -> dict | None:
        for path in self.retractions.rglob("*.md"):
            record = self._validate_retraction_record(parse_md(path), path)
            if record["target_fact_id"] == fact_id:
                return record
        return None

    def _ensure_mirror(self, record: dict) -> str | None:
        if not self.mirror:
            return None
        mirror_path = self.mirror / "retractions" / record["project"] / f"{record['id']}.md"
        if mirror_path.exists():
            return None
        try:
            mirror_path.parent.mkdir(parents=True, exist_ok=True)
            self._atomic_write(mirror_path, self._render_retraction(record))
            return None
        except Exception as exc:  # mirror degrades rollback resistance only
            return str(exc)

    def retract(self, fact_id: str, reason: str = "") -> bool:
        fact = self.get_fact(fact_id)
        if fact is None:
            return False
        sources = set(fact.get("source_ids") or [])
        ledger = self._ledger_for(fact_id)
        if fact["status"] == "retracted" and ledger is not None:
            # Retry path: the forget already took effect; only heal a missing mirror.
            mirror_error = self._ensure_mirror(ledger)
            if mirror_error:
                raise RuntimeError(f"retraction applied but mirror write failed: {mirror_error}")
            self._load_retraction_index()
            return True
        # Ledger FIRST: a crash between ledger and tombstone is repaired by
        # startup replay, while the opposite order can resurrect facts when
        # an old memory backup is restored.
        cascade_facts = []
        if fact["status"] != "retracted":
            # Cascade must cover every non-retracted version that shares a source,
            # including superseded ones: otherwise mode=all (audit reads) would keep
            # returning the old text after the source was retracted.
            cascade_facts = [f["id"] for f in self.query(fact["project"], mode="all")
                             if f["id"] != fact_id and f.get("status") != "retracted"
                             and sources & set(f.get("source_ids") or [])]
        cascaded_candidates = [c["id"] for c in self.list_candidates(status="pending")
                               if c["project"] == fact["project"]
                               and c["source_event_id"] in sources]
        existing_record = ledger
        if existing_record is None:
            record = {
                "id": "r_" + uuid.uuid4().hex[:16],
                "project": fact["project"],
                "target_fact_id": fact_id,
                "target_source_ids": sorted(sources),
                "retracted_at": now_iso(),
                "cascade_candidate_ids": cascaded_candidates,
                "cascade_fact_ids": cascade_facts,
                "reason": reason or "requested",
            }
            rendered = self._render_retraction(record)
            self._atomic_write(self._retraction_path(fact["project"], record["id"]), rendered)
            existing_record = record
        mirror_error = self._ensure_mirror(existing_record)
        marker = f"[RETRACTED: {reason or 'requested'}]"
        targets = ([fact_id] if fact["status"] != "retracted" else []) + cascade_facts
        failed = False
        for target in targets:
            try:
                closed = self._close_fact(target, "retracted", now_iso(),
                                          marker if target == fact_id else f"[RETRACTED: cascade of {fact_id}]")
                if not closed:
                    failed = True
            except Exception:
                failed = True
        if failed:
            # Self-heal inside the same call: the ledger is already durable,
            # so replay can close whatever the interrupted pass missed.
            try:
                self._replay_retractions(strict=False)
            except Exception as exc:
                self.read_failure = f"retraction replay failed: {exc}"
                raise RuntimeError(self.read_failure) from exc
            missing = [t for t in targets
                       if (self.get_fact(t) or {}).get("status") != "retracted"]
            if missing:
                # Fail closed: the ledger is durable but this process cannot
                # stop serving the stale fact, so refuse further reads.
                self.read_failure = f"retraction incomplete for {missing}"
                raise RuntimeError(f"{self.read_failure}; ledger durable, replay failed")
        if mirror_error:
            # The forget took effect, but the rollback-proof copy is missing:
            # surface it so an operator can fix the mirror and retry. Refresh
            # the in-process source index first so approval blocking is current.
            self._load_retraction_index()
            raise RuntimeError(f"retraction applied but mirror write failed: {mirror_error}")
        self._load_retraction_index()
        return True

    @staticmethod
    def _ledger_targets(path: Path, fact_id: str) -> bool:
        try:
            return parse_md(path).get("target_fact_id") == fact_id
        except (OSError, ValueError, json.JSONDecodeError):
            return False

    # ---------- candidate review (never recalled before approval) ----------
    @staticmethod
    def _candidate_hash(text: str, details: dict) -> str:
        content = text.strip()
        if any(details.values()):
            content = json.dumps([content, details], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _candidate_details(payload: dict) -> dict:
        details = {}
        for key, limit in CANDIDATE_DETAILS.items():
            value = payload.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > limit
                                      or "\x00" in value or (key == "scope_note" and re.search(r"[\r\n]", value))):
                raise ValueError(f"invalid {key}")
            details[key] = value
        return details

    @staticmethod
    def _candidate_identity(project: str, subject: str, source_event_id: str,
                            content_hash: str) -> str:
        canonical = json.dumps([project, subject, source_event_id, content_hash],
                               ensure_ascii=False, separators=(",", ":"))
        return "c_" + uuid.uuid5(uuid.NAMESPACE_URL, canonical).hex[:16]

    def _candidate_path(self, candidate: dict) -> Path:
        if not PROJECT_RE.fullmatch(candidate["project"]):
            raise ValueError("unsafe project in candidate")
        return self.candidates_dir / candidate["project"] / f"{candidate['id']}.md"

    @staticmethod
    def _render_candidate(candidate: dict) -> str:
        lines = ["---"]
        for key in CANDIDATE_KEYS:
            value = candidate.get(key)
            if key in CANDIDATE_DETAILS:
                value = json.dumps(value, ensure_ascii=False)
            lines.append(f"{key}: {'null' if value is None else value}")
        lines.extend(("---", candidate["text"], ""))
        return "\n".join(lines)

    def _write_candidate(self, candidate: dict) -> None:
        self._atomic_write(self._candidate_path(candidate), self._render_candidate(candidate))

    def _index_candidate(self, candidate: dict) -> None:
        columns = tuple(key for key in CANDIDATE_KEYS if key not in CANDIDATE_DETAILS) + ("text",)
        names = ",".join(columns)
        placeholders = ",".join("?" for _ in columns)
        self.db.execute(f"INSERT OR REPLACE INTO candidates ({names}) VALUES ({placeholders})",
                        [candidate.get(key) for key in columns])
        values = (candidate.get("source_quote"), candidate.get("scope_note"))
        if any(value is not None for value in values):
            self.db.execute("INSERT OR REPLACE INTO candidate_details VALUES (?,?,?)", (candidate["id"], *values))
        else:
            self.db.execute("DELETE FROM candidate_details WHERE id=?", (candidate["id"],))
        self.db.commit()

    def create_candidate(self, payload: dict) -> dict:
        source_event_id = payload.get("source_event_id") or payload.get("event_id")
        event = {"event_id": source_event_id, "project": payload.get("project"),
                 "subject": payload.get("subject"), "text": payload.get("text"),
                 "perspective": payload.get("perspective", "self")}
        validate_event(event)
        if re.search(r"[\r\n\x00]", source_event_id):
            raise ValueError("invalid candidate source reference")
        details = self._candidate_details(payload)
        content_hash = self._candidate_hash(event["text"], details)
        cid = self._candidate_identity(event["project"], event["subject"],
                                       source_event_id, content_hash)
        existing = self.get_candidate(cid)
        if existing:
            return {"candidate": existing, "duplicate": True}
        candidate = {
            "id": cid, "project": event["project"], "subject": event["subject"],
            "perspective": event["perspective"], "status": "pending",
            "source_event_id": source_event_id, "content_hash": content_hash,
            "created_at": now_iso(), "reviewed_at": None, "review_note": None,
            "fact_id": None, "text": event["text"].strip(),
            "suggested_fact_id": payload.get("suggested_fact_id") or None,
            "suggested_action": payload.get("suggested_action") or None, **details,
        }
        if candidate["suggested_action"] not in (None, "replace", "exception", "duplicate"):
            raise ValueError("invalid suggested action")
        suggested = candidate["suggested_fact_id"]
        if candidate["suggested_action"] and not suggested:
            raise ValueError("suggested action needs a target")
        if suggested is not None:
            if not isinstance(suggested, str):
                raise ValueError("invalid suggested fact")
            target = self._replacement_target(candidate, suggested)
            if candidate["suggested_action"] in ("replace", "exception"):
                at = candidate["created_at"]
                if (target["status"] != "current" or target["perspective"] not in ("self", "relayed")
                        or not fact_valid_at(target, _read_bound(at))):
                    raise ReviewConflict("建议目标须是当前有效的已确认记忆")
        self._write_candidate(candidate)
        self._index_candidate(candidate)
        return {"candidate": candidate, "duplicate": False}

    def get_candidate(self, candidate_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM candidates WHERE id=?", (candidate_id,)).fetchone()
        if not row:
            return None
        cols = [c[0] for c in self.db.execute("SELECT * FROM candidates LIMIT 0").description]
        candidate = dict(zip(cols, row))
        path = self._candidate_path(candidate)
        if path.exists():
            # Markdown is authoritative. Refresh the index before every review
            # so external edits cannot be approved through a stale DB row.
            candidate = parse_md(path)
            self._index_candidate(candidate)
        return candidate

    def list_candidates(self, status: str | None = None, project: str | None = None, *,
                        subject: str | None = None, fact_ids: list[str] | None = None) -> list[dict]:
        if status and status not in {"pending", "approved", "rejected"}:
            raise ValueError("invalid candidate status")
        sql = ("SELECT c.*, d.source_quote, d.scope_note FROM candidates AS c "
               "LEFT JOIN candidate_details AS d ON c.id=d.id")
        args: list = []
        clauses = []
        if status:
            clauses.append("status=?")
            args.append(status)
        if project:
            if not PROJECT_RE.fullmatch(project):
                raise ValueError("unsafe project")
            clauses.append("project=?")
            args.append(project)
        if subject is not None:
            clauses.append("c.subject=?")
            args.append(subject)
        if fact_ids is not None:
            if not fact_ids:
                return []
            placeholders = ",".join("?" for _ in fact_ids)
            clauses.append(f"c.fact_id IN ({placeholders})")
            args.extend(fact_ids)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        cursor = self.db.execute(sql + " ORDER BY created_at", args)
        cols = [c[0] for c in cursor.description]
        return [dict(zip(cols, row)) for row in cursor.fetchall()]

    @staticmethod
    def _group_source(row: dict) -> dict:
        return {"candidate_id": row["id"], "source_ref": row["source_event_id"],
                "created_at": row["created_at"], "text": row["text"],
                "content_hash": row["content_hash"], "source_quote": row.get("source_quote"),
                "scope_note": row.get("scope_note")}

    @staticmethod
    def _group_hash(group: dict) -> str:
        return hashlib.sha256(json.dumps({key: value for key, value in group.items() if key != "group_hash"},
                                         ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def repeated_corrections(self, project: str, subject: str, matching: str = "equivalent") -> list[dict]:
        """Find reviewable repetitions from distinct sources without changing state."""
        self._assert_readable()
        if not PROJECT_RE.fullmatch(project) or not subject.strip() or len(subject) > 256 \
                or re.search(r"[\r\n\x00]", subject):
            raise ValueError("A valid project and subject are required.")
        if matching not in {"exact", "equivalent"}:
            raise ValueError("matching must be exact or equivalent")
        pending = {}
        rejected = set()
        rows = self.db.execute("""SELECT id FROM candidates WHERE project=? AND subject=? AND perspective='self'
                                 AND status IN ('pending','rejected') AND suggested_action IN ('replace','exception')
                                 ORDER BY created_at,id""", (project, subject))
        for (cid,) in rows:
            try:
                row = parse_md(self._candidate_path({"project": project, "id": cid}))
                if (row["id"], row["project"], row["subject"]) != (cid, project, subject):
                    continue
                self._check_review(row, row["content_hash"])
                source = row["source_event_id"]
                target, action = row.get("suggested_fact_id"), row.get("suggested_action")
                if (row["perspective"] != "self" or action not in {"replace", "exception"} or not target
                        or source.startswith("mcp:auto:") or (project, source) in self._retracted_sources):
                    continue
                if once_only(row["text"], row.get("scope_note"), row.get("source_quote")) and row["status"] == "pending":
                    continue
                wording = row["text"] if matching == "exact" else equivalent_wording(row["text"])
                if not wording:
                    continue
                constraints = source_constraints(row.get("source_quote"))
                key = (action, row.get("scope_note"), wording, constraints)
                if row["status"] == "rejected":
                    rejected.add((target, key))
                elif row["status"] == "pending":
                    pending.setdefault(target, {}).setdefault(key, []).append(row)
            except (OSError, ValueError, KeyError, ReviewConflict):
                continue

        result = []
        now = current_instant()
        for target_id, alternatives in pending.items():
            repeated = [(key, members) for key, members in alternatives.items()
                        if len({row["source_event_id"] for row in members}) >= 2 and (target_id, key) not in rejected]
            if not repeated:
                continue
            try:
                target = self._replacement_target({"project": project, "subject": subject}, target_id)
                authoritative = parse_md(self._path(target))
                if (target["status"] != "current" or target["perspective"] not in {"self", "relayed"}
                        or not fact_valid_at(target, now) or not fact_valid_at(authoritative, now)
                        or fact_review_hash(target) != fact_review_hash(authoritative)):
                    continue
            except (OSError, ValueError, KeyError, ReviewConflict):
                continue
            for key, members in repeated:
                action = key[0]
                if action == "exception" and not self.has_approved_candidate(target_id):
                    continue
                # A single card may carry a bounded set of evidence; larger
                # groups remain available for individual review.
                display_size = sum(len(row["text"]) + len(row.get("source_quote") or "") for row in members)
                if len(members) > 24 or display_size > 24000:
                    continue
                group = {
                    "project": project, "subject": subject, "scope_note": key[1],
                    "action": action, "text": members[0]["text"], "target_hash": fact_review_hash(target),
                    "target": {field: target[field] for field in ("id", "text", "source_ids")},
                    "sources": [self._group_source(row) for row in members],
                    "competing_candidate_ids": [row["id"] for other_key, rows in alternatives.items()
                                                if other_key != key for row in rows],
                }
                group["group_hash"] = self._group_hash(group)
                result.append(group)
        return result

    def approve_correction_group(self, project: str, subject: str, candidate_id: str,
                                 group_hash: str, matching: str = "equivalent") -> dict:
        if matching not in ("exact", "equivalent"):
            raise ValueError("matching must be exact or equivalent")
        if not isinstance(group_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", group_hash):
            raise ValueError("invalid group review hash")
        candidate = self.get_candidate(candidate_id)
        if not candidate or (candidate["project"], candidate["subject"]) != (project, subject):
            raise ReviewConflict("candidate is outside the current review scope")
        if candidate["status"] == "approved":
            entry = {"project": project, "id": candidate["fact_id"]}
            path = self._staging_path(entry)
            if not path.exists():
                path = self._path(entry)
            if not path.exists():
                raise ReviewConflict("reviewed fact is missing")
            fact = parse_md(path)
            group = fact.get("group_review")
            if (not group or self._group_hash(group) != group_hash or group["group_hash"] != group_hash
                    or group["sources"][0]["candidate_id"] != candidate_id):
                raise ReviewConflict("a different decision already consumed this candidate")
        else:
            group = next((row for row in self.repeated_corrections(project, subject, matching)
                          if row["group_hash"] == group_hash and row["sources"][0]["candidate_id"] == candidate_id), None)
            if group is None:
                raise ReviewConflict("correction group changed; review the new card")
        result = self.approve_candidate(
            candidate_id, group["sources"][0]["content_hash"], supersedes_fact_id=group["target"]["id"],
            add_exception=group["action"] == "exception", expected_target_hash=group["target_hash"],
            group_review=group,
        )
        result["group_hash"] = group_hash
        result["reviewed_candidate_ids"] = [row["candidate_id"] for row in group["sources"]]
        return result

    def _complete_group_members(self, fact: dict) -> None:
        """Project one durable approval onto all unchanged source candidates."""
        group = fact.get("group_review")
        if not group:
            return
        if (group.get("group_hash") != self._group_hash(group)
                or (group["project"], group["subject"]) != (fact["project"], fact["subject"])
                or fact["event_id"] != "candidate:" + group["sources"][0]["candidate_id"]
                or fact["supersedes"] != group["target"]["id"]):
            raise ReviewConflict("invalid grouped approval receipt")
        primary = self.get_candidate(group["sources"][0]["candidate_id"])
        if not primary or primary["status"] != "approved" or primary["fact_id"] != fact["id"]:
            raise ReviewConflict("grouped approval lacks a durable primary decision")
        for source in group["sources"][1:]:
            row = self.get_candidate(source["candidate_id"])
            if (not row or row["status"] != "pending" or (row["project"], row["subject"]) != (fact["project"], fact["subject"])
                    or row.get("suggested_fact_id") != group["target"]["id"] or row.get("suggested_action") != group["action"]
                    or self._group_source(row) != source):
                continue
            row.update(status="approved", fact_id=fact["id"], reviewed_at=fact["recorded_at"])
            self._write_candidate(row)
            self._index_candidate(row)

    def has_approved_candidate(self, fact_id: str) -> bool:
        return self.db.execute(
            "SELECT 1 FROM candidates WHERE fact_id=? AND status='approved' LIMIT 1", (fact_id,),
        ).fetchone() is not None

    def _check_review(self, candidate: dict | None, expected_hash: str) -> dict:
        if not candidate:
            raise KeyError("unknown candidate")
        if not self._candidate_path(candidate).exists():
            raise ReviewConflict("candidate Markdown is missing")
        try:
            actual_hash = self._candidate_hash(candidate["text"], self._candidate_details(candidate))
        except ValueError as exc:
            raise ReviewConflict("candidate evidence is invalid") from exc
        if actual_hash != expected_hash or candidate["content_hash"] != expected_hash:
            raise ReviewConflict("candidate content hash is stale")
        identity = self._candidate_identity(candidate["project"], candidate["subject"],
                                            candidate["source_event_id"], actual_hash)
        if identity != candidate["id"]:
            raise ReviewConflict("candidate project, subject or source changed")
        return candidate

    def _staging_path(self, fact: dict) -> Path:
        if not PROJECT_RE.fullmatch(fact["project"]):
            raise ValueError("unsafe project in staged fact")
        return self.staging / fact["project"] / f"{fact['id']}.md"

    def _replacement_target(self, entry: dict, fact_id: str) -> dict:
        old = self.get_fact(fact_id)
        if old is None or old["project"] != entry["project"] or old["subject"] != entry["subject"] or not old["confirmed"]:
            raise ReviewConflict("替换目标不在当前范围，或尚未确认")
        return old

    def _commit_staged_fact(self, fact: dict) -> dict:
        target = fact.get("supersedes")
        if target:
            self._replacement_target(fact, target)
            self._close_predecessor(fact)
        src = self._staging_path(fact)
        dst = self._path(fact)
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, dst)
        committed = parse_md(dst)
        self._index(committed)
        self._record_event(committed)
        self._complete_group_members(committed)
        return committed

    def _recover_staging(self) -> dict:
        moved = kept = removed = blocked = 0
        for path in sorted(self.staging.rglob("*.md")):
            try:
                fact = parse_md(path)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                warnings.warn(f"memlayer: skipping unreadable staged fact {path}: {exc}")
                kept += 1
                continue
            candidate = self._candidate_by_fact_id(fact["id"])
            status = candidate["status"] if candidate else None
            if status == "approved":
                sources = set(fact.get("source_ids") or [])
                if candidate and (candidate["project"], candidate["source_event_id"]) in self._retracted_sources \
                        or any((fact["project"], s) in self._retracted_sources for s in sources):
                    # A source was retracted after approval but before commit:
                    # never publish it; a human must reject or re-source it.
                    warnings.warn(f"memlayer: staged fact {fact['id']} blocked by retraction ledger")
                    blocked += 1
                    continue
                try:
                    self._commit_staged_fact(fact)
                    moved += 1
                except ReviewConflict as exc:
                    warnings.warn(f"memlayer: staged replacement blocked: {exc}")
                    blocked += 1
            elif status == "rejected":
                path.unlink()
                removed += 1
            else:
                # Pending or orphaned: stay invisible until a human decides.
                kept += 1
        return {"moved": moved, "kept": kept, "removed": removed, "blocked": blocked}

    def _candidate_by_fact_id(self, fact_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM candidates WHERE fact_id=?", (fact_id,)).fetchone()
        if not row:
            return None
        cols = [c[0] for c in self.db.execute("SELECT * FROM candidates LIMIT 0").description]
        return dict(zip(cols, row))

    def approve_candidate(self, candidate_id: str, expected_hash: str, note: str = "",
                          supersedes_fact_id: str | None = None, *, add_exception: bool = False,
                          expected_target_hash: str | None = None, valid_from: str | None = None,
                          group_review: dict | None = None) -> dict:
        activation = parse_query_time(valid_from, "valid_from") if valid_from is not None else None
        if activation is not None and (not supersedes_fact_id or add_exception):
            raise ValueError("valid_from is available for scheduled replacement only")
        scheduled = {"valid_from": activation.isoformat()} if activation is not None else {}
        if expected_target_hash is not None and (
            not supersedes_fact_id or not isinstance(expected_target_hash, str)
            or not re.fullmatch(r"[a-f0-9]{64}", expected_target_hash)
        ):
            raise ValueError("invalid review hash for the selected current memory")
        clean_note = review_note(note)
        candidate = self._check_review(self.get_candidate(candidate_id), expected_hash)
        if candidate["status"] == "approved":
            fid = candidate["fact_id"]
            entry = {"project": candidate["project"], "id": fid}
            staged = self._staging_path(entry)
            destination = self._path(entry)
            path = staged if staged.exists() else destination
            if not path.exists():
                raise ReviewConflict("已确认记录缺失，请核对记忆库")
            fact = parse_md(path)
            if (fact.get("supersedes") != supersedes_fact_id
                    or ("author-exceptions" in fact["tags"]) != add_exception
                    or self._payload_from_fact(fact).get("valid_from") != scheduled.get("valid_from")):
                raise ReviewConflict("候选已按另一种方式或时间确认，请刷新")
            if path == staged:
                if any((candidate["project"], source) in self._retracted_sources for source in fact["source_ids"]):
                    raise ReviewConflict("候选来源已撤回")
                self._commit_staged_fact(fact)
            else:
                self._index(fact)
                self._record_event(fact)
                self._complete_group_members(fact)
            return {"candidate": candidate, "fact_id": fid, "duplicate": True, **scheduled}
        if candidate["status"] != "pending":
            raise ReviewConflict("only pending candidates can be approved")
        if (candidate["project"], candidate["source_event_id"]) in self._retracted_sources:
            raise ReviewConflict("candidate source was retracted; approve is blocked")
        if supersedes_fact_id is not None:
            old = self._replacement_target(candidate, supersedes_fact_id)
            if old["status"] != "current":
                raise ReviewConflict("旧记忆已有替换安排或已停用，请重新核对")
            if activation is not None:
                now = _read_bound(now_iso())
                if activation <= now:
                    raise ValueError("valid_from must be after the approval time")
                if not fact_valid_at(old, now) or (old["valid_to"] and _read_bound(old["valid_to"]) < activation):
                    raise ReviewConflict("旧记忆须持续有效到预约生效时点")
            if expected_target_hash is not None:
                try:
                    markdown = parse_md(self._path(old))
                    matching_review = all(fact_review_hash(snapshot) == expected_target_hash
                                          for snapshot in (old, markdown))
                except (OSError, ValueError, KeyError) as exc:
                    raise ReviewConflict("无法核对旧记忆，请重新读取") from exc
                if not matching_review:
                    raise ReviewConflict("旧记忆已修改，请重新核对")
                old = markdown
        if add_exception and not supersedes_fact_id:
            raise ValueError("请选择要补充例外的现行记忆")
        wording = candidate["text"]
        tags = ["human-approved"]
        sources = [candidate["source_event_id"]]
        if group_review:
            sources = [item["source_ref"] for item in group_review["sources"]]
        if candidate.get("scope_note"):
            wording += "\n适用范围：" + candidate["scope_note"]
        if add_exception:
            if not self.has_approved_candidate(supersedes_fact_id):
                raise ReviewConflict("例外需要关联作者已确认的记忆")
            sources.extend(old["source_ids"])
            if any((candidate["project"], source) in self._retracted_sources for source in sources):
                raise ReviewConflict("现行记忆的来源已撤回")
            wording = old["text"] + "\n\n适用例外（只在下述条件成立时优先）：\n" + wording
            if len(wording) > 1800:
                raise ReviewConflict("合并后的约定太长，请先整理现行规则")
            tags.append("author-exceptions")
        fact = self._fact_from_event({
            "event_id": "candidate:" + candidate_id,
            "supersedes": supersedes_fact_id,
            "project": candidate["project"], "subject": candidate["subject"],
            "text": wording, "perspective": candidate["perspective"],
            "confirmed": True, "source_msg": candidate["source_event_id"],
            "tags": tags, **({"add_exception": True} if add_exception else {}), **scheduled,
        })
        if supersedes_fact_id is not None:
            self._replacement_deadline(fact, old)
        fact["source_ids"] = list(dict.fromkeys(sources))
        if group_review:
            fact["group_review"] = group_review
        # Staged commit: the fact is invisible to every query and injection until
        # the candidate row says approved AND the file has moved into memory/.
        staging = self._staging_path(fact)
        self._atomic_write(staging, render_md(fact))
        candidate["status"] = "approved"
        candidate["fact_id"] = fact["id"]
        candidate["reviewed_at"] = now_iso()
        candidate["review_note"] = clean_note
        self._write_candidate(candidate)
        self._index_candidate(candidate)
        self._commit_staged_fact(fact)
        return {"candidate": candidate, "fact_id": fact["id"], "duplicate": False, **scheduled}

    def reject_candidate(self, candidate_id: str, expected_hash: str, note: str = "") -> dict:
        clean_note = review_note(note)
        candidate = self._check_review(self.get_candidate(candidate_id), expected_hash)
        if candidate["status"] == "rejected":
            return {"candidate": candidate, "duplicate": True}
        if candidate["status"] != "pending":
            raise ReviewConflict("only pending candidates can be rejected")
        # Destroy the staged copy first: a crash after this point can never make
        # the unapproved fact visible.
        staged = self._staging_path({"project": candidate["project"],
                                     "id": self._event_fact_id(candidate["project"], "candidate:" + candidate_id)})
        if staged.exists():
            staged.unlink()
        # Legacy/external facts already in memory are tombstoned, not deleted.
        orphan_id = self._event_fact_id(candidate["project"], "candidate:" + candidate_id)
        orphan_path = self.memory / candidate["project"] / f"{orphan_id}.md"
        if orphan_path.exists():
            orphan = parse_md(orphan_path)
            self._index(orphan)
            self._record_event(orphan)
            self.retract(orphan_id, "candidate rejected")
        candidate["status"] = "rejected"
        candidate["reviewed_at"] = now_iso()
        candidate["review_note"] = clean_note
        self._write_candidate(candidate)
        self._index_candidate(candidate)
        return {"candidate": candidate, "duplicate": False}

    def _assert_readable(self) -> None:
        if self.read_failure:
            raise RuntimeError(f"store read blocked: {self.read_failure}")

    def query(self, project: str, subject: str | None = None, mode: str = "current",
              include_inferred: bool = True, confirmed_only: bool = False, *,
              as_of: datetime | None = None) -> list[dict]:
        self._assert_readable()
        if not PROJECT_RE.fullmatch(project):
            raise ValueError("unsafe project")
        if mode not in {"current", "all"}:
            raise ValueError("mode must be current or all")
        sql = "SELECT * FROM facts WHERE project=?"
        args: list = [project]
        if subject:
            sql += " AND subject=?"
            args.append(subject)
        if as_of is not None and mode != "current":
            raise ValueError("as_of cannot be combined with mode=all.")
        instant = None
        if mode == "current":
            instant = as_of if as_of is not None else current_instant()
            sql += " AND status IN ('current','superseded')"
            # An ISO calendar day older than yesterday is expired regardless of
            # offset. The final check still handles exact instants and older formats.
            day = date.fromordinal(max(1, instant.astimezone(timezone.utc).toordinal() - 1))
            sql += (" AND (valid_to IS NULL OR substr(valid_to,1,10)>=?"
                    " OR substr(valid_to,1,10) NOT GLOB ?)")
            args.extend((day.isoformat(), ISO_DAY_GLOB))
        else:
            sql += " AND status<>'retracted'"
        if not include_inferred:
            sql += " AND perspective<>'inferred'"
        if confirmed_only:
            sql += " AND confirmed=1"
        cursor = self.db.execute(sql + " ORDER BY recorded_at", args)
        rows = cursor.fetchall()
        cols = [column[0] for column in cursor.description]
        out = []
        for row in rows:
            item = dict(zip(cols, row))
            if instant is not None and not fact_valid_at(item, instant):
                continue
            if instant is not None and as_of is None:
                # A replaced rule can still be effective until the handover.
                item["status"] = "current"
            item["source_ids"] = json.loads(item["source_ids"])
            item["tags"] = json.loads(item["tags"])
            item["confirmed"] = bool(item["confirmed"])
            out.append(item)
        return out

    def status(self) -> dict:
        q = lambda sql: self.db.execute(sql).fetchone()[0]
        return {
            "facts_total": q("SELECT COUNT(*) FROM facts"),
            "facts_current": q("SELECT COUNT(*) FROM facts WHERE status='current'"),
            "facts_superseded": q("SELECT COUNT(*) FROM facts WHERE status='superseded'"),
            "facts_retracted": q("SELECT COUNT(*) FROM facts WHERE status='retracted'"),
            "events": q("SELECT COUNT(*) FROM events"),
            "queue_pending": q("SELECT COUNT(*) FROM queue WHERE status='pending'"),
            "candidates_pending": q("SELECT COUNT(*) FROM candidates WHERE status='pending'"),
            "candidates_approved": q("SELECT COUNT(*) FROM candidates WHERE status='approved'"),
            "candidates_rejected": q("SELECT COUNT(*) FROM candidates WHERE status='rejected'"),
            "staging": len(list(self.staging.rglob("*.md"))),
        }

    def rebuild(self) -> dict:
        recovered = self._recover_pending()
        rebuilt = self._reconcile_all()
        replay = self._replay_retractions()
        staging = self._recover_staging()
        return {"rebuilt": rebuilt, "recovered_pending": recovered["recovered"],
                "retraction_replay": replay["replayed"], "staging": staging}

    def close(self) -> None:
        self.db.close()
