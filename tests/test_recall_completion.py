from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from bridge import BridgeService
from local_embedding import PassageEvidence, _independently_supported
from mcp_stdio import MemlayerBridge


class Reranker:
    def __init__(self):
        self.queries = []
        self.windows = []

    def score(self, query, texts):
        self.queries.append(query)
        self.windows.extend(texts)
        return [1.0 if "reboot marker X9" in text else -8.0 for text in texts]


class EvidenceCompletionTest(unittest.TestCase):
    query = "What is the service handoff for ID-94?"
    fields = {"prep": "approved preparation", "recover": "failure recovery reboot marker"}

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.service = BridgeService(Path(self.temp.name) / "store", port=0).start()
        self.addCleanup(self.service.close)
        self.client = MemlayerBridge(self.service.url, "p_demo", "notes")
        self.model = Reranker()
        self.service.local_reranker = self.model
        self.prep_text = "ID-94 approved preparation uses brass clips."
        self.prep = self.append("prep", self.prep_text)
        self.recovery = self.append("recover", "ID-94 failure recovery uses reboot marker X9.")
        self.append("adjacent", "ID-940 failure recovery uses reboot marker X9.")
        self.append("other-project", "ID-94 failure recovery uses reboot marker X9.", project="p_other")

    def append(self, key, text, *, project="p_demo"):
        with self.service.lock:
            return self.service.store.append({"project": project, "subject": "notes", "text": text,
                                               "event_id": key, "confirmed": True})["fact_id"]

    def begin(self, *, limit=1):
        return self.client.begin_evidence(self.query, self.fields, limit=limit)

    def finish(self, begin, witnesses):
        return self.client.complete_evidence(begin["recall_ticket"], witnesses)

    def test_retain_one_original_witness_and_search_only_the_missing_field(self):
        begin = self.client.begin_evidence("ID-94 approved preparation", self.fields, limit=1)
        self.assertEqual([row["id"] for row in begin["facts"]], [self.prep])
        witness = {"prep": {"id": self.prep, "quote": self.prep_text}}
        complete = self.finish(begin, witness)
        self.assertTrue(complete["followup_used"])
        self.assertEqual(self.model.queries, [self.fields["recover"]])
        self.assertEqual(complete["evidence"]["prep"]["text"], self.prep_text)
        self.assertEqual(complete["evidence"]["recover"]["id"], self.recovery)
        self.assertEqual(complete["evidence"]["recover"]["source_ids"], ["recover"])
        self.assertEqual(complete["review_fields"], ["recover"])
        with self.assertRaisesRegex(ValueError, "already been completed"):
            self.finish(begin, witness)

    def test_every_field_has_a_witness_so_neural_retrieval_stops(self):
        begin = self.begin(limit=10)
        witness = {"prep": {"id": self.prep, "quote": "preparation uses brass clips"},
                   "recover": {"id": self.recovery, "quote": "recovery uses reboot marker X9"}}
        complete = self.finish(begin, witness)
        self.assertFalse(complete["followup_used"])
        self.assertEqual(complete["missing_fields"], [])
        self.assertEqual(self.model.queries, [])

    def test_cannot_claim_fabricated_quote_or_expand_scope(self):
        with self.assertRaisesRegex(ValueError, "anchor must occur"):
            self.client.begin_evidence(self.query, self.fields, anchor="ID-940")
        begin = self.client.begin_evidence("ID-94 approved preparation", self.fields, limit=1)
        with self.assertRaisesRegex(ValueError, "verbatim"):
            self.finish(begin, {"prep": {"id": self.prep, "quote": "preparation uses nickel"}})
        result = self.finish(begin, {})
        self.assertEqual(result["evidence"]["recover"]["id"], self.recovery)

    def test_existing_approved_passage_is_not_returned_as_new_evidence(self):
        begin = self.begin(limit=10)
        self.assertIn(self.recovery, {row["id"] for row in begin["facts"]})
        result = self.finish(begin, {"prep": {"id": self.prep, "quote": self.prep_text}})
        self.assertTrue(result["followup_used"])
        self.assertEqual(result["missing_fields"], ["recover"])
        self.assertEqual(self.model.windows, [])

    def test_duplicate_draft_does_not_take_a_slot_from_unseen_evidence(self):
        draft_text = "ID-94 failure recovery reboot marker review. No action was authorized."
        draft = self.append("first-draft", draft_text)
        self.append("identical-draft-copy", draft_text)
        first = [{"id": draft, "text": draft_text}, {"id": self.prep, "text": self.prep_text}]
        ticket = self.client._issue_evidence_ticket(self.fields, "ID-94", first)
        result = self.client.complete_evidence(ticket, {"prep": {"id": self.prep, "quote": self.prep_text}})
        self.assertEqual(result["evidence"]["recover"]["id"], self.recovery)
        self.assertNotIn(draft_text, self.model.windows)

    def test_a_seen_record_can_supply_a_new_original_passage(self):
        start = "ID-94 approved preparation uses steel clips."
        end = "ID-94 housekeeping is complete."
        hidden = "The emergency reboot marker X9 is approved for the spare controller."
        original = f"{start}\n\n{hidden}\n\n{end}"
        fact = self.append("multi-passage", original)
        ticket = self.client._issue_evidence_ticket(self.fields, "ID-94", [
            {"id": fact, "text": f"{start}\n[…]\n{end}"},
            {"id": self.recovery, "text": "ID-94 failure recovery uses reboot marker X9."},
        ])
        result = self.client.complete_evidence(ticket, {"prep": {"id": fact, "quote": "preparation uses steel clips"}})
        self.assertEqual(result["evidence"]["recover"]["id"], fact)
        self.assertIn(hidden, result["evidence"]["recover"]["text"])
        self.assertIn(result["evidence"]["recover"]["text"], original)
        self.assertNotIn(start, result["evidence"]["recover"]["text"])

    def test_supplement_prioritizes_semantic_support_over_lexical_overlap(self):
        draft = PassageEvidence({}, 5.0, 0.8, "draft field", "draft field")
        signed = PassageEvidence({}, 2.0, 0.4, "signed field", "signed field")
        reranker = Mock()
        reranker.score.return_value = [2.0, 3.0]
        ranked = _independently_supported(reranker, "approved field", [draft, signed], semantic_priority=True)
        self.assertEqual(ranked, [signed, draft])

    def test_retracted_witness_cannot_survive_gap_search(self):
        begin = self.begin(limit=10)
        with self.service.lock:
            self.service.store.retract(self.prep, "test withdrawal")
        result = self.finish(begin, {"prep": {"id": self.prep, "quote": self.prep_text}})
        self.assertTrue(result["followup_used"])
        self.assertFalse(any(row["id"] == self.prep for row in result["evidence"].values()))

    def test_a_ticket_can_be_spent_only_once_by_concurrent_callers(self):
        begin = self.client.begin_evidence("ID-94 approved preparation", self.fields, limit=1)
        with ThreadPoolExecutor(2) as pool:
            requests = [pool.submit(self.finish, begin, {}) for _ in range(2)]
            self.assertEqual(sum(item.exception() is None for item in requests), 1)
        self.assertEqual(self.model.queries.count(self.fields["recover"]), 1)


if __name__ == "__main__":
    unittest.main()
