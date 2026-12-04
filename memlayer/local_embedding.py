"""CPU inference for a locally provisioned BGE-small-zh-v1.5 ONNX model."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import sys
from collections import Counter
from dataclasses import dataclass


def load_session(model_path, ort):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])


def model_inputs(encoded, names, np):
    inputs = {
        "input_ids": [item.ids for item in encoded],
        "attention_mask": [item.attention_mask for item in encoded],
        "token_type_ids": [item.type_ids for item in encoded],
    }
    return {name: np.array(inputs[name], dtype=np.int64) for name in names}


class LocalEmbedder:
    dim = 512
    batch = 8
    query_prefix = "为这个句子生成表示以用于检索相关文章："

    def __init__(self, directory: str | Path):
        root = Path(directory).resolve(strict=True)
        packages = root / "packages"
        if packages.is_dir() and str(packages) not in sys.path:
            sys.path.append(str(packages))
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_path = root / "model_quantized.onnx"
        tokenizer_path = root / "tokenizer.json"
        digest = hashlib.sha256(tokenizer_path.read_bytes())
        with model_path.open("rb") as model:
            for chunk in iter(lambda: model.read(1024 * 1024), b""):
                digest.update(chunk)
        self.model = "local-bge-small-zh-v1.5:" + digest.hexdigest()
        self.np = np
        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("[PAD]"))
        self.session = load_session(model_path, ort)
        self.input_names = {value.name for value in self.session.get_inputs()}
        if len(self.embed(["本地模型预热"])[0]) != self.dim:
            raise ValueError("unexpected local embedding dimension")

    def embed(self, texts: list[str]) -> list[list[float]]:
        output = []
        for start in range(0, len(texts), self.batch):
            encoded = self.tokenizer.encode_batch(texts[start:start + self.batch])
            data = model_inputs(encoded, self.input_names, self.np)
            vectors = self.session.run(["last_hidden_state"], data)[0][:, 0, :]
            if not self.np.isfinite(vectors).all() or not self.np.any(vectors, axis=1).all():
                raise ValueError("invalid local embedding")
            output.extend(vectors.tolist())
        return output

    def embed_query(self, text: str) -> list[float]:
        return self.embed([self.query_prefix + text])[0]


class LocalReranker:
    """Score a query and each candidate together with BGE's cross-encoder."""

    # Dynamic quantization uses one pair at a time so scores do not
    # change when another candidate is added to the batch.
    batch = 1

    def __init__(self, directory: Path):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        self.session = load_session(directory / "model_quantized.onnx", ort)
        self.input_names = {value.name for value in self.session.get_inputs()}
        self.score("模型预热", ["本机重排"])

    def score(self, query: str, texts: list[str]) -> list[float]:
        scores = []
        for start in range(0, len(texts), self.batch):
            pairs = [(query, text) for text in texts[start:start + self.batch]]
            inputs = model_inputs(self.tokenizer.encode_batch(pairs), self.input_names, self.np)
            logits = self.session.run(["logits"], inputs)[0].reshape(-1).tolist()
            if len(logits) != len(pairs) or not all(math.isfinite(score) for score in logits):
                raise ValueError("invalid local reranking score")
            scores.extend(logits)
        return scores

    # Prefer topical evidence over overlap in generic writing or output terms.
    # Logit limits are calibrated for the BGE reranker v2 m3 INT8 model.
    pool_size = 6
    scope_boundary = re.compile(r"固定(?:用|为)|使用|应先|先(?:写|列|说明|交代|展示)|不(?:展开|写|报)|必须")
    clauses = re.compile(r"[，。；！？,;!?]")

    def _scope_without_format_matches(self, query: str, scope: str, format_terms: set[str]) -> bool:
        if not format_terms:
            return True
        alternatives = [rf"\b{re.escape(term)}\b" if term.isascii() else re.escape(term)
                        for term in sorted(format_terms)]
        pattern = re.compile("|".join(alternatives), re.IGNORECASE)
        if not pattern.search(scope):
            return True
        return self.score(pattern.sub(" ", query), [pattern.sub(" ", scope)])[0] >= -3.7

    def _trim_distant_candidates(self, query, accepted, full_scores):
        best = full_scores[accepted[0]["id"]]
        if best < 3.0:
            return accepted
        leading = [item for item in accepted if best - full_scores[item["id"]] < 3.0]
        if len(leading) == len(accepted):
            return accepted

        questions = [part.strip() for part in re.findall(r"[^。！!?？]+[?？]", query) if len(part.strip()) >= 5]
        if len(questions) < 2:
            return leading
        if len(questions) > 3:
            return accepted
        # A smaller overall score can still answer a different question in
        # the same turn. Keep it when that question has independent support.
        tails = accepted[len(leading):]
        texts = [item["text"] for item in accepted]
        supported = set()
        for question in questions:
            scores = self.score(question, texts)
            reference = max(scores[:len(leading)])
            supported.update(item["id"] for item, score in zip(tails, scores[len(leading):])
                             if score >= -2.1 and score - reference >= 0.8)
        return leading + [item for item in tails if item["id"] in supported]

    def select(self, query: str, dense: list, lexical: list[dict], limit: int,
               format_terms: set[str]) -> list[dict]:
        ranked = sorted(dense, key=lambda pair: pair[1], reverse=True)
        similarity = {item["id"]: score for item, score in ranked}
        pool = {item["id"]: item for item in lexical[:2]}
        for item, _ in ranked:
            if len(pool) == self.pool_size:
                break
            pool.setdefault(item["id"], item)
        candidates = list(pool.values())
        if not candidates:
            return []

        scores = self.score(query, [item["text"] for item in candidates])
        shortlisted = [(item, score) for item, score in zip(candidates, scores) if score >= -4.4]
        shortlisted.sort(key=lambda pair: pair[1], reverse=True)
        if not shortlisted:
            return []
        shortlisted = shortlisted[:3]
        runner_up = sorted(scores, reverse=True)[1] if len(scores) > 1 else -math.inf
        lexical_ids = {item["id"] for item in lexical}
        scopes = [self.scope_boundary.split(item["text"], maxsplit=1)[0].rstrip(" ，：:")
                  for item, _ in shortlisted]
        parts = [part.strip() for part in self.clauses.split(query) if len(part.strip()) >= 5]

        accepted = []
        fallback = None
        for index, ((item, full), scope) in enumerate(zip(shortlisted, scopes)):
            dense_score = similarity.get(item["id"], 0)
            has_scope = scope != item["text"]
            semantic_only = item["id"] not in lexical_ids
            strong = full >= -2.1 and dense_score >= 0.57
            # Scope inference is only useful when it can change this decision.
            can_fallback = (index == 0 and semantic_only and has_scope and dense_score >= 0.48
                            and full >= -3.8 and full - runner_up >= 2.0)
            paraphrase = False
            if not strong and has_scope and (full >= -2.1 or can_fallback):
                topical = self.score(query, [scope])[0]
                strong = full >= -2.1 and topical >= -2.48
                paraphrase = can_fallback and topical >= -3.7
            supported_clause = (
                not strong and index == 0 and has_scope and len(parts) > 1
                and dense_score >= 0.48 and full - runner_up >= 0.8
                and self.score(parts[0], [scope])[0] >= -4.15
            )
            if not (strong or supported_clause or paraphrase):
                continue
            if semantic_only and not self._scope_without_format_matches(query, scope, format_terms):
                continue
            if strong or supported_clause:
                accepted.append(item)
            else:
                fallback = item
        if not accepted and fallback is not None:
            accepted.append(fallback)
        if len(accepted) > 1:
            accepted = [accepted[0], *(item for item in accepted[1:] if item["id"] in lexical_ids)]
            full_scores = {item["id"]: score for item, score in shortlisted}
            accepted = self._trim_distant_candidates(query, accepted, full_scores)
        return [{**item, "match": "local-semantic"} if item["id"] not in lexical_ids else item
                for item in accepted[:limit]]


_WORD = re.compile(r"[a-z0-9]+", re.IGNORECASE | re.ASCII)
_HAN = re.compile(r"[\u3400-\u9fff]")
_COMMON = frozenset("""
a about am an and any are as at be been being by can could did do does for from
give had has have he her here hers him his how i if in into is it its me might
my of on or our out please said say she should some tell than that the their
them then there these they this those through to up us was we were what when
where which who why will with would you your remember mentioned know
""".split())


_EVIDENCE_TOKEN = re.compile(r"[\u3400-\u9fff]+|[^\W_]+")
_EVIDENCE_CHAR_BUDGET = 960


def _evidence_tokens(text: str):
    for match in _EVIDENCE_TOKEN.finditer(text):
        word = match.group()
        if _HAN.fullmatch(word[0]) and len(word) > 1:
            for i in range(len(word) - 1):
                yield word[i:i+2], match.start()+i, match.start()+i+2
        else:
            yield word.casefold(), match.start(), match.end()


@dataclass
class PassageEvidence:
    record: dict
    score: float
    coverage: float
    focus: str
    excerpt: str


def _best_span(tokens, weights, min_matches=2):
    matches = [(term, start, end, i) for i, (term, start, end) in enumerate(tokens) if term in weights]
    best_weight, best_span = 0.0, None
    window_tokens = 24
    for offset, (_, start, _, i) in enumerate(matches):
        distinct = set()
        for term, _, end, j in matches[offset:offset + window_tokens]:
            if j - i >= window_tokens:
                break
            distinct.add(term)
            weight = sum(weights[w] for w in distinct)
            if len(distinct) >= min_matches and weight > best_weight:
                best_weight, best_span = weight, (start, end)
    return best_span, best_weight


def _excerpt(text, span, width):
    start = max(0, min(span[0] - width // 3, len(text) - width))
    return text[start:start + width]


def passage_candidates(query: str, items: list[dict], limit: int, format_terms=frozenset(), *,
                       broad: bool = False, independent: bool = False, supplement: bool = False,
                       shown: tuple[str, ...] = ()) -> list[PassageEvidence]:
    """Rank independently supported evidence windows without needing an embedding cache."""
    if limit < 1:
        return []
    terms = {word for word, _, _ in _evidence_tokens(query)} - _COMMON - format_terms
    min_matches = 1 if supplement else 2
    if len(terms) < min_matches:
        return []
    passages = []
    frequencies = Counter()
    for item in items:
        text = item["text"]
        if not independent and len(text) < 96:
            continue
        tokens = list(_evidence_tokens(text))
        if not independent and len(tokens) < 32:
            continue
        counts = Counter(word for word, _, _ in tokens if word in terms)
        passages.append((item, tokens, counts))
        frequencies.update(counts.keys())
    size = len(passages)
    if not size:
        return []
    avg = sum(len(tokens) for _, tokens, _ in passages) / size
    anchors = {term for term, count in frequencies.items() if broad or count <= max(2, size * 0.25)}
    idf = {term: math.log1p((size - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
           for term in sorted(terms)}
    total = sum(idf.values())
    ranked = []
    for item, tokens, counts in passages:
        if len(counts) < min_matches or not anchors.intersection(counts):
            continue
        span, weight = _best_span(tokens, idf, min_matches)
        if span is None:
            continue
        # Compute coverage and relevance from the same local range. Unrelated
        # mentions spread across a long record should not add support.
        local_terms = {word for word, start, end in tokens if start >= span[0] and end <= span[1]}
        if not anchors.intersection(local_terms):
            continue
        norm = 1.2 * (0.25 + 0.75 * len(tokens) / avg)
        score = sum(idf[term] * 2.2 * counts[term] / (counts[term] + norm)
                    for term in local_terms if term in idf)
        text = item["text"]
        # Keep the anchor near the beginning of a compact pair. Shifting the
        # window left to fill it at the end of a source can hide the match when
        # the cross-encoder applies its token limit, especially for Han text.
        focus_start = max(0, span[0] - 28)
        focus = text[focus_start:focus_start + 192] if independent else _excerpt(text, span, 440)
        if shown and any(focus.strip() in earlier for earlier in shown):
            continue
        coverage = weight / total if len(local_terms.intersection(idf)) >= 2 else 0.0
        ranked.append(PassageEvidence(item, score, coverage, focus, _excerpt(text, span, _EVIDENCE_CHAR_BUDGET)))
    ranked.sort(key=lambda entry: entry.score, reverse=True)
    if supplement:
        unique = {}
        for entry in ranked:
            unique.setdefault(entry.focus.strip(), entry)
        ranked = list(unique.values())
    return ranked[:limit]


_FACET_SPLIT = re.compile(r"[?？；;]+|\s+(?:and|or)\s+(?=(?:what|which|when|how|where|who)\b)", re.I)
_ENGLISH_PREFACE = re.compile(r"^([^,:?]+)[,:]\s*(?=(?:what|which|when|how|where|who)\b)", re.I)
_COLLECTION_REQUEST = re.compile(r"\bhow many\b(?:\s+(?:times|different))?|\blist\s+all\b|一共|总共|哪几次", re.I)


def _evidence_requests(query):
    if len(query) > 500:
        return [], (), False
    scope = tuple(dict.fromkeys(re.findall(r"《([^》]+)》", query)))
    if len(scope) > 1:
        scope = ()
    preface = _ENGLISH_PREFACE.match(query)
    if preface:
        scope = tuple(word.casefold() for word in re.findall(r"\b[A-Z][\w-]+", preface[1])
                      if word.casefold() not in _COMMON)
        query = query[preface.end():]
    parts = [part.strip() for part in _FACET_SPLIT.split(query) if part.strip()]
    if parts:
        parts[0] = parts[0].rsplit("。", 1)[-1].strip()
    if 2 <= len(parts) <= 3 and all(len({w for w, _, _ in _evidence_tokens(part)} - _COMMON) >= 2
                                    for part in parts):
        return parts, scope, False
    if framing := _COLLECTION_REQUEST.search(query):
        return [query[:framing.start()] + query[framing.end():]], scope, True
    return [], (), False


def _independently_supported(reranker, question, candidates, *, semantic_priority=False):
    scores = reranker.score(question, [hit.focus for hit in candidates])
    approved = [(hit, score) for hit, score in zip(candidates, scores, strict=True)
                if score >= 0 or (score >= -2.1 and hit.coverage >= 0.25)]
    if semantic_priority:
        approved.sort(key=lambda pair: (pair[1], pair[0].score), reverse=True)
    else:
        approved.sort(key=lambda pair: (pair[1] >= 0, pair[0].score, pair[1]), reverse=True)
    return [hit for hit, _ in approved]


def _source_passages(hits):
    groups = {}
    for hit in hits:
        groups.setdefault(hit.record["id"], []).append(hit)
    results = []
    for selected in groups.values():
        record = selected[0].record
        original = record["text"]
        starts = {hit.focus: original.index(hit.focus) for hit in selected}
        spans = sorted((start, start + len(focus)) for focus, start in starts.items())
        merged = []
        for start, end in spans:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        row = {**record, "match": "passage-evidence"}
        if len(merged) > 1:
            row["recall_excerpts"] = [original[start:end] for start, end in merged]
        elif len(selected) > 1:
            start, end = merged[0]
            row["recall_excerpt"] = original[start:end]
        elif len(selected[0].excerpt) < len(original):
            row["recall_excerpt"] = selected[0].excerpt
        results.append(row)
    return results


def retrieve_independent_passages(reranker, query, items, limit, format_terms):
    """Use original spans from independently supported question parts or repeated events."""
    questions, scope, collection = _evidence_requests(query)
    if not questions or limit < 2:
        return []
    scope = tuple(x.casefold() for x in scope)
    scoped = [row for row in items if all(x in row["text"].casefold() for x in scope)] if scope else items
    candidates_by_question = [
        passage_candidates(question, scoped, min(limit, 6) if collection else 2,
                           format_terms, broad=bool(scope) or collection, independent=True)
        for question in questions
    ]
    if any(not candidates for candidates in candidates_by_question):
        return []
    hits = []
    for question, candidates in zip(questions, candidates_by_question, strict=True):
        supported = _independently_supported(reranker, question, candidates)
        if not supported:
            return []
        hits.extend(supported if collection else supported[:1])
    if collection:
        different_sources = {}
        for hit in hits:
            source = tuple(hit.record.get("source_ids") or (hit.record["id"],))
            different_sources.setdefault(source, hit)
        if len(different_sources) < 2:
            return []
        hits = list(different_sources.values())
    results = _source_passages(hits)
    return results if len(results) <= limit else []


def passage_matches(query: str, items: list[dict], limit: int) -> list[dict]:
    """Return independently strong passage matches without a semantic model."""
    return [hit.record for hit in passage_candidates(query, items, max(1, limit * 2))
            if hit.coverage >= 0.5][:limit]


def rank_passage_evidence(reranker, query: str, candidates: list[PassageEvidence], limit: int) -> list[dict]:
    if not candidates:
        return []
    scores = reranker.score(query, [hit.focus for hit in candidates])
    accepted = []
    for hit, score in zip(candidates, scores, strict=True):
        # Sparse support and positive semantic relevance are two usable signals.
        # A secondary lexical hit needs confirmation from the text window itself.
        if hit.coverage >= 0.5 or (hit.coverage >= 0.25 and score >= -2.1) or score >= 0.0:
            accepted.append((hit, score))
    accepted.sort(key=lambda pair: (pair[1] >= -2.1, pair[0].score), reverse=True)
    return [{**hit.record, "recall_excerpt": hit.excerpt} if len(hit.excerpt) < len(hit.record["text"])
             else hit.record for hit, _ in accepted[:limit]]


_SCOPE_PHRASE = re.compile(
    r"\b([A-Z][A-Za-z0-9]{2,}(?:[ \t]+[A-Z][A-Za-z0-9]{2,})*)"
    r"[ \t]+([a-z][a-z0-9]{2,})[ \t]+([a-z][a-z0-9]{2,})\b"
)


_TITLE_SCOPE = re.compile(
    r"\b[A-Z][a-z0-9]{2,}(?:[ \t]+[A-Z][a-z0-9]{2,}){2,}\b"
)


def _named_scopes(text: str) -> set[tuple[str, str, str]]:
    scopes = set()
    phrases = [match.groups() for match in _SCOPE_PHRASE.finditer(text)]
    for match in _TITLE_SCOPE.finditer(text):
        *names, first, second = match.group().split()
        phrases.append((" ".join(names), first, second))
    for raw_name, first, second in phrases:
        first, second = first.lower(), second.lower()
        if first in _COMMON or second in _COMMON:
            continue
        names = raw_name.lower().split()
        while names and names[0] in _COMMON:
            names.pop(0)
        if names:
            scopes.add((" ".join(names), first, second))
    return scopes


def _without_competing_scopes(query: str, candidates: list[dict]) -> list[dict]:
    """Suppress explicit sibling scopes once the requested scope is present."""
    if not query or not candidates:
        return candidates
    query_words = _WORD.findall(query.lower())
    padded_query = " " + " ".join(query_words) + " "
    scopes = [_named_scopes(item["text"]) for item in candidates]
    requested = {(name, first, second) for group in scopes for name, first, second in group
                 if f" {name} {first} {second} " in padded_query}
    if not requested:
        return candidates
    requested_topics = {(first, second) for _, first, second in requested}
    query_terms = set(query_words)
    requested_names = {name for name, _, _ in requested}
    result = []
    for item, group in zip(candidates, scopes, strict=True):
        conflicting = any((first, second) in requested_topics and not set(name.split()) <= query_terms
                          for name, first, second in group)
        if conflicting:
            padded_text = " " + " ".join(_WORD.findall(item["text"].lower())) + " "
            if not any(f" {name} " in padded_text for name in requested_names):
                continue
        result.append(item)
    return result


def merge_passage_matches(reranked: list[dict], passages: list[dict], limit: int, *,
                          query: str = "") -> list[dict]:
    """Keep high-confidence sparse evidence and merge it within the result budget."""
    if limit < 1:
        return []
    candidates = [*passages[:2], *reranked, *passages[2:]]
    # Sparse passage matches establish the request's scope before excluding siblings.
    if passages and query:
        candidates = _without_competing_scopes(query, candidates)
    results = {}
    for item in candidates:
        results.setdefault(item["id"], item)
        if len(results) == limit:
            break
    return list(results.values())
