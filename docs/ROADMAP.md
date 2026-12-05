# Evaluation roadmap

Memlayer is an open-source beta for approved, project-scoped memory. The published baseline uses local storage, original excerpts with source references, and operator approval for durable corrections. Its paired answer-quality run covers 14 LongMemEval-S items. See the [evaluation record](EVALUATION.md).

## Milestones

| Stage | Work | Evidence required to advance |
| --- | --- | --- |
| 1. Reproducible retrieval | Measure the current release and each candidate on the full LongMemEval-S and LoCoMo inputs. Record complete source coverage, complete annotated excerpts, and retrieval latency. Replay scoped project handoffs in fresh agent sessions. | Publish input and code fingerprints, runnable commands, and results by question. Scope, approval, replacement, and withdrawal checks must pass. A retrieval gain must be observable, with failures and trade-offs reported. |
| 2. Matched answer quality | Run the full suites using the same reader, judge, context budget and ingestion contract. Compare with public versions of Hindsight, Honcho and Mem0 OSS. Report abstention and error categories alongside score, tokens, and p95. | Reproduce each comparator and publish comparable answer scores before claiming a tier. Track paired wins, losses and uncertainty. Keep separate holdouts and engineering tasks for each release decision. |
| 3. Competitive text and coding memory | Add stable event and time cues alongside original evidence. Test real engineering continuations, then use the Agent Memory Leaderboard text and coding contracts. Extend long-history testing through BEAM. | Aim for the top three in each applicable public track. Verify rank with the published same-track evaluation. Publish the points gap, the test version, and independently reproducible evidence for changes. |
| 4. Broader coverage | Evaluate image-text memory and other tracks when Memlayer can ingest and cite those sources. Continue comparing across workload sizes and rechecking new benchmarks. | Report each track separately. Keep the top-three target per applicable track and the first-place target on independently verified comparisons. |

## Public reference points

- The second Agent Memory Challenge lists Resurface, mnemotree and starwingMem at 61.22, 60.81 and 60.56 in the open-source textual track. The open-source coding track lists InsightMem, Aranea-Agents Memory and ZfaiOpen at 63.33%, 62.00% and 61.00%. Each track has its own protocol. [AML results and methods](https://github.com/AML-memory/agent-memory-leaderboard)
- Hindsight reports 94.6% on LongMemEval-S and 92.0% on the 1,540-question LoCoMo evaluation in its benchmark suite. Its search combines semantic, keyword, graph and temporal retrieval. Honcho appears at 90.4% and 89.9% in the same comparison page. [Benchmark suite](https://benchmarks.hindsight.ai/benchmarks) · [Hindsight retrieval design](https://github.com/hindsightai/hindsight)
- Mem0 reports 91.0% on LongMemEval using its self-hosted pipeline with GPT-5 as extractor, answerer and judge. Its managed platform has separate results. [Mem0 OSS method and per-question results](https://github.com/mem0ai/memory-benchmarks#oss-with-different-extraction-models)

The protocols above use different datasets, context limits and evaluators. Use a shared runner for head-to-head claims. Every release note should identify the exact baseline and candidate, dataset and split, reader and judge, delivered evidence, regressions and measured cost. Publish retrieval coverage separately from answer accuracy.

The next retrieval investigation uses speaker, date and event fields to find source turns, then returns the original verified evidence. Resurface's turn-level retrieval and neighboring turns give one reproducible approach. The October 2026 Microsoft paper tests separate episodic and relational representations, which motivates a second index over time and event links. Keep derived links attached to original source IDs and check both layers after correction or withdrawal. [Resurface methods](https://github.com/lilysttail/Resurface/blob/main/METHODS.md) · [Complementary curation and consolidation](https://arxiv.org/abs/2610.39790)
