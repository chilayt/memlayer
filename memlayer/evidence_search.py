"""Experimental passage-level retrieval over source records that are already visible."""

from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from functools import cached_property
import math
import re
from threading import Lock
import unicodedata

from evidence_calendar import DAY, REPORTED, calendar_header, passage_day, specific_day


WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_]+")
HAN = re.compile(r"[\u3400-\u9fff]")
BOUNDARY = re.compile(r"(?<=[.!?。！？；])\s*|\n+")
IDENTIFIER = re.compile(r"\b[a-z][a-z0-9]*(?:[-_][a-z0-9]+)*[-_]\d+[a-z0-9]*\b", re.IGNORECASE)
EVENT_SET = re.compile(r"\b(?:how many|which (?:ones|events|times)|list (?:all|every)|each|both)\b"
                       r"|一共|共有|各次|哪几次|分别|每次|多少次|几次|逐次", re.IGNORECASE)
SPEAKER = re.compile(r"^(?P<name>[^\W\d_][\w.-]{0,23}(?: [^\W\d_][\w.-]{0,23})?)(?::[ \t]+|：[ \t]*)",
                     re.MULTILINE)
STATEMENT = re.compile(r"[^.!?。！？\r\n]+[.!?。！？]?")
CLAUSE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[。！？；])|[\r\n]+")
SECOND_PERSON = re.compile(r"\b(?:you|your|yours|yourself)\b|你|您", re.IGNORECASE)
SELF_POSSESSION = re.compile(r"\b(?:my|mine|our|ours)\b|我的|我们的", re.IGNORECASE)
GREETING = re.compile(r"^\s*(?:hey|hi|hello|thanks|thank you)\b|^\s*(?:你好|嗨|谢谢)", re.IGNORECASE)
ADDRESS_BOUNDARY = re.compile(r"[,，]")
EVENT_REFERENCE = re.compile(
    r"\b(?:during|with|at the|in the|at that|in that)\s+(.+?)(?=\b(?:besides|other than|except|during|after|before|at the|in the)\b|[?.!]|$)",
    re.IGNORECASE,
)
HAN_EVENT_REFERENCE = re.compile(r"(?:在|于)([^，。！？；\n]{2,30}?)(?:期间|过程中|当时)")
COMMON = frozenset("""
a about am an and any are as at be been being but by can could did do does for from had has have he her here hers him
his how i if in into is it its me might my of on or our out please said say she should some tell than that the their them
then there these they this those through to up us was we were what when where which who why will with would you your
remember mentioned know information date assistant user something
""".split())


def terms(text):
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for term in WORDS.findall(normalized):
        if len(term) > 1 and "\u3400" <= term[0] <= "\u9fff":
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
        if end - begin <= 270:
            spans.append((begin, end))
            continue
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

    @cached_property
    def calendar_views(self):
        references = {}
        views = []
        for passage in self.passages:
            body = passage.focus
            reference = None
            if body.startswith("Date: "):
                header, sep, tail = body.partition("\n")
                if sep:
                    if passage.record not in references:
                        references[passage.record] = specific_day(header[6:])
                    reference, body = references[passage.record], tail
            views.append((reference, passage_day(body, reference)))
        return tuple(views)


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


def event_reference(query):
    """Extract an explicit event description when the query has a single clear modifier."""
    matches = (HAN_EVENT_REFERENCE if HAN.search(query) else EVENT_REFERENCE).findall(query)
    if len(matches) != 1:
        return frozenset()
    description = matches[0]
    if re.search(r"\b(?:or|and then)\b|或者|或是", description, re.IGNORECASE):
        return frozenset()
    cues = evidence_cues(description)
    return cues if 2 <= len(cues) <= 12 else frozenset()


def named_subject(query, originals):
    """Detect an unambiguous named speaker in already retrieved transcript lines."""
    query = query.casefold()
    query_words = " " + " ".join(WORDS.findall(query)) + " "
    speakers = {match["name"].casefold() for original in originals for match in SPEAKER.finditer(original)}
    speakers.difference_update({"date", "user", "assistant"})
    named = {name for name in speakers if (name in query if HAN.search(name)
             else " " + " ".join(WORDS.findall(name)) + " " in query_words)}
    return named.pop() if len(named) == 1 else None


def statement_cues(quote, subject, event_cues=frozenset()):
    """Use the speaker label to bind actual claims to a named subject."""
    if quote.startswith("Date: ") and "\n" in quote:
        quote = quote.partition("\n")[2]
    speaker = SPEAKER.match(quote)
    body = quote[speaker.end():] if speaker else quote
    if not speaker or subject is None:
        if not event_cues:
            return evidence_cues(body)
        matching = set()
        for match in STATEMENT.finditer(body):
            assertion = match.group()
            if assertion.endswith(("?", "？")):
                continue
            cues = evidence_cues(assertion)
            if event_cues <= cues:
                matching.update(cues)
        return matching
    own_claim = speaker["name"].casefold() == subject
    explicit_mention = re.compile(re.escape(subject) if HAN.search(subject) else rf"(?<!\w){re.escape(subject)}(?!\w)",
                                  re.IGNORECASE)
    assertions = []
    for match in STATEMENT.finditer(body):
        text = match.group()
        if text.endswith(("?", "？")):
            continue
        if not own_claim:
            greeting = GREETING.match(text)
            if greeting:
                address = ADDRESS_BOUNDARY.split(text[greeting.end():].lstrip(" ,，"), maxsplit=1)
                text = address[1] if len(address) == 2 else ""
            if not explicit_mention.search(text):
                continue
        elif SECOND_PERSON.search(text) and not SELF_POSSESSION.search(text):
            continue
        if event_cues and not event_cues <= evidence_cues(text):
            continue
        assertions.append(text)
    cues = evidence_cues("\n".join(assertions))
    if own_claim and cues:
        cues.update(evidence_cues(subject))
    return cues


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
    query = rankings[0][0]
    event_cues = frozenset() if multiple_fields else event_reference(query)
    identifiers = {match.group().casefold() for match in IDENTIFIER.finditer(query)}
    subject = None
    subject_cues = set()
    checked_subject = False

    options = []
    for route, (query, ranked, shortlist) in enumerate(routes):
        wanted = evidence_cues(query)
        if len(wanted) < 2:
            continue
        active = visible.keys() & shortlist
        if not multiple_fields:
            active &= primary_records
        considered = Counter()
        minimum = 2 if multiple_fields else 3
        for rank, number in enumerate(ranked):
            if not active:
                break
            passage = passages[number]
            record = passage.record
            if record not in active:
                continue
            considered[record] += 1
            if considered[record] == 6:
                active.remove(record)
            original = records[record]["text"]
            span = excerpt_span(passage, original, with_context=False)
            if span is None:
                continue
            start, end, _ = span
            if end - start + 20 > remaining or any(left < end and start < right for left, right in visible[record]):
                continue
            quote = original[start:end]
            if identifiers:
                mentioned = {match.group().casefold() for match in IDENTIFIER.finditer(quote)}
                if mentioned and not mentioned & identifiers:
                    continue
            signals = (statement_cues(quote, subject, event_cues) if checked_subject or event_cues
                       else evidence_cues(quote))
            support = wanted & signals
            if len(support) < minimum:
                continue
            if record not in cues:
                earlier = [original[left:right] for left, right in visible[record]]
                cues[record] = evidence_cues("\n".join(earlier))
                quotes[record].update(" ".join(text.casefold().split()) for text in earlier)
            shared = len(support & cues[record])
            new = support - cues[record] - subject_cues
            repeated_event = collection and shared >= 3
            fills_gap = bool(new) and (multiple_fields or shared >= 2)
            if not (fills_gap or repeated_event):
                continue
            if not checked_subject:
                subject = named_subject(rankings[0][0], (records[r]["text"][a:b] for r, a, b in packed))
                subject_cues = evidence_cues(subject) if subject is not None else set()
                checked_subject = True
                support &= statement_cues(quote, subject, event_cues)
                shared = len(support & cues[record])
                repeated_event = collection and shared >= 3
                if not (repeated_event or (support - cues[record] - subject_cues and (multiple_fields or shared >= 2))):
                    continue
            if len(support - subject_cues) < 2 or len(support) < minimum:
                continue
            options.append((rank, record, start, end, support, repeated_event, route,
                            " ".join(quote.casefold().split())))

    # Prefer new support, then stronger overlap with the request and the original rank.
    options.sort(key=lambda entry: (not bool(entry[4] - cues[entry[1]] - subject_cues), -len(entry[4]), entry[0]))
    served = set()
    added = 0
    for _, record, start, end, support, repeated_event, route, quote in options:
        cost = end - start + 20
        if ((multiple_fields and route in served) or cost > remaining or len(visible[record]) >= 4
                or any(quote in shown for shown in quotes[record])
                or any(left < end and start < right for left, right in visible[record])
                or not (repeated_event or support - cues[record] - subject_cues)):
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


def rank_for_day(queries, prepared, ranked_routes):
    """Promote event-dated hits when they also carry the requested topic."""
    day = specific_day(queries[0]) if queries else None
    if day is None:
        return ranked_routes, frozenset()
    reporting = bool(REPORTED.search(queries[0]))
    views = prepared.calendar_views
    dates = [view[0] if reporting else view[1] for view in views]
    exact = {number for number, value in enumerate(dates) if value == day}
    if not exact:
        return ranked_routes, frozenset()

    aligned = set()
    routed = []
    for query, ranked in zip(queries, ranked_routes, strict=True):
        wanted = evidence_cues(DAY.sub(" ", query))
        matching = []
        for number in ranked:
            if number not in exact:
                continue
            reference, body = calendar_header(prepared.passages[number].focus)
            speaker = SPEAKER.match(body)
            if speaker:
                body = body[speaker.end():]
            for claim in CLAUSE_BREAK.split(body):
                if (not claim.endswith(("?", "？")) and (reporting or passage_day(claim, reference) == day)
                        and len(wanted & evidence_cues(DAY.sub(" ", claim))) >= 2):
                    matching.append(number)
                    break
        if not matching:
            routed.append(ranked)
            continue
        selected = set(matching)
        aligned.update(selected)
        retained = [number for number in ranked if number not in selected and (reporting or dates[number] in (None, day))]
        routed.append(matching + retained)
    return routed, aligned


def candidate_passages(records, queries, budget=7500, *, prepared=None):
    """Keep a bounded union of evidence hits from passage and parent text searches."""
    if prepared is None:
        prepared = EvidenceIndex(records)
    passages = prepared.passages
    routes, rankings = [], []
    queries = tuple(queries)
    ranked_routes, aligned = rank_for_day(queries, prepared, [prepared.local.rank(query) for query in queries])
    for query, ranked in zip(queries, ranked_routes, strict=True):
        local = unique_records(ranked, passages, 16)
        full_records = prepared.full.rank(query)[:16]
        pending = set(full_records)
        by_record = {}
        for number in ranked:
            if not pending:
                break
            record = passages[number].record
            if record in pending:
                by_record[record] = number
                pending.remove(record)
        full = [by_record[record] for record in full_records if record in by_record]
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
            span = excerpt_span(passage, records[record]["text"], with_context=number not in aligned)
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
