"""Exercise the adapter through a real MCP stdio subprocess and an isolated bridge."""
from __future__ import annotations

import asyncio
import io
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "memlayer"))
from bridge import BridgeService
from mcp_stdio import BridgeError, MemlayerBridge, confirm_candidate, loopback_origin, main


def terminal_review(args, answer):
    stdin, stdout, stderr = io.StringIO(), io.StringIO(), io.StringIO()
    with (
        patch.object(stdin, "isatty", return_value=True),
        patch.object(stdout, "isatty", return_value=True),
        patch.multiple(sys, argv=args, stdin=stdin, stdout=stdout, stderr=stderr),
        patch("builtins.input", side_effect=answer) as prompt,
    ):
        status = main()
    return status, stdout.getvalue(), stderr.getvalue(), prompt.call_args


async def run_checks() -> None:
    with tempfile.TemporaryDirectory(prefix="memlayer-mcp-test-") as tmp:
        service = BridgeService(Path(tmp) / "store", port=0).start()
        try:
            await verify(service)
        finally:
            service.close()


async def verify(service: BridgeService) -> None:
    args = [str(ROOT / "memlayer" / "mcp_stdio.py"), "--bridge", service.url, "--project", "p_mcp_test"]
    bridge = MemlayerBridge(service.url, "p_mcp_test", "author-note")

    def seed(identifier, project, subject, *, confirmed=True, perspective="self"):
        with service.lock:
            return service.store.append({
                "event_id": identifier,
                "project": project,
                "subject": subject,
                "text": f"AnchorQ77 synthetic row {identifier}",
                "confirmed": confirmed,
                "perspective": perspective,
            })["fact_id"]

    known = seed("allowed", "p_mcp_test", "author-note")
    blocked_targets = [
        seed("other-project", "p_else", "author-note"),
        seed("other-subject", "p_mcp_test", "private-note"),
        seed("unconfirmed", "p_mcp_test", "author-note", confirmed=False),
        seed("inferred", "p_mcp_test", "author-note", perspective="inferred"),
    ]
    for bad_address in (
        "http://outside.invalid:8770",
        "http://name@127.0.0.1:8770",
        "http://127.0.0.1:8770/elsewhere",
        "https://127.0.0.1:8770",
    ):
        try:
            loopback_origin(bad_address)
        except ValueError:
            pass
        else:
            raise AssertionError("Unexpected non-local bridge origin accepted")

    params = StdioServerParameters(command=sys.executable, args=["-B", *args, "serve"])
    async with Client(params, read_timeout_seconds=10) as client:
        tools = (await client.list_tools()).tools
        assert {tool.name for tool in tools} == {"recall_memory", "lookup_memory", "list_current_memories",
                                                "review_repeated_corrections", "propose_memory", "complete_memory_recall",
                                                "search_memory_evidence", "select_memory_evidence"}
        assert all(tool.annotations.read_only_hint is True for tool in tools if tool.name != "propose_memory")

        async def call(name, arguments):
            result = await client.call_tool(name, arguments)
            assert not result.is_error, result.content
            assert isinstance(result.structured_content, dict), result.content
            return result.structured_content

        rows = (await call("recall_memory", {"query": "AnchorQ77", "limit": 10}))["facts"]
        assert [row["id"] for row in rows] == [known], rows
        page = await call("list_current_memories", {"limit": 1})
        assert [row["id"] for row in page["memories"]] == [known] and page["next_offset"] is None
        assert (await call("recall_memory", {"query": "UnrelatedArtifactJ91"}))["facts"] == []
        bad_query = await client.call_tool("recall_memory", {"query": " ", "limit": 1})
        assert bad_query.is_error
        punct = await client.call_tool("recall_memory", {"query": "?!", "limit": 1})
        assert punct.is_error
        bad_write = await client.call_tool("propose_memory", {"text": "x" * 2001})
        assert bad_write.is_error

        statement = "FixtureGateM51 synthetic preference: use the amber marker."
        proposal = await call("propose_memory", {"text": statement})
        candidate_id = proposal["candidate_id"]
        assert proposal["status"] == "pending" and proposal["awaiting_confirmation"]
        retry = await call("propose_memory", {"text": statement})
        assert retry["candidate_id"] == candidate_id and not retry["created"]
        assert (await call("recall_memory", {"query": "FixtureGateM51"}))["facts"] == []
        assert (await call("lookup_memory", {"source_ref": proposal["source_ref"]}))["status"] == "no_current_memory"
        assert [row["id"] for row in (await call("list_current_memories", {}))["memories"]] == [known]

        piped = subprocess.run(
            [sys.executable, "-B", *args, "approve", candidate_id],
            input=f"APPROVE {candidate_id}\n", text=True, capture_output=True, timeout=10,
        )
        assert piped.returncode == 2 and "interactive terminal" in piped.stderr
        assert bridge.pending()[0]["id"] == candidate_id

        fake_stdin, fake_stdout = io.StringIO(), io.StringIO()
        with (
            patch.object(fake_stdin, "isatty", return_value=True),
            patch.object(fake_stdout, "isatty", return_value=True),
            patch.multiple(sys, stdin=fake_stdin, stdout=fake_stdout),
            patch("builtins.input", side_effect=["CANCEL", f"APPROVE {candidate_id}"]),
        ):
            assert not confirm_candidate(bridge, candidate_id)
            assert bridge.pending()[0]["id"] == candidate_id
            assert confirm_candidate(bridge, candidate_id)
        assert statement in fake_stdout.getvalue()
        assert bridge.pending() == []

        visible = (await call("recall_memory", {"query": "FixtureGateM51"}))["facts"]
        assert len(visible) == 1 and visible[0]["text"] == statement
        current_id = visible[0]["id"]
        exact = await call("lookup_memory", {"source_ref": proposal["source_ref"]})
        assert exact["status"] == "current" and exact["facts"] == visible
        assert (await call("lookup_memory", {"source_ref": proposal["source_ref"][:-1]}))["facts"] == []

        # The listing filter also matches references in other facts. Exercise a target
        # beyond the first page so terminal review can locate an older rule by ID.
        with service.lock:
            for index in range(21):
                service.store.append({
                    "event_id": f"review-filter-noise-{index}",
                    "project": bridge.project,
                    "subject": bridge.subject,
                    "text": f"Reference noise {index} for {current_id}",
                    "at": "2099-12-31T00:00:00+00:00",
                })
        assert bridge.current_fact(current_id)["text"] == statement

        async def propose(text, source):
            proposal = await call("propose_memory", {"text": text, "source_ref": source})
            assert proposal["status"] == "pending"
            return proposal["candidate_id"]

        correction = "FixtureRevisedZ16: use the silver marker for the archive."
        proposed = await call("propose_memory", {"text": correction, "source_ref": "fixture-correction",
                                                  "target_fact_id": current_id, "action": "replace"})
        replacement = proposed["candidate_id"]
        assert proposed["suggested_fact_id"] == current_id and proposed["suggested_action"] == "replace"
        assert (await call("recall_memory", {"query": "FixtureRevisedZ16"}))["facts"] == []
        for wrong_id in blocked_targets:
            invalid = await client.call_tool("propose_memory", {"text": "Invalid target proposal",
                                               "target_fact_id": wrong_id, "action": "replace"})
            assert invalid.is_error, invalid.content
            status, preview, error, prompt = terminal_review(
                [*args, "approve", replacement, "--replace", wrong_id], AssertionError("Unexpected prompt")
            )
            assert status == 2 and "configured project and subject" in error and not preview and prompt is None
        command = [*args, "approve", replacement, "--use-suggestion"]
        approval = f"REPLACE {replacement} {current_id}"
        piped = subprocess.run(
            [sys.executable, "-B", *command], input=approval + "\n", text=True, capture_output=True, timeout=10,
        )
        assert piped.returncode == 2 and "interactive terminal" in piped.stderr
        status, preview, error, prompt = terminal_review(command, [f"APPROVE {replacement}"])
        assert status == 1 and not error and approval in prompt.args[0]
        assert correction in preview and statement in preview
        assert (await call("recall_memory", {"query": "FixtureGateM51"}))["facts"][0]["id"] == current_id
        status, _, error, _ = terminal_review(command, [approval])
        assert status == 0 and not error, error
        assert (await call("recall_memory", {"query": "FixtureGateM51"}))["facts"] == []
        revised = (await call("recall_memory", {"query": "FixtureRevisedZ16"}))["facts"][0]
        assert revised["text"] == correction and revised["source_ids"] == ["fixture-correction"]
        assert (await call("lookup_memory", {"source_ref": "fixture-correction"}))["facts"] == [revised]
        offset, current_ids = 0, set()
        while offset is not None:
            page = await call("list_current_memories", {"limit": 5, "offset": offset})
            current_ids.update(row["id"] for row in page["memories"])
            offset = page["next_offset"]
        assert current_id not in current_ids and revised["id"] in current_ids
        with service.lock:
            assert service.store.get_fact(current_id)["status"] == "superseded"

        limited = "FixtureExceptionT24: for the annual night audit only, use the violet marker."
        exception_id = await propose(limited, "fixture-exception")
        assert (await call("recall_memory", {"query": "FixtureExceptionT24"}))["facts"] == []
        status, preview, error, prompt = terminal_review(
            [*args, "approve", exception_id, "--exception", revised["id"]],
            [f"EXCEPTION {exception_id} {revised['id']}"],
        )
        assert status == 0 and not error, error
        assert limited in preview and correction in preview and prompt.args[0].startswith("Type EXCEPTION ")
        active = (await call("recall_memory", {"query": "FixtureExceptionT24"}))["facts"][0]
        assert correction in active["text"] and limited in active["text"]
        assert set(active["source_ids"]) == {"fixture-correction", "fixture-exception"}
        assert (await call("recall_memory", {"query": "FixtureRevisedZ16"}))["facts"][0]["id"] == active["id"]

        edited = await propose("FixtureEditedN38: use a second conditional marker.", "fixture-edit")
        with service.lock:
            active_path = service.store._path(service.store.get_fact(active["id"]))
            original_markdown = active_path.read_text(encoding="utf-8")

        for rebuild in (False, True):
            def edit_while_reviewing(_prompt):
                with service.lock:
                    active_path.write_text(original_markdown + "\nSynthetic edited wording.\n", encoding="utf-8")
                    if rebuild:
                        service.store.rebuild()
                return f"EXCEPTION {edited} {active['id']}"

            status, preview, error, _ = terminal_review(
                [*args, "approve", edited, "--exception", active["id"]], edit_while_reviewing,
            )
            assert status == 2 and "Review both again" in error
            assert "Synthetic edited wording" not in preview
            assert any(row["id"] == edited for row in bridge.pending())
            assert (await call("recall_memory", {"query": "FixtureEditedN38"}))["facts"] == []
            with service.lock:
                active_path.write_text(original_markdown, encoding="utf-8")
                if rebuild:
                    service.store.rebuild()

        stale = await propose("FixtureStaleX44: disagree with the current rule.", "fixture-stale")

        def withdraw_while_reviewing(_prompt):
            with service.lock:
                service.store.retract(active["id"], "synthetic concurrent withdrawal")
            return f"REPLACE {stale} {active['id']}"

        status, _, error, _ = terminal_review(
            [*args, "approve", stale, "--replace", active["id"]], withdraw_while_reviewing,
        )
        assert status == 2 and "Review both again" in error
        assert any(row["id"] == stale for row in bridge.pending())
        assert (await call("recall_memory", {"query": "FixtureStaleX44"}))["facts"] == []
        assert (await call("recall_memory", {"query": "FixtureExceptionT24"}))["facts"] == []

        scope = {"project": "p_mcp_test", "subject": "author-note", "confirmed": True}
        start, change = "2025-03-01T00:00:00+00:00", "2025-03-05T00:00:00+00:00"
        with service.lock:
            older = service.store.append({**scope, "event_id": "historical-old", "valid_from": start,
                "source_msg": "historical-source", "text": "HistoryGateQ58 uses Amber."})["fact_id"]
            newer = service.store.supersede(older, {**scope, "event_id": "historical-new", "valid_from": change,
                "at": change, "text": "HistoryGateQ58 uses Coral."})["fact_id"]
        current_history_query = await call("recall_memory", {"query": "HistoryGateQ58"})
        assert [row["id"] for row in current_history_query["facts"]] == [newer]
        when = {"query": "HistoryGateQ58", "as_of": "2025-03-01T08:00:00+08:00"}
        historical = await call("recall_memory", when)
        assert historical["as_of"] == start
        assert [row["text"] for row in historical["facts"]] == ["HistoryGateQ58 uses Amber."]
        assert [(row["id"], row["valid_from"], row["valid_to"], row["source_ids"])
                for row in historical["facts"]] == [(older, start, change, ["historical-source"])]
        assert (await client.call_tool("recall_memory", {**when, "as_of": "2025-03-01"})).is_error
        with service.lock:
            assert service.store.retract(older, "fixture historical withdrawal")
        assert (await call("recall_memory", when))["facts"] == []

        # An older bridge may ignore the query parameter and return current facts.
        with patch.object(bridge, "_request", return_value={"ok": True, "facts": current_history_query["facts"]}):
            try:
                bridge.recall(**when)
            except BridgeError as error:
                assert "updated Memlayer bridge" in str(error)
            else:
                raise AssertionError("Current results were accepted as historical results")

        schedule = await call("propose_memory", {"text": "HistoryGateQ58 uses Jade.", "source_ref": "scheduled-source",
                                                    "target_fact_id": newer, "action": "replace"})
        cid = schedule["candidate_id"]
        due = "2099-01-01T00:00:00+00:00"
        schedule_args = [*args, "approve", cid, "--use-suggestion", "--valid-from", "2099-01-01T08:00:00+08:00"]
        code, preview, _, prompt = terminal_review(schedule_args, [f"REPLACE {cid} {newer}"])
        assert code == 1 and due in preview and due in prompt.args[0]
        assert any(row["id"] == cid for row in bridge.pending())
        code, receipt, errors, _ = terminal_review(schedule_args, [f"SCHEDULE {cid} {newer} {due}"])
        assert code == 0 and due in receipt, errors
        assert [row["id"] for row in (await call("recall_memory", {"query": "HistoryGateQ58"}))["facts"]] == [newer]
        planned = await call("recall_memory", {"query": "HistoryGateQ58", "as_of": due})
        assert [row["source_ids"] for row in planned["facts"]] == [["scheduled-source"]]

        for source_ref in ("review-source-1", "review-source-2"):
            await call("propose_memory", {"text": "AnchorQ77 use the corrected marker.", "source_ref": source_ref,
                                          "target_fact_id": known, "action": "replace"})
        preview = await call("review_repeated_corrections", {})
        group, = preview["groups"]
        assert group["target"]["id"] == known
        assert [row["source_ref"] for row in group["sources"]] == ["review-source-1", "review-source-2"]

        withdrawn = await call("lookup_memory", {"source_ref": "fixture-correction"})
        assert withdrawn["status"] == "no_current_memory" and withdrawn["facts"] == []
    read_only = StdioServerParameters(command=sys.executable, args=["-B", *args, "serve", "--read-only"])
    async with Client(read_only, read_timeout_seconds=10) as client:
        assert {tool.name for tool in (await client.list_tools()).tools} == {"recall_memory", "lookup_memory",
            "list_current_memories", "review_repeated_corrections", "complete_memory_recall",
            "search_memory_evidence", "select_memory_evidence"}
        repeated = await client.call_tool("review_repeated_corrections", {})
        assert not repeated.is_error and repeated.structured_content == preview
        absent = await client.call_tool("lookup_memory", {"source_ref": "fixture-correction"})
        assert not absent.is_error and absent.structured_content["status"] == "no_current_memory"
        inventory = await client.call_tool("list_current_memories", {"limit": 10})
        assert not inventory.is_error
        assert active["id"] not in {row["id"] for row in inventory.structured_content["memories"]}
    print("PASS stdio discovery, exact and historical recall, grouped correction preview, read-only mode, and approval")


if __name__ == "__main__":
    asyncio.run(run_checks())
