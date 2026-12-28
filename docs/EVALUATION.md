# Memlayer evaluation

## Public datasets

[LongMemEval-S and LoCoMo](PUBLIC-BENCHMARKS.md) · [中文报告](PUBLIC-BENCHMARKS.zh-CN.md) · [Results JSON](evaluation/public-beta8.json)

The public evaluation covers 2,486 questions across seven retrieval configurations. The separate 360-query synthetic test below focuses on rule handling and text fidelity. See the [roadmap](ROADMAP.md) for planned evaluations.

## Beta 8 recall

**What changed when a query needs more than one record?** Across ten synthetic sets the beta 8 candidate retrieved all required IDs for 133 of 138 such queries. The baseline retrieved 129. The retrieval path is the local MCP `recall_memory` tool with its default offline lexical backend, limit five. Optional embeddings were disabled.

| Retrieval snapshot | Required IDs complete /264 | Multiple records complete /138 | Unrelated queries returning any memory /90 | Extra records across all queries |
|---|---:|---:|---:|---:|
| v13, baseline with beta 7 bridge | 255 | 129 | 68 | 1,026 |
| v16 | 217 | 97 | 43 | 210 |
| v17 | 220 | 97 | 59 | 226 |
| v18 | 248 | 123 | 45 | 599 |
| v19 | 256 | 131 | 41 | 616 |
| v20, beta 8 candidate | 259 | 133 | 44 | 663 |

These labels identify development snapshots. Each read used a reopened synthetic store after the writing session closed. The 360 queries comprise 48 independently authored after code freeze and 312 regressions. The new set covered all 16 multi-record queries, versus 15 for the baseline. The full set includes 264 queries requiring records, 90 unrelated queries and six withdrawal checks. Extra records are outside required and optional labels. Older sets lack optional labels. Extra records may still be useful.

One required record was lost relative to the baseline and five were gained. Returned text included the final evidence snippet for all 14 long-record checks, versus zero for the baseline. No cross-project, retracted or unconfirmed item surfaced in the checks. The candidate still brought in more extra records than v19, and only 19 of 40 override or scope checks passed cleanly. Keep host approval and explicit task scoping for consequential actions.

**Answer check.** Six independent GPT-6.2 Sol medium contexts received anonymized, rotated results on a further 24 new queries and 24 reused queries. Each context answered both sets, with instructions to use only the current question. All required key strings were present without disallowed strings on 15 of 18 multi-record tasks for both the baseline and beta 8 candidate. This small diagnostic measures factual use. It does not establish a general improvement in writing quality.

**Timing.** In a separate 1,000-record local HTTP bridge run, each of six snapshots was reopened 12 times with alternating order. Median first query after opening fell from 65.56 ms in v19 to 58.08 ms in v20. The baseline was faster at 45.13 ms. Median first query after a single append rose from 33.25 to 37.92 ms versus v19. Warm P95 fell from 58.53 to 48.95 ms. These timings exclude process startup and depend on the machine and workload.

**Reproduce the public subset** from the source root with Python 3.11+.

```sh
python eval/recall-pairs.py
python tests/test_recall_identity.py
```

The replay uses 15 notation pairs and 12 condition pairs, two insertion orders and two store sizes. It checks that both source texts survive across sessions, with 108/108 passing on the release build. The unit tests include provenance, withdrawal and concurrent first reads. After the frozen comparison we removed experimental comparison modes and synchronized lazy index construction. The release build reproduced all 436 ordered ID and text results on replay (360 main and 76 dedicated checks). Timing figures refer to the frozen snapshots.

[Aggregate results by set](evaluation/recall-0.4.0-beta.8.json) include counts and timings. The larger evaluation sets and prior development snapshots are not bundled. These internal synthetic results are not public leaderboard scores.

## v0.4.0-beta.7 task rules

Can an agent preparing a release handoff retrieve its approved checklist without passing that checklist to a code review of the same service? [Task rules](TASK-RULES.md) use an action ID supplied by the host. The default search path is unchanged.

| Synthetic lookup | Expected | Passed |
| --- | --- | ---: |
| Bound action and object | Exact fact ID, wording and source | 12/12 |
| Different, unbound action on the same object | Empty | 12/12 |
| Same action on an unbound object | Empty | 12/12 |
| Skip the matching ID once | Empty | 12/12 |
| Next lookup | Original rule restored | 12/12 |

The [matrix](../eval/task-rule-matrix.py) creates 12 approvals and bindings in a temporary store across engineering, fiction and commerce. Each domain has two actions and two objects. The script checks the entire returned list for equality, including exclusions when two actions are bound to the same object. It automates the operator replies. The store, loopback bridge and receipt file are real.

Run these commands from the source root with Python 3.11 or newer. The first command only needs the standard library.

```bash
python eval/task-rule-matrix.py
python -m pip install -r requirements-mcp.txt
python tests/task-rules-stdio-check.py
python tests/mcp-stdio-check.py
python -m unittest discover -s tests -p "test_*.py"
```

The [stdio check](../tests/task-rules-stdio-check.py) starts real MCP processes. It passed three matches, six other-operation exclusions and six scope exclusions, plus one-call skip, a new session, replacement, rebinding and withdrawal. The approval and binding steps use simulated operator input. The [release assets](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.7) include the measured matrix output and verification summary.

**What this establishes.** The tool delivered the configured rules in 60/60 controlled checks with zero model calls. Timings in the attached JSON measure warm Python lookup, including local bridge calls when required. The mixed sample contains 36 empty results that can finish without contacting the bridge. It excludes setup, human confirmation, MCP transport and answer generation. These checks do not measure a model's ability to infer the action, use a rule in its answer, or improve general recall. Automatic task inference remains experimental and is excluded from this build.

## v0.4.0-beta.6 date-qualified original evidence

We paired beta.5 and beta.6 using the same source text, context budget and DeepSeek V4.1 Flash reader through OpenCode Go with max reasoning. The calendar view uses an explicit event date or a simple relative date with a dated source header. A question about what was discussed on a given day can also use the source day as a retrieval signal. The original excerpt, source ID and available reference day remain auditable. [LongMemEval retrieval designs](https://arxiv.org/abs/2410.10813) · [Chronos](https://arxiv.org/abs/2603.16862) · [SAG-Mem](https://arxiv.org/abs/2611.33124)

| DSH new-session check | beta.5 | beta.6 |
| --- | ---: | ---: |
| Correct structured artifacts | 5/6 | 6/6 |
| Required original witnesses verified | 3/4 | 4/4 |
| Correct unknown answers | 3/3 | 3/3 |
| Marked wrong-day mentions in search candidates | 16 | 6 |
| Marked distractors in verified selections | 0 | 0 |

Three workflows ran in the installed DSH host using its MCP search and selection tools. They covered a mixed-day mirror receipt, verification of a real GitHub prerelease, and a two-field cluster cutover handoff. The new version recovered a receipt described as “yesterday” in a note written the following day. Both cutover fields still returned and the marked wrong-day values were absent from both cutover candidates. The GitHub release workflow retained additional undated references and answered both queries correctly.

The 99 held-out public retrieval queries returned byte-identical reader context on both versions. All 21 questions selected for real-model reading shared one answer per pair. LongMemEval-S was 2/3 and LoCoMo answerable F1 was 0.8193 with 9/10 correct abstentions. We scanned 2,486 public question strings and ran both retrievers on the 118 with an eligible exact day. Three contexts changed, and all 57 previously delivered annotated originals in that slice were preserved. A separate regression replay kept 515 prior annotated original occurrences and 30 verified engineering witnesses. This release shows a scoped DSH improvement. The public holdout gives no evidence of a broader answer-score gain.

With the lexical index already built, median time for the first exact-day query in each of ten LoCoMo histories was 0.71 → 5.44 ms. The date view is built on that first eligible query. Subsequent dated retrieval was 0.56 → 0.64 ms median over the date-qualified sample. In the six DSH sessions per arm, median end-to-end time was 11.47 → 9.85 s and maximum was 13.84 → 13.64 s. Those sessions vary with model and host time. [Frozen inputs, scores and timing](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.6)

## v0.4.0-beta.5 keep related events separate

We paired v0.4.0-beta.4 and v0.4.0-beta.5 on 202 frozen public retrieval questions and 21 real-model answer pairs. Earlier diagnostics and scored batches were excluded from the new sample. Both versions used the same 7,500-character budget and DeepSeek V4.1 Flash through OpenCode Go with max reasoning. The 20 answer pairs with byte-identical context share one generated answer. The changed pair was a LoCoMo abstention case. Its incorrect answer in the published version used a different gaming event, while the new version correctly answered that the detail was missing.

| Frozen public holdout | v0.4.0-beta.4 | v0.4.0-beta.5 |
| --- | ---: | ---: |
| LoCoMo questions with all annotated originals | 117/120 | 117/120 |
| LongMemEval-S questions with all annotated originals | 10/12 | 10/12 |
| LoCoMo mean F1 on nine answerable questions | 0.8543 | 0.8543 |
| LoCoMo correct abstentions | 5/8 | 6/8 |
| LongMemEval-S correct answers | 4/4 | 4/4 |

The regression replay preserved 377 annotated original occurrences and 23 engineering witnesses already recovered by prior runs. All three same-person wrong-event excerpts from the earlier audit were filtered. Separately, the final event guard changed two new LoCoMo results relative to the intermediate local version. One removed excerpt lacked the specified place and the other described a different gaming activity. The full comparison against beta.4 removed 16 supplemental excerpts, including 10 outside annotated sessions. The reader sample is small and supports a targeted conclusion about event binding.

Three workflows ran in genuine new DSH sessions through the search and selection tools. They covered wiring a historical-recall client against the published interface, retrieving one restore window from a mixed engineer's journal, and counting three independent signed verification runs. Both versions returned and verified all seven required originals and produced all six semantically correct artifacts, including three abstentions per version. Both returned the correct ordered verification IDs using the Chinese list separator. The mixed restore's known query dropped the other window's receipt and measured latency. The unknown query still returned them through primary retrieval. Both versions selected no marked distractor as evidence.

In direct bridge profiling of the same larger dialogue store, the published cold maximum was 18.21 ms, with 16.25 ms in index construction. The candidate's cold maxima across two repeat runs were 16.31 and 16.47 ms. Building the word postings accounted for most of index construction. Warm p95 totals were 2.24 ms for the published version and 2.08–2.21 ms for the candidate. The warm maximum varied, including a 3.40 ms candidate call with 2.12 ms in final SQLite verification. The new public LoCoMo warm p95 was 1.042 → 1.024 ms. Short query schedules, candidate count, and SQLite scope and verification work affect these measurements. The DSH session end-to-end maximum was 38.18 → 16.06 s, while the slowest baseline session spent 0.58 ms in evidence search, so the full-session timing cannot isolate retrieval speed. [Per-query data and profiles](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.5)

## v0.4.0-beta.4 independent passages within a record

We paired v0.4.0-beta.3 and v0.4.0-beta.4 on the same inputs. The public sample was frozen separately from the development sample. Its question IDs exclude cases used for the earlier original-loss diagnosis and known earlier scored runs. Both versions used the same 7,500-character context budget and the same DeepSeek V4.1 Flash (OpenCode Go, max) reader. Identical reader inputs share one generated answer.

| Public holdout | v0.4.0-beta.3 | v0.4.0-beta.4 |
| --- | ---: | ---: |
| LongMemEval-S questions with all annotated originals, 37 retrieval questions | 24 | 24 |
| LoCoMo questions with all annotated originals, 154 annotated of 204 retrieval questions | 135 | 135 |
| LongMemEval-S correct answers, masked category grading | 6/7 | 7/7 |
| LoCoMo mean token F1 on nine answerable questions | 0.4993 | 0.4944 |
| LoCoMo correct abstentions | 3/4 | 3/4 |
| LongMemEval-S warm lexical retrieval p95 | 0.929 ms | 1.329 ms |
| LoCoMo warm lexical retrieval p95 | 0.326 ms | 0.709 ms |

Both versions returned the same set of source sessions for every public query. The new version added 9 LongMemEval-S excerpts, all from annotated sessions, and 27 LoCoMo excerpts, 17 outside annotated sessions. Ten of those 17 came from abstention questions, which have no annotated positive source. Session annotations measure source agreement. The answer checks and engineering distractors measure different outcomes. Only four of the twenty real-model answer pairs had different context, so the public score movement is descriptive for this sample.

The DSH check used the installed host, genuine new sessions, and read-only MCP search and selection. It covered a snapshot restore handoff with a rule replacement and withdrawal, a signed replay event count, and an MCP client integration handoff sourced from this project's released guide and adapter. The first two use controlled engineering records. All three included an unanswered request. Both versions used the same model and facet prompts.

| DSH new-session check, eight sessions per version | v0.4.0-beta.3 | v0.4.0-beta.4 |
| --- | ---: | ---: |
| Correct JSON deliverables | 3/8 | 8/8 |
| Required original witnesses returned and then selected | 11/17 | 17/17 |
| Correct unknown answers | 3/3 | 3/3 |
| Marked distractor mentions in search candidates | 12 | 12 |
| Marked distractor mentions in verified selections | 0 | 0 |
| Local bridge search median / maximum | 1.369 / 3.513 ms | 1.308 / 4.070 ms |
| Full session median / maximum | 14.31 / 24.37 s | 12.33 / 20.95 s |

The candidate preserved the separate fallback instruction, the additional signed events, and all three client contract clauses. Stale or withdrawn rules and the neighboring identifiers were absent from observed candidates. End-to-end times include model and host overhead and vary by run. The retained record set and primary excerpts are preserved. Supplemental passages use spare context for exact, disjoint text that contributes evidence cues for separate fields or events. This addresses source selection within records already admitted to retrieval. [Frozen IDs and per-question measurements](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.4)

## v0.4.0-beta.3 repeated evidence search

We paired the release candidate with v0.4.0-beta.2 on identical local stores and ran each request through the evidence MCP adapter and loopback HTTP bridge. Ten LoCoMo histories received 12 different questions each. Eight LongMemEval-S histories each replayed the same query eight times. All 184 candidate responses per version matched after removing the random search ticket. Candidate ordering, original excerpt text and source IDs matched.

| Local search time | v0.4.0-beta.2 | v0.4.0-beta.3 |
| --- | ---: | ---: |
| LoCoMo first query median (10) | 31.74 ms | 35.71 ms |
| LoCoMo repeated queries median (110) | 26.61 ms | 3.26 ms |
| LoCoMo repeated queries p95 (110) | 42.97 ms | 21.26 ms |
| LongMemEval-S first query median (8) | 153.93 ms | 147.35 ms |
| LongMemEval-S repeated queries median (56) | 144.91 ms | 6.75 ms |
| LongMemEval-S repeated queries p95 (56) | 179.91 ms | 30.96 ms |

Repeated queries reuse the prepared lexical indexes only when the exact ordered set of visible original records matches. Retractions and replacements clear prepared indexes. Scheduled activation and expiration change the visible snapshot on the next read. Results recheck current scope, approval and exact original text before delivery. Regression tests exercise concurrent retraction during preparation, scope, date boundaries and cache eviction.

The timing rows include local MCP bridge requests and evidence assembly. They measure repeated use of one running bridge and exclude ingestion and model generation. The bridge keeps up to four snapshots with a combined limit of one million original-text characters. A larger snapshot is processed without being cached. [Per-query comparison, source fingerprints and release files](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.3)

Eight fresh DSH sessions on a synthetic engineering handoff used the same DeepSeek V4.1 Flash max model and real read-only MCP tools. Both versions produced 4/4 correct handoffs across the initial rule, replacement, withdrawal and an unknown reading. The audit found no neighboring-project or invalidated value in either version's tool results. Median end-to-end time was 12.44 s and 11.92 s respectively. The model and host dominate that time in this small run. The candidate also passed 19 Python test scripts, 16 DSH adapter tests, and the DSH bridge integration.

## v0.4.0-beta.2 evidence retrieval

This comparison uses the published v0.4.0-beta.1 and the overlap-aware packer. Both ingest the same public conversation chunks, use the same lexical routes and a 7,500-character excerpt budget. The runner counts annotated context before a model selects evidence or generates an answer. LoCoMo measures all 1,986 rows in the source dataset, with evidence coverage denominators limited to the 1,531 rows with usable positive annotations. LongMemEval-S has 470 such rows out of 500.

| Retrieval measure | v0.4.0-beta.1 | v0.4.0-beta.2 |
| --- | ---: | ---: |
| LongMemEval-S complete annotated sessions | 426/470 | 426/470 |
| LongMemEval-S complete annotated original turns | 284/470 | 284/470 |
| LongMemEval-S multi-session complete original turns | 58/121 | 58/121 |
| LoCoMo all annotated turns included in returned sources | 1,226/1,531 | 1,226/1,531 |
| LoCoMo complete annotated original text delivered | 763/1,531 | 763/1,531 |
| Local LongMemEval-S retrieval p95 on the test machine | 126.97 ms | 131.21 ms |
| Local LoCoMo retrieval p95 on the test machine | 26.06 ms | 26.46 ms |

The full-corpus coverage stayed even. The two measures distinguish finding the right source and returning its annotated original text. These are evidence search measurements, and they give no external leaderboard position.

On 10 previously unused LoCoMo questions, the DeepSeek V4.1 Flash max reader received identical context for both versions. Both scored 0.307 mean token F1 on six answerable questions and abstained correctly on three of four unanswerable questions. Exact-context replies were shared between arms.

We also ran two new synthetic engineering handoffs in 12 separate DSH sessions using the same DeepSeek reasoning tier and only the real Memlayer MCP search and verification tools. Correct outputs rose from 5/6 to 6/6 and complete verified evidence from 3/4 to 4/4. On the repaired handoff, two overlapping excerpts had consumed both slots while the dispatch destination was farther down the same original record. The candidate delivered all three required facts. Both arms excluded the seeded neighboring and withdrawn values. Median session time was 11.18 → 10.58 s and the slowest session was 14.10 → 15.03 s. Sample size and model timing variation limit the interpretation.

The candidate passed 19 Python regression scripts, 16 DSH adapter unit tests, and the DSH bridge integration. [Per-question metrics, deployment checks and synthetic DSH fixture definitions](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.2)

Reproduce the retrieval comparison with both source trees and their public data files locally. The script records the dataset fingerprint, search code fingerprint, budget, category summaries and per-question results.

```bash
python eval/compare-evidence.py --baseline ../memlayer-0.4.0-beta.1 --dataset longmemeval_s_cleaned.json --suite longmemeval --output longmemeval.json
python eval/compare-evidence.py --baseline ../memlayer-0.4.0-beta.1 --dataset locomo10.json --suite locomo --output locomo.json
```

Input datasets are available from [LongMemEval](https://github.com/xiaowu0162/LongMemEval) and [LoCoMo](https://github.com/snap-research/locomo).

## v0.4.0-beta.1 candidate

### LongMemEval-S paired sample

We froze 14 questions from [LongMemEval-S](https://github.com/xiaowu0162/LongMemEval) before running either retrieval path. The sample excludes question families found in earlier local benchmark records and covers 10 multi-session, two knowledge-update, and two temporal-reasoning questions. It contains no abstention items. Both arms start from the same dialogue chunks, use a 7,500-character answer context budget, and answer with OpenCode Go DeepSeek V4.1 Flash at maximum reasoning. A separate model invocation uses the LongMemEval grading prompts without the system names.

The published release uses its regular local lexical recall with a limit of five records. The candidate uses the new MCP evidence search and selection path with the same DeepSeek model planning the search and selecting excerpts. The comparison measures these two workflows. It covers the default lexical deployment on the published side.

| Metric | v0.3.1 recall | v0.4.0-beta.1 evidence workflow |
| --- | ---: | ---: |
| Correct answers | 2/14 | 9/14 |
| Correct answers on multi-session questions | 0/10 | 6/10 |
| Multi-session questions with all annotated turns in the answer context | 0/10 | 5/10 |
| Multi-session questions with all annotated session IDs in the answer context | 3/10 | 8/10 |
| Session IDs outside the annotated answer sessions, summed per question | 18 | 0 |
| Median local retrieval tool time | 0.033 s | 0.197 s |
| Median time through retrieval and final answer | 5.213 s | 20.922 s |

The two knowledge-update answers passed in both arms. The candidate provided fewer of the annotated sessions on those items. A session outside the annotations can still contain useful context. The candidate adds two model steps before answering. Their time is included above, along with local tool time and final answer time. Use the optional evidence workflow for questions that need several independent pieces of evidence. This 14-question sample gives a local paired estimate. Full-suite and leaderboard comparisons need a separate run under a common evaluation protocol.

[Frozen question IDs, dataset and source fingerprints, and per-question results](evaluation/longmemeval-0.4.0-beta.1.json)

### Compatibility and real-agent development checks

- The candidate passed 19 Python test scripts, the 16 DSH adapter unit tests, and the DSH adapter integration test against its own bridge.
- An isolated v0.3.1 store retained its original source reference through upgrade, candidate restart, and a trial rollback from a copied store.
- In an earlier DeepSeek V4.1 Flash development comparison, the same optional evidence workflow improved correctness from 9/27 to 16/27 on multi-session questions against the then-current one-pass follow-up. Complete annotated original evidence rose from 4/27 to 11/27. The six abstention cases passed with both workflows, and LoCoMo moved in different directions across two small batches.
- In the earlier real-DSH pilot, grounded deliverables passed 7/12 with regular recall and 11/12 with the evidence workflow. The first-run per-session medians were 76.10 and 34.64 seconds respectively. The pilot used isolated stores, public project material, and simulated approvals. Each arm had one timeout. The evidence-arm failure passed a fresh-session replay after the anchor fix.

## Public release verification

| Surface | What we exercised | Observed result |
| --- | --- | --- |
| **Python engine** | Event idempotency, current and historical facts, scoped reads, approval conflicts, retraction, replay, and index rebuild. | 134 checks passed on v0.3.1. |
| **DSH adapter** | Project-scoped capture and recall with the Node test suite, plus an integration test against the Python bridge. | 16 adapter tests passed. The bridge integration exercised shadow capture, an approved exception, and retraction. |
| **MCP stdio** | Discovery, project and subject isolation, validation, repeat submissions, interactive approval, replacement, exceptions, and edits or withdrawal during review. | The end-to-end smoke test passed. Stale reviews leave the candidate pending. |
| **Codex CLI 0.163.0** | Two real Codex sessions on v0.3.0 with one isolated synthetic store and simulated terminal approval. | A pending proposal returned zero matches. After approval, a new session returned the same text and original source ID. |
| **CodeBuddy HY4 Flash** | Two synthetic sessions on v0.3.1 with a lasting correction and a one-time request. The harness simulated approval of the replacement. | One candidate for the lasting correction. The old rule remained current until approval, then a fresh session recalled the replacement. |
| **OpenCode 2.2.7** | Local MCP discovery on Windows. | The client reported the server connected. |

Download the [v0.3.1 source archive](https://github.com/chilayt/memlayer/releases/tag/v0.3.1) and run these commands with Python 3.11+ from the source root. The protocol test provides a loopback bridge and an isolated fixture store. It requires no model API key.

```bash
python -m pip install -r requirements-mcp.txt
python tests/mcp-stdio-check.py
```

The archive also includes the [engine tests](https://github.com/chilayt/memlayer/tree/v0.3.1/tests) and the [DSH adapter verification commands](https://github.com/chilayt/memlayer/tree/v0.3.1/plugin). For the DSH bridge integration, set the `MEMLAYER_PYTHON` environment variable to your Python 3.11+ interpreter when it is outside your default PATH. See [MCP setup and manual approval](MCP.md) for an interactive walkthrough.

## Development snapshot with later recall fixes

### Same-model DSH comparison with Memorix

A separate task-authoring agent froze three synthetic tasks covering an engineering change, a release evidence report, and a fiction continuation. Each task ran three times against each backend. Each workflow had six required stages in fresh DSH sessions. The completed workflows account for **108 required-stage sessions**. Retry and repair attempts were tracked separately. A separate reviewer scored anonymized deliverables against the frozen requirements.

The backends were a **Memlayer development snapshot based on v0.3.1** and **Memorix 1.10.4**. Both used DSH OpenCode Go with **DeepSeek V4.1 Flash at max reasoning**, the same local embedding weights, source material and authorized memory decisions. The starting backend alternated across repeats. The workflows included mid-task corrections, withdrawal of an older instruction, and follow-up queries. One human reviewed six decisions together. Both systems reused the approved decisions and each cumulative total counts the same 152.3 seconds of human review once.

| Metric across nine paired workflows | Memlayer snapshot | Memorix 1.10.4 |
| --- | ---: | ---: |
| All six stages completed normally on the first run | 6/9 | 5/9 |
| Initial deliverables passing blind review | 7/9 | 5/9 |
| Final deliverables passing blind review after recovery or repair | 9/9 | 9/9 |
| Recovery or repair operations counted as rework | 5 | 6 |
| Cumulative workflow time including recovery, repair and one shared approval period | 17,882.0 s | 18,974.0 s |

Some runs timed out or needed repair. In the four pairs where both sides completed cleanly on the first run, both scored 4/4. Their cumulative times were 5,386.3 s and 6,365.4 s, respectively, including the shared review period. The timing sums individual task durations. Initial blind review scores the first available artifact, including artifacts from runs that later needed recovery to complete all six stages.

### Retrieval and desktop integration

- **Chinese retrieval on the development snapshot.** The same CodeBuddy HY4 Flash model received eight original prompts and six held-out prompts with three memory conditions, for 42 responses. With local embeddings and reranking, the retrieval layer hit all six relevant original prompts. Extra memory injection in the original eight fell from five prompts to zero. It hit all three held-out paraphrases and returned empty recall on all three unrelated held-out queries. In the retrieved-memory arm, all 14 fixture answers passed.
- **Local e-commerce and writing desktop hosts.** We tested approved preferences across fresh topics or conversations, scope isolation, and removal from recall after withdrawal. These tests used real desktop and bridge code with synthetic fixture-model requests. The e-commerce regression also paired a filming-opening question with an unrelated writing-opening question.

The source archive reproduces the published protocol checks. Development figures are aggregate results from the separately described local workflows.
