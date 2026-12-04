"""Check scheduled handover through HTTP, including interrupted approval and restart."""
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

START = "2025-02-01T00:00:00+00:00"
APPROVAL = "2025-02-03T00:00:00+00:00"
HANDOVER = "2025-02-05T00:00:00.250000+00:00"
LOCAL_HANDOVER = "2025-02-05T08:00:00.25+08:00"
BEFORE_HANDOVER = "2025-02-05T00:00:00.249999+00:00"
AFTER_HANDOVER = "2025-02-06T00:00:00+00:00"
SCHEDULE_PATH = "/v1/candidates/approve-scheduled-replacement"
SCOPE = {"project": "scheduled-fixture", "subject": "author-note"}


class ScheduledReplacementTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"MEMLAYER_SEMANTIC": "0"})
        self.env.start()
        self.addCleanup(self.env.stop)
        temp = TemporaryDirectory(prefix="memlayer-scheduled-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "store"
        self.service = BridgeService(self.root, port=0).start()
        self.addCleanup(lambda: self.service.close())

    def restart(self):
        self.service.close()
        self.service = BridgeService(self.root, port=0).start()

    def send(self, route, payload):
        return request(self.service, route, payload)["result"]

    def event(self, key, value, **bounds):
        return {**SCOPE, "event_id": key, "source_msg": key, "text": f"ScheduleQ43 uses {value}.",
                "confirmed": True, "trust": "direct", "valid_from": START, **bounds}

    def proposal(self, key="candidate", text="ScheduleQ43 uses Coral."):
        return self.send("/v1/candidates", {**SCOPE, "source_event_id": key, "text": text})["candidate"]

    def approve(self, row, target):
        return {"candidate_id": row["id"], "expected_hash": row["content_hash"],
                "supersedes_fact_id": target, "valid_from": LOCAL_HANDOVER}

    def facts(self, at, **params):
        with patch("memlayer.now_iso", return_value=at):
            url = "/v1/facts?" + urlencode({**SCOPE, "q": "ScheduleQ43", **params})
            return request(self.service, url)["facts"]

    def check_ids(self, at, expected, **params):
        self.assertEqual([row["id"] for row in self.facts(at, **params)], expected)

    def check_http_error(self, route, body, expected_code):
        with self.assertRaises(HTTPError) as raised:
            self.send(route, body)
        with raised.exception as error:
            self.assertEqual(error.code, expected_code)

    def test_direct_replacement_and_fractional_offset_boundary(self):
        with patch("memlayer.now_iso", return_value=APPROVAL):
            old = self.send("/v1/events", self.event("old", "Amber"))["fact_id"]
            new = self.send("/v1/facts/supersede", {"old_fact_id": old,
                "event": self.event("new", "Coral", valid_from=LOCAL_HANDOVER)})["fact_id"]
        self.check_ids(APPROVAL, [old])
        row, = self.facts(BEFORE_HANDOVER, q="", offset=0, source_ref="old", review_hash="true")
        self.assertEqual((row["id"], row["status"], row["valid_to"]), (old, "current", HANDOVER))
        # A lookup crossing the deadline uses one time for ranking and validation.
        clock = BEFORE_HANDOVER
        rank = self.service._lexical_rank

        def rank_across_boundary(*args):
            nonlocal clock
            clock = HANDOVER
            return rank(*args)

        url = "/v1/facts?" + urlencode({**SCOPE, "q": "ScheduleQ43"})
        with patch("memlayer.now_iso", side_effect=lambda: clock), \
                patch.object(self.service, "_lexical_rank", side_effect=rank_across_boundary):
            self.assertEqual([fact["id"] for fact in request(self.service, url)["facts"]], [old])
        self.check_ids(HANDOVER, [new])
        self.restart()
        self.check_ids(BEFORE_HANDOVER, [old])
        self.check_ids(HANDOVER, [new])
        self.check_ids(AFTER_HANDOVER, [old], as_of=BEFORE_HANDOVER)
        self.check_ids(AFTER_HANDOVER, [new], as_of=HANDOVER)

    def test_human_approval_is_idempotent_and_rejects_a_competing_successor(self):
        with patch("memlayer.now_iso", return_value=APPROVAL):
            base = self.proposal("base", "ScheduleQ43 uses Amber.")
            old = self.send("/v1/candidates/approve", {"candidate_id": base["id"],
                            "expected_hash": base["content_hash"]})["fact_id"]
            reviewed = self.approve(self.proposal(), old)
            self.check_ids(HANDOVER, [old], as_of=HANDOVER)
            self.check_http_error("/v1/candidates/approve-replacement", reviewed, 400)
            self.check_http_error(SCHEDULE_PATH, {**reviewed, "valid_from": START}, 400)
            response = self.send(SCHEDULE_PATH, reviewed)
            new = response["fact_id"]
            self.assertEqual(response["valid_from"], HANDOVER)
            self.check_http_error(SCHEDULE_PATH, {**reviewed, "valid_from": AFTER_HANDOVER}, 409)
            self.check_http_error(SCHEDULE_PATH, self.approve(self.proposal("competing"), old), 409)
        with patch("memlayer.now_iso", return_value=AFTER_HANDOVER):
            repeated = self.send(SCHEDULE_PATH, {**reviewed, "valid_from": HANDOVER})
            self.assertEqual((repeated["duplicate"], repeated["fact_id"]), (True, new))
        self.check_ids(BEFORE_HANDOVER, [old])
        row, = self.facts(HANDOVER)
        self.assertEqual((row["id"], row["source_ids"], row["valid_from"]), (new, ["candidate"], HANDOVER))

    def test_withdrawal_before_activation_keeps_existing_deadline(self):
        with patch("memlayer.now_iso", return_value=APPROVAL):
            old = self.send("/v1/events", self.event("old", "Amber"))["fact_id"]
            new = self.send(SCHEDULE_PATH, self.approve(self.proposal(), old))["fact_id"]
            self.send("/v1/facts/retract", {"fact_id": new, "reason": "fixture withdrawal"})
        self.restart()
        self.check_ids(BEFORE_HANDOVER, [old])
        self.check_ids(HANDOVER, [])
        self.check_ids(AFTER_HANDOVER, [], as_of=HANDOVER)

    def test_restart_recovers_approval_after_predecessor_was_closed(self):
        with patch("memlayer.now_iso", return_value=APPROVAL):
            old = self.send("/v1/events", self.event("old", "Amber"))["fact_id"]
            reviewed = self.approve(self.proposal(), old)

            def interrupt(fact):
                self.service.store._close_predecessor(fact)
                raise OSError("fixture interruption before publishing the successor")

            with patch.object(self.service.store, "_commit_staged_fact", side_effect=interrupt):
                self.check_http_error(SCHEDULE_PATH, reviewed, 500)
            self.check_ids(BEFORE_HANDOVER, [old])
            self.restart()
            approved = self.send(SCHEDULE_PATH, reviewed)
        self.assertTrue(approved["duplicate"])
        self.check_ids(BEFORE_HANDOVER, [old])
        self.check_ids(HANDOVER, [approved["fact_id"]])

    def test_scheduled_approval_cannot_extend_an_existing_expiry(self):
        with patch("memlayer.now_iso", return_value=APPROVAL):
            old = self.send("/v1/events", self.event("old", "Amber", valid_to=BEFORE_HANDOVER))["fact_id"]
            self.check_http_error(SCHEDULE_PATH, self.approve(self.proposal(), old), 409)
        self.check_ids(APPROVAL, [old])
        self.check_ids(BEFORE_HANDOVER, [])


if __name__ == "__main__":
    unittest.main()
