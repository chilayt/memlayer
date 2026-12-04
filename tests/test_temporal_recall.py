"""Fixed-time HTTP checks for current rules and point-in-time recall."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode

from test_recall_queries import request


PROJECT = "temporal-evaluation"
SUBJECT = "author-note"
FIRST = "2025-03-01T00:00:00+00:00"
CHANGE = "2025-03-03T06:00:00+00:00"
EXCEPTION = "2025-03-05T00:00:00+00:00"
NOW = "2025-03-07T00:00:00+00:00"


def seed(service):
    def approve(at, source, text, *, target=None, exception=False):
        with patch("memlayer.now_iso", return_value=at):
            row = request(service, "/v1/candidates", {"project": PROJECT, "subject": SUBJECT,
                          "source_event_id": source, "text": text})["result"]["candidate"]
            path = "/v1/candidates/approve"
            params = {"candidate_id": row["id"], "expected_hash": row["content_hash"]}
            if target:
                path += "-exception" if exception else "-replacement"
                params["supersedes_fact_id"] = target
            return request(service, path, params)["result"]["fact_id"]

    original = approve(FIRST, "rule-v1", "RoutePolicyQ51 uses Amber by default.")
    changed = approve(CHANGE, "rule-v2", "RoutePolicyQ51 uses Coral by default.", target=original)
    approve(EXCEPTION, "exception", "For an offline rehearsal, RoutePolicyQ51 uses Jade.",
            target=changed, exception=True)
    removed = approve(FIRST, "withdrawn-source", "WithdrawnQ53 uses Bronze.")
    request(service, "/v1/facts/retract", {"fact_id": removed, "reason": "replay fixture"})
    request(service, "/v1/candidates", {"project": PROJECT, "subject": SUBJECT,
                  "source_event_id": "draft", "text": "RoutePolicyQ51 uses pending Silver."})

    def event(source, content, **overrides):
        request(service, "/v1/events", {"event_id": source, "source_msg": source, "trust": "direct",
                  "project": PROJECT, "subject": SUBJECT, "text": content, "confirmed": True,
                  "valid_from": FIRST, **overrides})

    event("scheduled", "ScheduledQ52 uses Violet.", valid_from="2025-03-10T08:00:00+08:00")
    event("other-project", "RoutePolicyQ51 uses Quartz.", project="other-project")
    event("other-subject", "RoutePolicyQ51 uses Copper.", subject="other-subject")
    event("unconfirmed", "RoutePolicyQ51 uses unconfirmed Gold.", confirmed=False)
    event("inferred", "RoutePolicyQ51 uses inferred Green.", perspective="inferred")
    event("legacy", "LegacyQ54 uses Indigo.", valid_from="2025-03-02", valid_to="2025-03-04")


def evaluate(service, *, after_restart=False):
    def query(**overrides):
        url = "/v1/facts?" + urlencode({"project": PROJECT, "subject": SUBJECT, "q": "RoutePolicyQ51", **overrides})
        try:
            result = request(service, url)
        except HTTPError as error:
            with error:
                return {"http": error.code}
        return {"sources": sorted(sorted(fact["source_ids"]) for fact in result["facts"]),
                "as_of": result.get("as_of")}

    def expected(sources, at=None):
        return {"sources": sources, "as_of": at}

    before_change = "2025-03-03T05:59:59.999999+00:00"
    cases = (
        ("before any approval", {"as_of": "2025-02-28T00:00:00Z"}, expected([], "2025-02-28T00:00:00+00:00")),
        ("first confirmed value", {"as_of": FIRST}, expected([["rule-v1"]], FIRST)),
        ("last instant before replacement", {"as_of": before_change}, expected([["rule-v1"]], before_change)),
        ("timezone offset at exact replacement boundary", {"as_of": "2025-03-03T14:00:00+08:00"},
         expected([["rule-v2"]], CHANGE)),
        ("before the exception was confirmed", {"as_of": "2025-03-04T00:00:00Z"},
         expected([["rule-v2"]], "2025-03-04T00:00:00+00:00")),
        ("exception and default retain both sources", {"as_of": EXCEPTION}, expected([["exception", "rule-v2"]], EXCEPTION)),
        ("current recall uses latest approved value", {}, expected([["exception", "rule-v2"]])),
        ("future rule before scheduled start", {"q": "ScheduledQ52", "as_of": NOW}, expected([], NOW)),
        ("future rule at scheduled start", {"q": "ScheduledQ52", "as_of": "2025-03-10T00:00:00Z"},
         expected([["scheduled"]], "2025-03-10T00:00:00+00:00")),
        ("withdrawn fact omitted even at its former date", {"q": "WithdrawnQ53", "as_of": FIRST}, expected([], FIRST)),
        ("legacy date-only bounds", {"q": "LegacyQ54", "as_of": CHANGE}, expected([["legacy"]], CHANGE)),
        ("legacy exclusive end", {"q": "LegacyQ54", "as_of": EXCEPTION}, expected([], EXCEPTION)),
        ("source lookup with historical pagination", {"q": "", "offset": 0, "source_ref": "rule-v1", "as_of": FIRST},
         expected([["rule-v1"]], FIRST)),
        ("ambiguous date rejected", {"as_of": "2025-03-03"}, {"http": 400}),
        ("blank timestamp rejected", {"as_of": ""}, {"http": 400}),
        ("history listing cannot also specify as-of", {"mode": "all", "as_of": FIRST}, {"http": 400}),
    )
    if after_restart:
        cases = (cases[1], cases[5], cases[9])
    results = []
    for label, params, value in cases:
        actual = query(**params)
        results.append({"case": label, "after_restart": after_restart, "expected": value, "actual": actual,
                        "pass": actual == value})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-dir", type=Path, default=Path(__file__).resolve().parents[1] / "memlayer")
    args = parser.parse_args()
    os.environ["MEMLAYER_SEMANTIC"] = "0"
    sys.path.insert(0, str(args.engine_dir.resolve(strict=True)))
    from bridge import BridgeService

    with TemporaryDirectory(prefix="memlayer-temporal-recall-") as temp, patch("memlayer.now_iso", return_value=NOW):
        root = Path(temp) / "store"
        results = []
        for after_restart in (False, True):
            service = BridgeService(root, port=0).start()
            try:
                if not after_restart:
                    seed(service)
                results.extend(evaluate(service, after_restart=after_restart))
            finally:
                service.close()
    for row in results:
        print(json.dumps(row))
    passed = sum(row["pass"] for row in results)
    print(f"{passed}/{len(results)} cases passed")
    return int(passed != len(results))


if __name__ == "__main__":
    raise SystemExit(main())
