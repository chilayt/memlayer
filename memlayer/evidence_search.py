"""Experimental passage-level retrieval over source records that are already visible."""

from collections import Counter, defaultdict
from dataclasses import dataclass
import math
import re
import unicodedata


WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_]+")
HAN = re.compile(r"[\u3400-\u9fff]")
BOUNDARY = re.compile(r"(?<=[.!?。！？；])\s*|\n+")
COMMON = frozenset("""
a about am an and any are as at be been being but by can could did do does for from had has have he her here hers him
his how i if in into is it its me might my of on or our out please said say she should some tell than that the their them
then there these they this those through to up us was we were what when where which who why will with would you your
remember mentioned know information date assistant user something
""".split())


def terms(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for term in WORDS.findall(normalized):
        if HAN.fullmatch(term[0]) and len(term) > 1:
            yield from (term[i:i+2] for i in range(len(term) - 1))
        elif term not in COMMON:
            yield term


@dataclass(frozen=True)
class Passage:
    record: int
    focus: str
    context: str


def split_spans(text, start=0):
    """Treat line breaks as passage boundaries and keep short sentences together."""
    spans = []
    for match in re.finditer(r"[^\n]+", text[start:]):
        begin, end = start + match.start(), start + match.end()
        piece = match.group()
        cap = 270 if len(HAN.findall(piece)) > len(piece) / 3 else 680
        while end - begin > cap:
            upper = begin + cap
            boundaries = [begin + point.end() for point in BOUNDARY.finditer(text[begin:upper])]
            boundary = next((point for point in reversed(boundaries) if point > begin + cap // 2), None)
            if boundary is None:
                space = text.rfind(" ", begin + cap // 2, upper)
                boundary = space + 1 if space >= 0 else upper
            spans.append((begin, boundary))
            begin = boundary
        if begin < end:
            spans.append((begin, end))
    return spans


def build_passages(records):
    for number, record in enumerate(records):
        text = record["text"]
        header, sep, _ = text.partition("\n")
        prefix = header + "\n" if sep and header.startswith("Date: ") else ""
        spans = split_spans(text, len(prefix))
        for i, (start, end) in enumerate(spans):
            if not text[start:end].strip():
                continue
            left = spans[i - 1][0] if i and end - spans[i - 1][0] <= 950 else start
            right = spans[i + 1][1] if i + 1 < len(spans) and spans[i + 1][1] - left <= 950 else end
            # Retrieve a compact statement, and retain nearby original context for reading.
            yield Passage(number, prefix + text[start:end].strip(), prefix + text[left:right].strip())


class SparseIndex:
    def __init__(self, texts):
        self.postings = defaultdict(list)
        self.length = []
        for number, text in enumerate(texts):
            counts = Counter(terms(text))
            self.length.append(sum(counts.values()))
            for term, n in counts.items():
                self.postings[term].append((number, n))
        count = len(self.length)
        typical = sum(self.length) / max(1, count)
        self.norm = [1.2 * (0.25 + 0.75 * n / max(1, typical)) for n in self.length]
        self.weights = {term: math.log1p((count - len(records) + 0.5) / (len(records) + 0.5))
                        for term, records in self.postings.items()}

    def rank(self, query):
        scores = defaultdict(float)
        for term in sorted(set(terms(query)) & self.weights.keys()):
            weight = self.weights[term]
            for number, frequency in self.postings[term]:
                scores[number] += weight * (2.2 * frequency / (frequency + self.norm[number]))
        return sorted(scores, key=scores.get, reverse=True)


def unique_records(passage_ids, passages, limit):
    if limit <= 0:
        return []
    chosen = {}
    for number in passage_ids:
        passage = passages[number]
        chosen.setdefault(passage.record, number)
        if len(chosen) >= limit:
            break
    return list(chosen.values())


def candidate_passages(records, queries, budget=7500):
    """Keep a bounded union of evidence hits from passage and parent text searches."""
    passages = list(build_passages(records))
    local = SparseIndex(passage.focus for passage in passages)
    full = SparseIndex(row["text"] for row in records)
    routes = []
    for query in queries:
        ranked = local.rank(query)
        routes.append(unique_records(ranked, passages, 16))
        by_record = {}
        for number in ranked:
            by_record.setdefault(passages[number].record, number)
        routes.append([by_record[record] for record in full.rank(query)[:16] if record in by_record])

    sent = []
    shown, per_record = set(), Counter()
    used = 0
    for depth in range(max(map(len, routes), default=0)):
        for route in routes:
            if depth >= len(route):
                continue
            number = route[depth]
            passage = passages[number]
            if number in shown or per_record[passage.record] >= 2:
                continue
            text = passage.focus
            if len(text) < 180 and len(passage.context) <= 520:
                text = passage.context
            if used + len(text) + 20 > budget:
                continue
            original = records[passage.record]["text"]
            if text not in original:
                # When a distant passage has a separate date header, keep the exact original excerpt.
                text = text.partition("\n")[2]
            if not text or text not in original:
                continue
            used += len(text) + 20
            shown.add(number)
            per_record[passage.record] += 1
            sent.append((passage.record, text))
    return sent
