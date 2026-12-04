"""English passage evidence survives the local reranker within the query budget."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from local_embedding import (merge_passage_matches, passage_matches, passage_candidates, rank_passage_evidence,
                             retrieve_independent_passages)
from mcp_stdio import short_fact


BACKGROUND = (
    "The group spent the rest of their meeting planning arrangements for the following month. "
    "Everyone brought a notebook, reviewed the available schedules, and discussed whether to "
    "prepare additional material ahead of the next appointment."
)
TARGET = "Mira renewed her observatory membership using a gift voucher. " + BACKGROUND


class PassageRecallTest(unittest.TestCase):
    def setUp(self):
        self.evidence = {"id": "evidence", "text": TARGET}
        self.other = {"id": "other", "text": "Mira visited the observatory with her friends. " + BACKGROUND}
        self.records = [self.other, self.evidence]

    def test_preserves_sparse_passage_even_when_reranker_returns_nothing(self):
        evidence = passage_matches("What gift voucher did Mira use for her observatory membership?", self.records, 5)
        self.assertEqual(evidence, [self.evidence])
        self.assertEqual(merge_passage_matches([], evidence, 5), [self.evidence])

    def test_withholds_passages_for_a_question_with_an_unmatched_specific_topic(self):
        self.assertEqual(passage_matches("What patent did Mira file for a gyroscope?",
                                         self.records, 5), [])

    def test_short_rules_and_non_english_queries_keep_normal_ranking(self):
        self.assertEqual(passage_matches("Mira observatory voucher",
                                         [{"id": "short", "text": "Mira observatory voucher"}], 5), [])
        self.assertEqual(passage_matches("Mira 的 observatory voucher 放哪？", self.records, 5), [])

    def test_merge_respects_limit_and_preserves_deduplication(self):
        self.assertEqual(merge_passage_matches([self.evidence, self.other], [self.evidence], 2),
                         [self.evidence, self.other])
        self.assertEqual(merge_passage_matches([self.other], [self.evidence], 1), [self.evidence])
        self.assertEqual(merge_passage_matches([self.other], [self.evidence], 0), [])

    def test_explicit_scope_excludes_a_different_project_with_the_same_topic(self):
        right = {"id": "a", "text": "For Cedar Lantern dispatch guide, use gate C17."}
        sibling = {"id": "b", "text": "Copper Lantern dispatch guide uses gate N53."}
        shared = {"id": "shared", "text": "The dispatch guide is available in the team archive."}
        query = "Which gate does the cedar lantern dispatch guide require?"
        self.assertEqual(merge_passage_matches([sibling, shared], [right], 5, query=query), [right, shared])

    def test_uses_title_case_scope_headings(self):
        a = {"id": "a", "text": "Cedar Crossing Intake Review\nThe ticket is UI-42."}
        b = {"id": "b", "text": "Copper Crossing Intake Review\nThe ticket is UI-73."}
        query = "Look up the Cedar Crossing intake review ticket."
        self.assertEqual(merge_passage_matches([b], [a], 3, query=query), [a])

    def test_keeps_both_names_in_an_explicit_comparison(self):
        right = {"id": "a", "text": "Cedar Lantern dispatch guide uses gate C17."}
        sibling = {"id": "b", "text": "Copper Lantern dispatch guide uses gate N53."}
        query = "Compare Cedar Lantern with Copper Lantern dispatch guide."
        self.assertEqual(merge_passage_matches([right, sibling], [sibling], 5, query=query), [sibling, right])

    def test_no_named_scope_does_not_remove_neutral_context(self):
        a = {"id": "a", "text": "Cedar Lantern dispatch guide uses gate C17."}
        b = {"id": "b", "text": "Copper Lantern dispatch guide uses gate N53."}
        query = "Which gate does the dispatch guide require?"
        self.assertEqual(merge_passage_matches([a], [b], 5, query=query), [b, a])


class WindowEvidenceTest(unittest.TestCase):
    class UnconvincedModel:
        def score(self, query, texts):
            return [-8.0 for _ in texts]

    def test_tail_evidence_survives_model_and_delivery(self):
        tail = "The Greenglass valve inspection uses retention token RV-502."
        text = (BACKGROUND + " ") * 18 + tail
        record = {"id": "field-note", "text": text, "source_ids": ["audit-log"]}
        query = "Greenglass valve inspection retention token"
        hits = passage_candidates(query, [record], 5)
        self.assertEqual(len(hits), 1)
        self.assertIn(tail, hits[0].focus)
        rows = rank_passage_evidence(self.UnconvincedModel(), query, hits, 5)
        self.assertIn(tail, short_fact(rows[0], focused=True)["text"])
        self.assertTrue(short_fact(rows[0], focused=True)["truncated"])
        self.assertEqual(short_fact(rows[0], focused=True)["source_ids"], ["audit-log"])
        self.assertNotIn(tail, short_fact(rows[0])["text"])

    def test_unrelated_mentions_in_distant_sections_do_not_make_a_window(self):
        text = "Cedar valve. " + (BACKGROUND + " ") * 8 + "Vanadium sensor."
        rows = passage_candidates("Cedar Vanadium", [{"id": "meeting", "text": text}], 5)
        self.assertEqual(rows, [])

    def test_secondary_lexical_support_needs_relevance_confirmation(self):
        row = {"id": "background", "text": BACKGROUND}
        hits = passage_candidates("arrangements schedules retrofit tungsten experimental acceleration",
                                  [row], 5)
        self.assertTrue(hits)
        self.assertEqual(rank_passage_evidence(self.UnconvincedModel(), "", hits, 5), [])

    def test_separate_questions_return_two_distant_verbatim_spans_from_the_same_source(self):
        first = "Juniper departure permit window is ten hours. The field coordinator checked the standing regulation and placed the permit in the incoming packet. "
        second = "Juniper return inspection checklist uses an amber stamp. The field coordinator signed the checklist and stored it alongside a paper ledger. "
        record = {"id": "document", "source_ids": ["manual"], "text": first + BACKGROUND * 25 + second}
        consulted = []

        class Model:
            def score(self, question, windows):
                consulted.append(question)
                expected = first if "departure" in question else second
                return [1 if expected.strip() in window else -8 for window in windows]

        query = "For Juniper, what is the departure permit window? What stamp does the return inspection checklist use?"
        extracted, = retrieve_independent_passages(Model(), query, [record], 5, set())
        self.assertEqual(len(consulted), 2)
        self.assertEqual(len(extracted["recall_excerpts"]), 2)
        received = short_fact(extracted, focused=True)
        self.assertIn(first.strip(), received["text"])
        self.assertIn(second.strip(), received["text"])
        self.assertIn("[…]", received["text"])
        self.assertEqual(received["source_ids"], ["manual"])

    def test_unconfirmed_facet_falls_back_to_existing_search(self):
        row = {"id": "document", "text": ("Juniper valve inspection window and route. " * 20)}
        query = "For Juniper, what is the valve inspection window? What gasket passed pressure testing?"
        self.assertEqual(retrieve_independent_passages(self.UnconvincedModel(), query, [row], 5, set()), [])

    def test_mcp_rejects_excerpts_that_are_out_of_order_or_are_not_verbatim(self):
        row = {"id": "document", "text": "Keep alpha before beta.", "recall_excerpts": ["beta", "alpha"]}
        self.assertEqual(short_fact(row, focused=True)["text"], row["text"])
        row["recall_excerpts"] = ["Keep alpha", "before gamma"]
        self.assertEqual(short_fact(row, focused=True)["text"], row["text"])

    def test_compact_chinese_tail_can_combine_with_a_short_rule(self):
        heading = "《白榆》设备保养记录。"
        tail = "电池验收标记用紫点，现场核对编号。"
        short = "《白榆》现场约定，空压机巡检标签使用绿签，有变化需由领班确认。"
        long = heading + "例会资料交给行政组登记，备品目录按季度留档。" * 40 + tail
        items = [{"id": "long", "text": long}, {"id": "short", "text": short}]

        class Model:
            def score(self, question, windows):
                expected = "紫点" if "电池" in question else "绿签"
                return [1 if expected in window[:192] else -9 for window in windows]

        query = "《白榆》的电池验收标记是什么？空压机巡检标签用什么？"
        hits = retrieve_independent_passages(Model(), query, items, 5, set())
        self.assertEqual([hit["id"] for hit in hits], ["long", "short"])


if __name__ == "__main__":
    unittest.main()

