"""Classify and remove unlinked visual superscripts."""

import logging
from dataclasses import dataclass, field

import regex as re
from bs4 import Comment, NavigableString, ProcessingInstruction, Tag

from .marker_text import (
    NOTEREF_ROLE_TOKENS,
    NOTEREF_TYPE_TOKENS,
    has_token,
    is_marker_text,
)
from .note_shapes import (
    HEADING_TAGS,
    NOTE_MARKER_BLOCK_TAGS,
    PROTECTED_STRUCTURE_TAGS,
    UNLINKED_NOTE_NUMBER_PATTERN,
    _contains_protected_anchor,
    _has_non_text_content,
    _is_complete_bracketed_citation_text,
    _is_math_protected_superscript,
    _is_orphan_note_block,
    _is_visual_superscript_marker,
    _normalized_marker_number,
    _orphan_content_items,
    _orphan_suffix_run_from_items,
    _previous_significant_char,
    _tag_has_own_style,
)

logger = logging.getLogger(__name__)

@dataclass(frozen=True)


class UnlinkedMarkerRemoval:
    document: str
    text: str
    tag_name: str
    tag_id: str = ""
    classes: tuple = ()
    context: str = ""
    fingerprint: tuple = ()
    is_visual_superscript: bool = False
    reason: str = ""

@dataclass(frozen=True)


class UnlinkedMarkerDiagnostic:
    document: str
    text: str
    context: str
    reason: str
    kind: str = "uncertain"


@dataclass(frozen=True)


class VisualMarkerVerdict:
    action: str
    reason: str
    tags: tuple
    text: str
    context: str = ""
    is_split_run: bool = False


@dataclass


class UnlinkedVisualMarkerAnalysis:
    verdicts_by_node_id: dict = field(default_factory=dict)
    diagnostics: list = field(default_factory=list)

    def verdict_for(self, tag):
        return self.verdicts_by_node_id.get(id(tag))

    def is_confirmed(self, tag):
        verdict = self.verdict_for(tag)
        return verdict is not None and verdict.action == "confirm"

    def unique_verdicts(self):
        seen = set()
        verdicts = []
        for verdict in self.verdicts_by_node_id.values():
            key = tuple(id(tag) for tag in verdict.tags)
            if key in seen:
                continue
            seen.add(key)
            verdicts.append(verdict)
        return tuple(verdicts)


@dataclass


class _VisualMarkerCandidate:
    tags: tuple
    text: str
    number: object
    style_key: tuple
    segment: int
    citation_position: bool
    math_protected: bool
    explicit_noteref: bool
    context: str
    is_split_run: bool = False
    action: str = "uncertain"
    reason: str = "insufficient citation evidence"


class MarkerRemovalReport(list):
    """Structured marker removals with list behavior plus diagnostics."""

    def __init__(self, iterable=(), *, diagnostics=None, analysis=None):
        super().__init__(iterable)
        self.diagnostics = list(diagnostics or ())
        self.analysis = analysis

    @property
    def records(self):
        return tuple(self)

SQUARE_BRACKETED_CITATION_PATTERN = re.compile(
    r"(?:\[\d{1,5}\]|［\d{1,5}］)"
)
STANDALONE_BRACKETED_CITATIONS_PATTERN = re.compile(
    r"(?:\s*(?:\[\d{1,5}\]|［\d{1,5}］))+\s*"
)
_BRACKET_PAIRS = (
    ("[", "]"),
    ("［", "］"),
    ("(", ")"),
    ("（", "）"),
)

NOTE_MARKER_BOUNDARY_CHARS = frozenset("。！？…」』）〉》】")
CITATION_PREV_CHARS = frozenset("。！？…」』〉》】!?\"'")
CITATION_NEXT_CHARS = frozenset("。！？…!?")

def _cleanup_visual_marker_analysis(soup, *, document="", protected_ids=None, analysis=None
):
    """Keep original evidence for repeated cleanup of the same DOM."""
    # Python-only state: do not serialize this into the EPUB markup or
    # recompute evidence after cleanup has removed a conflicting marker.
    cached = soup.__dict__.get("_cleanup_visual_marker_analysis")
    if cached is not None:
        return cached
    if analysis is None:
        analysis = analyze_unlinked_visual_markers(
            soup, document=document, protected_ids=protected_ids
        )
    soup.__dict__["_cleanup_visual_marker_analysis"] = analysis
    return analysis

def analyze_unlinked_visual_markers(soup, *, document="", protected_ids=None
):
    """Read-only classification of unlinked visual superscripts in one document."""
    protected_ids = {str(value) for value in (protected_ids or ())}
    analysis = UnlinkedVisualMarkerAnalysis()
    items = _orphan_content_items(soup, protected_ids=protected_ids)
    segments = _heading_segments_from_items(items)
    item_segment = {}
    segment_unique_notes = []
    for index, segment_items in enumerate(segments):
        _, labels = _orphan_suffix_run_from_items(
            segment_items, protected_ids
        )
        counts = {}
        for label in labels:
            number = _normalized_marker_number(label)
            if number is None:
                continue
            counts[number] = counts.get(number, 0) + 1
        segment_unique_notes.append(
            {number for number, count in counts.items() if count == 1}
        )
        for item in segment_items:
            if isinstance(item, Tag):
                item_segment[id(item)] = index

    logical_candidates = _collect_visual_marker_candidates(
        soup, protected_ids, item_segment
    )
    groups = {}
    for candidate in logical_candidates:
        if candidate.math_protected and candidate.explicit_noteref:
            candidate.action = "uncertain"
            candidate.reason = "math and citation evidence conflict"
        elif candidate.math_protected:
            candidate.action = "protect"
            candidate.reason = "math structure"
        elif candidate.explicit_noteref:
            candidate.action = "confirm"
            candidate.reason = "explicit noteref semantics"
        elif _is_complete_bracketed_citation_text(candidate.text):
            candidate.action = "confirm"
            candidate.reason = "bracketed visual citation"
        groups.setdefault(
            (candidate.segment, candidate.style_key), []
        ).append(candidate)

    for key, members in groups.items():
        unique_notes = (
            segment_unique_notes[key[0]]
            if 0 <= key[0] < len(segment_unique_notes)
            else set()
        )
        _apply_chapter_note_confirmation(
            members, unique_notes, document, analysis
        )

    for candidate in logical_candidates:
        verdict = VisualMarkerVerdict(
            action=candidate.action,
            reason=candidate.reason,
            tags=candidate.tags,
            text=candidate.text,
            context=candidate.context,
            is_split_run=candidate.is_split_run,
        )
        for tag in candidate.tags:
            analysis.verdicts_by_node_id[id(tag)] = verdict
        if candidate.action == "uncertain":
            analysis.diagnostics.append(
                UnlinkedMarkerDiagnostic(
                    document=document,
                    text=candidate.text,
                    context=candidate.context,
                    reason=candidate.reason,
                )
            )
    return analysis

def _collect_visual_marker_candidates(soup, protected_ids, item_segment):
    candidates = []
    consumed = set()
    for tag in soup.find_all(True):
        if id(tag) in consumed:
            continue
        if not _is_visual_superscript_marker(tag):
            text = _styled_square_bracket_citation_value(tag, protected_ids)
            if text is None:
                continue
            candidate = _visual_marker_candidate_from_tags(
                (tag,),
                text,
                is_split=False,
                protected_ids=protected_ids,
                item_segment=item_segment,
            )
            if candidate is not None:
                consumed.add(id(tag))
                candidates.append(candidate)
            continue

        if _is_visual_superscript_root(tag):
            run = _visual_superscript_run(tag)
            groups = _complete_bracketed_visual_groups(run)
            if groups:
                for group_tags, group_text in groups:
                    if group_tags[0] is not tag:
                        continue
                    # Claim each complete group before nested digits, including
                    # when a link, protected anchor or image keeps the group.
                    _consume_visual_superscript_run(group_tags, consumed)
                    if not _visual_superscript_run_is_removable(
                        group_tags, protected_ids
                    ):
                        continue
                    candidate = _visual_marker_candidate_from_tags(
                        group_tags,
                        group_text,
                        is_split=True,
                        protected_ids=protected_ids,
                        item_segment=item_segment,
                    )
                    if candidate is not None:
                        candidates.append(candidate)
                if id(tag) in consumed:
                    continue

        text = _unlinked_note_marker_value(tag)
        if text is None or _unlinked_marker_is_protected(
            tag, protected_ids
        ):
            continue
        consumed.add(id(tag))
        candidate = _visual_marker_candidate_from_tags(
            (tag,),
            text,
            is_split=False,
            protected_ids=protected_ids,
            item_segment=item_segment,
        )
        if candidate is not None:
            candidates.append(candidate)
    return candidates


def _consume_visual_superscript_run(run, consumed):
    for piece in run:
        consumed.add(id(piece))
        consumed.update(id(child) for child in piece.find_all(True))


def _is_incomplete_bracketed_citation_prefix(text):
    if not text:
        return True
    for open_b, _close_b in _BRACKET_PAIRS:
        if text == open_b:
            return True
        if text.startswith(open_b):
            inner = text[len(open_b):]
            if inner.isdigit() and len(inner) <= 5:
                return True
    return False


def _complete_bracketed_visual_groups(run):
    """Cut sibling superscripts into complete paired-bracket groups.

    Groups are aligned to whole sibling nodes. A single node that already
    holds a complete citation is left to the single-node path.
    """
    if len(run) < 2:
        return []
    texts = [piece.get_text(strip=True) for piece in run]
    groups = []
    index = 0
    while index < len(run):
        matched = False
        concat = ""
        for end in range(index + 1, len(run) + 1):
            concat += texts[end - 1]
            if end == index + 1:
                if not _is_incomplete_bracketed_citation_prefix(concat):
                    break
                continue
            if _is_complete_bracketed_citation_text(concat):
                groups.append((tuple(run[index:end]), concat))
                index = end
                matched = True
                break
            if not _is_incomplete_bracketed_citation_prefix(concat):
                break
        if not matched:
            index += 1
    return groups


def _visual_marker_candidate_from_tags(
    tags, text, *, is_split, protected_ids, item_segment
):
    tag = tags[0]
    block = tag.find_parent(NOTE_MARKER_BLOCK_TAGS)
    if _is_orphan_note_block(block, protected_ids=protected_ids):
        return None
    if is_split:
        container = block or tag.parent
        if not container or container.get_text(strip=True) == text:
            return None
    parent = tag.parent
    return _VisualMarkerCandidate(
        tags=tags,
        text=text,
        number=_normalized_marker_number(text),
        style_key=_visual_superscript_style_key(tags[0]),
        segment=_segment_id_for_tag(tag, item_segment),
        citation_position=_has_visual_citation_position(
            tag, run=tags if is_split else None, text=text
        ),
        math_protected=(
            not is_split and _is_math_protected_superscript(tag)
        ),
        explicit_noteref=any(
            _has_explicit_noteref_semantics(node)
            for piece in tags
            for node in (piece, *piece.find_all(True))
        ),
        context=" ".join(parent.stripped_strings)[:120]
        if parent is not None
        else "",
        is_split_run=is_split,
    )

def _apply_chapter_note_confirmation(members, unique_notes, document, analysis
):
    if not members or not _visual_style_key_has_features(
        members[0].style_key
    ):
        return

    numbered_members = [
        member for member in members if member.number is not None
    ]
    if (
        len({member.number for member in numbered_members}) < 3
        or not _numbers_strictly_increase(numbered_members)
    ):
        return

    matched = [
        member
        for member in numbered_members
        if member.citation_position
        and member.number in unique_notes
        and not member.math_protected
        and member.action != "protect"
        and "conflict" not in member.reason
    ]
    if len({member.number for member in matched}) >= 3 and len(matched) >= 3:
        for member in matched:
            if member.action == "confirm":
                continue
            member.action = "confirm"
            member.reason = "chapter note correspondence"
        return

    unconfirmed_members = [
        member for member in numbered_members if member.action != "confirm"
    ]
    if not unconfirmed_members:
        return
    analysis.diagnostics.append(
        UnlinkedMarkerDiagnostic(
            document=document,
            text=",".join(
                str(member.number) for member in unconfirmed_members
            ),
            context=unconfirmed_members[0].context,
            reason="suspected note-marker group without matching notes",
            kind="suspected_group",
        )
    )

def _visual_style_key_has_features(style_key):
    if not style_key or len(style_key) < 3:
        return False
    _, classes, style = style_key
    return bool(classes) or bool(style)

def _numbers_strictly_increase(members):
    previous = None
    for member in members:
        number = member.number
        if number is None:
            return False
        if previous is not None and number <= previous:
            return False
        previous = number
    return True

def _heading_segments_from_items(items):
    segments = []
    current = []
    for item in items:
        if isinstance(item, Tag) and item.name in HEADING_TAGS:
            if current:
                segments.append(current)
                current = []
            current.append(item)
            continue
        current.append(item)
    if current:
        segments.append(current)
    return segments or [list(items)]

def _segment_id_for_tag(tag, item_segment):
    current = tag
    while current is not None:
        if id(current) in item_segment:
            return item_segment[id(current)]
        parent = getattr(current, "parent", None)
        current = parent if isinstance(parent, Tag) else None
    return 0

def _visual_superscript_style_key(tag):
    root = tag
    parent = getattr(tag, "parent", None)
    if not _is_visual_superscript_root(tag) and parent is not None:
        if _is_visual_superscript_root(parent):
            root = parent
    style = re.sub(r"\s+", "", str(root.get("style", "") or "")).lower()
    classes = tuple(sorted(root.get("class", []) or ()))
    return (root.name, classes, style)

def _has_explicit_noteref_semantics(tag):
    current = tag
    while isinstance(current, Tag):
        if (
            current.name in NOTE_MARKER_BLOCK_TAGS
            and current is not tag
        ):
            break
        if has_token(current, "role", NOTEREF_ROLE_TOKENS):
            return True
        if has_token(current, "epub:type", NOTEREF_TYPE_TOKENS):
            return True
        parent = current.parent
        current = parent if isinstance(parent, Tag) else None
    return False

def _is_complete_square_bracketed_citation_text(text):
    payload = " ".join(str(text or "").split())
    return bool(
        payload and SQUARE_BRACKETED_CITATION_PATTERN.fullmatch(payload)
    )

def _styled_square_bracket_citation_value(tag, protected_ids):
    """Leaf classed/styled span whose whole text is `[34]` / `［34］`."""
    if tag.name in NOTE_MARKER_BLOCK_TAGS:
        return None
    if tag.find(True):
        return None
    if tag.has_attr("href") or tag.find_parent("a") or tag.find("a"):
        return None
    if _unlinked_marker_is_protected(tag, protected_ids):
        return None
    if not _tag_has_own_style(tag):
        return None
    text = tag.get_text(strip=True)
    if not _is_complete_square_bracketed_citation_text(text):
        return None
    container = tag.find_parent(NOTE_MARKER_BLOCK_TAGS)
    if not container or container.get_text(strip=True) == text:
        return None
    return text

def _has_visual_citation_position(tag, run=None, text=None):
    first = run[0] if run else tag
    last = run[-1] if run else tag
    previous = _previous_significant_char(first)
    if previous and previous in CITATION_PREV_CHARS:
        return True
    if text is None:
        if run:
            text = "".join(piece.get_text(strip=True) for piece in run)
        else:
            text = tag.get_text(strip=True)
    if not _is_complete_bracketed_citation_text(text):
        return False
    nxt = _next_significant_char(last)
    return bool(nxt and nxt in CITATION_NEXT_CHARS)

def _next_significant_char(tag):
    block = tag.find_parent(NOTE_MARKER_BLOCK_TAGS) or tag.parent
    node = tag
    while node is not None and node is not block:
        sibling = node.next_sibling
        while sibling is not None:
            char = _first_significant_char_in(sibling, block)
            if char:
                return char
            sibling = sibling.next_sibling
        parent = getattr(node, "parent", None)
        node = parent if isinstance(parent, Tag) else None
    return None

def _first_significant_char_in(node, block):
    if isinstance(node, NavigableString) and not isinstance(
        node, (Comment, ProcessingInstruction)
    ):
        for char in str(node):
            if not char.isspace():
                return char
        return None
    if not isinstance(node, Tag) or node is block:
        return None
    if node.name in NOTE_MARKER_BLOCK_TAGS:
        return None
    for child in node.descendants:
        if isinstance(child, NavigableString) and not isinstance(
            child, (Comment, ProcessingInstruction)
        ):
            for char in str(child):
                if not char.isspace():
                    return char
    return None

def remove_unlinked_note_markers(soup, *, document="", protected_ids=None, analysis=None
):
    """Remove confirmed unlinked visual superscripts and repeated non-superscript markers."""
    protected_ids = {str(value) for value in (protected_ids or ())}
    analysis = _cleanup_visual_marker_analysis(
        soup, document=document, protected_ids=protected_ids, analysis=analysis
    )
    candidates = []

    for tag in soup.find_all(True):
        if _is_visual_superscript_marker(tag):
            continue
        marker_value = _unlinked_note_marker_value(tag)
        if marker_value is None or _unlinked_marker_is_protected(
            tag, protected_ids
        ):
            continue
        candidates.append(
            (
                tag,
                marker_value,
                _has_note_marker_boundary(tag),
            )
        )

    removals = MarkerRemovalReport(
        diagnostics=list(analysis.diagnostics),
        analysis=analysis,
    )
    removals.extend(_remove_standalone_bracketed_citations(
        soup, analysis, document, protected_ids
    ))
    consumed = set()
    for verdict in analysis.unique_verdicts():
        if verdict.action != "confirm":
            continue
        removals.extend(
            _remove_confirmed_visual_verdict(
                verdict, document, consumed, protected_ids
            )
        )

    candidates_by_fingerprint = {}
    for tag, marker_value, has_boundary in candidates:
        if tag.parent is None:
            continue
        fingerprint = _unlinked_note_marker_fingerprint(tag)
        if fingerprint is None:
            continue
        candidates_by_fingerprint.setdefault(fingerprint, []).append(
            (tag, marker_value, has_boundary)
        )

    for grouped in candidates_by_fingerprint.values():
        sequence = []
        for candidate in grouped:
            if sequence and not _marker_sequence_continues(
                sequence[-1], candidate
            ):
                removals.extend(
                    _remove_note_marker_sequence(sequence, document)
                )
                sequence = []
            sequence.append(candidate)
        removals.extend(_remove_note_marker_sequence(sequence, document))

    if analysis.diagnostics:
        logger.debug(
            "Retained %d unlinked visual markers in %s",
            sum(
                1
                for item in analysis.diagnostics
                if item.kind == "uncertain"
            ),
            document or "<unknown>",
        )
    if removals:
        logger.debug("Removed %d unlinked note markers", len(removals))

    return removals


def _remove_standalone_bracketed_citations(soup, analysis, document, protected_ids):
    """Remove citation-only paragraphs beside confirmed inline citations."""
    evidence_paragraphs = set()
    for verdict in analysis.unique_verdicts():
        if verdict.action != "confirm" or not _is_complete_bracketed_citation_text(
            verdict.text
        ):
            continue
        pieces = _logical_visual_candidate_pieces(verdict, set(), protected_ids)
        if pieces:
            paragraph = pieces[0].find_parent("p")
            if paragraph is not None:
                evidence_paragraphs.add(id(paragraph))
    if not evidence_paragraphs:
        return []

    candidates = []
    for paragraph in soup.find_all("p"):
        if not STANDALONE_BRACKETED_CITATIONS_PATTERN.fullmatch(
            paragraph.get_text().strip()
        ):
            continue
        if (
            paragraph.find_parent(tuple(PROTECTED_STRUCTURE_TAGS) + ("pre",))
            or paragraph.find(NOTE_MARKER_BLOCK_TAGS + ("math",))
            or not _visual_superscript_run_is_removable((paragraph,), protected_ids)
        ):
            continue
        neighbors = (paragraph.find_previous_sibling(), paragraph.find_next_sibling())
        if any(id(neighbor) in evidence_paragraphs for neighbor in neighbors):
            candidates.append(paragraph)

    # Select before removing paragraphs so deletion cannot create new evidence.
    removals = []
    for paragraph in candidates:
        removals.append(_unlinked_marker_removal_record(
            paragraph, document,
            reason="standalone bracketed citation next to confirmed citation",
        ))
        paragraph.decompose()
    return removals

def _unlinked_note_marker_value(tag):
    if tag.has_attr('href') or tag.find_parent('a') or tag.find('a'):
        return None
    if tag.find(True):
        return None

    marker_text = tag.get_text(strip=True)
    match = UNLINKED_NOTE_NUMBER_PATTERN.fullmatch(marker_text)
    visual_bracketed = (
        _is_visual_superscript_marker(tag)
        and _is_complete_bracketed_citation_text(marker_text)
    )
    if not match and not is_marker_text(marker_text) and not visual_bracketed:
        return None

    if _is_visual_superscript_marker(tag):
        if tag.name in NOTE_MARKER_BLOCK_TAGS:
            return None
        container = tag.find_parent(NOTE_MARKER_BLOCK_TAGS) or tag.parent
    elif match and match.group("bracketed"):
        container = tag.find_parent(NOTE_MARKER_BLOCK_TAGS)
    else:
        container = tag.parent
    if not container or container.get_text(strip=True) == marker_text:
        return None

    return marker_text

def _is_visual_superscript_root(tag):
    """True for an inline visual superscript, not merely a tag inside one."""
    if getattr(tag, "name", None) in NOTE_MARKER_BLOCK_TAGS:
        return False
    if getattr(tag, "name", None) == "sup":
        return True
    style = re.sub(r"\s+", "", str(tag.get("style", "") or "")).lower()
    return "vertical-align:super" in style

def _adjacent_visual_superscript_root(tag, *, before):
    node = tag.previous_sibling if before else tag.next_sibling
    while node is not None:
        if isinstance(node, NavigableString) and not str(node).strip():
            node = node.previous_sibling if before else node.next_sibling
            continue
        if isinstance(node, Tag) and _is_visual_superscript_root(node):
            return node
        return None
    return None

def _visual_superscript_run(tag):
    """Sibling visual-superscript roots around tag, allowing only whitespace between."""
    if not _is_visual_superscript_root(tag):
        return [tag]
    run = [tag]
    current = tag
    while True:
        previous = _adjacent_visual_superscript_root(current, before=True)
        if previous is None:
            break
        run.insert(0, previous)
        current = previous
    current = tag
    while True:
        nxt = _adjacent_visual_superscript_root(current, before=False)
        if nxt is None:
            break
        run.append(nxt)
        current = nxt
    return run

def _visual_superscript_run_is_removable(run, protected_ids):
    for piece in run:
        if piece.has_attr("href") or piece.find_parent("a") or piece.find("a"):
            return False
        if _unlinked_marker_is_protected(piece, protected_ids):
            return False
        if _has_non_text_content(piece):
            return False
    return True

def _decompose_visual_superscript_run(run, document, consumed, *, text, reason=""
):
    removals = []
    first = next((piece for piece in run if piece.parent is not None), None)
    if first is None:
        return removals
    record = _unlinked_marker_removal_record(
        first, document, reason=reason
    )
    removals.append(
        UnlinkedMarkerRemoval(
            document=record.document,
            text=text,
            tag_name=record.tag_name,
            tag_id=record.tag_id,
            classes=record.classes,
            context=record.context,
            fingerprint=record.fingerprint,
            is_visual_superscript=True,
            reason=reason,
        )
    )
    for piece in run:
        if piece.parent is None:
            continue
        consumed.add(id(piece))
        piece.decompose()
    return removals

def _logical_visual_candidate_pieces(verdict, consumed, protected_ids=None
):
    protected_ids = {
        str(value) for value in (protected_ids or ()) if str(value)
    }
    if any(id(piece) in consumed for piece in verdict.tags):
        return None
    pieces = []
    for piece in verdict.tags:
        if piece.parent is None:
            return None
        pieces.append(piece)
    if not _visual_superscript_run_is_removable(pieces, protected_ids):
        return None
    return pieces

def _remove_confirmed_visual_verdict(verdict, document, consumed, protected_ids=None
):
    pieces = _logical_visual_candidate_pieces(
        verdict, consumed, protected_ids
    )
    if not pieces:
        return []
    return _decompose_visual_superscript_run(
        pieces,
        document,
        consumed,
        text=verdict.text,
        reason=verdict.reason,
    )

def _unlinked_marker_is_protected(tag, protected_ids):
    if not protected_ids:
        return False
    if _contains_protected_anchor(tag, protected_ids):
        return True
    parent = tag.parent
    if parent is not None and getattr(parent, "name", None) == "sup":
        return _contains_protected_anchor(parent, protected_ids)
    return False

def _unlinked_marker_removal_record(tag, document="", reason=""):
    fingerprint = _unlinked_note_marker_fingerprint(tag) or ()
    parent = tag.parent
    return UnlinkedMarkerRemoval(
        document=document,
        text=tag.get_text(strip=True),
        tag_name=tag.name,
        tag_id=str(tag.get("id", "")),
        classes=tuple(tag.get("class", [])),
        context=" ".join(parent.stripped_strings)[:120]
        if parent is not None
        else "",
        fingerprint=fingerprint,
        is_visual_superscript=_is_visual_superscript_marker(tag),
        reason=reason,
    )

def _marker_sequence_continues(previous, current):
    previous_match = UNLINKED_NOTE_NUMBER_PATTERN.fullmatch(previous[1])
    current_match = UNLINKED_NOTE_NUMBER_PATTERN.fullmatch(current[1])
    if previous_match and current_match:
        previous_value = int(
            previous_match.group("bracketed") or previous_match.group("plain")
        )
        current_value = int(
            current_match.group("bracketed") or current_match.group("plain")
        )
        return current_value == previous_value + 1
    return previous[1] == current[1] and not previous_match and not current_match

def _unlinked_note_marker_fingerprint(tag):
    parent = tag.parent
    fingerprint = (
        tuple(sorted(tag.get('class', []))),
        re.sub(r'\s+', '', tag.get('style', '')),
        tag.get('role', ''),
        tag.get('epub:type', ''),
        tuple(sorted(parent.get('class', []))) if parent else (),
        re.sub(r'\s+', '', parent.get('style', '')) if parent else '',
    )

    return fingerprint if any(fingerprint) else None

def _has_note_marker_boundary(tag):
    if tag.name in NOTE_MARKER_BLOCK_TAGS:
        return False

    block = tag.find_parent(NOTE_MARKER_BLOCK_TAGS) or tag.parent
    previous = tag.previous_element
    while previous and previous is not block:
        if isinstance(previous, str):
            text = previous.rstrip()
            if text:
                return text[-1] in NOTE_MARKER_BOUNDARY_CHARS
        previous = previous.previous_element

    return False

def _remove_note_marker_sequence(sequence, document=""):
    boundary_count = sum(candidate[2] for candidate in sequence)
    if len(sequence) < 3 or boundary_count < 2 or boundary_count * 2 < len(sequence):
        return []

    removals = []
    for tag, _, _ in sequence:
        removals.append(
            _unlinked_marker_removal_record(tag, document)
        )
        tag.decompose()

    return removals
