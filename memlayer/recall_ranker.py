"""Offline lexical recall: strict separation of search normalization from fact identity
(never using casefold, NFKC, punctuation stripping, or whitespace collapsing to fold distinct
facts; preserving provenance/source traceability), low-overlap single-attribute & weak-field
multi-subtask protection, lazy long-record span caching, and incremental append-only indexing.

Pure Python, zero external dependencies, zero task-type keyword whitelists.
"""
from __future__ import annotations

from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
import math
import re
from threading import Lock
import unicodedata

from evidence_search import split_spans

HAN_RUN = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f\U00030000-\U000323af]+)")
_WORD_RUN_RE = re.compile(r"[^\W]+")
FORMAT_TERMS = frozenset(
    "标题 章名 章节 场景 片段 段落 格式 前缀 开头 结尾 内容 示例 输出 给出 只写 一行 单行 "
    "title heading chapter scene format prefix output example".split()
)

# Purely grammatical Chinese particles, pronouns, and deictic glue characters.
_ZH_GLUE_CHARS = frozenset(
    "的得地了着过吗呢吧啊呀哦嘛之其所把被让给向往从于跟都很太更最就才又再还已曾"
    "我你您他她它咱这那哪谁什怎某该此个些"
)

# Extra ultra-generic Chinese verbs/auxiliaries excluded ONLY from rare-char paraphrase rescue.
_ZH_SKIP_EXCLUDE_CHARS = _ZH_GLUE_CHARS | frozenset(
    "是有无没不能可要会应须需请帮问说看查写做用按为以和与或及并但而若如"
    "一二两三四五六七八九十百千万几多少每各本同"
)

# Purely functional Chinese discourse/modal/connector words (zero domain words).
_ZH_STOP_WORDS = frozenset(
    "我们 你们 他们 她们 它们 自己 可以 能够 应该 需要 想要 希望 请问 帮我 帮忙 一下 一起 "
    "已经 正在 还是 或者 以及 还有 同时 另外 但是 不过 虽然 因为 所以 如果 假如 关于 对于 "
    "按照 根据 通过 进行 使用 采用 作为 成为 觉得 认为 知道 记得 提到 告诉 什么 怎么 怎样 "
    "为什么 哪些 是否 这个 那个 这里 那里 本次 这次 此次 分别 看看 查查 问问".split()
)

_EN_COMMON = frozenset(
    "a about am an and any are as at be been being but by can could did do does for from "
    "give had has have he her here hers him his how i if in into is it its me might my of "
    "on or our out please said say she should some tell than that the their them then there "
    "these they this those through to up us was we were what when where which who why will "
    "with would you your remember mentioned know information something".split()
)

_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"[A-Za-z]{2,12}[-_][0-9]{1,}[A-Za-z0-9_-]*"
    r"|[A-Za-z][-_][0-9]{2,}[A-Za-z0-9_-]*"
    r"|[A-Za-z]{1,12}[0-9]{2,}[A-Za-z0-9_-]*"
    r")(?![A-Za-z0-9_-])"
)
_TITLE_RE = re.compile(r"《([^》]{1,48})》")
_FENCE_RE = re.compile(r"(?ms)^[ \t]*(?:```|~~~)[^\n]*\n.*?^[ \t]*(?:```|~~~)[ \t]*$")
_IGNORED_REF_RE = re.compile(
    r"(?:参考资料|背景材料|附注|示例资料|附件材料)\s*[（(][^）)\n]{1,24}"
    r"(?:忽略|与本题无关|不适用|不作为依据)[^）)\n]{0,16}[）)][：:]?[\s\S]*$"
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[，。！？；、\r\n,;!?.]+|"
    r"(?<=[\u3400-\u9fff])(?:以及|还有|并且|同时|另外|外加)(?=[\u3400-\u9fff])|"
    r"(?<=[\u3400-\u9fff]{2})(?<!不)(?:再|然后|最后|并说明|并告知)(?=[\u3400-\u9fff]{2})(?!次|说|见|度|三)|"
    r"\s+(?:and|or|plus|以及|还有)\s+",
    re.IGNORECASE,
)
_NEG_SPAN_RE = re.compile(
    r"(?:(?:本次|这次|此次|本轮|现在|暂时|先|这里)?(?:"
    r"不要|不用|不按|不套用|不采用|不执行|不沿用|不必|无需|免去|取消|撤回|排除|忽略|跳过|"
    r"别用|别按|勿用|勿按|不看|不查|不涉及|不再使用|暂停使用|不限|而非|而不是|"
    r"\b(?:instead\s+of|without|except|exclude|excluding|ignore|ignoring|skip|do\s+not\s+use|don't\s+use)\b"
    r"))\s*([^，。！？；、\r\n,;!?]+)",
    re.IGNORECASE,
)
_POST_NEG_RE = re.compile(
    r"([^，。！？；、\r\n,;!?]{2,20}?)(?:先不用|不用了|暂不用|不再用|先不按|先不走|先取消|这次不用)"
)
_REWRITE_HINT_RE = re.compile(
    r"(?:改为|改用|改成|调整为|更新为|变更为|修订为|以最新|最终确定|最终改为|撤销原|取代原|"
    r"\b(?:revised\s+to|updated\s+to|changed\s+to|replaced\s+by|final\s+decision)\b)",
    re.IGNORECASE,
)
_COORD_HE_RE = re.compile(r"([\u3400-\u9fff]{2,})[和与及]([\u3400-\u9fff]{2,})")

LONG_RECORD_THRESHOLD = 360
SHORTLIST_CAP = 32
MAX_INCREMENTAL_DELTA = 16


def normalize_search(text: str) -> str:
    """Search-only normalization (NFKC + casefold). NEVER used for fact identity or deduplication."""
    if text.isascii():
        return text.lower()
    if unicodedata.is_normalized("NFKC", text):
        return text.casefold()
    return unicodedata.normalize("NFKC", text).casefold()


def is_han(char: str) -> bool:
    return "\u3400" <= char <= "\u9fff" or "\U00020000" <= char <= "\U000323af"


def is_han_bigram(term: str) -> bool:
    return len(term) == 2 and is_han(term[0]) and is_han(term[1])


def is_substantive_term(term: str) -> bool:
    if not term or term in FORMAT_TERMS or term in _ZH_STOP_WORDS or term in _EN_COMMON:
        return False
    if is_han_bigram(term):
        return term[0] not in _ZH_GLUE_CHARS and term[1] not in _ZH_GLUE_CHARS
    if len(term) == 1 and is_han(term):
        return term not in _ZH_GLUE_CHARS
    return any(ch.isalnum() for ch in term)


def is_strong_non_han_term(term: str) -> bool:
    """Non-Han word/token meaningful enough to indicate topical match (excludes bare 1-digit numbers)."""
    if is_han_bigram(term) or (len(term) == 1 and is_han(term)):
        return False
    if len(term) == 1 and term.isdigit():
        return False
    return any(ch.isalnum() for ch in term)


_FORMAT_HAN_RE = re.compile(
    "|".join(sorted((t for t in FORMAT_TERMS if any(is_han(c) for c in t)), key=len, reverse=True))
)


def atomic_terms(normalized: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    parts = HAN_RUN.split(normalized)
    for seq in parts[1::2]:
        n = len(seq)
        if n == 1:
            counts[seq] += 1
        else:
            for i in range(n - 1):
                counts[seq[i:i + 2]] += 1
    for part in parts[::2]:
        if not part:
            continue
        for word in _WORD_RUN_RE.findall(part):
            if word.strip("_"):
                counts[word] += 1
    return counts


def _fast_doc_terms(normalized: str) -> tuple[dict[str, int], int]:
    """Fast C-regex lexical term counter used during index construction and lazy span caching."""
    counts: dict[str, int] = {}
    total = 0
    parts = HAN_RUN.split(normalized)
    for seq in parts[1::2]:
        n = len(seq)
        if n == 1:
            counts[seq] = counts.get(seq, 0) + 1
            total += 1
        else:
            for i in range(n - 1):
                bg = seq[i:i + 2]
                counts[bg] = counts.get(bg, 0) + 1
            total += n - 1
    for part in parts[::2]:
        if not part:
            continue
        for word in _WORD_RUN_RE.findall(part):
            if word.strip("_"):
                counts[word] = counts.get(word, 0) + 1
                total += 1
    return counts, total


def han_content_chars_clean(normalized: str) -> set[str]:
    cleaned = _FORMAT_HAN_RE.sub(" ", normalized)
    chars: set[str] = set()
    for seq in HAN_RUN.split(cleaned)[1::2]:
        for ch in seq:
            if ch not in _ZH_SKIP_EXCLUDE_CHARS:
                chars.add(ch)
    return chars


def extract_codes(text: str) -> frozenset[str]:
    if not any("0" <= c <= "9" for c in text):
        return frozenset()
    norm_text = text if text.isascii() else unicodedata.normalize("NFKC", text)
    return frozenset(m.group().casefold() for m in _CODE_RE.finditer(norm_text))


def _code_prefix(code: str) -> str:
    m = re.match(r"[a-z]+", code.casefold())
    return m.group() if m else ""


def extract_titles(text: str) -> frozenset[str]:
    if "《" not in text:
        return frozenset()
    return frozenset(normalize_search(m.group(1)).strip() for m in _TITLE_RE.finditer(text) if m.group(1).strip())


def strict_fact_identity(item: dict) -> tuple:
    """Strict fact identity key completely decoupled from search normalization.

    Never applies casefold, NFKC, punctuation stripping, or whitespace collapsing.
    Requires exact raw text equality AND identical scope, validity interval, perspective,
    tags, and provenance (source_ids) so deduplication can NEVER collapse distinct notation
    or erase source traceability.
    """
    raw_text = item.get("text", "")
    sources = tuple(sorted(item.get("source_ids") or ()))
    tags = tuple(sorted(item.get("tags") or ()))
    return (
        raw_text,
        item.get("project"),
        item.get("subject"),
        item.get("perspective", "self"),
        item.get("valid_from"),
        item.get("valid_to"),
        tags,
        sources,
    )


def _compute_long_spans(raw_text: str) -> list[tuple[int, int, int, int, str, dict[str, int], int, bool]]:
    """Pre-split a long record into derived span entries (no raw text copy stored)."""
    spans = split_spans(raw_text, 0)
    out: list[tuple[int, int, int, int, str, dict[str, int], int, bool]] = []
    for start, end in spans:
        chunk = raw_text[start:end]
        seg = chunk.strip()
        if not seg:
            continue
        real_start = start + len(chunk) - len(chunk.lstrip())
        real_end = real_start + len(seg)
        sn = normalize_search(seg)
        stc, slen = _fast_doc_terms(sn)
        is_rw = bool(_REWRITE_HINT_RE.search(seg))
        out.append((start, end, real_start, real_end, sn, stc, slen, is_rw))
    return out


class LexicalIndex:
    """Lightweight derived inverted index for one immutable scoped snapshot (no raw text cached).

    Builds ONLY lexical postings on construction/extension; char-level paraphrase postings,
    long-record span stats, code extraction, and title extraction are computed lazily ONLY
    when a query actually needs them. Reuses unchanged posting lists on append.
    """

    __slots__ = (
        "n_docs", "postings", "df",
        "doc_len", "total_len", "short_total_len", "short_count", "doc_is_long",
        "id_to_doc_i",
        "_char_postings", "_char_df", "_char_lock",
        "_long_spans",
    )

    def __init__(self, items: list[dict], *, _empty: bool = False):
        self.n_docs = 0
        self.postings: dict[str, list[tuple[int, int]]] = {}
        self.df: dict[str, int] = {}
        self.doc_len: list[int] = []
        self.total_len = 0
        self.short_total_len = 0
        self.short_count = 0
        self.doc_is_long: list[bool] = []
        self.id_to_doc_i: dict[str, int] = {}
        self._char_postings: dict[str, list[int]] | None = None
        self._char_df: dict[str, int] | None = None
        self._char_lock = Lock()
        self._long_spans: dict[int, list[tuple[int, int, int, int, str, dict[str, int], int, bool]]] = {}
        if not _empty and items:
            self._append_docs(items, copy_lists=False)

    def _append_docs(self, new_items: list[dict], *, copy_lists: bool) -> None:
        copied_terms: set[str] = set()
        postings = self.postings
        df = self.df
        start_idx = self.n_docs

        for offset, item in enumerate(new_items):
            idx = start_idx + offset
            fid = item.get("id")
            if fid is not None:
                self.id_to_doc_i[fid] = idx
            raw_text = item["text"]
            tn = normalize_search(raw_text)
            tc, dlen = _fast_doc_terms(tn)
            self.doc_len.append(dlen)
            self.total_len += dlen
            is_long = len(raw_text) > LONG_RECORD_THRESHOLD
            self.doc_is_long.append(is_long)
            if not is_long:
                self.short_total_len += dlen
                self.short_count += 1

            for term, tf in tc.items():
                plist = postings.get(term)
                if plist is None:
                    postings[term] = [(idx, tf)]
                    df[term] = 1
                else:
                    if copy_lists and term not in copied_terms:
                        plist = list(plist)
                        postings[term] = plist
                        copied_terms.add(term)
                    plist.append((idx, tf))
                    df[term] = df[term] + 1

        self.n_docs = start_idx + len(new_items)

    def get_long_spans(self, doc_i: int, raw_text: str) -> list[tuple[int, int, int, int, str, dict[str, int], int, bool]]:
        cached = self._long_spans.get(doc_i)
        if cached is None:
            cached = _compute_long_spans(raw_text)
            self._long_spans[doc_i] = cached
        return cached

    def ensure_char_index(self, items: list[dict]) -> tuple[dict[str, list[int]], dict[str, int]]:
        """Build character postings only for queries that need them."""
        # Concurrent bridge readers share this snapshot. Publish the completed
        # index exactly once, without holding the store or global cache lock.
        with self._char_lock:
            if self._char_postings is None:
                cpost: dict[str, list[int]] = {}
                for idx, item in enumerate(items):
                    tn = normalize_search(item["text"])
                    chars = {ch for seq in HAN_RUN.split(tn)[1::2] for ch in seq
                             if ch not in _ZH_SKIP_EXCLUDE_CHARS}
                    for ch in chars:
                        cpost.setdefault(ch, []).append(idx)
                self._char_df = {ch: len(ids) for ch, ids in cpost.items()}
                self._char_postings = cpost
            assert self._char_df is not None
            return self._char_postings, self._char_df

    @classmethod
    def extend(cls, base: "LexicalIndex", appended_items: list[dict]) -> "LexicalIndex":
        """Create an extended snapshot reusing untouched posting lists and lazy span stats."""
        child = cls([], _empty=True)
        child.n_docs = base.n_docs
        child.postings = dict(base.postings)
        child.df = dict(base.df)
        child.doc_len = list(base.doc_len)
        child.total_len = base.total_len
        child.short_total_len = base.short_total_len
        child.short_count = base.short_count
        child.doc_is_long = list(base.doc_is_long)
        child.id_to_doc_i = dict(base.id_to_doc_i)
        child._long_spans = dict(base._long_spans)
        child._char_postings = None
        child._char_df = None
        child._append_docs(appended_items, copy_lists=True)
        return child

    @property
    def avg_len(self) -> float:
        return self.total_len / max(1, self.n_docs)

    @property
    def avg_short_len(self) -> float:
        return (self.short_total_len / self.short_count) if self.short_count else self.avg_len

    def bm25_norm(self, doc_i: int) -> float:
        return 1.2 * (0.25 + 0.75 * self.doc_len[doc_i] / max(1.0, self.avg_len))

    def term_idf(self, term: str) -> float:
        """Corpus-size-smoothed IDF so tiny stores (2-5 docs) keep the same f=1/f=2 weighting as 12-doc stores."""
        f = self.df.get(term, 0)
        eff_n = max(self.n_docs, 12)
        return math.log(1.0 + (eff_n - min(f, eff_n) + 0.5) / (f + 0.5))

    def is_background(self, term: str) -> bool:
        """Mark corpus-wide boilerplate ONLY in stores with >=6 docs and freq >=5 & df/N >= 0.65."""
        if self.n_docs < 6:
            return False
        freq = self.df.get(term, 0)
        return freq >= 5 and (freq / self.n_docs) >= 0.65


class LexicalIndexCache:
    """Scoped, bounded, generation-checked LRU cache supporting safe append-only incremental reuse."""

    def __init__(self, max_entries: int = 4, max_characters: int = 1_000_000):
        self._max_entries = max_entries
        self._max_characters = max_characters
        self._entries: OrderedDict = OrderedDict()  # scope -> (snap, index, size)
        self._characters = 0
        self._generation = 0
        self._lock = Lock()

    def generation(self) -> int:
        with self._lock:
            return self._generation

    def get(self, scope: tuple, items: list[dict], generation: int) -> LexicalIndex:
        size = sum(len(row["text"]) for row in items)
        if not items or size > self._max_characters:
            return LexicalIndex(items)
        snap = tuple((row["id"], row["text"]) for row in items)

        base_index: LexicalIndex | None = None
        append_offset = 0
        with self._lock:
            if generation == self._generation and scope in self._entries:
                old_snap, old_idx, _ = self._entries[scope]
                if old_snap == snap:
                    self._entries.move_to_end(scope)
                    return old_idx
                delta = len(snap) - len(old_snap)
                if 0 < delta <= MAX_INCREMENTAL_DELTA and snap[:len(old_snap)] == old_snap:
                    base_index = old_idx
                    append_offset = len(old_snap)

        if base_index is not None:
            prepared = LexicalIndex.extend(base_index, items[append_offset:])
        else:
            prepared = LexicalIndex(items)

        with self._lock:
            if generation != self._generation:
                return prepared
            existing = self._entries.get(scope)
            if existing is not None:
                if existing[0] == snap:
                    self._entries.move_to_end(scope)
                    return existing[1]
                self._characters -= existing[2]
                del self._entries[scope]
            while (len(self._entries) >= self._max_entries
                   or self._characters + size > self._max_characters):
                _, (_, _, removed) = self._entries.popitem(last=False)
                self._characters -= removed
            self._entries[scope] = (snap, prepared, size)
            self._characters += size
        return prepared

    def clear(self, _fact_id=None) -> None:
        with self._lock:
            self._entries.clear()
            self._characters = 0
            self._generation += 1


def _strip_ignored_material(query: str) -> str:
    cleaned = _IGNORED_REF_RE.sub("", query).strip()
    if cleaned:
        query = cleaned
    unfenced = _FENCE_RE.sub(" ", query).strip()
    if unfenced and any(ch.isalnum() for ch in unfenced):
        query = unfenced
    return query


def _split_clauses(text: str) -> list[str]:
    raw_parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(text) if p and p.strip()]
    out: list[str] = []
    for part in raw_parts:
        m = _COORD_HE_RE.fullmatch(part)
        if m:
            left, right = m.group(1), m.group(2)
            l_sub = {t for t in atomic_terms(normalize_search(left)) if is_substantive_term(t)}
            r_sub = {t for t in atomic_terms(normalize_search(right)) if is_substantive_term(t)}
            if l_sub and r_sub:
                out.extend((left, right))
                continue
        expanded = False
        if len(part) >= 6:
            for sep in ("和", "与", "及"):
                if part.count(sep) == 1:
                    left, right = part.split(sep, 1)
                    l_sub = {t for t in atomic_terms(normalize_search(left)) if is_substantive_term(t)}
                    r_sub = {t for t in atomic_terms(normalize_search(right)) if is_substantive_term(t)}
                    if l_sub and r_sub and len(left) >= 2 and len(right) >= 2:
                        out.extend((left.strip(), right.strip()))
                        expanded = True
                        break
        if not expanded:
            out.append(part)
    return out


def _han_runs(normalized: str) -> list[str]:
    return [seq for seq in HAN_RUN.split(normalized)[1::2] if len(seq) >= 3]


def _has_3char_han_overlap(query_runs: list[str], item_norm: str, active_terms: set[str]) -> bool:
    for run in query_runs:
        for i in range(len(run) - 2):
            tri = run[i:i + 3]
            if tri[0] in _ZH_GLUE_CHARS or tri[2] in _ZH_GLUE_CHARS:
                continue
            if tri[:2] not in active_terms or tri[1:] not in active_terms:
                continue
            if tri in item_norm:
                return True
    return False


def _has_compact_rare_char_window(item_norm: str, rare_chars: set[str], max_span: int = 12) -> tuple[bool, int]:
    if len(rare_chars) < 2:
        return False, 0
    cleaned = _FORMAT_HAN_RE.sub(" ", item_norm)
    positions: list[tuple[int, str]] = []
    for pos, ch in enumerate(cleaned):
        if ch in rare_chars:
            positions.append((pos, ch))
    if len(positions) < 2:
        return False, 0
    best_distinct = 0
    left = 0
    window_counts: Counter[str] = Counter()
    for right in range(len(positions)):
        rpos, rch = positions[right]
        window_counts[rch] += 1
        while rpos - positions[left][0] > max_span:
            lch = positions[left][1]
            window_counts[lch] -= 1
            if window_counts[lch] == 0:
                del window_counts[lch]
            left += 1
        if len(window_counts) > best_distinct:
            best_distinct = len(window_counts)
    return best_distinct >= 2, best_distinct


@dataclass
class QueryPlan:
    raw_norm: str
    positive_norm: str
    positive_clause_raws: list[str]
    positive_clause_norms: list[str]
    positive_clauses: list[set[str]]
    positive_clause_codes: list[frozenset[str]]
    positive_clause_titles: list[frozenset[str]]
    positive_all_terms: set[str]
    positive_sub_terms: set[str]
    excluded_terms: set[str]
    query_codes: frozenset[str]
    query_titles: frozenset[str]
    positive_han_runs: list[str]
    identifier: str | None


def analyze_query(query: str, normalized: str, identifier: str | None) -> QueryPlan:
    if identifier is not None:
        id_terms = set(atomic_terms(identifier))
        code_set = frozenset({identifier.casefold()})
        return QueryPlan(
            raw_norm=normalized,
            positive_norm=identifier,
            positive_clause_raws=[identifier],
            positive_clause_norms=[identifier],
            positive_clauses=[id_terms],
            positive_clause_codes=[code_set],
            positive_clause_titles=[frozenset()],
            positive_all_terms=id_terms,
            positive_sub_terms=id_terms,
            excluded_terms=set(),
            query_codes=code_set,
            query_titles=frozenset(),
            positive_han_runs=[],
            identifier=identifier,
        )

    cleaned = _strip_ignored_material(query.strip())
    raw_clauses = _split_clauses(cleaned)
    pos_chunks: list[str] = []
    neg_chunks: list[str] = []

    for clause in raw_clauses:
        post_m = _POST_NEG_RE.fullmatch(clause.strip())
        if post_m:
            neg_chunks.append(post_m.group(1).strip())
            continue
        matches = list(_NEG_SPAN_RE.finditer(clause))
        if not matches:
            pos_chunks.append(clause)
            continue
        cursor = 0
        for m in matches:
            before = clause[cursor:m.start()].strip()
            if before:
                pos_chunks.append(before)
            neg_chunks.append(m.group(1).strip())
            cursor = m.end()
        after = clause[cursor:].strip()
        if after:
            pos_chunks.append(after)

    pos_clause_raws: list[str] = []
    pos_clause_norms: list[str] = []
    pos_clause_terms: list[set[str]] = []
    pos_clause_codes: list[frozenset[str]] = []
    pos_clause_titles: list[frozenset[str]] = []
    pos_all: set[str] = set()
    pos_sub: set[str] = set()
    for chunk in pos_chunks:
        cnorm = normalize_search(chunk)
        cterms = set(atomic_terms(cnorm))
        csub = {t for t in cterms if is_substantive_term(t)}
        if csub:
            pos_clause_raws.append(chunk)
            pos_clause_norms.append(cnorm)
            pos_clause_terms.append(csub)
            pos_clause_codes.append(extract_codes(chunk))
            pos_clause_titles.append(extract_titles(chunk))
        pos_all.update(cterms)
        pos_sub.update(csub)

    neg_sub: set[str] = set()
    for chunk in neg_chunks:
        cnorm = normalize_search(chunk)
        neg_sub.update(t for t in atomic_terms(cnorm) if is_substantive_term(t))

    if not pos_sub:
        pos_text = cleaned
        pos_norm = normalize_search(pos_text)
        pos_all = set(atomic_terms(pos_norm))
        pos_sub = {t for t in pos_all if is_substantive_term(t)}
        pos_clause_raws = []
        pos_clause_norms = []
        pos_clause_terms = []
        pos_clause_codes = []
        pos_clause_titles = []
        for chunk in raw_clauses:
            cnorm = normalize_search(chunk)
            sub = {t for t in atomic_terms(cnorm) if is_substantive_term(t)}
            if sub:
                pos_clause_raws.append(chunk)
                pos_clause_norms.append(cnorm)
                pos_clause_terms.append(sub)
                pos_clause_codes.append(extract_codes(chunk))
                pos_clause_titles.append(extract_titles(chunk))
        if not pos_clause_terms:
            pos_clause_raws = [pos_text]
            pos_clause_norms = [pos_norm]
            pos_clause_terms = [pos_sub if pos_sub else pos_all]
            pos_clause_codes = [extract_codes(pos_text)]
            pos_clause_titles = [extract_titles(pos_text)]
        net_excluded: set[str] = set()
    else:
        pos_text = " ".join(pos_chunks)
        pos_norm = normalize_search(pos_text)
        net_excluded = neg_sub - pos_sub

    return QueryPlan(
        raw_norm=normalize_search(cleaned),
        positive_norm=pos_norm,
        positive_clause_raws=pos_clause_raws or [pos_text],
        positive_clause_norms=pos_clause_norms or [pos_norm],
        positive_clauses=pos_clause_terms or ([pos_sub] if pos_sub else [pos_all]),
        positive_clause_codes=pos_clause_codes or [extract_codes(pos_text)],
        positive_clause_titles=pos_clause_titles or [extract_titles(pos_text)],
        positive_all_terms=pos_all,
        positive_sub_terms=pos_sub,
        excluded_terms=net_excluded,
        query_codes=extract_codes(pos_text),
        query_titles=extract_titles(pos_text),
        positive_han_runs=_han_runs(pos_norm),
        identifier=None,
    )


def _score_long_record_local(
    idx: LexicalIndex,
    doc_i: int,
    raw_text: str,
    active_terms: set[str],
    secondary_terms: set[str],
    active_clauses: list[tuple[set[str], float, str, frozenset[str], frozenset[str]]],
    idf_map: dict[str, float],
    avg_short_len: float,
) -> tuple[set[str], list[float], float, str]:
    """Score a long record (>360 chars) using lazily cached derived span stats."""
    cached_spans = idx.get_long_spans(doc_i, raw_text)
    if not cached_spans:
        tn = normalize_search(raw_text)
        tc, dlen = _fast_doc_terms(tn)
        matched = active_terms & tc.keys()
        norm_f = 1.2 * (0.25 + 0.75 * dlen / max(1.0, avg_short_len))
        bm25 = sum(idf_map[t] * (2.2 * tc[t] / (tc[t] + norm_f)) for t in matched)
        ccovs = [sum(idf_map[t] for t in (ct & matched)) / max(1e-9, cw) for ct, cw, _, _, _ in active_clauses]
        return matched, ccovs, bm25, tn

    best_span_score = -1.0
    best_span_data = (set(), [0.0] * len(active_clauses), 0.0, "")
    per_clause_best: list[tuple[float, int, set[str], float, str]] = [
        (0.0, -1, set(), 0.0, "") for _ in active_clauses
    ]

    for s_idx, (_, _, _, _, sn, stc, slen, _) in enumerate(cached_spans):
        matched = active_terms & stc.keys()
        if not matched:
            continue
        norm_f = 1.2 * (0.25 + 0.75 * slen / max(1.0, avg_short_len))
        bm25 = sum(idf_map[t] * (2.2 * stc[t] / (stc[t] + norm_f)) for t in matched)
        if secondary_terms:
            for t in (secondary_terms & stc.keys()):
                bm25 += 0.20 * idf_map[t] * (2.2 * stc[t] / (stc[t] + norm_f))
        ccovs = []
        for c_idx, (ct, cw, _, _, _) in enumerate(active_clauses):
            cm = ct & matched
            cov = sum(idf_map[t] for t in cm) / max(1e-9, cw) if cm else 0.0
            ccovs.append(cov)
            if cov > per_clause_best[c_idx][0]:
                per_clause_best[c_idx] = (cov, s_idx, matched, bm25, sn)
        if bm25 > best_span_score:
            best_span_score = bm25
            best_span_data = (matched, ccovs, bm25, sn)

    if best_span_score < 0:
        return set(), [0.0] * len(active_clauses), 0.0, ""

    matched_union = set(best_span_data[0])
    ccovs_final = list(best_span_data[1])
    bm25_final = best_span_data[2]
    local_norm_joined = best_span_data[3]
    if len(active_clauses) > 1:
        extra_span = None
        extra_gain = 0.0
        for c_idx, (cov, s_idx, sm, sbm25, sn) in enumerate(per_clause_best):
            if s_idx >= 0 and cov >= 0.30 and cov > ccovs_final[c_idx] + 0.15:
                gain = (cov - ccovs_final[c_idx]) * active_clauses[c_idx][1]
                if gain > extra_gain:
                    extra_gain = gain
                    extra_span = (c_idx, cov, sm, sbm25, sn)
        if extra_span is not None:
            c_idx, cov, sm, sbm25, sn = extra_span
            matched_union.update(sm)
            ccovs_final[c_idx] = cov
            bm25_final = max(bm25_final, bm25_final + 0.5 * sbm25)
            local_norm_joined = local_norm_joined + "\n" + sn

    return matched_union, ccovs_final, bm25_final, local_norm_joined


def _is_strictly_identical_fact(cand: dict, selected: list[dict]) -> bool:
    """True ONLY when cand has byte-exact identical raw text AND identical scope, validity,
    perspective, tags, and provenance (source_ids) as an already-selected fact."""
    ckey = cand.get("_strict_id")
    if ckey is None:
        ckey = strict_fact_identity(cand["item"])
        cand["_strict_id"] = ckey
    for sel in selected:
        skey = sel.get("_strict_id")
        if skey is None:
            skey = strict_fact_identity(sel["item"])
            sel["_strict_id"] = skey
        if ckey == skey:
            return True
    return False


def _focused_excerpts_for_long_record(
    text: str,
    active_terms: set[str],
    idf: dict[str, float],
    *,
    cached_spans: list[tuple[int, int, int, int, str, dict[str, int], int, bool]] | None = None,
    max_chars: int = 2350,
) -> tuple[str | None, list[str] | None]:
    if len(text) <= 2400:
        return None, None
    spans_data = cached_spans if cached_spans is not None else _compute_long_spans(text)
    if not spans_data:
        return None, None

    scored = []
    n_spans = len(spans_data)
    for s_idx, (start, end, real_start, real_end, _, stc, _, is_rewrite) in enumerate(spans_data):
        matched = stc.keys() & active_terms
        if not matched and not is_rewrite:
            continue
        score = sum(idf.get(t, 1.0) for t in matched)
        scored.append((s_idx, real_start, real_end, real_end - real_start, matched, score, is_rewrite))

    if not scored:
        return None, None

    chosen = []
    covered: set[str] = set()
    used_chars = 0
    remaining = list(scored)
    while remaining and len(chosen) < 3:
        def gain(entry):
            s_idx, _, _, _, matched, base_s, is_rw = entry
            new_w = sum(idf.get(t, 1.0) for t in (matched - covered))
            rw_bonus = 2.0 if (chosen and is_rw and s_idx > chosen[0][0] and (matched or s_idx >= n_spans - 4)) else (0.35 if is_rw else 0.0)
            return (new_w + 0.25 * base_s + rw_bonus, base_s, s_idx)

        best = max(remaining, key=gain)
        remaining.remove(best)
        s_idx, start, end, seg_len, matched, base_s, is_rw = best
        if not chosen and not matched:
            continue
        if chosen and not (matched - covered) and not (is_rw and s_idx > chosen[0][0]):
            continue
        left_idx = max(0, s_idx - 1) if seg_len < 160 else s_idx
        right_idx = min(n_spans - 1, s_idx + 1) if seg_len < 260 else s_idx
        exp_start = spans_data[left_idx][0]
        exp_end = spans_data[right_idx][1]
        if exp_end - exp_start > 850:
            exp_start, exp_end = start, end
        excerpt = text[exp_start:exp_end].strip()
        if not excerpt or excerpt not in text:
            continue
        if any(exp_start < c_end and c_start < exp_end for c_start, c_end, _ in chosen):
            continue
        if used_chars + len(excerpt) + 12 > max_chars:
            continue
        chosen.append((exp_start, exp_end, excerpt))
        covered.update(matched)
        used_chars += len(excerpt) + 8

    if not chosen:
        return None, None
    chosen.sort(key=lambda item: item[0])
    parts = [part for _, _, part in chosen]
    if len(parts) == 1:
        return parts[0], None
    return None, parts


def attach_long_excerpts(
    items: list[dict],
    query: str,
    normalized: str,
    identifier: str | None,
    *,
    index: LexicalIndex | None = None,
) -> list[dict]:
    if not query or not any(len(it.get("text", "")) > 2400 for it in items):
        return items
    plan = analyze_query(query, normalized, identifier)
    active = plan.positive_sub_terms or plan.positive_all_terms
    idf = {t: 1.0 for t in active}
    out = []
    for row in items:
        if len(row.get("text", "")) > 2400 and "recall_excerpt" not in row and "recall_excerpts" not in row:
            c_spans = None
            if index is not None:
                doc_i = index.id_to_doc_i.get(row.get("id"))
                if doc_i is not None:
                    c_spans = index.get_long_spans(doc_i, row["text"])
            ex, exs = _focused_excerpts_for_long_record(row["text"], active, idf, cached_spans=c_spans)
            if exs:
                row = {**row, "recall_excerpts": exs}
            elif ex:
                row = {**row, "recall_excerpt": ex}
        out.append(row)
    return out


def _rank_core(
    items: list[dict],
    query: str,
    normalized: str,
    identifier: str | None,
    *,
    index: LexicalIndex | None = None,
    limit: int | None = None,
    trace: bool = False,
) -> tuple[list[tuple[float, str, dict]], dict | None]:
    if not query:
        out = [(0.0, it["recorded_at"], it) for it in reversed(items)]
        return out, ({"empty_query": True} if trace else None)
    if not items:
        return [], ({"empty_items": True} if trace else None)

    plan = analyze_query(query, normalized, identifier)
    if not plan.positive_all_terms:
        return [], ({"no_terms": True} if trace else None)

    idx = index if index is not None else LexicalIndex(items)
    n_docs = idx.n_docs

    # Fast bare-identifier path (100% compatible with exact identifier lookup tests).
    if plan.identifier is not None:
        id_term = plan.identifier
        plist = idx.postings.get(id_term, ())
        ranked = [(3.0, items[doc_i]["recorded_at"], items[doc_i]) for doc_i, _ in plist]
        ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return ranked, ({"identifier_fast_path": True, "hits": [r[2]["id"] for r in ranked]} if trace else None)

    non_bg_sub = {t for t in plan.positive_sub_terms if not idx.is_background(t)}
    using_specific_tier = bool(non_bg_sub)
    if non_bg_sub:
        active_terms = non_bg_sub
    elif plan.positive_sub_terms:
        active_terms = plan.positive_sub_terms
    else:
        active_terms = plan.positive_all_terms - FORMAT_TERMS

    idf_map = {t: idx.term_idf(t) for t in (plan.positive_all_terms | plan.excluded_terms)}
    total_active_idf = sum(idf_map[t] for t in active_terms)
    secondary_terms = plan.positive_all_terms - active_terms - FORMAT_TERMS

    active_clauses: list[tuple[set[str], float, str, frozenset[str], frozenset[str]]] = []
    for cnorm, csub, ccodes, ctitles in zip(
        plan.positive_clause_norms,
        plan.positive_clauses,
        plan.positive_clause_codes,
        plan.positive_clause_titles,
    ):
        cterms = (csub & active_terms) if active_terms else csub
        if not cterms:
            continue
        cweight = sum(idf_map[t] for t in cterms)
        if cweight <= 0:
            continue
        active_clauses.append((cterms, cweight, cnorm, ccodes, ctitles))
    if not active_clauses and active_terms and total_active_idf > 0:
        active_clauses = [(active_terms, total_active_idf, plan.positive_norm, plan.query_codes, plan.query_titles)]

    # ---------------- STAGE 1: Inverted-Index Broad Candidate Generation ----------------
    doc_bm25: dict[int, float] = defaultdict(float)
    doc_matched: dict[int, set[str]] = defaultdict(set)
    for term in active_terms:
        plist = idx.postings.get(term)
        if not plist:
            continue
        w = idf_map[term]
        for doc_i, tf in plist:
            doc_matched[doc_i].add(term)
            doc_bm25[doc_i] += w * (2.2 * tf / (tf + idx.bm25_norm(doc_i)))

    exact_fallback_docs: set[int] = set()
    if not active_terms or (
        plan.raw_norm and len(plan.raw_norm) <= 32
        and (not doc_bm25 or any(t not in idx.postings for t in active_terms))
    ):
        needle = plan.raw_norm
        for doc_i, item in enumerate(items):
            if needle and needle in normalize_search(item["text"]):
                exact_fallback_docs.add(doc_i)
                doc_bm25.setdefault(doc_i, 0.0)

    # Lazy compact rare-char paraphrase rescue ONLY for positive clauses with ZERO lexical hits.
    rescued_clause_map: dict[int, dict[int, float]] = defaultdict(dict)
    zero_hit_clauses = [
        (c_idx, cnorm) for c_idx, (cterms, _, cnorm, _, _) in enumerate(active_clauses)
        if not any(idx.postings.get(t) for t in cterms)
    ]
    if zero_hit_clauses:
        char_postings, char_df = idx.ensure_char_index(items)

        def is_rare_han_char(ch: str) -> bool:
            freq = char_df.get(ch, 0)
            if freq == 0:
                return False
            if n_docs >= 6:
                return (freq / n_docs) <= 0.30
            return freq <= max(1, n_docs - 1) if n_docs >= 3 else True

        for c_idx, cnorm in zero_hit_clauses:
            c_rare = {ch for ch in han_content_chars_clean(cnorm) if is_rare_han_char(ch)}
            if len(c_rare) < 2:
                continue
            char_hits: Counter[int] = Counter()
            for ch in c_rare:
                for doc_i in char_postings.get(ch, ()):
                    char_hits[doc_i] += 1
            top_rare = [(doc_i, cnt) for doc_i, cnt in char_hits.most_common(8)
                        if cnt >= 2 and (cnt / len(c_rare)) >= 0.40]
            for doc_i, _ in top_rare:
                ok_win, distinct_cnt = _has_compact_rare_char_window(
                    normalize_search(items[doc_i]["text"]), c_rare, max_span=12
                )
                if ok_win and (distinct_cnt / len(c_rare)) >= 0.40:
                    rescued_clause_map[doc_i][c_idx] = min(0.70, 0.50 * (distinct_cnt / len(c_rare)))
                    doc_bm25.setdefault(doc_i, 0.0)

    broad_doc_ids = set(doc_bm25.keys()) | exact_fallback_docs
    if not broad_doc_ids:
        return [], ({"stage1_broad": [], "query_rejected": True} if trace else None)

    if len(broad_doc_ids) <= SHORTLIST_CAP:
        shortlist_ids = list(broad_doc_ids)
    else:
        ordered_broad = sorted(broad_doc_ids, key=lambda d: (doc_bm25[d], items[d]["recorded_at"]), reverse=True)
        shortlist_set = set(ordered_broad[:SHORTLIST_CAP])
        for c_idx, (cterms, cw, _, _, _) in enumerate(active_clauses):
            clause_docs = sorted(
                (
                    (sum(idf_map[t] for t in (doc_matched.get(d, set()) & cterms)) / max(1e-9, cw)
                     + rescued_clause_map.get(d, {}).get(c_idx, 0.0), d)
                    for d in broad_doc_ids
                ),
                key=lambda x: x[0],
                reverse=True,
            )
            for cov, d in clause_docs[:2]:
                if cov > 0:
                    shortlist_set.add(d)
        shortlist_ids = list(shortlist_set)

    doc_sec_boost: dict[int, float] = defaultdict(float)
    if secondary_terms:
        short_set = set(shortlist_ids)
        for t in secondary_terms:
            plist = idx.postings.get(t)
            if not plist:
                continue
            w = 0.25 * idf_map[t]
            for doc_i, tf in plist:
                if doc_i in short_set:
                    doc_sec_boost[doc_i] += w * (2.2 * tf / (tf + idx.bm25_norm(doc_i)))

    doc_excl_idf: dict[int, float] = defaultdict(float)
    if plan.excluded_terms:
        short_set = set(shortlist_ids)
        for t in plan.excluded_terms:
            plist = idx.postings.get(t)
            if not plist:
                continue
            w = idf_map[t]
            for doc_i, _ in plist:
                if doc_i in short_set:
                    doc_excl_idf[doc_i] += w

    short_codes: dict[int, frozenset[str]] = {}
    short_titles: dict[int, frozenset[str]] = {}
    matched_q_titles: set[str] = set()
    if plan.query_codes:
        for doc_i in shortlist_ids:
            short_codes[doc_i] = extract_codes(items[doc_i]["text"])
    if plan.query_titles:
        for doc_i in shortlist_ids:
            ts = extract_titles(items[doc_i]["text"])
            short_titles[doc_i] = ts
            if ts & plan.query_titles:
                matched_q_titles.update(ts & plan.query_titles)

    # ---------------- STAGE 2: Clause-Scoped Filtering, Lazy Local-Window Scoring & Query Gate ----------------
    stage2_dropped: dict[str, str] = {}
    candidates = []

    for doc_i in shortlist_ids:
        item = items[doc_i]
        raw_text = item["text"]
        fid = item["id"]

        item_codes = short_codes.get(doc_i, frozenset())
        item_titles = short_titles.get(doc_i, frozenset())
        matched_code_anchor = bool(plan.query_codes and (item_codes & plan.query_codes))
        matched_title_anchor = bool(plan.query_titles and (item_titles & plan.query_titles))
        matched_anchor = matched_code_anchor or matched_title_anchor

        is_long = idx.doc_is_long[doc_i]
        if is_long and active_terms:
            matched_active, clause_covs, bm25, local_norm = _score_long_record_local(
                idx, doc_i, raw_text, active_terms, secondary_terms, active_clauses, idf_map, idx.avg_short_len
            )
            tnorm = local_norm if local_norm else normalize_search(raw_text)
        else:
            tnorm = normalize_search(raw_text)
            matched_active = set(doc_matched.get(doc_i, ()))
            bm25 = doc_bm25[doc_i] + doc_sec_boost.get(doc_i, 0.0)
            clause_covs = [
                sum(idf_map[t] for t in (ct & matched_active)) / max(1e-9, cw) if (ct & matched_active) else 0.0
                for ct, cw, _, _, _ in active_clauses
            ]

        rescued = rescued_clause_map.get(doc_i)
        if rescued:
            for c_idx, rcov in rescued.items():
                if rcov > clause_covs[c_idx]:
                    clause_covs[c_idx] = rcov
                    bm25 += 0.9 * rcov

        # Clause-scoped sibling-code check
        if plan.query_codes and item_codes and not matched_code_anchor:
            matched_clause_idxs = [ci for ci, cov in enumerate(clause_covs) if cov >= 0.12]
            if not matched_clause_idxs:
                matched_clause_idxs = list(range(len(active_clauses)))
            covers_code_free_clause = any(not active_clauses[ci][3] for ci in matched_clause_idxs)
            if not covers_code_free_clause:
                relevant_q_codes = set().union(*(active_clauses[ci][3] for ci in matched_clause_idxs))
                q_prefixes = {_code_prefix(c) for c in relevant_q_codes}
                if any(_code_prefix(c) in q_prefixes for c in item_codes):
                    stage2_dropped[fid] = "sibling_code_conflict"
                    continue

        # Clause-scoped title check (only when requested title matches at least one shortlist candidate)
        if plan.query_titles and item_titles and not matched_title_anchor and not matched_code_anchor and matched_q_titles:
            matched_clause_idxs = [ci for ci, cov in enumerate(clause_covs) if cov >= 0.12]
            if not matched_clause_idxs:
                matched_clause_idxs = list(range(len(active_clauses)))
            covers_title_free_clause = any(not active_clauses[ci][4] for ci in matched_clause_idxs)
            if not covers_title_free_clause:
                relevant_q_titles = set().union(*(active_clauses[ci][4] for ci in matched_clause_idxs))
                if relevant_q_titles & matched_q_titles:
                    stage2_dropped[fid] = "title_scope_conflict"
                    continue

        exact_raw = bool(plan.raw_norm and plan.raw_norm in tnorm)
        exact_pos = bool(len(plan.positive_norm) >= 2 and plan.positive_norm in tnorm)
        exact = exact_raw or exact_pos or (doc_i in exact_fallback_docs)

        matched_active_idf = sum(idf_map[t] for t in matched_active)
        total_cov = matched_active_idf / max(1e-9, total_active_idf) if active_terms else (1.0 if exact else 0.0)
        max_clause_cov = max(clause_covs, default=total_cov)

        if plan.excluded_terms and not exact:
            excl_idf = doc_excl_idf.get(doc_i, 0.0)
            if excl_idf > 0:
                eff_pos_idf = matched_active_idf + (0.8 * len(rescued) if rescued else 0.0)
                if eff_pos_idf <= 0 or (excl_idf > 1.25 * eff_pos_idf and max_clause_cov < 0.35):
                    stage2_dropped[fid] = "negated_or_overridden"
                    continue

        has_non_han = any(is_strong_non_han_term(t) for t in matched_active)
        has_3char_han = _has_3char_han_overlap(plan.positive_han_runs, tnorm, active_terms) if plan.positive_han_runs else False

        if not exact and not matched_anchor:
            if not matched_active and not rescued:
                stage2_dropped[fid] = "no_specific_match"
                continue
            if len(matched_active) == 1 and not has_non_han and not rescued:
                only_term = next(iter(matched_active))
                df_cnt = idx.df.get(only_term, 0)
                df_ratio = df_cnt / max(1, n_docs)
                if is_long and max_clause_cov < 0.26:
                    stage2_dropped[fid] = "long_doc_weak_single_bigram"
                    continue
                if n_docs >= 6 and df_cnt >= 5 and df_ratio >= 0.45 and max_clause_cov < 0.22:
                    stage2_dropped[fid] = "high_df_single_bigram"
                    continue
                if len(active_clauses) == 1 and max_clause_cov < 0.10 and total_cov < 0.10:
                    stage2_dropped[fid] = "single_clause_tiny_overlap"
                    continue

        score = bm25 + 1.3 * total_cov + 0.9 * max_clause_cov
        if exact:
            score += 3.0
        if matched_anchor:
            score += 2.0
        if has_3char_han:
            score += 0.35
        if len(active_clauses) > 1:
            strong_clauses = sum(1 for c in clause_covs if c >= 0.22)
            score += 0.55 * (strong_clauses / len(active_clauses))

        candidates.append({
            "doc_i": doc_i,
            "item": item,
            "is_long": is_long,
            "content_norm": tnorm,
            "score": score,
            "recorded_at": item["recorded_at"],
            "matched_active": matched_active,
            "rescued": bool(rescued),
            "clause_covs": clause_covs,
            "total_cov": total_cov,
            "max_clause_cov": max_clause_cov,
            "exact": exact,
            "matched_anchor": matched_anchor,
            "has_3char_han": has_3char_han,
            "has_non_han": has_non_han,
        })

    if not candidates:
        tinfo = {"stage1_broad": [items[d]["id"] for d in shortlist_ids], "stage2_dropped": stage2_dropped, "selected": []} if trace else None
        return [], tinfo

    candidates.sort(key=lambda c: (c["score"], c["recorded_at"], c["item"]["id"]), reverse=True)

    # Decision A (Query-Level Relevance Gate):
    # Protects low-surface-overlap single-attribute queries on short docs (distinctive rare term
    # or >=2 specific non-background terms) while keeping tighter density on long docs (>360 chars).
    def _cand_has_strong_query_evidence(c: dict) -> bool:
        if c["exact"] or c["matched_anchor"] or c["rescued"] or c["has_3char_han"] or c["has_non_han"]:
            return True
        m_cnt = len(c["matched_active"])
        if c["is_long"]:
            if m_cnt >= 3 and c["max_clause_cov"] >= 0.16:
                return True
            if m_cnt >= 2 and (c["max_clause_cov"] >= 0.22 or c["total_cov"] >= 0.18):
                return True
            return m_cnt == 1 and c["max_clause_cov"] >= 0.32
        if m_cnt >= 2:
            if c["max_clause_cov"] >= 0.10 or c["total_cov"] >= 0.08:
                return True
            if n_docs < 6 or any(idx.df.get(t, 0) <= 2 for t in c["matched_active"]):
                return True
            return False
        if m_cnt == 1:
            only_t = next(iter(c["matched_active"]))
            df_cnt = idx.df.get(only_t, 0)
            is_distinctive = (n_docs < 6) or (df_cnt <= 2) or ((df_cnt / max(1, n_docs)) <= 0.20)
            if is_distinctive and (c["max_clause_cov"] >= 0.16 or c["total_cov"] >= 0.14):
                return True
            return c["max_clause_cov"] >= 0.25 or c["total_cov"] >= 0.22
        return False

    if not any(_cand_has_strong_query_evidence(c) for c in candidates):
        tinfo = None
        if trace:
            tinfo = {
                "stage1_broad": [items[d]["id"] for d in shortlist_ids],
                "stage2_kept": [c["item"]["id"] for c in candidates],
                "stage2_dropped": {**stage2_dropped, **{c["item"]["id"]: "query_level_irrelevant_gate" for c in candidates}},
                "query_rejected": True,
                "stage3_skipped": {},
                "truncated_by_limit": [],
                "selected": [],
            }
        return [], tinfo

    cap = len(candidates) if limit is None else max(1, limit)
    # ---------------- STAGE 3: Strict-Identity-Only Dedup + Weak-Field Gap Protection ----------------
    selected = []
    stage3_skipped: dict[str, str] = {}
    truncated_by_limit: list[str] = []

    if cap == 1 or len(candidates) == 1:
        selected = candidates[:cap]
        truncated_by_limit = [c["item"]["id"] for c in candidates[cap:]]
    else:
        pool = list(candidates)
        covered_terms: set[str] = set()
        clause_best = [0.0] * len(active_clauses)
        top_score = pool[0]["score"]

        def accept(cand: dict) -> None:
            selected.append(cand)
            covered_terms.update(cand["matched_active"])
            for ci, cov in enumerate(cand["clause_covs"]):
                if cov > clause_best[ci]:
                    clause_best[ci] = cov

        # Pass 3A: always keep #1 candidate.
        accept(pool.pop(0))

        # Pass 3B: protect gap-filling evidence for EVERY uncovered or weakly-covered positive clause.
        if len(active_clauses) > 1:
            for c_idx in range(len(active_clauses)):
                if len(selected) >= cap or not pool:
                    break
                cur_best = clause_best[c_idx]
                if cur_best >= 0.40:
                    continue
                best_i = -1
                best_key = None
                for idx_p, cand in enumerate(pool):
                    cov = cand["clause_covs"][c_idx]
                    if cur_best == 0.0:
                        if cov <= 0.0:
                            continue
                    else:
                        if cov < 0.12 or cov <= cur_best + 0.06:
                            continue
                    if _is_strictly_identical_fact(cand, selected):
                        continue
                    key = (cov, cand["score"], cand["recorded_at"], cand["item"]["id"])
                    if best_key is None or key > best_key:
                        best_key = key
                        best_i = idx_p
                if best_i >= 0:
                    accept(pool.pop(best_i))

        # Pass 3C: scan remaining candidates by marginal relevance; fold ONLY strictly identical
        # facts with identical provenance/scope, and protect weak-field short-doc evidence.
        while pool and len(selected) < cap:
            best_i = -1
            best_key = None
            best_meta = None
            for idx_p, cand in enumerate(pool):
                new_terms = cand["matched_active"] - covered_terms
                new_idf = sum(idf_map[t] for t in new_terms)
                clause_gain = sum(
                    (cov - clause_best[ci]) * active_clauses[ci][1]
                    for ci, cov in enumerate(cand["clause_covs"])
                    if (clause_best[ci] == 0.0 and cov > 0.0) or (cov >= 0.12 and cov > clause_best[ci] + 0.06)
                )
                mscore = 0.45 * cand["score"] + 1.0 * new_idf + 1.6 * clause_gain
                key = (mscore, cand["score"], cand["recorded_at"], cand["item"]["id"])
                if best_key is None or key > best_key:
                    best_key = key
                    best_i = idx_p
                    best_meta = (new_terms, new_idf, clause_gain)

            cand = pool.pop(best_i)
            fid = cand["item"]["id"]

            if _is_strictly_identical_fact(cand, selected):
                stage3_skipped[fid] = "strict_identical_fact"
                continue

            new_terms, new_idf, clause_gain = best_meta
            new_non_han = any(is_strong_non_han_term(t) for t in new_terms)
            min_new_df_ratio = (
                min(idx.df.get(t, 0) / max(1, n_docs) for t in new_terms) if new_terms else 1.0
            )
            min_matched_df_cnt = (
                min(idx.df.get(t, 0) for t in cand["matched_active"]) if cand["matched_active"] else n_docs
            )
            min_matched_df_ratio = min_matched_df_cnt / max(1, n_docs)

            if cand["is_long"]:
                adds_new_evidence = (
                    clause_gain >= 0.08
                    or (
                        bool(new_terms) and (
                            len(new_terms) >= 2
                            or (total_active_idf > 0 and (new_idf / total_active_idf) >= 0.08)
                            or new_non_han
                            or min_new_df_ratio <= 0.35
                        )
                    )
                )
                complementary_same_topic = (
                    (
                        len(cand["matched_active"]) >= 2
                        and (cand["has_3char_han"] or cand["max_clause_cov"] >= 0.18 or cand["score"] >= 0.35 * top_score)
                    )
                    or cand["has_3char_han"]
                    or cand["has_non_han"]
                    or (cand["score"] >= 0.30 * top_score and cand["max_clause_cov"] >= 0.18)
                    or not using_specific_tier
                )
            else:
                adds_new_evidence = (
                    clause_gain >= 0.06
                    or (
                        bool(new_terms) and (
                            len(new_terms) >= 2
                            or (total_active_idf > 0 and (new_idf / total_active_idf) >= 0.05)
                            or new_non_han
                            or n_docs < 6
                            or min_new_df_ratio <= 0.58
                        )
                    )
                )
                complementary_same_topic = (
                    len(cand["matched_active"]) >= 2
                    or cand["has_3char_han"]
                    or cand["has_non_han"]
                    or (cand["score"] >= 0.24 * top_score and (cand["max_clause_cov"] >= 0.14 or cand["total_cov"] >= 0.14))
                    or (
                        len(cand["matched_active"]) == 1
                        and (n_docs < 6 or min_matched_df_cnt <= 2 or min_matched_df_ratio <= 0.25)
                        and (cand["score"] >= 0.14 * top_score or cand["max_clause_cov"] >= 0.14)
                    )
                    or (
                        len(cand["matched_active"]) == 1
                        and min_matched_df_ratio <= 0.35
                        and cand["score"] >= 0.20 * top_score
                    )
                    or not using_specific_tier
                )

            if cand["exact"] or cand["matched_anchor"] or cand["rescued"] or adds_new_evidence or complementary_same_topic:
                accept(cand)
            else:
                stage3_skipped[fid] = "weak_tail_noise"
                continue

        if pool:
            truncated_by_limit = [c["item"]["id"] for c in pool]

    out = [(cand["score"], cand["recorded_at"], cand["item"]) for cand in selected]
    tinfo = None
    if trace:
        tinfo = {
            "stage1_broad": [items[d]["id"] for d in shortlist_ids],
            "stage2_kept": [c["item"]["id"] for c in candidates],
            "stage2_dropped": stage2_dropped,
            "query_rejected": False,
            "stage3_skipped": stage3_skipped,
            "truncated_by_limit": truncated_by_limit,
            "selected": [c["item"]["id"] for c in selected],
        }
    return out, tinfo


def rank_lexical(
    items: list[dict],
    query: str,
    normalized: str,
    identifier: str | None,
    *,
    index: LexicalIndex | None = None,
    limit: int | None = None,
) -> list[tuple[float, str, dict]]:
    ranked, _ = _rank_core(
        items, query, normalized, identifier,
        index=index, limit=limit, trace=False,
    )
    return ranked


def trace_rank_lexical(
    items: list[dict],
    query: str,
    normalized: str,
    identifier: str | None,
    *,
    index: LexicalIndex | None = None,
    limit: int | None = None,
) -> tuple[list[tuple[float, str, dict]], dict]:
    ranked, info = _rank_core(
        items, query, normalized, identifier,
        index=index, limit=limit, trace=True,
    )
    return ranked, info or {}
