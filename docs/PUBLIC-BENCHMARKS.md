# Memlayer on LongMemEval-S and LoCoMo

[中文](PUBLIC-BENCHMARKS.zh-CN.md) · [Paired scores (CSV)](evaluation/public-beta8-paired.csv) · [Full breakdown (JSON)](evaluation/public-beta8.json) · [Reproduce retrieval](#reproduce-retrieval)

**Beta.8 answered 79 more LongMemEval-S questions correctly while passing 34.6% fewer evidence characters to the reader** than beta.7 on the default path. On LoCoMo, answerable token F1 increased from 0.4733 to 0.5587 with 16.3% less evidence text.

We ran 2,486 public questions through seven configurations with the same reader, **Gemini Helium (Medium)**, and a 7,500-character evidence budget per question. The tables report our runs of the configurations below.

## Results by configuration

| Retrieval configuration | LongMemEval-S correct /500 | Multi-session subset /121 | LoCoMo answerable F1 | Correct abstentions /446 |
|---|---:|---:|---:|---:|
| Memlayer beta.7 default | 232 (46.4%) | 18 | 0.4733 | 431 |
| Memlayer beta.8 default | 311 (62.2%) | 38 | 0.5587 | 431 |
| Memlayer beta.7 evidence | 362 (72.4%) | 64 | 0.4704 | 434 |
| Memlayer beta.8 evidence | 362 (72.4%) | 64 | 0.4704 | 434 |
| Resurface lexical + adjacent turns | 298 (59.6%) | 35 | 0.5176 | 426 |
| Mem0 OSS raw + BGE | 392 (78.4%) | 79 | 0.5387 | 429 |
| Hindsight archived chunks¹ | 113 (22.6%) | 11 | 0.0586 | 443 |

¹ Hindsight used previously saved retrieval results from its chunks mode. Helium answered those questions again using the verified contexts.

On the 121 multi-session questions, Helium answered 64 correctly with evidence search and 38 with beta.8 default recall. On LoCoMo the default path had the highest answerable F1 in this run.

LongMemEval-S counts correct answers across all 500 questions. The multi-session column is a subset. LoCoMo measures token overlap on 1,540 answerable questions. The last column counts correct abstentions on 446 separate questions. Higher values are better in all four columns.

## What changed in default recall?

| Measurement | beta.7 | beta.8 |
|---|---:|---:|
| LongMemEval-S temporal reasoning | 41/127 | 76/127 |
| LongMemEval-S multi-session reasoning | 18/121 | 38/121 |
| LongMemEval-S knowledge updates | 54/72 | 58/72 |
| LongMemEval-S preferences | 1/30 | 9/30 |
| LoCoMo answerable responses containing an unknown-answer marker | 480 | 328 |
| Mean evidence length per LongMemEval-S question | 6,233 characters | 4,077 characters |
| Mean evidence length per LoCoMo question | 5,071 characters | 4,243 characters |

On LongMemEval-S, **99 questions changed from incorrect to correct and 20 went the other way**. On LoCoMo, the count of correct abstentions held at 431 while 152 fewer answerable responses contained “not mentioned” or “no information available”. The marker check counts phrases even if a response also contains a partial answer.

### Original evidence coverage

A question counts as complete when every annotated quote appears in full in an excerpt from its own session after whitespace normalization. A short excerpt can still contain enough information to answer. The denominator includes only questions with mapped original text. Nine LoCoMo questions without usable source annotations still count for answer F1.

Mean character counts include all questions in each dataset, including unanswerable ones.

| Retrieval configuration | LongMemEval-S /470 | LoCoMo /1,531 | Mean chars · LongMemEval-S | Mean chars · LoCoMo |
|---|---:|---:|---:|---:|
| Memlayer beta.7 default | 154 | 856 | 6,233 | 5,071 |
| Memlayer beta.8 default | 238 | 1,037 | 4,077 | 4,243 |
| Memlayer beta.7 evidence | 286 | 790 | 6,144 | 5,512 |
| Memlayer beta.8 evidence | 286 | 790 | 6,144 | 5,512 |
| Resurface lexical + adjacent turns | 260 | 920 | 7,452 | 7,442 |
| Mem0 OSS raw + BGE | 351 | 1,005 | 7,312 | 7,277 |
| Hindsight archived chunks¹ | 44 | 65 | 7,362 | 7,278 |

### Time to retrieve evidence

We wrote each history to a local Markdown and SQLite store, closed it, reopened it, and called both versions over loopback HTTP. Times cover the bridge call, including database access, on one machine with concurrent reader activity. These times exclude startup, stdio transport and answer generation.

| Default path | beta.7 median | beta.8 median | beta.7 P95 | beta.8 P95 |
|---|---:|---:|---:|---:|
| LongMemEval-S first lookup, 500 histories | 93.79 ms | 64.98 ms | 115.23 ms | 84.29 ms |
| LoCoMo first lookup, 10 histories | 28.74 ms | 30.37 ms | 37.99 ms | 40.01 ms |
| LoCoMo subsequent lookups, 1,976 requests | 26.21 ms | 14.48 ms | 39.07 ms | 26.81 ms |

The HTTP check matched the frozen comparison contexts in 9,942 of 9,944 calls, including every default call. For one question the evidence bridge applied an identifier filter in both versions. Both annotated excerpts remained visible. The answer table uses the original frozen contexts throughout.

## Method

- **Inputs.** Identical histories and original questions for every configuration. Each system retrieved once. The reader saw a maximum of 7,500 characters of evidence, with no reference answers or system names. Context lengths count evidence characters including date headers and separators, excluding instructions and questions.
- **Memlayer.** [Beta.7](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.7) and [beta.8](https://github.com/chilayt/memlayer/releases/tag/v0.4.0-beta.8) used identical chunks with optional embeddings disabled. Default recall selected up to five records. Evidence search used the original question as a single facet. Its packed contexts were identical across versions. Each path was scored independently.
- **Other configurations.** [Resurface](https://github.com/lilysttail/Resurface/commit/2e56bdbc9908b3798b08fde87f03a17ef9e4bc7a) used local lexical search with one adjacent turn on either side. [Mem0 OSS](https://github.com/mem0ai/mem0) 2.2.1 stored raw chunks with `infer=False`, local Qdrant and precomputed BGE-small-en-v1.5 embeddings, without optional BM25 or fact extraction. [Hindsight](https://github.com/hindsightai/hindsight) 1.3.1 used archived 1,800-character chunks with BGE and reciprocal rank fusion. We checked dataset, question and context fingerprints before reuse. All comparisons refer to these specific settings.
- **Answering and grading.** The 17,402 question–configuration pairs produced 14,844 unique prompts. Identical prompts shared an answer. We used 1,560 fresh Antigravity CLI sessions with 8–10 questions per batch, each from a different history. Alternative contexts for one question ran in separate sessions. We accepted only single-turn responses with no tool steps. For LongMemEval-S, the same model graded 1,163 distinct responses with the upstream category prompts in 59 separate, backend-blind sessions. LoCoMo uses the upstream token F1 functions for categories 1–4 and separate abstention checks for category 5.
- **Paired differences.** We resampled questions for LongMemEval-S and whole conversations for LoCoMo (10 conversations), using 3,000 bootstrap draws. The 95% intervals describe variation across sampled histories under this protocol. Questions in one batch share a context, and the same model answers and grades LongMemEval-S.

| Difference | Estimate | 95% interval |
|---|---:|---:|
| Default beta.8 minus beta.7 · LongMemEval-S accuracy | +15.8 pp | +11.8 to +19.8 pp |
| Default beta.8 minus beta.7 · LoCoMo F1 | +0.0854 | +0.0678 to +0.0996 |
| Default beta.8 minus Mem0 raw · LoCoMo F1 | +0.0200 | −0.0058 to +0.0450 |
| Default beta.8 minus Resurface lexical · LoCoMo F1 | +0.0411 | +0.0273 to +0.0549 |

The LoCoMo interval for the Mem0 comparison includes zero. The [results file](evaluation/public-beta8.json) lists the paired differences for both datasets and both Memlayer paths.

## Check the scores

Run the [score verifier](../eval/verify_public_scores.py) from the repository root with the Python standard library. It recomputes all seven configurations from the paired CSV and checks scores, categories, abstentions, evidence coverage and character counts against the JSON. It uses the recorded judgements and makes no model calls.

```sh
python eval/verify_public_scores.py
```

## Reproduce retrieval

Use Python 3.11+ and trusted source trees from the two release tags. Obtain [LongMemEval-S cleaned](https://github.com/xiaowu0162/LongMemEval) and [LoCoMo-10](https://github.com/snap-research/locomo) from the maintainers. From this repository root, choose an empty output directory and run the [offline replay](../eval/reproduce_public_benchmark.py).

```sh
python -B -X utf8 eval/reproduce_public_benchmark.py \
  --beta7-dir /path/to/memlayer-beta7 \
  --beta8-dir /path/to/memlayer-beta8 \
  --longmemeval-json /path/to/longmemeval_s_cleaned.json \
  --locomo-json /path/to/locomo10.json \
  --out-dir /path/to/fresh-results \
  --verify-report docs/evaluation/public-beta8.json
```

The script checks dataset fingerprints, counts and all four Memlayer context manifests. A matching run prints `"report_match": true`. It reproduces retrieval only. For a quick check, replace `--verify-report docs/evaluation/public-beta8.json` with `--max-questions 10`. Keep the generated records and labels local.

The [paired CSV](evaluation/public-beta8-paired.csv) contains public question IDs and measurements. Filter by `metric` before averaging the score columns. Use `accuracy` for LongMemEval-S, `token_f1` for answerable LoCoMo questions and `abstention` for the others. A blank `originals_complete` field means the question has no mapped source annotation. The JSON manifest hashes the sorted lines of question ID, a space, the context SHA-256 and a newline.
