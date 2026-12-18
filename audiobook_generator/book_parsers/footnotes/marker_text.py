"""Shared marker spellings, semantic tokens, and attribute helpers."""

import re
import unicodedata
from typing import Iterable, Optional, Set, Tuple

import cn2an
from bs4 import Comment, NavigableString, ProcessingInstruction, Tag


NOTE_ROLE_TOKENS = frozenset(
    ("doc-note", "doc-footnote", "doc-endnote", "doc-rearnote")
)
NOTE_TYPE_TOKENS = frozenset(("note", "footnote", "endnote", "rearnote"))
# Shared with extractor and leftover notes-heading cleanup. Keep the values
# identical; do not grow this set for heading chrome.
LEGACY_NOTE_WRAPPER_CLASSES = frozenset(
    ("foot", "footnote", "footnotes", "endnote", "endnotes")
)
NOTEREF_ROLE_TOKENS = frozenset(("doc-noteref",))
NOTEREF_TYPE_TOKENS = frozenset(("noteref",))
BACKLINK_ROLE_TOKENS = frozenset(("doc-backlink",))
BACKLINK_TYPE_TOKENS = frozenset(("backlink",))
EXCLUDED_TYPE_TOKENS = frozenset(("toc", "pagelist", "pagebreak"))
EXCLUDED_ROLE_TOKENS = frozenset(("doc-toc", "doc-pagelist", "doc-pagebreak"))

# Circled ordinals usable as note markers, in order. Keep in sync with
# MARKER_PATTERN; tests/test_footnote_detector.py asserts the two agree.
CIRCLED_ORDINALS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
# Dingbat variants. 毒梟烏托邦 uses ➀ (U+2780), which is not ① (U+2460).
_DINGBAT_CIRCLED_ORDINAL_GROUPS = (
    "➀➁➂➃➄➅➆➇➈➉",
    "❶❷❸❹❺❻❼❽❾❿",
    "➊➋➌➍➎➏➐➑➒➓",
)
_CIRCLED_ORDINAL_GROUPS = (CIRCLED_ORDINALS,) + _DINGBAT_CIRCLED_ORDINAL_GROUPS
_CIRCLED_MARKER_CHARS = "".join(_CIRCLED_ORDINAL_GROUPS)
# Lookup by exact character rather than "text in CIRCLED_ORDINALS": substring
# membership also accepts a run of circled characters ("①②") and would then
# report the position of its first character.
CIRCLED_ORDINAL_VALUES = {
    character: ordinal
    for group in _CIRCLED_ORDINAL_GROUPS
    for ordinal, character in enumerate(group, start=1)
}
# Leading-label counterpart of the spellings marker_token_ordinal resolves.
# Keep the two in step: a note label is only useful to _marker_matches_target
# when the body marker reads the same way.
_ORDINAL_MARKER_PATTERN = re.compile(
    r"\[\s*\d{1,5}\s*\]|\(\s*\d{1,5}\s*\)|（\s*\d{1,5}\s*）|"
    r"[*＊†‡]\s*\d{1,5}|\d{1,5}"
)
# A leading label must end where the note text starts, otherwise "12th century"
# would be read as label 12.
_LABEL_SEPARATOR_PATTERN = re.compile(r"^[\s.:：、,，。\)\]）]")
# Run variant, used to strip the label together with its trailing punctuation
# ("1." / "1、 " -> "").
_LABEL_SEPARATOR_RUN_PATTERN = re.compile(r"^[\s.:：、,，。\)\]）]+")
MARKER_PATTERN = re.compile(
    r"^(?:\d{1,5}|\[\s*\d{1,5}\s*\]|\(\s*\d{1,5}\s*\)|"
    r"（\s*\d{1,5}\s*）|"
    r"[*＊†‡＃](?:\s*\d{1,5})?|"
    rf"[{re.escape(_CIRCLED_MARKER_CHARS)}]|"
    r"㊟)$"
)
FIGURE_TABLE_LABEL_PATTERN = re.compile(
    r"^[图圖表]\s*\d{1,4}(?:[-–—.]\d{1,4})*$"
)
NOTE_LIKE_PATTERN = re.compile(
    r"(?:foot[-_ ]?note|end[-_ ]?note|fnote|side[-_ ]?note|note[-_ ]?ref|noteref)",
    re.IGNORECASE,
)
NOTE_TARGET_ID_PATTERN = re.compile(
    r"^(?:note|footnote|endnote|fn|ftn|en|n)[-_:]?\d+[a-z]?$", re.IGNORECASE
)
NOTEREF_ID_PATTERN = re.compile(
    r"^(?:noteref|fnref|ftnref|ref|r)[-_:]?\d+[a-z]?$", re.IGNORECASE
)
BIBLIOGRAPHY_PATTERN = re.compile(r"(?:bibliograph|glossar)", re.IGNORECASE)

# Extractor: fullmatch against link text. Allows a bare "back"/"return" and
# does not require 返回 to be followed by 正文. Do not merge with
# SPOKEN_FOOTNOTE_NAVIGATION_PATTERN.
NAVIGATION_BACKLINK_PATTERN = re.compile(
    r"^(?:[\u21a9\u21b5\u2934\u2b06\u2190\u2192]+|"
    r"back(?:\s+to\s+(?:text|body|note))?|"
    r"return(?:\s+to\s+(?:text|body|note))?|"
    r"\u8fd4\u56de(?:\u6b63\u6587|\u6ce8\u91cb|\u8a3b\u8173)?|"
    r"\u56de(?:\u5230)?(?:\u6b63\u6587|\u6ce8\u91cb|\u8a3b\u8173))\s*$",
    re.IGNORECASE,
)
NOTE_SYMBOL_PATTERN = re.compile(r"[⤴↑↺⏎]")

# Parser / strict: search extracted note body. Does not include ←→, requires
# "back to …", and 返回 must be followed by 正文/註釋/註腳. Do not merge with
# NAVIGATION_BACKLINK_PATTERN.
SPOKEN_FOOTNOTE_NAVIGATION_PATTERN = re.compile(
    r"(?:[\u21a9\u21b5\u2934\u2b06]+|"
    r"back\s+to\s+(?:text|body|note)|"
    r"return\s+to\s+(?:text|body|note)|"
    r"\u8fd4\u56de(?:\u6b63\u6587|\u6ce8\u91cb|\u8a3b\u8173)|"
    r"\u56de(?:\u5230)?(?:\u6b63\u6587|\u6ce8\u91cb|\u8a3b\u8173))",
    re.IGNORECASE,
)


def inline_marker_text(element: Optional[Tag]) -> str:
    """Visible marker text without inserting spaces between adjacent tags.

    BeautifulSoup's ``stripped_strings`` joins with a space, so
    ``[<span>12</span>]`` becomes ``[ 12 ]``. Marker matching and leading-label
    removal need the characters as they appear, with only whitespace that
    already exists in the DOM being normalized.
    """
    if element is None:
        return ""
    parts = []
    for node in element.descendants:
        if isinstance(node, NavigableString) and not isinstance(
            node, (Comment, ProcessingInstruction)
        ):
            parts.append(str(node))
    return " ".join("".join(parts).split())


def is_marker_text(text: str) -> bool:
    return bool(MARKER_PATTERN.fullmatch(" ".join(str(text).split())))


def has_ascii_digit(text: str) -> bool:
    """True if text contains ASCII 0-9.

    Circled ordinals such as ①/➀ are digits according to str.isdigit(), but
    they are unique marker characters and appear inline in CJK notes.
    """
    return any("0" <= char <= "9" for char in text)


def is_numeric_label_continuation(label: str, remainder: str) -> bool:
    """A decimal, grouped number or time must not be stripped as a note label."""
    return label.isdecimal() and bool(re.match(r"[.,:，：]\d", remainder))


def attr_tokens(tag: Tag, attribute: str) -> Set[str]:
    value = tag.get(attribute)
    if value is None and attribute == "epub:type":
        for key, candidate in tag.attrs.items():
            if key == "epub:type" or str(key).endswith("}type"):
                value = candidate
                break
    if value is None:
        return set()
    if isinstance(value, (list, tuple)):
        value = " ".join(str(part) for part in value)
    return {token.lower() for token in re.split(r"\s+", str(value).strip()) if token}


def has_token(tag: Tag, attribute: str, tokens: Iterable[str]) -> Optional[str]:
    present = attr_tokens(tag, attribute)
    for token in tokens:
        if token in present:
            return token
    return None


def is_semantic_note(tag: Tag) -> bool:
    return bool(
        has_token(tag, "role", NOTE_ROLE_TOKENS)
        or has_token(tag, "epub:type", NOTE_TYPE_TOKENS)
    )


def preceding_text_is_blank(container: Tag, element: Tag) -> bool:
    """True when no visible text precedes ``element`` inside ``container``."""
    preceding = []
    for descendant in container.descendants:
        if descendant is element:
            break
        if isinstance(descendant, NavigableString):
            preceding.append(str(descendant))
    return not "".join(preceding).strip()


def marker_token_ordinal(token: str) -> Optional[int]:
    """Ordinal carried by a marker token ("1", "[1]", "①", "*2" -> 1, 1, 1, 2).

    Shares _ORDINAL_MARKER_PATTERN with the leading-label counterpart, so
    both sides of a pair accept exactly the same spellings and brackets
    must be paired ("(1]" carries no ordinal). Bare symbols ("*", "†", "‡")
    deliberately return None: they carry no position, so a legacy group
    cannot be matched by ordinal and the link stays on the stricter
    evidence paths instead of guessing an order.
    """
    if token in CIRCLED_ORDINAL_VALUES:
        return CIRCLED_ORDINAL_VALUES[token]
    match = _ORDINAL_MARKER_PATTERN.fullmatch(token)
    if match is None:
        return None
    number = re.search(r"\d{1,5}", match.group(0))
    return int(number.group(0)) if number is not None else None


_NOTE_NUMBER = rf"(?:\d{{1,5}}|[⁰¹²³⁴⁵⁶⁷⁸⁹]{{1,5}}|[{_CIRCLED_MARKER_CHARS}]|[零〇一二三四五六七八九十百千萬万]{{1,10}})"
_ONE_WAY_LABEL = re.compile(
    rf"(?:[註注]\s*)?(?:{_NOTE_NUMBER}|\[\s*{_NOTE_NUMBER}\s*\]|"
    rf"［\s*{_NOTE_NUMBER}\s*］|〔\s*{_NOTE_NUMBER}\s*〕|【\s*{_NOTE_NUMBER}\s*】|"
    rf"\(\s*{_NOTE_NUMBER}\s*\)|（\s*{_NOTE_NUMBER}\s*）)"
)


def one_way_label(text: str) -> Tuple[Optional[int], str]:
    """Read a numbered link or note prefix, retaining its exact spelling for removal."""
    match = _ONE_WAY_LABEL.match(text)
    if not match:
        return None, ""
    label = match.group()
    rest = text[match.end():]
    number = label.strip("註注[［〔【(（]］〕】)） ").strip()
    if rest[:1] in CIRCLED_ORDINAL_VALUES:
        return None, ""
    if rest and label.endswith(number) and number not in CIRCLED_ORDINAL_VALUES:
        if not _LABEL_SEPARATOR_PATTERN.match(rest) or is_numeric_label_continuation(number, rest):
            return None, ""
    if number in CIRCLED_ORDINAL_VALUES:
        return CIRCLED_ORDINAL_VALUES[number], label
    number = unicodedata.normalize("NFKC", number)
    if number.isdecimal():
        return int(number), label
    try:
        return cn2an.cn2an(number.replace("萬", "万"), "strict"), label
    except ValueError:
        return None, ""


def strip_leading_label(text: str, label: str) -> str:
    """Remove a leading note label ("1.", "[1]", "①") from note text."""
    if not text or not label:
        return text
    if text.strip() == label.strip():
        # The text is nothing but the label: the note is empty. Without
        # this the separator requirement below would keep the label itself
        # and report the container as carrying content.
        return ""
    return re.sub(
        rf"^{re.escape(label)}(?:\s|[.:：、,，。\)\]）])+",
        "",
        text,
        count=1,
    ).strip()


def split_leading_label(text: str) -> Tuple[Optional[int], str]:
    """Split note text into its leading label ordinal and the text after it.

    Returns (None, text) when the text does not open with a label, so the
    caller can keep treating the whole text as payload. The remainder has
    the label and its trailing separators removed, which is what the empty
    note checks compare against.
    """
    if not text:
        return None, text
    first = text[0]
    if first in CIRCLED_ORDINAL_VALUES:
        # A circled ordinal is a single character and CJK notes run
        # straight into their content ("①第一條"), so it needs no
        # separator. A second circled character means a run of markers
        # ("①②") rather than a label, so it carries no ordinal.
        if text[1:2] in CIRCLED_ORDINAL_VALUES:
            return None, text
        return CIRCLED_ORDINAL_VALUES[first], text[1:].strip()
    match = _ORDINAL_MARKER_PATTERN.match(text)
    if match is None:
        return None, text
    rest = text[match.end():]
    if rest and not _LABEL_SEPARATOR_PATTERN.match(rest):
        return None, text
    return (
        marker_token_ordinal(match.group(0)),
        _LABEL_SEPARATOR_RUN_PATTERN.sub("", rest, count=1).strip(),
    )
