"""Remove chapter-end orphan note blocks, matching body markers, and an emptied notes heading."""

import logging
from dataclasses import dataclass

from bs4 import Comment, NavigableString, ProcessingInstruction, Tag

from .marker_text import (
    EXCLUDED_ROLE_TOKENS,
    EXCLUDED_TYPE_TOKENS,
    LEGACY_NOTE_WRAPPER_CLASSES,
    NOTE_ROLE_TOKENS,
    NOTE_TYPE_TOKENS,
    has_token,
)
from .note_shapes import (
    HEADING_TAGS,
    NON_TEXT_CONTENT_TAGS,
    NOTE_MARKER_BLOCK_TAGS,
    PROTECTED_STRUCTURE_TAGS,
    _contains_protected_anchor,
    _has_non_text_content,
    _is_blank_text,
    _is_orphan_note_block,
    _is_styled_unlinked_citation_marker,
    _is_visual_superscript_marker,
    _normalized_marker_number,
    _orphan_block_has_usable_href,
    _orphan_content_items,
    _orphan_note_leading_label,
    _orphan_suffix_run_from_items,
)
from .visual_markers import (
    MarkerRemovalReport,
    _cleanup_visual_marker_analysis,
    _remove_confirmed_visual_verdict,
    _unlinked_note_marker_fingerprint,
)

logger = logging.getLogger(__name__)

@dataclass(frozen=True)


class OrphanNoteRemoval:
    document: str
    text: str
    tag_name: str
    tag_id: str = ""
    classes: tuple = ()
    label: str = ""

NOTES_HEADING_CANDIDATE_TAGS = HEADING_TAGS + ("p", "div", "header")
NOTES_HEADING_SIMPLE_INLINE_TAGS = frozenset(
    ("span", "strong", "b", "em", "i", "u", "small", "font")
)
NOTES_HEADING_WORDS = frozenset(
    (
        "注釋",
        "註釋",
        "注释",
        "章末註",
        "章末注",
        "注",
        "註",
        "notes",
        "note",
        "endnotes",
        "endnote",
        "footnotes",
        "footnote",
    )
)
NOTES_HEADING_EDGE_DECORATIONS = "▌│｜•·●■□※*"
NOTES_HEADING_TRAILING_PUNCT = (":", "：", ".")
CHAPTER_CONTAINER_TAGS = frozenset(("body", "html", "section", "article"))

HEADING_CLEANUP_EXCLUDED_TYPE_TOKENS = EXCLUDED_TYPE_TOKENS | frozenset(("landmarks",))
HEADING_CLEANUP_MATH_TAGS = ("math",)

def _visual_candidate_matches_orphan_labels(text, labels):
    if not text or not labels:
        return False
    if text in labels:
        return True
    number = _normalized_marker_number(text)
    if number is None:
        return False
    for label in labels:
        if _normalized_marker_number(label) == number:
            return True
    return False

def remove_orphan_note_blocks(soup,
    *,
    document="",
    protected_ids=None,
    confirmed_marker_records=(),
    analysis=None,
    renderer_heading_evidence=(),
    removed_note_ancestors=(),
):
    """Remove a chapter-end run of unlinked note blocks with return symbols."""
    protected_ids = {
        str(value) for value in (protected_ids or ()) if str(value)
    }
    analysis = _cleanup_visual_marker_analysis(
        soup, document=document, protected_ids=protected_ids, analysis=analysis
    )
    items = _orphan_content_items(soup, protected_ids=protected_ids)
    run, orphan_labels = _orphan_suffix_run_from_items(
        items, protected_ids
    )

    removals = MarkerRemovalReport(analysis=analysis)
    orphan_heading_evidence = None
    if orphan_labels:
        orphan_heading_evidence = _heading_preceding_orphan_run(
            items, run, protected_ids
        )
        for block in run:
            if not isinstance(block, Tag):
                continue
            label = _orphan_note_leading_label(block) or ""
            if label:
                removals.append(
                    OrphanNoteRemoval(
                        document=document,
                        text=" ".join(block.stripped_strings)[:160],
                        tag_name=block.name or "",
                        tag_id=str(block.get("id", "") or ""),
                        classes=tuple(block.get("class", []) or ()),
                        label=label,
                    )
                )
            block.decompose()

        removals.extend(
            _remove_orphan_matching_body_markers(
                soup,
                labels=orphan_labels,
                document=document,
                protected_ids=protected_ids,
                confirmed_marker_records=confirmed_marker_records,
                analysis=analysis,
            )
        )
        if removals:
            logger.debug("Removed %d orphan note blocks", len(orphan_labels))

    heading_removals = _remove_empty_notes_section_chrome(
        soup,
        document=document,
        protected_ids=protected_ids,
        orphan_heading_evidence=orphan_heading_evidence,
        renderer_heading_evidence=renderer_heading_evidence,
        removed_note_ancestors=removed_note_ancestors,
    )
    if heading_removals:
        removals.extend(heading_removals)
    return removals

def _remove_orphan_matching_body_markers(soup,
    *,
    labels,
    document="",
    protected_ids=None,
    confirmed_marker_records=(),
    analysis=None,
):
    unique_labels = {label for label in labels if label}
    if not unique_labels:
        return []

    confirmed_fingerprints = {
        record.fingerprint
        for record in (confirmed_marker_records or ())
        if getattr(record, "fingerprint", None)
        and getattr(record, "tag_name", "") != "sup"
        and not getattr(record, "is_visual_superscript", False)
    }
    protected_ids = {
        str(value) for value in (protected_ids or ()) if str(value)
    }

    removals = []
    consumed = set()
    if analysis is not None:
        for verdict in analysis.unique_verdicts():
            if verdict.action != "confirm":
                continue
            if not _visual_candidate_matches_orphan_labels(
                verdict.text, unique_labels
            ):
                continue
            records = _remove_confirmed_visual_verdict(
                verdict, document, consumed, protected_ids
            )
            for record in records:
                removals.append(
                    OrphanNoteRemoval(
                        document=record.document,
                        text=record.text,
                        tag_name=record.tag_name,
                        tag_id=record.tag_id,
                        classes=record.classes,
                        label=record.text,
                    )
                )

    candidates = []
    for tag in soup.find_all(True):
        if id(tag) in consumed or tag.parent is None:
            continue
        if tag.name in NOTE_MARKER_BLOCK_TAGS:
            continue
        if tag.find(True):
            continue
        if _is_visual_superscript_marker(tag):
            continue
        marker_text = tag.get_text(strip=True)
        if marker_text not in unique_labels:
            continue
        if tag.has_attr("href") or tag.find_parent("a") or tag.find("a"):
            continue
        if _contains_protected_anchor(tag, protected_ids):
            continue
        if not _has_orphan_marker_citation_evidence(
            tag, confirmed_fingerprints
        ):
            continue
        candidates.append(tag)

    for tag in candidates:
        if tag.parent is None or id(tag) in consumed:
            continue
        removals.append(
            OrphanNoteRemoval(
                document=document,
                text=tag.get_text(strip=True),
                tag_name=tag.name,
                tag_id=str(tag.get("id", "") or ""),
                classes=tuple(tag.get("class", []) or ()),
                label=tag.get_text(strip=True),
            )
        )
        consumed.add(id(tag))
        tag.decompose()
    return removals

def _has_orphan_marker_citation_evidence(tag, confirmed_fingerprints):
    fingerprint = _unlinked_note_marker_fingerprint(tag)
    if fingerprint and fingerprint in confirmed_fingerprints:
        return True
    # Matching orphan labels already prove the number; do not also require
    # a 3+ same-style run in this chapter (a same-class ＊ can split it).
    return _is_styled_unlinked_citation_marker(tag)

def _tag_is_descendant_or_self(node, ancestor):
    current = node
    while current is not None:
        if current is ancestor:
            return True
        current = getattr(current, "parent", None)
    return False

def _tag_belongs_to_root(tag, root):
    return _tag_is_descendant_or_self(tag, root)

def _notes_heading_visible_text(tag):
    if not isinstance(tag, Tag):
        return ""
    return tag.get_text()

def _normalize_notes_heading_text(text):
    collapsed = " ".join(str(text).split())
    collapsed = collapsed.strip().strip(NOTES_HEADING_EDGE_DECORATIONS).strip()
    if collapsed.endswith(NOTES_HEADING_TRAILING_PUNCT):
        collapsed = collapsed[:-1]
    return collapsed.strip().strip(NOTES_HEADING_EDGE_DECORATIONS).strip()

def _is_notes_heading_word(normalized):
    if not normalized:
        return False
    return normalized.casefold() in NOTES_HEADING_WORDS

def _has_non_text_or_math(tag):
    if not isinstance(tag, Tag):
        return False
    if tag.name in NON_TEXT_CONTENT_TAGS or tag.name in HEADING_CLEANUP_MATH_TAGS:
        return True
    if _has_non_text_content(tag):
        return True
    return tag.find(HEADING_CLEANUP_MATH_TAGS) is not None

def _has_only_simple_inline_markup(tag):
    for child in tag.descendants:
        if not isinstance(child, Tag):
            continue
        if child.name in NOTES_HEADING_SIMPLE_INLINE_TAGS or child.name in ("br", "wbr"):
            continue
        return False
    return True

def _notes_heading_has_protected_structure(tag):
    # Inspect descendants of this node, but not unrelated descendants of ancestors.
    for current in (tag, *tag.parents, *tag.find_all(True)):
        if current.name in PROTECTED_STRUCTURE_TAGS:
            return True
        if has_token(current, "epub:type", HEADING_CLEANUP_EXCLUDED_TYPE_TOKENS):
            return True
        if has_token(current, "role", EXCLUDED_ROLE_TOKENS):
            return True
    return False

def _notes_heading_has_protected_ancestor_id(tag, protected_ids):
    if not protected_ids:
        return False
    current = getattr(tag, "parent", None)
    while isinstance(current, Tag):
        if _contains_protected_anchor(
            current, protected_ids, include_descendants=False
        ):
            return True
        current = current.parent
    return False

def _notes_node_is_protected(tag, protected_ids):
    if not isinstance(tag, Tag):
        return False
    if _notes_heading_has_protected_structure(tag):
        return True
    if _has_non_text_or_math(tag):
        return True
    if _orphan_block_has_usable_href(tag):
        return True
    if _contains_protected_anchor(tag, protected_ids):
        return True
    if _notes_heading_has_protected_ancestor_id(tag, protected_ids):
        return True
    return False

def _is_explicit_note_wrapper(tag):
    if not isinstance(tag, Tag):
        return False
    if tag.name in ("html", "body", "[document]"):
        return False
    classes = {
        str(value).strip().lower() for value in (tag.get("class") or ())
    }
    if classes & LEGACY_NOTE_WRAPPER_CLASSES:
        return True
    if has_token(tag, "epub:type", NOTE_TYPE_TOKENS):
        return True
    if has_token(tag, "role", NOTE_ROLE_TOKENS):
        return True
    return False

def _nearest_explicit_note_wrapper(tag):
    current = getattr(tag, "parent", None)
    while isinstance(current, Tag):
        if current.name in ("html", "[document]"):
            return None
        if _is_explicit_note_wrapper(current):
            return current
        current = current.parent
    return None

def _is_notes_section_heading(item, protected_ids=None):
    if not isinstance(item, Tag) or item.name not in NOTES_HEADING_CANDIDATE_TAGS:
        return False
    # Ordinary prose does not need the descendant/ancestor protection scans.
    normalized = _normalize_notes_heading_text(_notes_heading_visible_text(item))
    if not _is_notes_heading_word(normalized):
        return False
    if not _has_only_simple_inline_markup(item):
        return False
    protected_ids = {
        str(value) for value in (protected_ids or ()) if str(value)
    }
    return not _notes_node_is_protected(item, protected_ids)

def _iter_notes_heading_candidates(root, protected_ids=None):
    if root is None:
        return
    seen = set()
    nodes = []
    if isinstance(root, Tag) and root.name in NOTES_HEADING_CANDIDATE_TAGS:
        nodes.append(root)
    if hasattr(root, "find_all"):
        nodes.extend(root.find_all(NOTES_HEADING_CANDIDATE_TAGS))
    for node in nodes:
        marker = id(node)
        if marker in seen:
            continue
        seen.add(marker)
        if _is_notes_section_heading(node, protected_ids):
            yield node

def _is_relationship_chrome(item):
    if not isinstance(item, Tag):
        return False
    if item.name in ("hr", "br"):
        return True
    if item.name == "p" and _is_blank_text(item.get_text()) and not _has_non_text_or_math(item):
        return True
    return False

def _region_parent_for_heading(heading):
    wrapper = _nearest_explicit_note_wrapper(heading)
    if wrapper is not None:
        return wrapper
    return heading.parent

def _children_after_heading(parent, heading):
    if parent is None:
        return []
    started = False
    items = []
    for child in parent.children:
        if not started:
            if child is heading:
                started = True
            elif isinstance(child, Tag) and _tag_is_descendant_or_self(heading, child):
                started = True
            continue
        items.append(child)
    return items

def _containers_matching_item(item, containers):
    matched = []
    if not isinstance(item, Tag):
        return matched
    for container in containers:
        if item is container or _tag_is_descendant_or_self(item, container):
            matched.append(container)
            continue
        if _tag_is_descendant_or_self(container, item) and _is_explicit_note_wrapper(item):
            matched.append(container)
    return matched

def _locally_following_note_containers(heading, containers):
    if heading is None or not containers:
        return []
    parent = _region_parent_for_heading(heading)
    if parent is None:
        return []
    wrapper = _nearest_explicit_note_wrapper(heading)
    heading_parent = heading.parent
    scoped = []
    for container in containers:
        if wrapper is not None:
            if container is wrapper or _tag_is_descendant_or_self(container, wrapper):
                scoped.append(container)
            continue
        if heading_parent is None:
            continue
        if container.parent is heading_parent or container is heading_parent:
            scoped.append(container)
            continue
        if _tag_is_descendant_or_self(container, heading_parent):
            scoped.append(container)
    if not scoped:
        return []

    matched = []
    seen = set()
    started = False
    for item in _children_after_heading(parent, heading):
        if isinstance(item, (Comment, ProcessingInstruction)):
            continue
        if isinstance(item, NavigableString):
            if _is_blank_text(str(item)):
                continue
            if not started:
                return []
            break
        if not isinstance(item, Tag):
            continue
        if _is_relationship_chrome(item):
            continue
        hits = _containers_matching_item(item, scoped)
        if hits:
            started = True
            for container in hits:
                marker = id(container)
                if marker in seen:
                    continue
                seen.add(marker)
                matched.append(container)
            continue
        if not started:
            return []
        break
    return matched

def _heading_preceding_orphan_run(items, run, protected_ids):
    run_ids = {id(item) for item in run}
    preceding = None
    for item in items:
        if id(item) in run_ids:
            break
        preceding = item
    if not _is_notes_section_heading(preceding, protected_ids):
        return None
    note_blocks = [
        item
        for item in run
        if isinstance(item, Tag)
        and _is_orphan_note_block(item, protected_ids=protected_ids)
    ]
    if not note_blocks:
        return None
    if not _locally_following_note_containers(preceding, note_blocks):
        return None
    return preceding

def _is_notes_skippable_chrome(item, protected_ids=None, emptied_container_ids=()):
    if isinstance(item, NavigableString):
        return _is_blank_text(str(item))
    if not isinstance(item, Tag):
        return False
    if item.name in CHAPTER_CONTAINER_TAGS or item.name == "[document]":
        return False
    if _notes_node_is_protected(item, protected_ids):
        return False
    if item.name in ("hr", "br"):
        return True
    if _is_explicit_note_wrapper(item) or id(item) in emptied_container_ids:
        return _is_blank_text(item.get_text())
    if item.name == "p" and _is_blank_text(item.get_text()):
        return True
    return False

def _container_clear_except_heading_and_chrome(
    container, heading, protected_ids, emptied_container_ids=()
):
    if not isinstance(container, Tag):
        return False
    for child in container.children:
        if isinstance(child, (Comment, ProcessingInstruction)):
            continue
        if isinstance(child, NavigableString):
            if _is_blank_text(str(child)):
                continue
            return False
        if not isinstance(child, Tag):
            continue
        if child is heading:
            continue
        if _tag_is_descendant_or_self(heading, child):
            if not _container_clear_except_heading_and_chrome(
                child, heading, protected_ids, emptied_container_ids
            ):
                return False
            continue
        if _is_notes_skippable_chrome(child, protected_ids, emptied_container_ids):
            continue
        return False
    return True

def _explicit_wrappers_to_remove(heading, protected_ids, emptied_container_ids=()):
    wrappers = []
    current = heading.parent
    while isinstance(current, Tag):
        if current.name in CHAPTER_CONTAINER_TAGS or current.name == "[document]":
            break
        if not _is_explicit_note_wrapper(current):
            break
        if not _container_clear_except_heading_and_chrome(
            current, heading, protected_ids, emptied_container_ids
        ):
            break
        wrappers.append(current)
        current = current.parent
    return wrappers

def _preceding_chrome_siblings(tag, protected_ids, emptied_container_ids=()):
    collected = []
    sibling = getattr(tag, "previous_sibling", None)
    while sibling is not None:
        if isinstance(sibling, (Comment, ProcessingInstruction)):
            sibling = sibling.previous_sibling
            continue
        if isinstance(sibling, NavigableString):
            if _is_blank_text(str(sibling)):
                sibling = sibling.previous_sibling
                continue
            break
        if isinstance(sibling, Tag) and _is_notes_skippable_chrome(
            sibling, protected_ids, emptied_container_ids
        ):
            collected.append(sibling)
            sibling = sibling.previous_sibling
            continue
        break
    return collected

def _renderer_evidence_for_heading(heading, soup, document, evidence_items):
    for item in evidence_items or ():
        if getattr(item, "heading", None) is not heading:
            continue
        if getattr(item, "document", None) != document:
            continue
        targets = getattr(item, "targets", ()) or ()
        if not targets:
            continue
        if not _tag_belongs_to_root(heading, soup):
            continue
        return True
    return False

def _notes_heading_tail_chrome(heading, root, protected_ids, emptied_container_ids=()):
    """Validate the DOM suffix without flattening unrelated sibling containers."""
    chrome = []
    current = heading
    while current is not root:
        for sibling in current.next_siblings:
            if isinstance(sibling, (Comment, ProcessingInstruction)):
                continue
            if isinstance(sibling, Tag) and sibling.name in ("script", "style", "noscript"):
                continue
            if not _is_notes_skippable_chrome(
                sibling, protected_ids, emptied_container_ids
            ):
                return None
            if isinstance(sibling, Tag):
                chrome.append(sibling)
        current = current.parent
    return chrome

def _decompose_notes_heading_nodes(tags, heading, document):
    if heading is None or heading.parent is None:
        return []
    label = _normalize_notes_heading_text(_notes_heading_visible_text(heading))
    record = OrphanNoteRemoval(
        document=document,
        text=" ".join(heading.stripped_strings)[:160],
        tag_name=heading.name or "",
        tag_id=str(heading.get("id", "") or ""),
        classes=tuple(heading.get("class", []) or ()),
        label=label,
    )
    unique = []
    for tag in tags:
        if not isinstance(tag, Tag) or tag.parent is None:
            continue
        unique.append(tag)
    top = []
    for tag in unique:
        if any(
            tag is other or _tag_is_descendant_or_self(tag, other) for other in top
        ):
            continue
        top = [
            other
            for other in top
            if not _tag_is_descendant_or_self(other, tag)
        ]
        top.append(tag)
    for tag in top:
        if tag.parent is not None:
            tag.decompose()
    return [record]

def _remove_empty_notes_section_chrome(
    soup,
    *,
    document="",
    protected_ids=None,
    orphan_heading_evidence=None,
    renderer_heading_evidence=(),
    removed_note_ancestors=(),
):
    protected_ids = {
        str(value) for value in (protected_ids or ()) if str(value)
    }
    # Evidence only authorizes empty containers in this exact rendered tree.
    emptied_container_ids = {
        id(tag)
        for tag in removed_note_ancestors
        if tag.parent is not None
        and _tag_belongs_to_root(tag, soup)
        and _is_blank_text(tag.get_text())
        and not _notes_node_is_protected(tag, protected_ids)
    }
    items = _orphan_content_items(soup, protected_ids=protected_ids)
    heading = None
    for item in reversed(items):
        if _is_notes_skippable_chrome(item, protected_ids, emptied_container_ids):
            continue
        if _is_notes_section_heading(item, protected_ids):
            heading = item
        break
    if heading is None:
        return []

    root = soup.find("body")
    if root is None:
        root = soup
    chrome = _notes_heading_tail_chrome(
        heading, root, protected_ids, emptied_container_ids
    )
    if chrome is None:
        return []

    has_a = (
        orphan_heading_evidence is not None and heading is orphan_heading_evidence
    )
    has_b = _renderer_evidence_for_heading(
        heading, soup, document, renderer_heading_evidence
    )
    wrapper = _nearest_explicit_note_wrapper(heading)
    has_c = False
    if wrapper is not None:
        has_c = _container_clear_except_heading_and_chrome(
            wrapper, heading, protected_ids, emptied_container_ids
        )
    elif (
        _is_explicit_note_wrapper(heading)
        and heading.name not in CHAPTER_CONTAINER_TAGS
    ):
        has_c = True
    if not (has_a or has_b or has_c):
        return []

    if wrapper is not None and not _container_clear_except_heading_and_chrome(
        wrapper, heading, protected_ids, emptied_container_ids
    ):
        return []

    to_remove = [heading]
    to_remove.extend(item for item in chrome if isinstance(item, Tag))
    wrappers = _explicit_wrappers_to_remove(heading, protected_ids, emptied_container_ids)
    to_remove.extend(wrappers)
    outer = wrappers[-1] if wrappers else heading
    to_remove.extend(
        _preceding_chrome_siblings(outer, protected_ids, emptied_container_ids)
    )
    records = _decompose_notes_heading_nodes(to_remove, heading, document)
    if records:
        logger.debug(
            "Removed empty notes section heading %r in %s",
            records[0].label,
            document or "<unknown>",
        )
    return records
