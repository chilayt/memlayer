"""Check the same HTTP recall cases against a checkout or a deployed engine."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PROJECT = "recall-evaluation"
SUBJECT = "release-notes"


def request(service, route, payload=None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = Request(service.url + route, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=10) as response:
        return json.load(response)


def seed(service):
    def event(key, content, **fields):
        return {"event_id": key, "project": PROJECT, "subject": SUBJECT, "text": content,
                "trust": "direct", "confirmed": True, **fields}

    ids = {}
    for key, content, fields in (
        ("russian", "Регламент для реестра аудита хранится отдельно.", {}),
        ("korean", "게시중단 사유는 증빙과 함께 보관한다.", {}),
        ("greek", "Κανόνας τεκμηρίωσης για τον έλεγχο.", {}),
        ("kana", "エビデンスは提出前に照合する。", {}),
        ("release", "更新RLS41证据后再发版。", {}),
        ("release-next", "更新RLS410证据后再发版。", {}),
        ("release-prefixed", "更新XRLS41证据后再发版。", {}),
        ("release-backup", "更新RLS41_backup证据后再发版。", {}),
        ("obsolete", "ObsoleteRhombus77 was the old rule.", {}),
        ("withdrawn", "DiscontinuedCopper52 is an expired rule.", {}),
        ("future", "FutureQuartz76 is effective next century.", {"valid_from": "2099-01-01T00:00:00Z"}),
        ("outside-project", "LapisAudit95 is scoped to another project.", {"project": "other-project"}),
        ("outside-subject", "RubyExport88 is scoped to another subject.", {"subject": "other-subject"}),
    ):
        ids[key] = request(service, "/v1/events", event(key, content, **fields))["result"]["fact_id"]

    request(service, "/v1/candidates", {"project": PROJECT, "subject": SUBJECT,
            "source_event_id": "pending", "text": "TentativeEmerald82 is still a candidate."})
    request(service, "/v1/facts/retract", {"fact_id": ids["withdrawn"], "reason": "evaluation"})
    ids["replacement"] = request(service, "/v1/facts/supersede", {
        "old_fact_id": ids["obsolete"], "event": event("replacement", "CurrentDiamond42 is the current rule."),
    })["result"]["fact_id"]

    # Seed an old target first so recent-items fallback cannot pass by accident.
    for index in range(24):
        key = f"noise-{index}"
        ids[key] = request(service, "/v1/events", event(key, f"共有台账登记项 K{index:03}"))["result"]["fact_id"]
    return {fact_id: key for key, fact_id in ids.items()}


def evaluate(service, identifiers_only=False):
    keys = seed(service)
    identifier_cases = (
        ("fullwidth release identifier", {"q": "ＲＬＳ４１"}, ["release"]),
        ("ASCII identifier adjacent to Han", {"q": "RLS41"}, ["release"]),
        ("identifier with final question mark", {"q": "RLS41？"}, ["release"]),
        ("complete longer identifier", {"q": "RLS410"}, ["release-next"]),
        ("complete identifier with suffix", {"q": "RLS41_backup"}, ["release-backup"]),
        ("absent identifier with similarly numbered entries", {"q": "RLS4"}, []),
        ("identifier outside project", {"q": "LapisAudit95"}, []),
        ("superseded identifier is absent", {"q": "ObsoleteRhombus77"}, []),
    )
    cases = (
        ("omitted query lists recent", {}, ["noise-23"]),
        ("empty query lists recent", {"q": ""}, ["noise-23"]),
        ("whitespace isn't a listing", {"q": "  \t"}, []),
        ("punctuation isn't a listing", {"q": "？！___"}, []),
        ("old Cyrillic fact", {"q": "реестра аудита"}, ["russian"]),
        ("old Hangul fact", {"q": "게시중단"}, ["korean"]),
        ("old Greek fact with case variation", {"q": "ΚΑΝΌΝΑΣ ΤΕΚΜΗΡΊΩΣΗΣ"}, ["greek"]),
        ("kana inside a mixed-script fact", {"q": "エビデンス"}, ["kana"]),
        ("unrelated Greek query", {"q": "μετρονόμος"}, []),
        ("unrelated kana query", {"q": "フルート"}, []),
        ("unrelated Cyrillic query", {"q": "электрогитара"}, []),
        ("both parts of a compound query", {"q": "RLS41？CurrentDiamond42？"}, ["release", "replacement"]),
        ("pending candidate is absent", {"q": "TentativeEmerald82"}, []),
        ("other subject is absent", {"q": "RubyExport88"}, []),
        ("future rule is absent", {"q": "FutureQuartz76"}, []),
        ("withdrawn rule is absent even in audit", {"q": "DiscontinuedCopper52", "mode": "all"}, []),
        ("replaced rule remains in history", {"q": "ObsoleteRhombus77", "mode": "all"}, ["obsolete"]),
        ("replacement is active", {"q": "CurrentDiamond42"}, ["replacement"]),
    )
    results = []
    for name, params, expected in identifier_cases if identifiers_only else cases + identifier_cases:
        query = {"project": PROJECT, "subject": SUBJECT, "limit": 4 if "q" in params and params["q"] else 1, **params}
        recalled = request(service, "/v1/facts?" + urlencode(query))["facts"]
        actual = [keys.get(fact["id"], "unexpected fact") for fact in recalled]
        results.append({"case": name, "expected": expected, "actual": actual,
                        "pass": sorted(actual) == sorted(expected)})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-dir", type=Path, default=Path(__file__).resolve().parents[1] / "memlayer")
    parser.add_argument("--local-embedding", type=Path, help="Run the identifier cases with local semantic recall enabled.")
    args = parser.parse_args()
    os.environ["MEMLAYER_SEMANTIC"] = "0"
    os.environ["MEMLAYER_SUBQUERY"] = "1"
    sys.path.insert(0, str(args.engine_dir.resolve(strict=True)))
    from bridge import BridgeService

    with TemporaryDirectory(prefix="memlayer-recall-queries-") as directory:
        service = BridgeService(Path(directory) / "store", port=0, local_embedding=args.local_embedding).start()
        try:
            if args.local_embedding is not None and not service.semantic_enabled:
                raise RuntimeError(service.semantic_status)
            results = evaluate(service, identifiers_only=args.local_embedding is not None)
        finally:
            service.close()
    for row in results:
        print(json.dumps(row, ensure_ascii=False))
    passed = sum(row["pass"] for row in results)
    print(f"{passed}/{len(results)} cases passed")
    return int(passed != len(results))


if __name__ == "__main__":
    raise SystemExit(main())
