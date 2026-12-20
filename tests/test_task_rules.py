"""Exercise task rule bindings against an isolated, real local bridge."""
import io
import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from bridge import MAX_TASK_RULE_BYTES, BridgeService
from mcp_stdio import BridgeError, MemlayerBridge
from task_rules import TaskRules, receipt_lock


class TaskRulesTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ, {"MEMLAYER_SEMANTIC": "0"})
        environment.start()
        self.addCleanup(environment.stop)
        directory = TemporaryDirectory(prefix="memlayer-task-rules-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "receipts.json"
        self.service = BridgeService(Path(directory.name) / "store", port=0).start()
        self.addCleanup(self.service.close)
        self.bridge = MemlayerBridge(self.service.url, "sample-project", "author-note")

    def rules(self, action="release.handoff", object_id=None, *, project=None, subject=None):
        bridge = self.bridge
        if project is not None or subject is not None:
            bridge = MemlayerBridge(bridge.address, project or bridge.project, subject or bridge.subject)
        return TaskRules(bridge, self.path, action, object_id)

    def candidate(self, reference, *, text="Place the test command first.", **fields):
        data = {"project": self.bridge.project, "subject": self.bridge.subject, "source_event_id": reference,
                "text": text, **fields}
        return self.bridge._request("/v1/candidates", body=data)["result"]["candidate"]

    def approve(self, reference, **fields):
        candidate = self.candidate(reference, **fields)
        bridge = MemlayerBridge(self.bridge.address, candidate["project"], candidate["subject"])
        return bridge._approve_reviewed(candidate)["fact_id"]

    def terminal(self, command, rules, fact, reply=None):
        output = io.StringIO()
        response = f"{command.upper()} {fact}" if reply is None else reply
        with (patch.object(sys.stdin, "isatty", return_value=True),
              patch.object(output, "isatty", return_value=True),
              patch.object(sys, "stdout", output),
              patch("builtins.input", side_effect=response if callable(response) else None,
                    return_value=response)):
            result = getattr(rules, command)(fact)
        return result, output.getvalue()

    def bind(self, rules, fact, reply=None):
        return self.terminal("bind", rules, fact, reply)

    def test_exact_scope_lookup_and_single_use_skip(self):
        handoff = self.approve("session:17")
        special = self.approve("session:22", text="Mention the staging URL when handing off.")
        self.assertTrue(self.bind(self.rules(), handoff)[0])
        accepted, displayed = self.bind(self.rules(object_id="service-a"), special)
        self.assertTrue(accepted)
        self.assertIn("Mention the staging URL", displayed)
        self.assertIn('"object": "service-a"', displayed)
        read = self.rules(object_id="service-a")
        self.assertEqual({row["id"] for row in read.lookup()["rules"]}, {handoff, special})
        self.assertEqual([row["id"] for row in read.lookup([handoff])["rules"]], [special])
        self.assertEqual({row["id"] for row in read.lookup()["rules"]}, {handoff, special})
        for rules in (self.rules(object_id="service-b"), self.rules(object_id="Service-a"), self.rules()):
            self.assertEqual([row["id"] for row in rules.lookup()["rules"]], [handoff])
        for rules in (self.rules("release.review"), self.rules("Release.handoff"),
                      self.rules(project="sample-other"), self.rules(subject="other-note")):
            self.assertEqual(rules.lookup()["rules"], [])
        document = self.path.read_text(encoding="utf-8")
        self.assertNotIn("session:", document)
        self.assertNotIn("Mention the staging URL", document)
        self.assertEqual(set(json.loads(document)["receipts"][0]),
                         {"project", "subject", "action", "object", "fact_id", "version"})

    def test_approval_fetch_is_limited_to_requested_ids_and_subject(self):
        first = self.approve("session:first")
        second = self.approve("session:second", text="Mention the rollback window.")
        other = self.approve("session:other", subject="other-note")
        with self.service.lock:
            fetch = self.service.store.list_candidates
            self.assertEqual(fetch(fact_ids=[]), [])
            self.assertEqual(fetch(fact_ids=[first + "' OR 1=1 --"]), [])
            rows = fetch(status="approved", project=self.bridge.project, subject=self.bridge.subject,
                         fact_ids=[first, other])
            self.assertEqual([row["fact_id"] for row in rows], [first])
            self.assertEqual({row["fact_id"] for row in fetch(status="approved")}, {first, second, other})

    def test_only_explicit_source_backed_self_approvals_are_allowed(self):
        direct = self.bridge._request("/v1/events", body={
            "event_id": "direct-write", "project": self.bridge.project, "subject": self.bridge.subject,
            "text": "A direct fact with an approval-looking tag.", "confirmed": True, "perspective": "self",
            "source_msg": "session:0", "tags": ["human-approved"], "trust": "direct",
        })["result"]["fact_id"]
        fallback = self.approve("mcp:auto:fixture")
        other_subject = self.approve("session:2", subject="other-note")
        other_project = self.approve("session:3", project="sample-other")
        relayed = self.approve("session:4", perspective="relayed")
        conditional = self.approve("session:5", scope_note="Only after manual QA.")
        long = self.approve("session:long", text="L" * MAX_TASK_RULE_BYTES)
        target = self.approve("session:6")
        base = self.bridge.current_fact(target)
        exception = self.bridge._approve_reviewed(
            self.candidate("session:7", text="During rollback, start with the rollback command."),
            target=base, exception=True,
        )["fact_id"]
        for fact in (direct, fallback, other_subject, other_project, relayed, conditional, long, exception):
            with self.subTest(fact=fact), self.assertRaisesRegex(ValueError, "No eligible current"):
                self.bind(self.rules(), fact)
        self.assertFalse(self.path.exists())

    def test_replacement_and_withdrawal_leave_no_live_binding(self):
        original = self.approve("session:1")
        self.assertTrue(self.bind(self.rules(), original)[0])
        replacement = self.bridge._approve_reviewed(
            self.candidate("session:2", text="Place the rollback command first."),
            target=self.bridge.current_fact(original),
        )["fact_id"]
        self.assertEqual(self.rules().lookup()["rules"], [])
        self.assertTrue(self.bind(self.rules(), replacement)[0])
        self.assertEqual([row["id"] for row in self.rules().lookup()["rules"]], [replacement])
        self.bridge._request("/v1/facts/retract", body={"fact_id": replacement, "reason": "fixture"})
        self.assertEqual(self.rules().lookup()["rules"], [])
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["receipts"]), 2)

    def test_unbind_removes_only_the_exact_binding_and_keeps_the_memory(self):
        fact = self.approve("session:1")
        self.assertTrue(self.bind(self.rules(), fact)[0])
        self.assertTrue(self.bind(self.rules(object_id="object-1"), fact)[0])
        self.assertIsNone(self.terminal("unbind", self.rules(object_id="object-2"), fact)[0])
        self.assertFalse(self.terminal("unbind", self.rules(), fact, f"UNBIND {fact} ")[0])
        self.assertTrue(self.terminal("unbind", self.rules(), fact)[0])
        self.assertIsNone(self.terminal("unbind", self.rules(), fact)[0])
        self.assertEqual(self.rules().lookup()["rules"], [])
        self.assertEqual([row["id"] for row in self.rules(object_id="object-1").lookup()["rules"]], [fact])
        self.assertEqual(self.bridge.current_fact(fact)["status"], "current")

    def test_batch_lookup_takes_one_snapshot_after_a_competing_withdrawal(self):
        first = self.approve("session:1")
        second = self.approve("session:2", text="Place the build ID last.")
        self.assertTrue(self.bind(self.rules(), first)[0])
        self.assertTrue(self.bind(self.rules(), second)[0])
        entered = Event()
        resolve = self.service.resolve_task_rules

        def observe(body):
            entered.set()
            return resolve(body)

        with ThreadPoolExecutor() as pool, patch.object(self.service, "resolve_task_rules", side_effect=observe) as call:
            with self.service.lock:
                pending = pool.submit(self.rules().lookup)
                self.assertTrue(entered.wait(5), "bridge did not reach batch resolution")
                self.assertTrue(self.service.store.retract(first, "fixture"))
            self.assertEqual([row["id"] for row in pending.result(timeout=5)["rules"]], [second])
            call.assert_called_once_with({"project": self.bridge.project, "subject": self.bridge.subject,
                                          "fact_ids": sorted([first, second])})

    def test_lookup_refuses_an_incomplete_bridge_response_or_concurrent_binding_change(self):
        fact = self.approve("session:1")
        self.assertTrue(self.bind(self.rules(), fact)[0])
        invalid = {"result": {"project": self.bridge.project, "subject": self.bridge.subject,
                              "rules": [{"id": fact, "text": "missing version"}]}}
        with patch.object(self.bridge, "_request", return_value=invalid), self.assertRaisesRegex(BridgeError, "snapshot"):
            self.rules().lookup()

        request = self.bridge._request

        def resolve_and_unbind(*args, **kwargs):
            response = request(*args, **kwargs)
            self.assertTrue(self.terminal("unbind", self.rules(), fact)[0])
            return response

        with patch.object(self.bridge, "_request", side_effect=resolve_and_unbind):
            with self.assertRaisesRegex(BridgeError, "bindings changed"):
                self.rules().lookup()

    def test_confirmation_is_exact_and_rechecks_changed_rule(self):
        fact = self.approve("session:1")
        self.assertFalse(self.bind(self.rules(), fact, f"BIND {fact} ")[0])
        self.assertFalse(self.path.exists())
        with patch.object(sys.stdin, "isatty", return_value=False), self.assertRaisesRegex(ValueError, "interactive"):
            self.rules().bind(fact)

        def withdraw(_):
            self.bridge._request("/v1/facts/retract", body={"fact_id": fact, "reason": "fixture"})
            return f"BIND {fact}"

        with self.assertRaisesRegex(ValueError, "changed during review"):
            self.bind(self.rules(), fact, withdraw)
        self.assertFalse(self.path.exists())

    def test_lock_refuses_another_writer_and_merges_after_interleaved_confirmation(self):
        first = self.approve("session:1")
        second = self.approve("session:2", text="Put the candidate build ID at the end.")
        with receipt_lock(self.path), self.assertRaisesRegex(ValueError, "busy"):
            self.bind(self.rules(), first)
        self.assertFalse(self.path.exists())

        def interleave(_):
            self.assertTrue(self.bind(self.rules(), second)[0])
            return f"BIND {first}"

        self.assertTrue(self.bind(self.rules(), first, interleave)[0])
        self.assertEqual({row["id"] for row in self.rules().lookup()["rules"]}, {first, second})
        self.assertTrue(self.bind(self.rules(), second)[0])
        self.assertEqual(len(json.loads(self.path.read_text(encoding="utf-8"))["receipts"]), 2)

    def test_bad_file_cannot_be_read_or_overwritten(self):
        fact = self.approve("session:1")
        self.assertTrue(self.bind(self.rules(), fact)[0])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        corrupt = ('{"schema":1,"schema":1,"receipts":[]}',
                   json.dumps({"schema": True, "receipts": []}),
                   json.dumps({"schema": 1, "receipts": data["receipts"] * 2}),
                   json.dumps({"schema": 1, "receipts": [], "extra": 1}))
        for raw in corrupt:
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "invalid"):
                    self.rules().lookup()
                with self.assertRaisesRegex(ValueError, "invalid"):
                    self.bind(self.rules(), fact)
                self.assertEqual(self.path.read_text(encoding="utf-8"), raw)

    def test_wrong_rule_version_is_excluded(self):
        fact = self.approve("session:1")
        self.assertTrue(self.bind(self.rules(), fact)[0])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["receipts"][0]["version"] = "0" * 64
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.rules().lookup()["rules"], [])
        bridge_off = MemlayerBridge("http://127.0.0.1:1", self.bridge.project, self.bridge.subject)
        rules = TaskRules(bridge_off, self.path, "release.handoff")
        with self.assertRaises(BridgeError):
            rules.lookup()
        self.assertEqual(rules.lookup([fact])["rules"], [])


if __name__ == "__main__":
    unittest.main()
