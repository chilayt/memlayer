"""Check feedback replay through the public command with an isolated journal."""
from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "memlayer"))
from usage import observation, open_journal, save, verdict

EARLY = "2026-11-01T00:00:00Z"
CUTOFF = "2026-11-02T00:00:00Z"
LATE = "2026-11-03T00:00:00Z"
WANTED, WRONG, OUTSIDE, SINGLE, CONFLICT = [f"f_{number:016x}" for number in range(1, 6)]


class FeedbackReplayTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="memlayer-feedback-replay-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "usage.db"
        self.con = open_journal(self.db)
        self.addCleanup(self.con.close)
        self.spec = {"version": 1, "cutoff": CUTOFF, "fit": [], "holdout": []}

    def add(self, reply, pool, *, split="holdout", host="studio", project="p_book", topic="audit",
            notes=(), wanted=(WANTED,), unwanted=(WRONG,), phase="completed"):
        at = EARLY if split == "fit" else LATE
        included = pool if split == "fit" else []
        row = observation(host, project, reply, at, phase, pool, included, [])
        row["feedback"] = [verdict(reason, fact, included, timestamp) for reason, fact, timestamp in notes]
        with self.con:
            save(self.con, row)
        case = {"host": host, "project": project, "reply_id": reply, "topic": topic}
        if split == "holdout":
            case.update(limit=1, wanted_ids=list(wanted), unwanted_ids=list(unwanted))
        self.spec[split].append(case)

    def replay(self, error=None):
        casefile = self.root / "cases.json"
        casefile.write_text(json.dumps(self.spec), encoding="utf-8")
        original = self.db.read_bytes()
        result = subprocess.run([
            sys.executable, "-B", "-X", "utf8", str(ROOT / "eval" / "replay-memory-feedback.py"),
            "--journal", str(self.db), "--cases", str(casefile),
        ], capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(self.db.read_bytes(), original)
        if error:
            self.assertEqual(result.returncode, 2)
            self.assertIn(error, result.stderr)
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def fit_two_turns(self):
        for turn in ("fit-1", "fit-2"):
            self.add(turn, [WRONG, WANTED], split="fit", notes=(
                ("wrong_scope", WRONG, EARLY), ("less_rework", WANTED, EARLY),
            ))

    def test_retrieval_limits_and_regressions_are_measured_on_held_out_turns(self):
        self.fit_two_turns()
        self.add("improves", [WRONG, WANTED], wanted=(WANTED, OUTSIDE))
        self.add("regresses", [WRONG, WANTED], wanted=(WRONG,), unwanted=(WANTED,))
        self.add("other-topic", [WRONG, WANTED], topic="layout")
        self.add("other-project", [WRONG, WANTED], project="p_other")
        self.add("other-host", [WRONG, WANTED], host="ecommerce")
        self.add("known-empty", [])
        self.add("unknown", None)
        self.add("cancelled", [WRONG], phase="aborted")
        report = self.replay()
        rows = {row["reply_id"]: row for row in report["cases"]}
        self.assertEqual(report["evaluated_turns"], 6)
        self.assertEqual(report["unknown_or_aborted_turns"], 2)
        self.assertEqual(rows["improves"]["recovered"], [WANTED])
        self.assertEqual(rows["improves"]["removed_unwanted"], [WRONG])
        self.assertEqual(rows["improves"]["outside_pool"], [OUTSIDE])
        self.assertEqual(rows["regresses"]["lost"], [WRONG])
        self.assertEqual(rows["regresses"]["new_unwanted"], [WANTED])
        self.assertEqual(rows["known-empty"]["outside_pool"], [WANTED])
        for unchanged in ("other-topic", "other-project", "other-host"):
            self.assertEqual(rows[unchanged]["proposed_ids"], [WRONG])
        self.assertEqual(report["total"]["outside_pool"], 2)
        self.assertEqual(report["total"]["recovered"], 1)
        self.assertEqual(report["total"]["lost"], 1)

    def test_late_duplicate_conflicting_and_ambiguous_feedback_does_not_drive_ranking(self):
        for index in range(3):
            notes = [("less_rework", WANTED, LATE), ("less_rework", None, EARLY),
                     ("not_applied", WRONG, EARLY), ("stale", OUTSIDE, EARLY),
                     ("wrong_scope" if index == 2 else "less_rework", CONFLICT, EARLY)]
            if index == 0:
                notes.extend([("less_rework", SINGLE, EARLY)] * 3)
            self.add(f"fit-{index}", [WRONG, WANTED, OUTSIDE, SINGLE, CONFLICT], split="fit", notes=notes)
        self.add("late-label", [WRONG, WANTED])
        self.add("one-turn", [WRONG, SINGLE], wanted=(SINGLE,))
        self.add("mixed", [WRONG, CONFLICT], wanted=(CONFLICT,))
        report = self.replay()
        self.assertEqual(report["fit_feedback_used"], 4)
        self.assertEqual(report["active_preferences"], 0)
        self.assertTrue(all(row["proposed_ids"] == [WRONG] for row in report["cases"]))

    def test_reply_overlap_and_wrong_cutoff_are_rejected(self):
        self.fit_two_turns()
        self.add("held-out", [WRONG, WANTED])
        overlap = {**self.spec["fit"][0], "limit": 1, "wanted_ids": [WANTED], "unwanted_ids": [WRONG]}
        self.spec["holdout"].append(overlap)
        self.replay(error="only once across both splits")
        self.spec["holdout"].pop()
        self.spec["cutoff"] = EARLY
        self.replay(error="Training replies must precede the cutoff")


if __name__ == "__main__":
    unittest.main()
