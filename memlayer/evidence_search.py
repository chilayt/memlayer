"""Experimental passage-level retrieval over source records that are already visible."""

from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
import math
import re
from threading import Lock
import unicodedata


WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_]+")
HAN = re.compile(r"[\u3400-\u9fff]")
BOUNDARY = re.compile(r"(?<=[.!?。！？；])\s*|\n+")
IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*[-_]\d+[a-z0-9]*\b", re.IGNORECASE)
EVENT_SET = re.compile(r"\b(?:how many|which (?:ones|events|times)|list (?:all|every)|each|both)\b"
                       r"|一共|共有|各次|哪几次|分别|每次|多少次|几次|逐次", re.IGNORECASE)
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
    focus_start: int
    context_start: int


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
            focus, context = text[start:end], text[left:right]
            yield Passage(number, prefix + focus.strip(), prefix + context.strip(),
                          start + len(focus) - len(focus.lstrip()), left + len(context) - len(context.lstrip()))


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


class EvidenceIndex:
    """Prepared lexical indexes for an ordered snapshot of originals."""

    def __init__(self, records):
        self.passages = tuple(build_passages(records))
        self.local = SparseIndex(passage.focus for passage in self.passages)
        self.full = SparseIndex(row["text"] for row in records)


class EvidenceIndexCache:
    """Keep a small set of exact scoped snapshots for one bridge process."""

    def __init__(self, max_entries=4, max_characters=1_000_000):
        self._max_entries = max_entries
        self._max_characters = max_characters
        self._entries = OrderedDict()
        self._characters = 0
        self._generation = 0
        self._lock = Lock()

    def generation(self):
        with self._lock:
            return self._generation

    def get(self, project, subject, records, generation):
        size = sum(len(row["text"]) for row in records)
        if not records or size > self._max_characters:
            return EvidenceIndex(records)
        key = (project, subject, tuple((row["id"], row["text"]) for row in records))
        with self._lock:
            entry = self._entries.get(key) if generation == self._generation else None
            if entry is not None:
                self._entries.move_to_end(key)
                return entry[0]

        # Build outside the cache lock so warm searches can continue.
        prepared = EvidenceIndex(records)
        with self._lock:
            if generation != self._generation:
                return prepared
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry[0]
            while (len(self._entries) >= self._max_entries
                   or self._characters + size > self._max_characters):
                _, (_, removed) = self._entries.popitem(last=False)
                self._characters -= removed
            self._entries[key] = prepared, size
            self._characters += size
        return prepared

    def clear(self, _fact_id=None):
        # Also used as the store's callback when a fact is closed.
        with self._lock:
            self._entries.clear()
            self._characters = 0
            self._generation += 1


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


def excerpt_span(passage, original, *, with_context=True):
    text, start = passage.focus, passage.focus_start
    if with_context and len(text) < 180 and len(passage.context) <= 520:
        text, start = passage.context, passage.context_start
    framed_length = len(text)
    if not original.startswith(text, start) and text.startswith("Date: "):
        if original.startswith(text):
            start = 0
        else:
            text = text.partition("\n")[2]
    if text and original.startswith(text, start):
        return start, start + len(text), framed_length
    return None


def evidence_cues(text):
    return {term for term in terms(IDENTIFIER.sub(" ", text)) if len(term) > 1 and not term.isdecimal()}


def complementary_spans(records, passages, rankings, packed, remaining):
    """Spend spare budget on disjoint lines that support uncovered cues or repeated events."""
    if remaining <= 20 or not packed:
        return
    visible = defaultdict(list)
    quotes = defaultdict(set)
    for record, start, end in packed:
        visible[record].append((start, end))
    cues = {}
    multiple_fields = len(rankings) > 1
    collection = bool(EVENT_SET.search(rankings[0][0]))
    # Unstructured questions have a weaker indication of what a second hit must prove.
    # Prefer the strongest retained records, while explicit facets each keep their own routing.
    primary_records = set(list(visible)[:4])
    routes = rankings[1:] if multiple_fields else rankings

    options = []
    for route, (query, ranked, shortlist) in enumerate(routes):
        wanted = evidence_cues(query)
        if len(wanted) < 2:
            continue
        active = visible.keys() & shortlist
        if not multiple_fields:
            active &= primary_records
        considered = Counter()
        for rank, number in enumerate(ranked):
            passage = passages[number]
            record = passage.record
            if record not in active or considered[record] >= 6:
                continue
            considered[record] += 1
            original = records[record]["text"]
            span = excerpt_span(passage, original, with_context=False)
            if span is None:
                continue
            start, end, _ = span
            if end - start + 20 > remaining or any(left < end and start < right for left, right in visible[record]):
                continue
            quote = original[start:end]
            support = wanted & evidence_cues(quote)
            if len(support) < (2 if multiple_fields else 3):
                continue
            if record not in cues:
                earlier = [original[left:right] for left, right in visible[record]]
                cues[record] = evidence_cues("\n".join(earlier))
                quotes[record].update(" ".join(text.casefold().split()) for text in earlier)
            shared = len(support & cues[record])
            new = support - cues[record]
            repeated_event = collection and shared >= 3
            fills_gap = bool(new) and (multiple_fields or shared >= 2)
            if fills_gap or repeated_event:
                options.append((rank, record, start, end, support, repeated_event, route,
                                " ".join(quote.casefold().split())))

    # Prefer new support, then stronger overlap with the request and the original rank.
    options.sort(key=lambda entry: (not bool(entry[4] - cues[entry[1]]), -len(entry[4]), entry[0]))
    served = set()
    added = 0
    for _, record, start, end, support, repeated_event, route, quote in options:
        cost = end - start + 20
        if ((multiple_fields and route in served) or cost > remaining or len(visible[record]) >= 4
                or any(quote in shown for shown in quotes[record])
                or any(left < end and start < right for left, right in visible[record])
                or not (repeated_event or support - cues[record])):
            continue
        yield record, start, end
        visible[record].append((start, end))
        quotes[record].add(quote)
        cues[record].update(support)
        served.add(route)
        remaining -= cost
        added += 1
        if added >= (len(routes) if multiple_fields else 2 if collection else 1) or remaining <= 20:
            return


def candidate_passages(records, queries, budget=7500, *, prepared=None):
    """Keep a bounded union of evidence hits from passage and parent text searches."""
    if prepared is None:
        prepared = EvidenceIndex(records)
    passages = prepared.passages
    routes, rankings = [], []
    for query in queries:
        ranked = prepared.local.rank(query)
        local = unique_records(ranked, passages, 16)
        by_record = {}
        for number in ranked:
            by_record.setdefault(passages[number].record, number)
        full = [by_record[record] for record in prepared.full.rank(query)[:16] if record in by_record]
        routes.extend((local, full))
        rankings.append((query, ranked, {passages[number].record for number in (*local, *full)}))

    sent, deferred = [], []
    shown, per_record = set(), Counter()
    used = 0
    for depth in range(max(map(len, routes), default=0)):
        for route in routes:
            if depth >= len(route):
                continue
            number = route[depth]
            passage = passages[number]
            if number in shown:
                continue
            record = passage.record
            span = excerpt_span(passage, records[record]["text"])
            if span is None:
                continue
            start, end, framed_length = span
            if per_record[record] >= 2:
                deferred.append((record, start, end))
            elif used + framed_length + 20 <= budget:
                used += end - start + 20
                shown.add(number)
                per_record[record] += 1
                sent.append((record, start, end))

    # Lock in every source that fit on the first pass. Merge only overlapping
    # original intervals so the excerpt retains their exact text and ordering.
    first, merged = {}, set()
    packed = []
    for record, start, end in sent:
        previous = first.setdefault(record, len(packed))
        if previous < len(packed):
            _, left, right = packed[previous]
            if left < end and start < right:
                used -= min(end, right) - max(start, left) + 20
                start, end = min(start, left), max(end, right)
                packed[previous] = (record, start, end)
                merged.add(record)
                continue
        packed.append((record, start, end))
    # A merged record regains one slot. Use it only for independent evidence
    # from that same record, leaving all other original sources in place.
    for record, start, end in deferred:
        if record not in merged:
            continue
        _, left, right = packed[first[record]]
        if left < end and start < right:
            continue
        cost = end - start + 20
        if used + cost <= budget:
            packed.append((record, start, end))
            merged.remove(record)
            used += cost
    packed.extend(complementary_spans(records, passages, rankings, packed, budget - used))
    return [(record, records[record]["text"][start:end]) for record, start, end in packed]
