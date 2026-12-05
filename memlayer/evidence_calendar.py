"""Calendar cues attached to exact original text in the current evidence scope."""

from datetime import date, timedelta
import re


MONTHS = {name: month for month, names in enumerate((
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
    ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
    ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"), ("dec", "december"),
), start=1) for name in names}
MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
DAY = re.compile(
    rf"(?<!\d)(?:(?P<year>\d{{4}})[-/年](?P<month>\d{{1,2}})[-/月](?P<day>\d{{1,2}})日?"
    rf"|(?P<day_first>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month_second>{MONTH})\.?[,]?\s+(?P<year_last>\d{{4}})"
    rf"|(?P<month_first>{MONTH})\.?\s+(?P<day_second>\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(?P<year_end>\d{{4}}))(?!\d)",
    re.IGNORECASE,
)
YEAR_HINT = re.compile(r"[0-9]{4}")
REPORTED = re.compile(r"\b(?:mention(?:ed)?|say|said|tell|told|discuss(?:ed)?|ask(?:ed)?|chat(?:ted)?|talk(?:ed)?)\b"
                      r"|提到|提及|告诉|说过|说了|聊到|讨论过|问过", re.IGNORECASE)
RANGE_END = re.compile(r"\b(?:before|after|since|until|by|from|between|as of|through)\s+$|(?:截至|之前|之后|起至|不晚于|自)\s*$",
                       re.IGNORECASE)
RANGE_START = re.compile(r"^\s*(?:之前|之后|起至|以来|以前|以后|起算|之前的|之后的)")
RELATIVE = re.compile(r"\b(?:day before yesterday|yesterday|today|the day after tomorrow|tomorrow)\b|前天|昨天|今天|后天|明天",
                      re.IGNORECASE)
OFFSETS = {"day before yesterday": -2, "yesterday": -1, "today": 0, "tomorrow": 1, "the day after tomorrow": 2,
           "前天": -2, "昨天": -1, "今天": 0, "明天": 1, "后天": 2}


def parse_day(match):
    fields = match.groupdict()
    year = fields["year"] or fields["year_last"] or fields["year_end"]
    month = fields["month"] or MONTHS[(fields["month_second"] or fields["month_first"]).casefold()]
    day = fields["day"] or fields["day_first"] or fields["day_second"]
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


def specific_day(text):
    """Use a complete day only when the query does not state a range or cutoff."""
    if not YEAR_HINT.search(text):
        return None
    return single_day(text, DAY.finditer(text))


def single_day(text, matches):
    days = set()
    for match in matches:
        if RANGE_END.search(text[max(0, match.start() - 24):match.start()]) or RANGE_START.match(text[match.end():]):
            return None
        days.add(parse_day(match))
    return days.pop() if len(days) == 1 else None


def calendar_header(text):
    if text.startswith("Date: "):
        header, sep, body = text.partition("\n")
        if sep:
            return specific_day(header[6:]), body
    return None, text


def passage_day(text, reference):
    """Resolve unambiguous dates mentioned by the passage, excluding a surrounding header."""
    matches = list(DAY.finditer(text)) if YEAR_HINT.search(text) else ()
    if matches:
        return single_day(text, matches)
    if reference is None:
        return None
    offsets = {OFFSETS[match.group().casefold()] for match in RELATIVE.finditer(text)
               if not RANGE_END.search(text[max(0, match.start() - 24):match.start()])}
    if len(offsets) == 1:
        try:
            return reference + timedelta(days=offsets.pop())
        except OverflowError:
            return None
    return None


def reference_metadata(original, excerpt):
    """Keep the source day available to the reader of an exact, possibly non-adjacent quote."""
    if not excerpt.startswith("Date: ") and RELATIVE.search(excerpt):
        day, _ = calendar_header(original)
        if day is not None:
            return {"reference_date": day.isoformat()}
    return {}
