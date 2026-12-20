"""Verify task rule bindings with a real local Bridge and MCP stdio subprocesses.

From the release root, with requirements-mcp.txt installed, run:
    python -B tests/task-rules-stdio-check.py

The test simulates a terminal operator typing exact approval and binding
phrases for public synthetic data. The CLI handlers, Bridge HTTP requests,
receipt file, and MCP client and server are real. The test passes explicit
task IDs using the same configuration a host would use.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import TextContent

MODULES = Path(__file__).resolve().parents[1] / "memlayer"
sys.path.insert(0, str(MODULES))
from bridge import BridgeService
from mcp_stdio import MemlayerBridge, main as memory_cli
from task_rules import main as task_rules_cli


PROJECT = "sample-lantern"
SUBJECT = "author-note"
SCENARIOS = (
    (
        "release.handoff", "sample-api",
        "For a Sample API release handoff, put the smoke test command first.",
        ("release.review", "release.rollback"),
    ),
    (
        "story.outline", "paper-lantern",
        "For the Paper Lantern story outline, end each scene summary with a choice.",
        ("story.copyedit", "story.summarize"),
    ),
    (
        "product.measurements", "canvas-bag",
        "For Canvas Bag listing measurements, use centimeters and list width first.",
        ("product.support", "product.stock-count"),
    ),
)


def terminal_call(command, args, answer):
    stdin, stdout, stderr = io.StringIO(), io.StringIO(), io.StringIO()
    with (
        patch.object(stdin, "isatty", return_value=True),
        patch.object(stdout, "isatty", return_value=True),
        patch.multiple(sys, argv=["memlayer-demo", *args], stdin=stdin, stdout=stdout, stderr=stderr),
        patch("builtins.input", return_value=answer) as prompt,
    ):
        code = command()
    return code, stdout.getvalue(), stderr.getvalue(), prompt.call_args


def confirm(command, args, phrase, expected_text):
    code, preview, error, prompt = terminal_call(command, args, phrase)
    assert code == 0 and not error, (code, error)
    assert prompt is not None and prompt.args == (f"Type {phrase} to confirm: ",), prompt
    assert expected_text in preview, preview
    return json.loads(preview.splitlines()[-1])


def stdio(module, args):
    parameters = StdioServerParameters(command=sys.executable, args=["-B", str(MODULES / module), *args, "serve"])
    return Client(parameters, read_timeout_seconds=10)


async def call(client, tool, arguments):
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    if result.structured_content is not None:
        payload = result.structured_content
    else:
        content, = result.content
        assert isinstance(content, TextContent), result.content
        payload = json.loads(content.text)
    assert isinstance(payload, dict), payload
    return payload


def scope(action, object_id, *, project=PROJECT, subject=SUBJECT):
    return {"project": project, "subject": subject, "action": action, "object": object_id}


async def expect_rules(client, selection, expected, *, skip=None):
    arguments = {} if skip is None else {"skip": skip}
    response = await call(client, "lookup_task_rules", arguments)
    assert response == {**selection, "rules": expected}, (selection, expected, response)


async def approve(client, memory_args, reference, text, *, replaces=None):
    arguments = {"text": text, "source_ref": reference}
    if replaces is not None:
        arguments.update(target_fact_id=replaces, action="replace")
    proposed = await call(client, "propose_memory", arguments)
    assert proposed["status"] == "pending" and proposed["awaiting_confirmation"], proposed
    candidate = proposed["candidate_id"]
    cli_args = [*memory_args, "approve", candidate]
    phrase = f"APPROVE {candidate}"
    if replaces is not None:
        cli_args.append("--use-suggestion")
        phrase = f"REPLACE {candidate} {replaces}"
    receipt = confirm(memory_cli, cli_args, phrase, text)
    assert receipt["status"] == "approved", receipt
    visible = await call(client, "lookup_memory", {"source_ref": reference})
    expected = {"id": receipt["fact_id"], "text": text, "source_ids": [reference]}
    assert visible["status"] == "current" and len(visible["facts"]) == 1, visible
    fact = visible["facts"][0]
    assert {key: fact[key] for key in expected} == expected, fact
    return expected


async def verify(service, receipts):
    memory_args = ["--bridge", service.url, "--project", PROJECT, "--subject", SUBJECT]

    def task_args(selection):
        args = ["--bridge", service.url, "--receipts", str(receipts),
                "--project", selection["project"], "--subject", selection["subject"],
                "--action", selection["action"]]
        if selection["object"] is not None:
            args.extend(["--object", selection["object"]])
        return args

    def task_client(selection):
        return stdio("task_rules.py", task_args(selection))

    async def check_scope(selection, expected):
        async with task_client(selection) as client:
            await expect_rules(client, selection, expected)

    def bind(selection, rule):
        fact_id = rule["id"]
        result = confirm(task_rules_cli, [*task_args(selection), "bind", fact_id], f"BIND {fact_id}", rule["text"])
        assert result == {"status": "bound", "id": fact_id}, result

    bridge = MemlayerBridge(service.url, PROJECT, SUBJECT)
    direct = bridge._request("/v1/events", body={
        "event_id": "demo-direct-note", "project": PROJECT, "subject": SUBJECT,
        "text": "Sample API teams can find the release calendar in the handbook.",
        "confirmed": True, "perspective": "self", "trust": "direct",
    })["result"]["fact_id"]

    async with stdio("mcp_stdio.py", memory_args) as memory:
        routes = []
        for action, object_id, text, neighbors in SCENARIOS:
            rule = await approve(memory, memory_args, f"demo:{action}", text)
            routes.append((scope(action, object_id), rule, neighbors))
        original_scope, original, _ = routes[0]
        ordinary = await approve(memory, memory_args, "demo:unbound-note",
                                 "The Sample API release handoff template is in the handbook.")

        inventory = await call(memory, "list_current_memories", {"limit": 10})
        assert {direct, ordinary["id"]} <= {row["id"] for row in inventory["memories"]}, inventory
        bind_args = [*task_args(original_scope), "bind", original["id"]]
        code, preview, error, prompt = terminal_call(task_rules_cli, bind_args, f"BIND {original['id']} ")
        assert code == 1 and "Binding cancelled." in preview and not error and prompt is not None
        assert not receipts.exists()
        code, _, error, prompt = terminal_call(task_rules_cli, [*task_args(original_scope), "bind", direct], "")
        assert code == 2 and "No eligible current" in error and prompt is None
        await check_scope(original_scope, [])

        for selection, rule, neighbors in routes:
            bind(selection, rule)
            await check_scope(selection, [rule])
            for neighbor in neighbors:
                await check_scope({**selection, "action": neighbor}, [])

        for different in (
            {"project": "sample-harbor"}, {"subject": "team-note"}, {"action": "Release.handoff"},
            {"object": "other-api"}, {"object": "Sample-api"}, {"object": None},
        ):
            await check_scope({**original_scope, **different}, [])

        async with task_client(original_scope) as client:
            tools = (await client.list_tools()).tools
            assert [tool.name for tool in tools] == ["lookup_task_rules"], tools
            tool = tools[0]
            assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is False
            assert set(tool.input_schema.get("properties", {})) == {"skip"}, tool.input_schema
            unchanged = receipts.read_bytes()
            await expect_rules(client, original_scope, [], skip=[original["id"]])
            await expect_rules(client, original_scope, [original])
            assert receipts.read_bytes() == unchanged

        async with task_client(original_scope) as new_client:
            await expect_rules(new_client, original_scope, [original])
            replacement = await approve(memory, memory_args, "demo:release.handoff:revised",
                                        "For a Sample API release handoff, put the build ID first.",
                                        replaces=original["id"])
            assert replacement["id"] != original["id"]
            assert (await call(memory, "lookup_memory", {"source_ref": "demo:release.handoff"}))["facts"] == []
            await expect_rules(new_client, original_scope, [])
            bind(original_scope, replacement)
            await expect_rules(new_client, original_scope, [replacement])
            withdrawn = bridge._request("/v1/facts/retract", body={
                "fact_id": replacement["id"], "reason": "Demo operator withdrew this rule.",
            })["result"]
            assert withdrawn["retracted"] is True, withdrawn
            await expect_rules(new_client, original_scope, [])
        await check_scope(original_scope, [])


async def main():
    os.environ["MEMLAYER_SEMANTIC"] = "0"
    with TemporaryDirectory(prefix="memlayer-task-rules-stdio-") as directory:
        temporary = Path(directory)
        service = BridgeService(temporary / "store", port=0).start()
        try:
            await verify(service, temporary / "task-rules.json")
        finally:
            service.close()
    print("PASS 3 matching task routes, 6 same-topic operation exclusions, 6 exact-scope exclusions")
    print("PASS one-lookup skip and recovery, fresh session, replacement, rebinding, and withdrawal")
    print("PASS explicit terminal binding, ordinary memory isolation, and read-only MCP discovery")


if __name__ == "__main__":
    asyncio.run(main())
