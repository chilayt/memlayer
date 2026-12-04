"""Regression coverage for reading host feedback without persisting content."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "memlayer"))
from bridge import BridgeService
from mcp_stdio import MemlayerBridge
from usage import lookup, open_journal, pending_age

AT = "2099-02-01T03:04:05.000Z"
FACT = "f_0123456789abcdef"
OTHER = "f_1123456789abcdef"
CANDIDATE = "c_0123456789abcdef"
PRIVATE = "fictional-notes-content-must-not-be-persisted"


class UsageTests(unittest.TestCase):
    def test_local_cli_links_studio_and_dsh_metadata_without_content(self):
        with TemporaryDirectory(prefix="memlayer-usage-") as folder:
            root = Path(folder)
            journal = root / "usage.db"
            conversation = root / "studio.json"
            conversation.write_text(json.dumps({"messages": [
                {"role": "author", "text": PRIVATE},
                {"id": "reply-1", "role": "assistant", "at": AT, "text": PRIVATE,
                 "memoryEvidence": [FACT], "memorySuggestion": {"id": CANDIDATE, "text": PRIVATE},
                 "memoryFeedback": [{"reason": "not_applied", "factId": FACT, "note": PRIVATE, "at": AT}]},
                {"id": "reply-hidden", "role": "assistant", "at": AT, "hiddenAt": AT, "memoryEvidence": []},
                {"id": "reply-incomplete", "role": "assistant", "at": AT, "incomplete": True, "memoryEvidence": []},
            ]}), encoding="utf-8")
            audit = root / "audit.jsonl"
            old_root = r"X:\Synthetic Workspace\fictional-project"
            project = "p_" + hashlib.sha256(b"x:/synthetic workspace/fictional-project").hexdigest()[:24]
            rows = [
                {"injectionId": "session:1", "phase": "prepared", "includedIds": [FACT]},
                {"injectionId": "session:1", "phase": "committed", "recalledIds": [FACT, OTHER],
                 "includedIds": [FACT], "project": old_root},
                {"injectionId": "session:2", "phase": "not-injected", "recalledIds": [],
                 "recallCompleted": True},
                {"injectionId": "session:3", "phase": "aborted", "recallCompleted": False},
                {"injectionId": "session:4", "phase": "prepared", "includedIds": [FACT]},
            ]
            audit.write_text("".join(json.dumps({"project": project, "at": AT, "query": PRIVATE, **row}) + "\n"
                                     for row in rows) + '{"partial":', encoding="utf-8")

            def cli(*arguments, ok=True):
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "memlayer" / "usage.py"),
                                         "--journal", str(journal), *arguments], capture_output=True, encoding="utf-8",
                                        timeout=15)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                return json.loads(result.stdout) if ok else result.stderr

            self.assertEqual(cli("import-studio", str(conversation), "--project", project)["imported"], 1)
            self.assertEqual(cli("import-dsh", str(audit))["imported"], 3)
            cli("feedback", "dsh", project, "session:1", "less_rework", "--fact-id", FACT,
                "--candidate-id", CANDIDATE)
            self.assertIn("included in the turn", cli("feedback", "dsh", project, "session:1",
                                                      "wrong_scope", "--fact-id", OTHER, ok=False))
            self.assertEqual(cli("import-dsh", str(audit))["imported"], 3)
            totals = {row["host"]: row for row in cli("summary")["observed"]}
            self.assertEqual(totals["dsh"]["observed_turns"], 3)
            self.assertEqual(totals["dsh"]["known_recalls"], 2)
            self.assertEqual(totals["dsh"]["feedback"], {"less_rework": 1})
            self.assertEqual(totals["studio"]["observed_candidates"], 1)
            self.assertEqual(totals["studio"]["feedback"], {"not_applied": 1})
            con = open_journal(journal)
            try:
                self.assertEqual(lookup(con, "dsh", project, "session:2")["recalled_ids"], [])
                self.assertIsNone(lookup(con, "dsh", project, "session:3")["recalled_ids"])
                self.assertIsNone(lookup(con, "studio", project, "reply-1")["recalled_ids"])
            finally:
                con.close()
            self.assertNotIn(PRIVATE.encode(), journal.read_bytes())
            self.assertNotIn(b"fictional-project", journal.read_bytes())

    def test_import_ecommerce_cli_export_and_distinguish_adoption_from_feedback(self):
        with TemporaryDirectory(prefix="memlayer-ecommerce-usage-") as folder:
            root = Path(folder)
            journal = root / "usage.db"
            source = root / "commerce.json"
            project = "ecom_" + hashlib.sha256(b"fictional-shop").hexdigest()
            rows = [
                {"project": project, "reply_id": "reply-a", "at": AT,
                 "recalled_ids": [FACT, OTHER], "included_ids": [FACT],
                 "candidate_ids": [CANDIDATE], "adopted": True, "private": PRIVATE},
                {"project": project, "reply_id": "reply-b", "at": AT, "recalled_ids": None,
                 "included_ids": [], "candidate_ids": [], "adopted": False},
                {"project": project, "reply_id": "reply-c", "at": AT, "recalled_ids": [],
                 "included_ids": [], "candidate_ids": [], "adopted": False},
            ]
            payload = {"ok": True, "app": "ecommerce", "command": "memory usage",
                       "data": {"schema": 1, "rows": rows}}
            source.write_text(json.dumps(payload), encoding="utf-8")

            def cli(*arguments, stdin=None, ok=True):
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "memlayer" / "usage.py"),
                                         "--journal", str(journal), *arguments], input=stdin,
                                        capture_output=True, encoding="utf-8", timeout=15)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                return json.loads(result.stdout) if ok else result.stderr

            self.assertEqual(cli("import-ecommerce", str(source))["imported"], 3)
            cli("feedback", "ecommerce", project, "reply-a", "less_rework", "--fact-id", FACT)
            self.assertIn("included in the turn", cli("feedback", "ecommerce", project, "reply-a",
                                                      "wrong_scope", "--fact-id", OTHER, ok=False))
            self.assertEqual(cli("import-ecommerce", "-", stdin=json.dumps(payload))["imported"], 3)
            studio = root / "new-studio.json"
            studio.write_text(json.dumps({"messages": [
                {"role": "assistant", "id": "studio-reply", "at": AT, "memoryRecalled": [FACT, OTHER],
                 "memoryEvidence": [FACT], "text": PRIVATE,
                 "memoryFeedback": [{"reason": "not_applied", "factId": FACT, "note": PRIVATE, "at": AT}]},
            ]}), encoding="utf-8")
            self.assertEqual(cli("import-studio", str(studio), "--project", "work_fixture")["imported"], 1)
            hosts = {row["host"]: row for row in cli("summary")["observed"]}
            self.assertEqual(hosts["studio"]["known_recalls"], 1)
            self.assertEqual(hosts["studio"]["known_adoptions"], 0)
            self.assertEqual(hosts["studio"]["feedback"], {"not_applied": 1})
            row = hosts["ecommerce"]
            self.assertEqual(row["host"], "ecommerce")
            self.assertEqual(row["observed_turns"], 3)
            self.assertEqual(row["known_recalls"], 2)
            self.assertEqual(row["empty_recalls"], 1)
            self.assertEqual(row["with_recalled_memory"], 1)
            self.assertEqual(row["with_included_memory"], 1)
            self.assertEqual(row["known_adoptions"], 3)
            self.assertEqual(row["adopted_replies"], 1)
            self.assertEqual(row["observed_candidates"], 1)
            self.assertEqual(row["feedback"], {"less_rework": 1})
            self.assertNotIn(PRIVATE.encode(), journal.read_bytes())

    def test_pending_queue_only_reads_the_configured_subject(self):
        with TemporaryDirectory(prefix="memlayer-queue-") as folder:
            service = BridgeService(Path(folder) / "store", port=0).start()
            try:
                bridge = MemlayerBridge(service.url, "p_test", "author-note")
                bridge.propose("Synthetic lasting preference", "event-1")
                MemlayerBridge(service.url, "p_test", "other").propose("Out of scope", "event-2")
                actual = pending_age(bridge, datetime.now(timezone.utc) + timedelta(hours=2))
                self.assertEqual(actual["pending"], 1)
                self.assertAlmostEqual(actual["oldest_pending_hours"], 2, places=2)
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()
