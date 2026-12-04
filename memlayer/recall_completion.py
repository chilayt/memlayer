"""Read-only evidence completion inputs shared by the bridge and MCP."""
from __future__ import annotations

import re
import unicodedata


MAX_FIELDS = 4
FACT_REFERENCE = re.compile(r"f_[a-f0-9]{16}")
INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
IDENTIFIER = re.compile(r"(?<![A-Za-z0-9-])[A-Za-z]{2,10}-[0-9]{2,}(?![A-Za-z0-9-])")


def bounded_text(value, limit: int, label: str) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit or INVALID_TEXT.search(value)):
        raise ValueError(f"{label} must contain 1–{limit} valid characters")
    return value


def evidence_fields(value) -> dict[str, str]:
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_FIELDS:
        raise ValueError(f"Specify 1–{MAX_FIELDS} evidence fields")
    fields = {}
    for key, description in value.items():
        key = bounded_text(key, 48, "field name")
        if key != key.strip() or "\n" in key or "\r" in key or "\t" in key:
            raise ValueError("Field names must be single-line and trimmed")
        fields[key] = bounded_text(description, 160, "field search terms").strip()
    return fields


def witnesses_by_field(value, fields: dict[str, str]) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict) or not value.keys() <= fields.keys():
        raise ValueError("Witnesses must refer to the originally requested fields")
    result = {}
    for key, witness in value.items():
        if not isinstance(witness, dict) or witness.keys() != {"id", "quote"}:
            raise ValueError("Each witness must contain an id and an original quote")
        fid = witness["id"]
        if not isinstance(fid, str) or not FACT_REFERENCE.fullmatch(fid):
            raise ValueError("Invalid witness fact ID")
        result[key] = {"id": fid, "quote": bounded_text(witness["quote"], 480, "witness quote")}
    return result


def initial_passages(value) -> dict[str, str]:
    if (not isinstance(value, dict) or len(value) > 10
            or any(not isinstance(key, str) or not FACT_REFERENCE.fullmatch(key) for key in value)):
        raise ValueError("Invalid initial recall passages")
    return {key: bounded_text(text, 2400, "initial recall passage") for key, text in value.items()}


def unseen_regions(original: str, shown: str) -> list[str]:
    """Remove original ranges delivered by the first recall, including disjoint excerpts."""
    parts = [shown] if shown in original else shown.split("\n[…]\n")
    spans = []
    for part in parts:
        if part:
            spans.extend((match.start(), match.end()) for match in re.finditer(re.escape(part), original))
    cursor = 0
    regions = []
    for start, end in sorted(spans):
        if start > cursor:
            regions.append(original[cursor:start])
        cursor = max(cursor, end)
    if cursor < len(original):
        regions.append(original[cursor:])
    return regions


def anchor_in(anchor: str, text: str) -> bool:
    def normalized(value):
        return " ".join(unicodedata.normalize("NFKC", value).casefold().split())

    needle = normalized(anchor)
    start = r"(?<![a-z0-9_-])" if needle[0].isascii() and needle[0].isalnum() else ""
    end = r"(?![a-z0-9_-])" if needle[-1].isascii() and needle[-1].isalnum() else ""
    return re.search(start + re.escape(needle) + end, normalized(text)) is not None


def recall_anchor(query: str, supplied: str | None) -> str | None:
    if supplied is not None:
        anchor = bounded_text(supplied, 96, "anchor").strip()
        if not anchor_in(anchor, query):
            raise ValueError("The anchor must occur verbatim in the original query")
    else:
        anchor = None
    identifiers = tuple(dict.fromkeys(match.group() for match in IDENTIFIER.finditer(query)))
    titles = tuple(dict.fromkeys(re.findall(r"《[^》]{1,60}》", query)))
    # Prefer an unambiguous explicit code over an agent's less specific project label.
    if len(identifiers) == 1:
        return identifiers[0]
    if len(titles) == 1:
        return titles[0]
    return anchor
