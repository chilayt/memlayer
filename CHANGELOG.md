# Changelog

## 0.4.0-beta.8

- Separate lexical search from strict fact identity. Preserve original text, scope, validity, perspective, tags and sources when comparing records.
- Rank complementary evidence and focus excerpts from long records. Reuse scoped lexical indexes after appends and synchronize concurrent first reads.
- Add a local 108-case pair replay and [six-way synthetic evaluation](docs/EVALUATION.md#beta-8-recall).
- Upgrade the whole source tree and restart the bridge and MCP clients. The bridge now imports `memlayer/recall_ranker.py`. Storage and approval workflows are unchanged.

## 0.4.0-beta.7

- Bind a reviewed memory version to an explicit action and optional object. Inspect it via the local CLI or the dedicated read-only MCP tool `lookup_task_rules`.
- Skip an ID for one lookup or unbind it without deleting the underlying fact. Replacement, withdrawal, or a changed approval invalidates the old binding.
- Verify the requested records and approvals in one local bridge snapshot. Existing MCP tools, default retrieval and storage formats remain unchanged.
- Run `python eval/task-rule-matrix.py` for a model-free synthetic example, or `python tests/task-rules-stdio-check.py` for the protocol test.

## 0.4.0-beta.6

- Use explicit event dates as a retrieval signal for a single complete day. Resolve simple relative dates from explicit source headers and return the original excerpt.
- Return `reference_date` with a dated-source excerpt when relative wording needs its original reference day.

## 0.4.0-beta.5

- Check the speaker, the claim and explicit event qualifiers before adding supplemental excerpts. Different fields and separate qualifying events can still contribute independent originals.
- Cut work in cold evidence-index preparation and reuse SQLite cursor metadata during source checks.

## 0.4.0-beta.4

- Keep complementary original passages for separate fields or events within a retained memory record. Prefer passages that contribute missing query cues and deduplicate repeated text.
- Keep the existing source shortlist and context budget. Search and selection still verify the current scope, approval, validity and original text.

## 0.4.0-beta.3

- Reuse bounded in-process lexical indexes when subsequent evidence queries see the same approved original records.
- Refresh the visible snapshot on every search, clear prepared indexes when a fact is closed, and recheck each excerpt against the current source before returning it.

## 0.4.0-beta.2

- Merge overlapping original excerpts from the same record. A reclaimed slot can carry an independent excerpt from farther down that record.
- Add a reproducible comparison on the complete LongMemEval-S and LoCoMo source datasets, including annotation coverage and local retrieval latency.
- Document the public evaluation roadmap and the protocols behind comparator scores.

## 0.4.0-beta.1

- Add optional, read-only MCP tools for searching across sessions with several factual queries and rechecking selected source excerpts before returning them.
- Add a one-pass follow-up for incomplete field-based recall. Retain verified excerpts and search for missing evidence within the configured scope.
- Review equivalent pending corrections together with their original wording and scope. Operator approval still governs when a correction takes effect.
- Add time-aware recall and retain the original sources across updates and scoped exceptions.

## 0.3.1 beta

- Let MCP operators approve a replacement or a limited exception from the terminal. Review shows both texts and requires a confirmation that names the action and both records.
- Check the reviewed rule's text and sources before writing, so an edit or withdrawal leaves the proposal pending.
- Guide MCP clients to propose the new wording and keep temporary instructions in the current task.

## 0.3.0 beta

- Add a local stdio MCP adapter for searching current, approved memories and submitting pending proposals.
- Pin each adapter to an operator-selected project and subject. Confirmation runs in a separate interactive terminal.
- Document Codex CLI, OpenCode v2, Claude Code, and generic stdio setup, and report the Codex CLI before-and-after approval test and OpenCode connection check.

## 0.2.4 beta

- Require local Host headers and the JSON media type for bridge writes. Configure external embedding credentials explicitly.
- Update the opt-in DSH adapter to 0.2.0-beta.2 with exact project scoping and a loopback-only bridge endpoint. Verify shadow capture, human approval, limited exceptions, and retraction against the Python bridge.
- Run the synthetic regression suite from temporary stores.

## Recent development versions

- 0.2.3 added limited exceptions to an approved preference while preserving the original wording, revision history, and both sources.
- 0.2.2 added explicit candidate replacement with approval and restart recovery.
- 0.2.1 integrated optional local semantic retrieval and reranking.

The release includes the full Apache-2.0 license and contributor notice.
