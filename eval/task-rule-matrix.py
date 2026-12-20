"""Run a reproducible synthetic routing check. No model or API key is needed."""
import io
import json
import os
from pathlib import Path
import sys
from math import ceil
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "memlayer"))
from bridge import BridgeService, VERSION
from mcp_stdio import MemlayerBridge
from task_rules import TaskRules


WORKFLOWS = (
    ("release", ("billing", "search"), (("handoff", "Show the test command first."),
                                        ("rollback", "Start with the last known good build."))),
    ("story", ("orchard", "station"), (("outline", "State the choice at the end of each scene."),
                                       ("copyedit", "Preserve intentional sentence fragments."))),
    ("catalog", ("lamp", "bottle"), (("listing", "State the product dimensions in centimeters."),
                                     ("returns", "Include the return window in the first paragraph."))),
)


def exercise(service, receipts):
    bridge = MemlayerBridge(service.url, "demo", "author-note")
    routes = []
    for area, objects, actions in WORKFLOWS:
        for obj in objects:
            for action, instruction in actions:
                operation = f"{area}.{action}"
                source = f"demo:{operation}:{obj}"
                text = f"{obj} / {operation}: {instruction}"
                row = bridge._request("/v1/candidates", body={
                    "project": bridge.project, "subject": bridge.subject,
                    "source_event_id": source, "text": text,
                })["result"]["candidate"]
                fact_id = bridge._approve_reviewed(row)["fact_id"]
                route = TaskRules(bridge, receipts, operation, obj)
                terminal = io.StringIO()
                # Simulate the operator only. The bridge, approvals and local file are real.
                with (patch.object(terminal, "isatty", return_value=True),
                      patch.multiple(sys, stdin=terminal, stdout=terminal),
                      patch("builtins.input", return_value=f"BIND {fact_id}")):
                    if not route.bind(fact_id):
                        raise RuntimeError("Binding was not confirmed")
                routes.append((operation, obj, {"id": fact_id, "text": text, "source_ids": [source]}))

    results = {}
    timings = {"matched": [], "empty": []}
    for operation, obj, fact in routes:
        # Other actions on this very object have their own live bindings.
        for case, action, target, skip, expected in (
            ("match", operation, obj, [], [fact]),
            ("unbound_action", operation.split(".")[0] + ".audit", obj, [], []),
            ("unbound_object", operation, obj + "-other", [], []),
            ("skip", operation, obj, [fact["id"]], []),
            ("next_lookup", operation, obj, [], [fact]),
        ):
            reader = TaskRules(bridge, receipts, action, target)
            start = perf_counter_ns()
            actual = reader.lookup(skip)["rules"]
            timings["matched" if expected else "empty"].append((perf_counter_ns() - start) / 1e6)
            if actual != expected:
                raise AssertionError(f"Unexpected {case} result for {operation}/{obj}")
            results[case] = results.get(case, 0) + 1
    def summarize(values):
        return {"n": len(values), "median_ms": round(median(values), 3),
                "p95_ms": round(sorted(values)[ceil(.95 * len(values)) - 1], 3)}

    elapsed = timings["matched"] + timings["empty"]
    return {"version": VERSION, "bindings": len(routes), "lookups": len(elapsed),
            "passed": results, "wrong_results": 0, "model_calls": 0,
            "timing": {"all": summarize(elapsed), **{k: summarize(v) for k, v in timings.items()}}}


if __name__ == "__main__":
    os.environ["MEMLAYER_SEMANTIC"] = "0"
    os.environ["MEMLAYER_LOCAL_EMBEDDING"] = ""
    with TemporaryDirectory(prefix="task-rule-matrix-") as folder:
        root = Path(folder)
        service = BridgeService(root / "store", port=0).start()
        try:
            print(json.dumps(exercise(service, root / "rules.json"), indent=2))
        finally:
            service.close()
