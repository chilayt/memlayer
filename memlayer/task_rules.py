"""Operator-approved, task-scoped lookup of existing Memlayer rules."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from bridge import MAX_TASK_RULES
from memlayer import PROJECT_RE
from mcp_stdio import FACT_ID, BridgeError, MemlayerBridge, required_text

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
DIGEST = re.compile(r"[a-f0-9]{64}")
MAX_RECEIPTS = MAX_TASK_RULES
MAX_FILE_BYTES = 512 * 1024


def token(value: Any, pattern: re.Pattern, name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"Invalid {name}.")
    return value


@dataclass(frozen=True)
class TaskScope:
    project: str
    subject: str
    action: str
    object: str | None

    def __post_init__(self) -> None:
        token(self.project, PROJECT_RE, "project")
        if not isinstance(self.subject, str) or required_text(self.subject, "subject", 256) != self.subject:
            raise ValueError("Invalid subject.")
        token(self.action, IDENTIFIER, "action ID")
        if self.object is not None:
            token(self.object, IDENTIFIER, "object ID")


@dataclass(frozen=True)
class Receipt:
    scope: TaskScope
    fact_id: str
    version: str

    def __post_init__(self) -> None:
        token(self.fact_id, FACT_ID, "fact ID")
        token(self.version, DIGEST, "rule version")

    def matches(self, scope: TaskScope) -> bool:
        return (self.scope.project == scope.project and self.scope.subject == scope.subject
                and self.scope.action == scope.action and self.scope.object in (None, scope.object))


def unique_keys(pairs: list[tuple]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate receipt file keys.")
    return result


def load_receipts(path: Path) -> list[Receipt]:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("The task rule receipt file exceeds its size limit.")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
        if (not isinstance(data, dict) or set(data) != {"schema", "receipts"}
                or type(data["schema"]) is not int or data["schema"] != 1
                or not isinstance(data["receipts"], list) or len(data["receipts"]) > MAX_RECEIPTS):
            raise ValueError("Invalid receipt file schema.")
        receipts = []
        for row in data["receipts"]:
            if not isinstance(row, dict) or set(row) != {"project", "subject", "action", "object", "fact_id", "version"}:
                raise ValueError("Invalid task rule receipt.")
            scope = TaskScope(row["project"], row["subject"], row["action"], row["object"])
            receipts.append(Receipt(scope, row["fact_id"], row["version"]))
        if len({(row.scope, row.fact_id) for row in receipts}) != len(receipts):
            raise ValueError("Duplicate task rule receipts.")
        return receipts
    except (ValueError, RecursionError) as error:
        raise ValueError("The task rule receipt file is invalid. Restore a valid copy before proceeding.") from error


@contextmanager
def receipt_lock(path: Path):
    """Keep the lock inode separate so replacing the JSON does not release it."""
    lock_path = path.with_name(path.name + ".lock")
    with os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600), "r+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("The task rule receipt file is busy. Retry after the other writer finishes.") from None
        yield


def save_receipts(path: Path, receipts: list[Receipt]) -> None:
    if len(receipts) > MAX_RECEIPTS:
        raise ValueError("The task rule receipt file is full.")
    rows = [{**asdict(row.scope), "fact_id": row.fact_id, "version": row.version} for row in receipts]
    data = json.dumps({"schema": 1, "receipts": rows}, ensure_ascii=False, indent=2) + "\n"
    pending = None
    try:
        with NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".task-rules-", delete=False) as handle:
            pending = Path(handle.name)
            handle.write(data.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(pending, path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def confirm(command: str, fact_id: str) -> bool:
    phrase = f"{command} {fact_id}"
    try:
        return input(f"Type {phrase} to confirm: ") == phrase
    except EOFError:
        return False


class TaskRules:
    def __init__(self, bridge: MemlayerBridge, path: Path, action: str, object_id: str | None = None):
        self.bridge = bridge
        self.path = path.resolve()
        self.scope = TaskScope(bridge.project, bridge.subject, action, object_id)

    def bind(self, fact_id: str) -> bool:
        token(fact_id, FACT_ID, "fact ID")
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ValueError("Binding requires an interactive terminal to review the rule and task scope.")
        load_receipts(self.path)
        fact = self.resolve([fact_id]).get(fact_id)
        if fact is None:
            raise ValueError("No eligible current, source-backed, operator-approved rule with that ID in this scope.")
        print(json.dumps({**asdict(self.scope), **self.preview(fact), "receipts": str(self.path)},
                         ensure_ascii=False, indent=2))
        if self.scope.object is None:
            print("This binding covers every object for the specified action.")
        if not confirm("BIND", fact_id):
            return False
        with receipt_lock(self.path):
            receipts = load_receipts(self.path)
            current = self.resolve([fact_id]).get(fact_id)
            if current is None or current["version"] != fact["version"]:
                raise ValueError("The rule or its approval changed during review. Review the current rule again.")
            receipt = Receipt(self.scope, fact_id, fact["version"])
            updated = [row for row in receipts if (row.scope, row.fact_id) != (self.scope, fact_id)]
            save_receipts(self.path, [*updated, receipt])
        return True

    def unbind(self, fact_id: str) -> bool | None:
        token(fact_id, FACT_ID, "fact ID")
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ValueError("Unbinding requires an interactive terminal to review the exact task scope.")
        receipt = next((row for row in load_receipts(self.path) if (row.scope, row.fact_id) == (self.scope, fact_id)), None)
        if receipt is None:
            return None
        print(json.dumps({**asdict(self.scope), "id": fact_id, "receipts": str(self.path)}, ensure_ascii=False, indent=2))
        if not confirm("UNBIND", fact_id):
            return False
        with receipt_lock(self.path):
            receipts = load_receipts(self.path)
            if receipt not in receipts:
                raise ValueError("The binding changed during review. Review the current binding again.")
            receipts.remove(receipt)
            save_receipts(self.path, receipts)
        return True

    @staticmethod
    def preview(fact: dict) -> dict:
        return {key: fact[key] for key in ("id", "text", "source_ids")}

    def resolve(self, fact_ids: list[str]) -> dict[str, dict]:
        response = self.bridge._request("/v1/task-rules/resolve", body={
            "project": self.scope.project, "subject": self.scope.subject, "fact_ids": fact_ids,
        }).get("result")
        invalid = BridgeError("The bridge did not return a valid scoped task rule snapshot.")
        if not self.bridge._in_scope(response) or not isinstance(response.get("rules"), list):
            raise invalid
        requested = set(fact_ids)
        resolved = {}
        for row in response["rules"]:
            if not isinstance(row, dict) or set(row) != {"id", "text", "source_ids", "version"}:
                raise invalid
            fact_id = row["id"]
            if (not isinstance(fact_id, str) or fact_id not in requested or fact_id in resolved
                    or not isinstance(row["text"], str) or not row["text"].strip()
                    or not isinstance(row["version"], str) or not DIGEST.fullmatch(row["version"])
                    or not isinstance(row["source_ids"], list) or not row["source_ids"]
                    or any(not isinstance(source, str) or not source for source in row["source_ids"])):
                raise invalid
            resolved[fact_id] = row
        return resolved

    def lookup(self, skip: list[str] | None = None) -> dict:
        if skip is None:
            skip = []
        if not isinstance(skip, list) or len(skip) > MAX_RECEIPTS:
            raise ValueError(f"Skip must contain at most {MAX_RECEIPTS} fact IDs.")
        skipped = {token(item, FACT_ID, "skipped fact ID") for item in skip}
        receipts = load_receipts(self.path)
        allowed = {}
        for receipt in receipts:
            if receipt.matches(self.scope) and receipt.fact_id not in skipped:
                allowed.setdefault(receipt.fact_id, set()).add(receipt.version)
        found = []
        if allowed:
            snapshot = self.resolve(sorted(allowed))
            found = [self.preview(row) for fact_id, row in snapshot.items() if row["version"] in allowed[fact_id]]
            if found and load_receipts(self.path) != receipts:
                raise BridgeError("Task rule bindings changed during lookup. Retry the lookup.")
        return {**asdict(self.scope), "rules": found}


def serve(rules: TaskRules) -> None:
    try:
        from mcp.server import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError
        from mcp.types import ToolAnnotations
    except ImportError:
        raise BridgeError("Install the optional adapter with: python -m pip install -r requirements-mcp.txt") from None
    server = MCPServer("memlayer-task-rules")

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    def lookup_task_rules(skip: list[str] | None = None) -> dict[str, Any]:
        """Read approved historical rules bound to this host-configured action and object.

        Use skip to omit fact IDs for this lookup only. Review the original wording
        and respect any conditions or current user instructions before using it.
        """
        try:
            return rules.lookup(skip)
        except (ValueError, BridgeError) as error:
            raise ToolError(str(error)) from None
        except OSError:
            raise ToolError("The task rule receipt file could not be read.") from None

    server.run(transport="stdio")


def main() -> int:
    parser = argparse.ArgumentParser(description="Bind and read approved task rules locally")
    parser.add_argument("--bridge", default="http://127.0.0.1:8770", help="loopback HTTP origin")
    parser.add_argument("--receipts", type=Path, required=True, help="operator-controlled local JSON file")
    parser.add_argument("--project", required=True, help="fixed Memlayer project ID")
    parser.add_argument("--subject", default="author-note", help="fixed Memlayer subject")
    parser.add_argument("--action", required=True, help="exact action ID chosen by the operator or host")
    parser.add_argument("--object", dest="object_id", help="optional exact object ID")
    commands = parser.add_subparsers(dest="command", required=True)
    bind = commands.add_parser("bind", help="review a current rule and bind it in an interactive terminal")
    bind.add_argument("fact_id")
    unbind = commands.add_parser("unbind", help="remove exactly one binding without changing memory")
    unbind.add_argument("fact_id")
    lookup = commands.add_parser("lookup", help="read current rules for the fixed task scope")
    lookup.add_argument("--skip", action="append", help="exclude a fact ID once, repeat for more IDs")
    commands.add_parser("serve", help="start the separate read-only stdio MCP server")
    args = parser.parse_args()
    try:
        bridge = MemlayerBridge(args.bridge, args.project, args.subject)
        rules = TaskRules(bridge, args.receipts, args.action, args.object_id)
        if args.command == "bind":
            if not rules.bind(args.fact_id):
                print("Binding cancelled.")
                return 1
            print(json.dumps({"status": "bound", "id": args.fact_id}))
        elif args.command == "unbind":
            removed = rules.unbind(args.fact_id)
            if removed is False:
                print("Unbinding cancelled.")
                return 1
            print(json.dumps({"status": "unbound" if removed else "not_bound", "id": args.fact_id}))
            return 0 if removed else 1
        elif args.command == "lookup":
            print(json.dumps(rules.lookup(args.skip), ensure_ascii=False, indent=2))
        else:
            serve(rules)
    except (ValueError, BridgeError, OSError) as error:
        print(f"memlayer task rules: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
