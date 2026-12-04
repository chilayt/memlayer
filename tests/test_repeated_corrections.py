"""Exercise repeated correction previews through the local HTTP bridge."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode

from test_recall_queries import request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from bridge import BridgeService

SCOPE = {"project": "review-fixture", "subject": "author-note"}
PROPOSED = "以后发布票据固定用银色。"


class RepeatedCorrectionsTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"MEMLAYER_SEMANTIC": "0"})
        env.start()
        self.addCleanup(env.stop)
        temp = TemporaryDirectory(prefix="memlayer-repeat-review-")
        self.addCleanup(temp.cleanup)
        self.service = BridgeService(Path(temp.name) / "store", port=0).start()
        self.addCleanup(self.service.close)
        target = self.propose("base", text="发布票据用白色。", action=None)
        self.target = self.submit("/v1/candidates/approve", self.review(target))["fact_id"]

    def submit(self, path, payload):
        return request(self.service, path, payload)["result"]

    def propose(self, source, *, text=PROPOSED, action="replace", **overrides):
        suggestion = {"suggested_fact_id": self.target, "suggested_action": action} if action is not None else {}
        return self.submit("/v1/candidates", {**SCOPE, "source_event_id": source, "text": text,
                          **suggestion, **overrides})["candidate"]

    @staticmethod
    def review(row):
        return {"candidate_id": row["id"], "expected_hash": row["content_hash"]}

    def groups(self, **scope):
        return request(self.service, "/v1/candidates/repeated?" + urlencode({**SCOPE, **scope}))["groups"]

    def test_one_preview_links_distinct_corrections_and_leaves_queue_untouched(self):
        first = self.propose("session-1")
        self.assertEqual(self.propose("session-1")["id"], first["id"])
        self.assertEqual(self.groups(), [])
        second = self.propose("session-4")
        changes = self.service.store.db.total_changes
        group, = self.groups()
        self.assertEqual(group["action"], "replace")
        self.assertEqual(group["text"], PROPOSED)
        self.assertEqual(group["target"], {"id": self.target, "text": "发布票据用白色。", "source_ids": ["base"]})
        self.assertEqual([(item["candidate_id"], item["source_ref"]) for item in group["sources"]],
                         [(first["id"], "session-1"), (second["id"], "session-4")])
        self.assertEqual(self.groups(), [group])
        self.assertEqual(self.service.store.db.total_changes, changes)
        recalled = request(self.service, "/v1/facts?" + urlencode({**SCOPE, "q": "发布票据"}))["facts"]
        self.assertEqual([row["id"] for row in recalled], [self.target])

    def test_competing_wording_and_exceptions_stay_distinct(self):
        self.propose("s1")
        self.propose("s2")
        opposite = self.propose("s3", text="以后发布票据不要用银色。")
        exception_a = self.propose("s4", action="exception")
        group, = self.groups()
        self.assertEqual(group["action"], "replace")
        self.assertEqual(group["competing_candidate_ids"], [opposite["id"], exception_a["id"]])
        self.propose("s5", action="exception")
        self.assertEqual({row["action"] for row in self.groups()}, {"replace", "exception"})

    def test_fallback_source_relay_and_one_time_request_are_not_evidence(self):
        self.propose("s1")
        self.propose("mcp:auto:known-fallback")
        self.propose("quote-1", perspective="relayed")
        self.propose("today-only", text="这次临时用银色。", action=None)
        self.assertEqual(self.groups(), [])

    def test_prior_human_rejection_prevents_reopening_the_same_suggestion(self):
        rejected = self.propose("rejected")
        self.submit("/v1/candidates/reject", self.review(rejected))
        self.propose("s1")
        self.propose("s2")
        self.assertEqual(self.groups(), [])

    def test_pending_approval_target_that_has_changed_is_excluded(self):
        self.propose("s1")
        self.propose("s2")
        self.assertEqual(len(self.groups()), 1)
        self.submit("/v1/facts/supersede", {"old_fact_id": self.target, "event": {**SCOPE,
            "event_id": "approved-correction", "confirmed": True, "text": "发布票据用墨色。"}})
        self.assertEqual(self.groups(), [])

    def test_candidate_body_edited_on_disk_is_excluded(self):
        row = self.propose("s1")
        self.propose("s2")
        path = self.service.store._candidate_path(row)
        path.write_text(path.read_text(encoding="utf-8").replace(PROPOSED, "以后发布票据固定用红色。"),
                        encoding="utf-8")
        self.assertEqual(self.groups(), [])

    def test_withdrawn_source_is_excluded(self):
        self.propose("s1")
        self.propose("s2")
        source = self.submit("/v1/events", {**SCOPE, "event_id": "source-fact", "source_msg": "s1",
            "confirmed": True, "trust": "direct", "text": "独立测试来源事实。"})["fact_id"]
        self.submit("/v1/facts/retract", {"fact_id": source, "reason": "fixture"})
        self.assertEqual(self.groups(), [])

    def test_project_and_subject_are_required_and_isolated(self):
        self.propose("s1")
        self.propose("s2")
        self.assertEqual(len(self.groups()), 1)
        self.assertEqual(self.groups(subject="other-subject"), [])
        self.assertEqual(self.groups(project="other-project"), [])
        with self.assertRaises(HTTPError) as raised:
            self.groups(subject="")
        with raised.exception as error:
            self.assertEqual(error.code, 400)


    def test_equivalent_review_is_one_card_and_one_atomic_confirmation(self):
        quote1 = "我确认，往后发布票据固定使用银色。"
        quote2 = "请记这条：发布票据固定采用银色。"
        first = self.propose("phrase-1", text="往后发布票据固定使用银色。", source_quote=quote1, scope_note="此项目发布")
        second = self.propose("phrase-2", text="发布票据固定采用银色。", source_quote=quote2, scope_note="此项目发布")
        self.assertEqual(self.groups(matching="exact"), [])
        group, = self.groups()
        self.assertEqual(group["scope_note"], "此项目发布")
        self.assertEqual([row["source_quote"] for row in group["sources"]], [quote1, quote2])
        self.assertEqual([row["text"] for row in group["sources"]], [first["text"], second["text"]])
        pending = request(self.service, "/v1/candidates?" + urlencode({**SCOPE, "status": "pending"}))["candidates"]
        self.assertEqual({row["id"] for row in pending}, {first["id"], second["id"]})
        self.assertEqual([row["id"] for row in self.service.store.query(**SCOPE)], [self.target])
        body = {**SCOPE, "candidate_id": first["id"], "group_hash": group["group_hash"]}
        approved = self.submit("/v1/candidates/approve-group", body)
        self.assertEqual(approved["reviewed_candidate_ids"], [first["id"], second["id"]])
        rule, = self.service.store.query(**SCOPE)
        self.assertEqual(rule["id"], approved["fact_id"])
        self.assertEqual(rule["source_ids"], ["phrase-1", "phrase-2"])
        self.assertIn("适用范围：此项目发布", rule["text"])
        self.assertEqual(self.groups(), [])
        self.assertTrue(self.submit("/v1/candidates/approve-group", body)["duplicate"])
        self.assertEqual(self.service.store.list_candidates("pending", SCOPE["project"]), [])
        # Interrupted projection after the lasting fact committed: index rebuild
        # must finish the already-approved second proposal.
        self.service.store._write_candidate(second)
        self.service.store.rebuild()
        self.assertEqual(self.service.store.get_candidate(second["id"])["fact_id"], rule["id"])

    def test_group_card_is_stale_if_original_scope_or_members_change(self):
        first = self.propose("phrase-1", text="往后发布票据固定使用银色。", source_quote="以后固定使用银色。")
        self.propose("phrase-2", text="发布票据固定采用银色。", source_quote="以后固定采用银色。")
        old, = self.groups()
        self.propose("phrase-3", text="发布票据固定用银色。", source_quote="以银色为准。")
        with self.assertRaises(HTTPError) as rejected:
            self.submit("/v1/candidates/approve-group", {
                **SCOPE, "candidate_id": first["id"], "group_hash": old["group_hash"],
            })
        self.assertEqual(rejected.exception.code, 409)
        self.assertEqual([row["id"] for row in self.service.store.query(**SCOPE)], [self.target])

    def test_group_rules_distinguish_scope_negation_and_temporary_evidence(self):
        for index, (text, location, quote) in enumerate((
            ("以后发布票据固定使用银色。", "所有发布", "这次临时用银色。"),
            ("发布票据固定采用银色。", "所有发布", "仅本轮用银色。"),
            ("以后发布票据固定使用银色。", "仅桌面版", "仅在桌面版固定使用银色。"),
            ("发布票据固定采用银色。", "仅移动版", "仅在移动版固定采用银色。"),
            ("以后发布票据固定使用银色。", None, "以后发布票据固定使用银色。"),
            ("发布票据固定采用银色。", None, "以后发布票据不要固定采用银色。"),
        )):
            self.propose(f"distinct-{index}", text=text, scope_note=location, source_quote=quote)
        self.assertEqual(self.groups(), [])

    def test_equivalent_exceptions_keep_default_and_all_source_refs(self):
        a = self.propose("exception-1", action="exception", scope_note="仅测试渠道", text="固定使用银色。")
        self.propose("exception-2", action="exception", scope_note="仅测试渠道", text="固定采用银色。")
        group, = self.groups()
        result = self.submit("/v1/candidates/approve-group",
                             {**SCOPE, "candidate_id": a["id"], "group_hash": group["group_hash"]})
        rule, = self.service.store.query(**SCOPE)
        self.assertEqual(rule["id"], result["fact_id"])
        self.assertIn("白色", rule["text"])
        self.assertIn("适用范围：仅测试渠道", rule["text"])
        self.assertEqual(rule["source_ids"], ["exception-1", "exception-2", "base"])


    def test_interrupted_confirmation_recovers_single_fact_and_consumes_both_candidates(self):
        first = self.propose("resume-1", text="往后发布票据固定使用银色。")
        second = self.propose("resume-2", text="发布票据固定采用银色。")
        group, = self.groups()
        body = {**SCOPE, "candidate_id": first["id"], "group_hash": group["group_hash"]}
        store = self.service.store
        with patch.object(store, "_commit_staged_fact", side_effect=OSError("interrupted staging migration")):
            with self.assertRaises(HTTPError) as interrupted:
                self.submit("/v1/candidates/approve-group", body)
        self.assertEqual(interrupted.exception.code, 500)
        self.assertEqual([row["id"] for row in store.query(**SCOPE)], [self.target])
        self.assertEqual(store.rebuild()["staging"]["moved"], 1)
        rule, = store.query(**SCOPE)
        self.assertEqual(rule["source_ids"], ["resume-1", "resume-2"])
        receipt = self.submit("/v1/candidates/approve-group", body)
        self.assertTrue(receipt["duplicate"])
        self.assertEqual(receipt["fact_id"], rule["id"])
        self.assertEqual(store.get_candidate(second["id"])["fact_id"], rule["id"])

    def test_new_fact_is_unservable_after_second_source_is_retracted(self):
        first = self.propose("source-1", text="往后发布票据固定使用银色。")
        self.propose("source-2", text="发布票据固定采用银色。")
        group, = self.groups()
        linked = self.submit("/v1/events", {**SCOPE, "event_id": "source-2-event", "source_msg": "source-2",
            "confirmed": True, "trust": "direct", "text": "独立确认的测试来源。"})["fact_id"]
        result = self.submit("/v1/candidates/approve-group",
                             {**SCOPE, "candidate_id": first["id"], "group_hash": group["group_hash"]})
        self.submit("/v1/facts/retract", {"fact_id": linked, "reason": "fixture"})
        self.assertEqual(self.service.store.get_fact(result["fact_id"])["status"], "retracted")
        self.assertEqual(self.service.store.query(**SCOPE, mode="all")[0]["id"], self.target)


if __name__ == "__main__":
    unittest.main()
