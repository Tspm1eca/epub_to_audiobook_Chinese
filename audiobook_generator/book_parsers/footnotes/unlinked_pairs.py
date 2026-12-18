"""Promote 1:1 unlinked body markers and chapter-end notes into noterefs.

Calibre-converted books often keep footnote marks as styled ``<a>`` without
``href``, plus a matching chapter-end block that starts with the same label
and a return symbol. Those never enter the link graph, so the renderer cannot
transplant them and orphan cleanup deletes both the mark and the note.

When a chapter-end orphan label has exactly as many body markers as notes,
pair them in document order and synthesize the same noteref records the
extractor and renderer already understand.
"""

from collections import defaultdict

from bs4 import Tag

from .marker_text import NOTE_SYMBOL_PATTERN, is_marker_text
from .note_shapes import (
    NOTE_MARKER_BLOCK_TAGS,
    _contains_protected_anchor,
    _href_is_usable,
    _is_math_protected_superscript,
    _is_orphan_note_block,
    _is_styled_unlinked_citation_marker,
    _is_visual_superscript_marker,
    _orphan_content_items,
    _orphan_note_leading_label,
    _orphan_suffix_run_from_items,
)
from .models import Detection, FragmentTarget, LinkRecord
from .tree_index import tagged_enter


UNLINKED_PAIR_REASON = "accepted: unlinked-marker-note-pair"


def synthesize_unlinked_noterefs(store, detections, detector=None):
    """Return extra accepted noterefs for stable unlinked marker/note pairs."""
    documents = getattr(store, "documents", None)
    if not isinstance(documents, dict) or not documents:
        return []

    claimed_sources, claimed_targets = _claimed_elements(detections)
    protected_by_document = _protected_fragments(store, detector)
    next_synthetic_id = _synthetic_id_factory(detector)
    synthesized = []
    names = list(getattr(store, "spine_order", None) or documents.keys())
    for document in names:
        soup = store.get_soup(document) if hasattr(store, "get_soup") else None
        if soup is None:
            soup = documents.get(document)
        if soup is None:
            continue
        synthesized.extend(
            _synthesize_document_pairs(
                store,
                document,
                soup,
                protected_ids=protected_by_document.get(document, set()),
                claimed_sources=claimed_sources,
                claimed_targets=claimed_targets,
                next_synthetic_id=next_synthetic_id,
            )
        )
    return synthesized


def _claimed_elements(detections):
    sources = set()
    targets = set()
    for detection in detections or ():
        if not getattr(detection, "accepted", False):
            continue
        source = getattr(getattr(detection, "link", None), "source_element", None)
        if source is not None:
            sources.add(id(source))
        if getattr(detection, "kind", None) != "noteref":
            continue
        target = getattr(getattr(detection, "link", None), "target_element", None)
        if target is not None:
            targets.add(id(target))
            targets.update(id(child) for child in target.find_all(True))
    return sources, targets


def _protected_fragments(store, detector):
    protected = defaultdict(set)
    graph = getattr(detector, "graph", None) if detector is not None else None
    for link in getattr(graph, "links", ()) or ():
        target = getattr(link, "target", None)
        if target is None or not getattr(target, "fragment", None):
            continue
        document = getattr(target, "document", None) or ""
        protected[document].add(str(target.fragment))
    return protected


def _synthetic_id_factory(detector):
    if detector is not None:
        next_id = getattr(detector, "_next_synthetic_id", None)
        if callable(next_id):
            return next_id

    counter = [0]

    def next_id():
        counter[0] += 1
        return counter[0]

    return next_id


def _synthesize_document_pairs(
    store,
    document,
    soup,
    *,
    protected_ids,
    claimed_sources,
    claimed_targets,
    next_synthetic_id,
):
    items = _orphan_content_items(soup, protected_ids=protected_ids)
    run, labels = _orphan_suffix_run_from_items(items, protected_ids)
    if not labels:
        return []

    suffix_ids = _tag_ids_in_run(run)
    notes_by_label = defaultdict(list)
    for item in run:
        if not isinstance(item, Tag):
            continue
        if not _is_orphan_note_block(item, protected_ids=protected_ids):
            continue
        if _note_already_claimed(item, claimed_targets):
            continue
        label = _orphan_note_leading_label(item)
        if not label or not _orphan_note_payload(item, label):
            continue
        notes_by_label[label].append(item)

    markers_by_label = defaultdict(list)
    for tag in soup.find_all(True):
        label = _pairable_body_marker_label(
            tag,
            protected_ids=protected_ids,
            suffix_ids=suffix_ids,
            claimed_sources=claimed_sources,
        )
        if label is None or label not in notes_by_label:
            continue
        markers_by_label[label].append(tag)

    synthesized = []
    for label, notes in notes_by_label.items():
        markers = markers_by_label.get(label, ())
        if len(markers) != len(notes) or not markers:
            continue
        notes = sorted(notes, key=_document_order)
        markers = sorted(markers, key=_document_order)
        for marker, note in zip(markers, notes):
            detection = _make_pair_detection(
                store,
                document,
                marker,
                note,
                next_synthetic_id,
            )
            if detection is None:
                continue
            synthesized.append(detection)
            claimed_sources.add(id(marker))
            claimed_targets.add(id(note))
            claimed_targets.update(id(child) for child in note.find_all(True))
    return synthesized


def _tag_ids_in_run(run):
    ids = set()
    for item in run:
        if not isinstance(item, Tag):
            continue
        ids.add(id(item))
        ids.update(id(child) for child in item.find_all(True))
    return ids


def _note_already_claimed(block, claimed_targets):
    if id(block) in claimed_targets:
        return True
    return any(id(child) in claimed_targets for child in block.find_all(True))


def _orphan_note_payload(block, label):
    text = NOTE_SYMBOL_PATTERN.sub("", block.get_text()).strip()
    if not text or text == label:
        return ""
    if text.startswith(label):
        return text[len(label):].lstrip(" \t.:：、,，。")
    return text


def _pairable_body_marker_label(
    tag,
    *,
    protected_ids,
    suffix_ids,
    claimed_sources,
):
    if id(tag) in suffix_ids or id(tag) in claimed_sources:
        return None
    if tag.name in NOTE_MARKER_BLOCK_TAGS:
        return None
    if tag.find(True):
        return None
    if _contains_protected_anchor(tag, protected_ids):
        return None
    if _href_is_usable(tag.get("href")):
        return None
    parent_link = tag.find_parent("a")
    if parent_link is not None and _href_is_usable(parent_link.get("href")):
        return None
    if parent_link is not None:
        return None
    text = tag.get_text(strip=True)
    if not is_marker_text(text):
        return None
    if _is_math_protected_superscript(tag):
        return None
    container = tag.find_parent(NOTE_MARKER_BLOCK_TAGS) or tag.parent
    if not isinstance(container, Tag) or container.get_text(strip=True) == text:
        return None
    if _is_visual_superscript_marker(tag) or _is_styled_unlinked_citation_marker(tag):
        return text
    return None


def _document_order(tag):
    return tagged_enter(tag) or 0


def _make_pair_detection(store, document, marker, note, next_synthetic_id):
    synthetic_id = next_synthetic_id()
    fragment = f"__unlinked_note_{synthetic_id}"
    while store.find(document, fragment) is not None:
        synthetic_id = next_synthetic_id()
        fragment = f"__unlinked_note_{synthetic_id}"
    target = FragmentTarget(document, fragment)
    link = LinkRecord(
        source_document=document,
        source_element=marker,
        href=f"{document}#{fragment}",
        target=target,
        target_element=note,
        source_index=None,
        synthetic_id=synthetic_id,
    )
    return Detection(
        link,
        "noteref",
        True,
        (UNLINKED_PAIR_REASON,),
    )
