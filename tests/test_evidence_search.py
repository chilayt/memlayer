from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from bridge import BridgeService
from evidence_calendar import calendar_header, passage_day, specific_day
from evidence_search import EvidenceIndex, EvidenceIndexCache, candidate_passages, event_reference, named_subject, statement_cues
from mcp_stdio import MemlayerBridge


class EvidenceSearchTest(unittest.TestCase):
    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.bridge = BridgeService(Path(sandbox.name) / "store", port=0).start()
        self.addCleanup(self.bridge.close)
        self.adapter = MemlayerBridge(self.bridge.url, "p_demo", "handoff")
        self.approved = self.append("approved", "OPS-740 approval. The revised archive is zinc box R6.")
        self.append("linked", "OPS-740 handoff note. The accepted closure condition is visual inspection.")
        self.append("nearby", "OPS-7400 handoff note. The alternate archive is blue case Q5.")
        self.append("foreign", "OPS-740 approval. The revised archive is an external clipboard.", project="p_other")
        self.append("wrong-topic", "OPS-740 approval. Use the purchasing register.", subject="costs")
        self.append("draft", "OPS-740 approval. The archive would be an unconfirmed tray.", confirmed=False)

    def append(self, key, text, *, project="p_demo", subject="handoff", confirmed=True):
        return self.bridge.store.append({"event_id": key, "project": project, "subject": subject, "text": text,
                                         "source_msg": key, "confirmed": confirmed})["fact_id"]

    def search(self):
        return self.adapter.search_evidence("What is the current OPS-740 handoff?", ["revised archive", "closure condition"])

    def test_candidate_and_selection_scope(self):
        before = self.bridge.store.status()
        response = self.search()
        self.assertEqual({tuple(row["source_ids"]) for row in response["candidates"]}, {("approved",), ("linked",)})
        keys = [row["key"] for row in response["candidates"]]
        selection = self.adapter.select_evidence(response["search_ticket"], keys)
        self.assertEqual(len(selection["selected"]), 2)
        self.assertTrue(any(row["text"] == "OPS-740 approval. The revised archive is zinc box R6." for row in selection["selected"]))
        self.assertEqual(self.bridge.store.status(), before)

    def test_overlap_preserves_a_distant_witness_in_the_same_original(self):
        note = ("Date: 2026-11-11\n"
                "ZLT-843 installation checklist.\n"
                "The calibration jig takes the Cobalt adapter.\n"
                "The preflight lock uses a Lilac seal.\n"
                + "Facilities confirmed the meeting room.\n" * 28
                + "The signed transport manifest goes to Orchid cabinet.")
        fact = self.append("installation", note)
        packet = self.adapter.search_evidence(
            "ZLT-843 calibration jig, preflight lock, and signed transport manifest",
            ["calibration jig adapter", "preflight lock seal", "signed transport manifest cabinet"],
        )
        selected = self.adapter.select_evidence(packet["search_ticket"], [row["key"] for row in packet["candidates"]])
        rows = selected["selected"]
        self.assertEqual({row["id"] for row in rows}, {fact})
        self.assertTrue(all(row["text"] in note for row in rows))
        self.assertEqual(len(rows), 2)
        text = "\n".join(row["text"] for row in rows)
        for value in ("Cobalt adapter", "Lilac seal", "Orchid cabinet"):
            self.assertEqual(text.count(value), 1)

    def test_independent_fields_in_one_record_survive_selection(self):
        filler = "\n" + "Janitorial scheduled window cleaning and recycling.\n" * 16
        witnesses = ("NMR-362 sample carrier uses the basalt tray.",
                     "NMR-362 inspection certificate is copper-proof.pdf.",
                     "NMR-362 customs manifest is filed in rack D7.")
        unsupported = "NMR-362 the caterer supplied oat biscuits."
        note = filler.join((*witnesses, unsupported))
        self.append("transfer", note)
        packet = self.adapter.search_evidence(
            "NMR-362 transfer checklist: sample carrier, inspection certificate, customs manifest",
            ["sample carrier", "inspection certificate", "customs manifest"],
        )
        checked = self.adapter.select_evidence(packet["search_ticket"], [row["key"] for row in packet["candidates"]])
        self.assertTrue(all(row["text"] in note for row in checked["selected"]))
        originals = "\n".join(row["text"] for row in checked["selected"])
        for witness in witnesses:
            self.assertIn(witness, originals)
        self.assertNotIn(unsupported, originals)

    def test_collection_can_keep_independent_events_with_repeated_wording(self):
        filler = "\n" + "The office moved the visitor tables.\n" * 20
        events = [f"NMR-371 seal inspection {code} was signed and passed." for code in ("C2", "T3", "D4")]
        note = filler.join((*events, events[0]))
        output = candidate_passages([{"text": note}], ["NMR-371 how many seal inspections were signed and passed?"])
        for event in events:
            self.assertEqual(sum(event in excerpt for _, excerpt in output), 1)

    def test_named_subject_uses_a_complete_transcript_label(self):
        text = ["Date: Tuesday\nMira Vale: I checked the build.\nTariq: I checked the guide."]
        self.assertEqual(named_subject("Which build did Mira Vale check?", text), "mira vale")
        self.assertIsNone(named_subject("What did Vale tell Mira?", text))
        self.assertIsNone(named_subject("Which builds did Mira Vale and Tariq check?", text))

    def test_dialogue_support_separates_claims_from_other_people_and_questions(self):
        self.assertIn("basalt", statement_cues("Mira: I staged the basalt bundle.", "mira"))
        self.assertIn("basalt", statement_cues("Tariq: Mira staged the basalt bundle.", "mira"))
        self.assertNotIn("basalt", statement_cues("Tariq: Hi Mira! I staged the basalt bundle.", "mira"))
        self.assertNotIn("basalt", statement_cues("Tariq: Hey Mira, I staged the basalt bundle.", "mira"))
        self.assertIn("basalt", statement_cues("Date: Tuesday\nMira: I staged the basalt bundle.", "mira"))
        self.assertNotIn("basalt", statement_cues("Mira: Did you stage the basalt bundle?", "mira"))
        self.assertNotIn("basalt", statement_cues("Mira: It's great that your basalt bundle worked.", "mira"))

    def test_named_event_modifiers_require_the_same_assertion(self):
        event = event_reference("Which artifact did Luz use during the offline signing rehearsal?")
        self.assertEqual(event, {"offline", "signing", "rehearsal"})
        wrong = "Luz: The offline signing rehearsal is tomorrow. During the online rehearsal I used older.tar."
        right = "Luz: During the offline signing rehearsal, I used verified.tar."
        self.assertNotIn("older", statement_cues(wrong, "luz", event))
        self.assertIn("verified", statement_cues(right, "luz", event))
        self.assertIn("verified", statement_cues(right, None, event))

    def test_explicit_condition_and_multiple_choices(self):
        self.assertEqual(event_reference("她在晚班演练期间留存的是哪张凭单？"), {"晚班", "班演", "演练"})
        self.assertFalse(event_reference("Which file was accepted during the first or second rehearsal?"))

    def test_another_rehearsal_does_not_supply_the_same_persons_receipt(self):
        spacer = "\n" + "The meeting sheet is maintained separately by the office coordinator.\n" * 16
        wanted = "Inez: During the cooling approval rehearsal, I filed the final archive as cedar.pkg."
        different = "Inez: During the power rehearsal, I filed the final archive filename as straw.pkg."
        note = spacer.join((wanted, different))
        rows = candidate_passages([{"text": note}],
                                  ["What final archive filename did Inez file during the cooling approval rehearsal?"])
        self.assertTrue(any("cedar.pkg" in text for _, text in rows))
        self.assertFalse(any("straw.pkg" in text for _, text in rows))

    def test_calendar_dates_separate_the_event_from_the_dated_note(self):
        from datetime import date

        reference, text = calendar_header("Date: 2026/03/02\nYesterday the trial archived the receipt.")
        self.assertEqual(reference, date(2026, 3, 2))
        self.assertEqual(passage_day(text, reference), date(2026, 3, 1))
        self.assertIsNone(passage_day(text, None))
        self.assertIsNone(passage_day("A description of the archive without a date", reference))
        self.assertEqual(specific_day("on 1st March, 2026"), date(2026, 3, 1))
        self.assertEqual(specific_day("2026年3月1日"), date(2026, 3, 1))
        self.assertIsNone(specific_day("after 2026-03-01"))
        self.assertIsNone(specific_day("on 2026-02-30"))
        self.assertIsNone(specific_day("from 2026-03-01 to 2026-03-04"))

    def test_relative_day_evidence_remains_exact_after_read_only_selection(self):
        note = ("Date: 2026-03-02\n"
                + "Facilities tracks conference room names and guest badges in a different binder.\n" * 16
                + "Yesterday the QXP-752 load test receipt was lime-audit.json.\n"
                + "2026-03-02 QXP-752 load test receipt filename is wrong-day.json.")
        self.append("dated-receipt", note)
        packet = self.adapter.search_evidence("What was the QXP-752 load test receipt filename on 2026-03-01?", [])
        quote = next(row for row in packet["candidates"] if "lime-audit.json" in row["text"])
        self.assertEqual(quote["reference_date"], "2026-03-02")
        selection = self.adapter.select_evidence(packet["search_ticket"], [quote["key"]])["selected"]
        self.assertEqual(selection[0]["text"], quote["text"])
        self.assertIn(quote["text"], note)
        self.assertEqual(selection[0]["reference_date"], "2026-03-02")
        self.assertFalse(any("wrong-day.json" in row["text"] for row in packet["candidates"]))

    def test_text_anchor_can_relax_without_crossing_scope(self):
        result = self.adapter.search_evidence("Prepare the current shift handover brief", ["revised archive", "closure condition"],
                                              "current shift handover brief")
        self.assertTrue(result["relaxed_anchor"])
        sources = {source for row in result["candidates"] for source in row["source_ids"]}
        self.assertIn("approved", sources)
        self.assertFalse(sources & {"foreign", "wrong-topic", "draft"})

    def test_missing_identifier_does_not_relax_scope(self):
        result = self.adapter.search_evidence("Write the OPS-741 archive handoff", ["archive location"])
        self.assertFalse(result["relaxed_anchor"])
        self.assertEqual(result["candidates"], [])

    def test_retraction_invalidates_picked_excerpt(self):
        response = self.search()
        with self.bridge.lock:
            self.bridge.store.retract(self.approved, "withdrawn")
        key = next(row["key"] for row in response["candidates"] if row["id"] == self.approved)
        self.assertEqual(self.adapter.select_evidence(response["search_ticket"], [key])["selected"], [])

    def test_retraction_during_index_search_excludes_the_candidate(self):
        def retract_during_scan(records, queries, *, prepared):
            rows = candidate_passages(records, queries, prepared=prepared)
            with self.bridge.lock:
                self.bridge.store.retract(self.approved, "withdrawn during scan")
            return rows

        with patch("bridge.candidate_passages", side_effect=retract_during_scan):
            response = self.search()
        self.assertEqual([row["source_ids"] for row in response["candidates"]], [["linked"]])

    def test_indexes_reuse_the_same_snapshot_and_observe_mutations(self):
        with patch("evidence_search.EvidenceIndex", wraps=EvidenceIndex) as build:
            first = self.search()
            check = self.adapter.search_evidence("OPS-740 current archive", ["closure condition"])
            self.assertEqual({row["id"] for row in first["candidates"]}, {row["id"] for row in check["candidates"]})
            self.assertEqual(build.call_count, 1)
            appended = self.append("label", "OPS-740 handoff label is green Q2.")
            self.assertIn(appended, {row["id"] for row in self.search()["candidates"]})
            self.assertEqual(build.call_count, 2)
            with self.bridge.lock:
                revised = self.bridge.store.supersede(self.approved, {
                    "event_id": "revised", "project": "p_demo", "subject": "handoff",
                    "text": "OPS-740 the revised archive is red locker T4.", "source_msg": "revised",
                    "confirmed": True,
                })["fact_id"]
            visible = {row["id"] for row in self.search()["candidates"]}
            self.assertIn(revised, visible)
            self.assertNotIn(self.approved, visible)
            with self.bridge.lock:
                self.bridge.store.retract(revised)
            self.assertNotIn(revised, {row["id"] for row in self.search()["candidates"]})
            self.assertEqual(build.call_count, 4)

    def test_cache_evicts_lru_and_rejects_invalidated_builds(self):
        cache = EvidenceIndexCache(max_entries=2, max_characters=14)
        original = [{"id": "a", "text": "alpha"}]
        other = [{"id": "b", "text": "beta"}]
        third = [{"id": "c", "text": "other"}]
        generation = cache.generation()
        first = cache.get("demo", "subject", original, generation)
        second = cache.get("demo", "subject", other, generation)
        self.assertIs(cache.get("demo", "subject", original, generation), first)
        cache.get("demo", "subject", third, generation)
        self.assertIsNot(cache.get("demo", "subject", other, generation), second)
        cache.clear()
        invalid = cache.get("demo", "subject", original, generation)
        self.assertIsNot(cache.get("demo", "subject", original, cache.generation()), invalid)
        large = [{"id": "large", "text": "x" * 15}]
        self.assertIsNot(cache.get("demo", "subject", large, cache.generation()),
                         cache.get("demo", "subject", large, cache.generation()))

    def test_cached_snapshot_tracks_activation_and_expiration_without_writes(self):
        scheduled = self.bridge.store.append({
            "event_id": "future-window", "project": "p_demo", "subject": "handoff",
            "text": "OPS-740 temporary handoff inspection uses cart P2.", "source_msg": "future-window",
            "confirmed": True, "valid_from": "2030-02-02T00:00:00+00:00",
            "valid_to": "2030-02-03T00:00:00+00:00",
        })["fact_id"]
        snapshots = []
        for day in (1, 2, 3):
            with patch("bridge.current_instant", return_value=datetime(2030, 2, day, tzinfo=timezone.utc)):
                snapshots.append({row["id"] for row in self.search()["candidates"]})
        self.assertNotIn(scheduled, snapshots[0])
        self.assertIn(scheduled, snapshots[1])
        self.assertNotIn(scheduled, snapshots[2])

    def test_retraction_during_index_build_does_not_reinsert_the_snapshot(self):
        def retract_during_build(records):
            with self.bridge.lock:
                self.bridge.store.retract(self.approved, "withdrawn during index build")
            return EvidenceIndex(records)

        with patch("evidence_search.EvidenceIndex", side_effect=retract_during_build):
            result = self.search()
        self.assertEqual([row["source_ids"] for row in result["candidates"]], [["linked"]])
        self.assertFalse(self.bridge._evidence_indexes._entries)

    def test_ticket_is_consumed_only_by_valid_selection(self):
        response = self.search()
        ticket = response["search_ticket"]
        with self.assertRaisesRegex(ValueError, "candidate keys"):
            self.adapter.select_evidence(ticket, [500])
        self.assertEqual(self.adapter.select_evidence(ticket, [])["selected"], [])
        with self.assertRaisesRegex(ValueError, "already been completed"):
            self.adapter.select_evidence(ticket, [0])

    def test_two_callers_cannot_consume_the_same_ticket(self):
        response = self.search()
        with ThreadPoolExecutor(2) as callers:
            attempts = [callers.submit(self.adapter.select_evidence, response["search_ticket"], [0]) for _ in range(2)]
            self.assertEqual(sum(item.exception() is None for item in attempts), 1)
            self.assertEqual(sum(isinstance(item.exception(), ValueError) for item in attempts), 1)


if __name__ == "__main__":
    unittest.main()
