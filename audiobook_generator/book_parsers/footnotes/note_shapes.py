"""Shared shape checks for visual superscripts, chapter-end orphan notes, and unlinked pairs.

This module does not decide what to delete. It does not import visual_markers
or orphan_notes.
"""

import regex as re
from bs4 import Comment, NavigableString, ProcessingInstruction, Tag

from .marker_text import (
    CIRCLED_ORDINAL_VALUES,
    NOTE_SYMBOL_PATTERN,
    _LABEL_SEPARATOR_PATTERN,
    is_marker_text,
)

CHINESE_CHAR_PATTERN = re.compile(r'[\u4e00-\u9fff]')
UNLINKED_NOTE_NUMBER_PATTERN = re.compile(
    r"(?:\[(?P<bracketed>\d{1,5})\]|(?P<plain>\d{1,5}))\Z"
)
# Calibre often splits "[56]" into sibling superscripts: <sup>[</sup><sup>5</sup>…
# Paired brackets only; mixed forms such as "[1）" are not citations.
SPLIT_BRACKETED_CITATION_PATTERN = re.compile(
    r"(?:\[\d{1,5}\]|［\d{1,5}］|\(\d{1,5}\)|（\d{1,5}）)"
)

MATH_EXPONENT_TEXTS = frozenset({"2", "3", "4", "n", "i", "x", "y"})
CJK_FORMULA_OPERATORS = frozenset("/×·⋅*")
CJK_UNIT_MAX_CHARS = 3

HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")

PROTECTED_STRUCTURE_TAGS = frozenset(
    (
        "nav",
        "ol",
        "ul",
        "dl",
        "li",
        "dt",
        "dd",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "td",
        "th",
        "caption",
        "colgroup",
        "col",
    )
)

NOTE_NUMBER_EXTRACT_PATTERN = re.compile(
    r"^[\[［\(\（]?\s*(?P<number>\d{1,5})\s*[\]］\)\）]?$"
)
NOTE_MARKER_BLOCK_TAGS = (
    "address", "article", "aside", "blockquote", "caption", "dd", "div", "dt",
    "figcaption", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header",
    "li", "main", "nav", "ol", "p", "pre", "section", "td", "th", "ul",
)
NESTED_ORPHAN_BLOCK_TAGS = frozenset((*NOTE_MARKER_BLOCK_TAGS, "hr"))
NON_TEXT_CONTENT_TAGS = (
    "img", "svg", "audio", "video", "canvas", "object", "iframe",
    "picture", "source", "embed",
)
ORPHAN_BRACKET_LABEL_PATTERN = re.compile(
    r"^(\[\s*\d{1,5}\s*\]|\(\s*\d{1,5}\s*\)|（\s*\d{1,5}\s*）)"
)
ORPHAN_STAR_LABEL_PATTERN = re.compile(r"^([*＊†‡](?:\s*\d{1,5})?)")
ORPHAN_BARE_NUMBER_LABEL_PATTERN = re.compile(r"^(\d{1,5})")

def _normalized_marker_number(text):
    payload = " ".join(str(text).split())
    if not payload:
        return None
    if payload in CIRCLED_ORDINAL_VALUES:
        return CIRCLED_ORDINAL_VALUES[payload]
    match = NOTE_NUMBER_EXTRACT_PATTERN.fullmatch(payload)
    if match:
        return int(match.group("number"))
    digits = re.search(r"\d{1,5}", payload)
    if digits and SPLIT_BRACKETED_CITATION_PATTERN.fullmatch(payload):
        return int(digits.group(0))
    return None

def _is_complete_bracketed_citation_text(text):
    payload = " ".join(str(text or "").split())
    return bool(
        payload and SPLIT_BRACKETED_CITATION_PATTERN.fullmatch(payload)
    )

def _orphan_suffix_run_from_items(items, protected_ids):
    run = []
    orphan_labels = []
    for item in reversed(items):
        if _contains_protected_anchor(item, protected_ids):
            break
        if (
            isinstance(item, Tag)
            and item.name == "a"
            and _href_is_usable(item.get("href"))
        ):
            break
        if _is_orphan_skippable_tail(item):
            run.append(item)
            continue
        if _is_orphan_note_block(item, protected_ids=protected_ids):
            label = _orphan_note_leading_label(item)
            if label:
                orphan_labels.append(label)
            run.append(item)
            continue
        break
    return run, orphan_labels

def _is_visual_superscript_marker(tag):
    if getattr(tag, "name", None) == "sup":
        return True
    parent = getattr(tag, "parent", None)
    if parent is not None and getattr(parent, "name", None) == "sup":
        return True
    style = re.sub(r"\s+", "", str(tag.get("style", "") or "")).lower()
    return "vertical-align:super" in style

def _is_math_protected_superscript(tag):
    if not _is_visual_superscript_marker(tag):
        return False
    previous = _previous_significant_char(tag)
    if previous and previous.isascii() and previous.isalnum():
        return True
    marker_text = tag.get_text(strip=True)
    if marker_text not in MATH_EXPONENT_TEXTS:
        return False
    if not previous or not CHINESE_CHAR_PATTERN.fullmatch(previous):
        return False
    before_unit = _char_before_cjk_run(tag)
    return bool(before_unit) and before_unit in CJK_FORMULA_OPERATORS

def _char_before_cjk_run(tag):
    """Skip a short CJK unit before tag and return the char in front of it."""
    block = tag.find_parent(NOTE_MARKER_BLOCK_TAGS) or tag.parent
    previous = tag.previous_element
    cjk_count = 0
    while previous is not None and previous is not block:
        if isinstance(previous, NavigableString) and not isinstance(
            previous, (Comment, ProcessingInstruction)
        ):
            for char in reversed(str(previous)):
                if char.isspace():
                    continue
                if CHINESE_CHAR_PATTERN.fullmatch(char):
                    cjk_count += 1
                    if cjk_count > CJK_UNIT_MAX_CHARS:
                        return None
                    continue
                return char
        previous = previous.previous_element
    return None

def _previous_significant_char(tag):
    block = tag.find_parent(NOTE_MARKER_BLOCK_TAGS) or tag.parent
    previous = tag.previous_element
    while previous is not None and previous is not block:
        if isinstance(previous, NavigableString) and not isinstance(
            previous, (Comment, ProcessingInstruction)
        ):
            for char in reversed(str(previous)):
                if not char.isspace():
                    return char
        previous = previous.previous_element
    return None

def _orphan_content_items(soup, protected_ids=None):
    root = soup.find("body")
    if root is None:
        root = soup
    items = []
    _collect_orphan_content_items(root, items, protected_ids)
    return items

def _collect_orphan_content_items(node, items, protected_ids=None):
    if _contains_protected_anchor(
        node, protected_ids, include_descendants=False
    ) or (node.name == "a" and _href_is_usable(node.get("href"))):
        items.append(node)
        return
    for child in list(node.children):
        if isinstance(child, (Comment, ProcessingInstruction)):
            continue
        if isinstance(child, NavigableString):
            if _is_blank_text(str(child)):
                continue
            items.append(child)
            continue
        if not isinstance(child, Tag):
            continue
        if child.name in ("script", "style", "noscript"):
            continue
        if child.name == "hr":
            items.append(child)
            continue
        if _has_nested_orphan_blocks(child):
            _collect_orphan_content_items(child, items, protected_ids)
            continue
        items.append(child)

def _has_nested_orphan_blocks(tag):
    return any(
        isinstance(child, Tag) and child.name in NESTED_ORPHAN_BLOCK_TAGS
        for child in tag.descendants
    )

def _is_blank_text(text):
    return not str(text).replace("\xa0", " ").replace("\u3000", " ").strip()

def _has_non_text_content(tag):
    if tag.name in NON_TEXT_CONTENT_TAGS:
        return True
    return tag.find(NON_TEXT_CONTENT_TAGS) is not None

def _is_orphan_skippable_tail(item):
    if not isinstance(item, Tag):
        return False
    if item.name == "hr":
        return True
    if _has_non_text_content(item):
        return False
    return _is_blank_text(item.get_text())

def _contains_protected_anchor(item, protected_ids, *, include_descendants=True
):
    if not protected_ids or not isinstance(item, Tag):
        return False
    tags = [item]
    if include_descendants:
        tags.extend(item.find_all(True))
    for tag in tags:
        for attr in ("id", "name"):
            value = tag.get(attr)
            if value is None:
                continue
            if isinstance(value, (list, tuple)):
                value = " ".join(str(part) for part in value)
            value = str(value).strip()
            if value and value in protected_ids:
                return True
    return False

def _is_orphan_note_block(item, protected_ids=None):
    protected_ids = {
        str(value) for value in (protected_ids or ()) if str(value)
    }
    if not isinstance(item, Tag) or item.name not in NOTE_MARKER_BLOCK_TAGS:
        return False
    if _contains_protected_anchor(item, protected_ids):
        return False
    visible = item.get_text()
    if not NOTE_SYMBOL_PATTERN.search(visible):
        return False
    if not _has_orphan_return_symbol(item, visible):
        return False
    if _orphan_block_has_usable_href(item):
        return False
    return _orphan_note_leading_label(item) is not None

def _has_orphan_return_symbol(block, visible=None):
    for tag in block.find_all(True):
        text = tag.get_text(strip=True)
        if len(text) == 1 and NOTE_SYMBOL_PATTERN.fullmatch(text):
            return True
    if visible is None:
        visible = block.get_text()
    stripped = visible.rstrip()
    return bool(stripped) and NOTE_SYMBOL_PATTERN.fullmatch(stripped[-1])

def _orphan_block_has_usable_href(block):
    anchors = []
    if block.name == "a":
        anchors.append(block)
    anchors.extend(block.find_all("a"))
    seen = set()
    for anchor in anchors:
        marker = id(anchor)
        if marker in seen:
            continue
        seen.add(marker)
        if _href_is_usable(anchor.get("href")):
            return True
    return False

def _href_is_usable(href):
    if href is None:
        return False
    value = str(href).strip()
    if not value or value == "#":
        return False
    if value.lower().startswith("javascript:"):
        return False
    return True

def _orphan_note_leading_label(block):
    payload = NOTE_SYMBOL_PATTERN.sub("", block.get_text()).strip()
    if not payload:
        return None
    first = _first_significant_orphan_child(block)
    if isinstance(first, Tag):
        node_payload = NOTE_SYMBOL_PATTERN.sub("", first.get_text()).strip()
        if is_marker_text(node_payload) and payload.startswith(node_payload):
            if ORPHAN_BARE_NUMBER_LABEL_PATTERN.fullmatch(node_payload):
                rest = payload[len(node_payload):]
                if rest and not _LABEL_SEPARATOR_PATTERN.match(rest):
                    return None
            return node_payload
    return _leading_note_marker_text(payload)

def _first_significant_orphan_child(block):
    for child in block.children:
        if isinstance(child, NavigableString):
            payload = NOTE_SYMBOL_PATTERN.sub("", str(child)).strip()
            if payload:
                return child
            continue
        if not isinstance(child, Tag):
            continue
        if child.name == "hr":
            continue
        text = child.get_text(strip=True)
        if len(text) == 1 and NOTE_SYMBOL_PATTERN.fullmatch(text):
            continue
        payload = NOTE_SYMBOL_PATTERN.sub("", child.get_text()).strip()
        if payload or _has_non_text_content(child):
            return child
    return None

def _leading_note_marker_text(text):
    text = str(text).lstrip()
    if not text:
        return None

    match = ORPHAN_BRACKET_LABEL_PATTERN.match(text)
    if match and is_marker_text(match.group(1)):
        return match.group(1)

    match = ORPHAN_STAR_LABEL_PATTERN.match(text)
    if match and is_marker_text(match.group(1)):
        return match.group(1)

    first = text[0]
    if first in CIRCLED_ORDINAL_VALUES:
        if text[1:2] in CIRCLED_ORDINAL_VALUES:
            return None
        if is_marker_text(first):
            return first
    if first == "㊟" and is_marker_text(first):
        return first

    match = ORPHAN_BARE_NUMBER_LABEL_PATTERN.match(text)
    if match:
        rest = text[match.end():]
        if rest and not _LABEL_SEPARATOR_PATTERN.match(rest):
            return None
        candidate = match.group(1)
        if is_marker_text(candidate):
            return candidate
    return None

def _is_styled_unlinked_citation_marker(tag):
    if not _tag_has_own_style(tag):
        return False
    text = tag.get_text(strip=True)
    if _is_complete_bracketed_citation_text(text):
        return True
    if not is_marker_text(text):
        return False
    # Bare "12" still needs the repeated-style sequence rule.
    return UNLINKED_NOTE_NUMBER_PATTERN.fullmatch(text) is None

def _tag_has_own_style(tag):
    if tag.get("class"):
        return True
    return bool(str(tag.get("style", "") or "").strip())
