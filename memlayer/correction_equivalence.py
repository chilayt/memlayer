"""Conservative equivalence for alternative phrasings of a correction."""

import re
import unicodedata


_ONE_OFF = re.compile(
    r"(?:^|[：:，。\n])\s*(?:这次|本次|这轮|本轮)(?!起|开始)|"
    r"(?:这次|本次|这轮|本轮|这一轮)(?:只|临时|先)|"
    r"(?:只|仅|就)(?:限|在|用在)?(?:这次|本次|这轮|本轮|今天|这一轮)|"
    r"(?:这次|这轮)(?:用[^。！？\n]{0,30})(?:就行|即可)|"
    r"(?:单次|一次性)(?:要求|调整|测试|处理|试验)|下不为例|(?:不用|不要|别)记(?:下|住)?|"
    r"\b(?:this time only|for this (?:run|turn) only|one[- ]off|do not remember)\b",
    re.I,
)

# High-precision phrase substitutions. Conditions, negation, modifiers,
# ordering, identifiers and numbers remain part of the comparison.
_PHRASES = (
    (r"^(?:以后|往后|今后|从今以后|从现在起)[，,\s]*", ""),
    (r"^(?:请|麻烦你)[，,\s]*", ""),
    (r"(?:核对稿件|审校稿件|审阅稿件|审稿|稿件核对)(?:的时候|时)?", "稿件核对"),
    (r"(?:同一类|同类型)的?问题", "同类问题"),
    (r"(?:把|将)同类问题(?:归一归|归到一起|合并起来|归并起来|合在一起|归为一组)", "归并同类问题"),
    (r"(?:合并|合拢|归整)同类问题", "归并同类问题"),
    (r"(?:并成一组|合到同一组|归到一组)", "归为一组"),
    (r"(?:指定为|设成|设置为|定为|改成|改用)", "改为"),
    (r"(?:固定使用|固定采用|固定用)", "固定用"),
    (r"(?<=票据)(?:使用|采用)(?=[^\s，,。]{1,8}色(?:[。！!.]|$))", "用"),
    (r"(?:仅限|只限|只在|仅在)", "仅在"),
)
_COMPILED = tuple((re.compile(pattern), replacement) for pattern, replacement in _PHRASES)
_HAN = r"[\u3400-\u9fff]"


def once_only(*values: str | None) -> bool:
    return any(value and _ONE_OFF.search(value) for value in values)


def equivalent_wording(text: str) -> str:
    value = unicodedata.normalize("NFC", text.replace("\r\n", "\n"))
    value = re.sub(rf"(?<={_HAN})[ \t]+(?={_HAN})", "", value).strip()
    value = re.sub(r"(?<=[\u3400-\u9fff])[，,]\s*(?=[\u3400-\u9fff])", "", value)
    for pattern, replacement in _COMPILED:
        value = pattern.sub(replacement, value)
    return value.rstrip("。！.! ").strip()


_PROTECTED = re.compile(
    r"[0-9０-９]|不|禁止|别|除非|例外|如果|(?:仅|只)(?:在|限)|先[^。！？；\n]{1,36}(?:再|后)|"
    r"(?:第[一二三四五六七八九十百]+[章节批])|\b(?:not|never|only|except|unless)\b",
    re.I,
)


def source_constraints(quote: str | None) -> tuple:
    # A rewritten proposal cannot erase a qualification in its source.
    return tuple(equivalent_wording(part) for part in re.split(r"[。！？；\n]", quote or "")
                 if _PROTECTED.search(part))
