"""Extract note text from the original DOM without modifying it."""

import copy
import enum
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

from bs4 import BeautifulSoup, Comment, NavigableString, ProcessingInstruction, Tag

from ..chapter_layout import is_hidden, is_unspoken, remove_unspoken
from .detector import (
    BLOCK_TAGS,
    HEADING_TAGS,
)
from .document_store import DocumentStore
from .link_graph import LinkGraph
from .marker_text import (
    LEGACY_NOTE_WRAPPER_CLASSES,
    MARKER_PATTERN,
    NAVIGATION_BACKLINK_PATTERN,
    NOTE_SYMBOL_PATTERN,
    has_ascii_digit,
    inline_marker_text,
    is_numeric_label_continuation,
    is_semantic_note,
    preceding_text_is_blank,
)
from .models import (
    Detection,
    ExtractedNote,
    FragmentTarget,
    NoteReferenceSegment,
    NoteTextSegment,
)
from .tree_index import (
    element_at_path,
    is_descendant_or_self,
    items_inside,
    order_tags_by_document,
    tagged_document,
    tagged_enter,
    tagged_order,
    tag_path,
)

logger = logging.getLogger(__name__)

# Stamped on clone nodes so note-content walks can keep nested noterefs
# after backlink / label cleanup has changed sibling indexes.
_ATTR_NESTED_DETECTION = "_fn_nested_detection"
_BLOCK_TOKEN = object()
# Private-use sentinels so whitespace collapse cannot eat the markers.
_REF_OPEN = "\ue000"
_REF_CLOSE = "\ue001"
_MEDIA_TAGS = frozenset(("audio", "img", "math", "object", "svg", "video"))
_LABEL_FOLLOW_CHARS = ".:：、，,。)]）】」』"
_LABEL_SEPARATOR_STRIP = re.compile(r"^\s*[.:：、，,。]\s*")


EXTRACTION_BLOCK_TAGS = frozenset(BLOCK_TAGS)


class _ContinuationResolution(enum.Enum):
    """Three-way result of _ranges_from_reciprocal_continuations().

    RESOLVED: the returned ranges cover the whole group.
    NO_CONTINUATION: proven that none of the notes carries continuation
        blocks, so the group must not be merged.
    UNRESOLVED: this wrapper cannot be decided here; the caller keeps trying
        the generic resolution.
    """

    RESOLVED = "resolved"
    NO_CONTINUATION = "no-continuation"
    UNRESOLVED = "unresolved"


TEXT_BLOCK_TAGS = EXTRACTION_BLOCK_TAGS | frozenset(
    ("h1", "h2", "h3", "h4", "h5", "h6")
)


@dataclass(frozen=True)
class _TargetStart:
    target: FragmentTarget
    target_element: Tag
    start_block: Tag
    wrapper: Tag


@dataclass(frozen=True)
class _MultiBlockRun:
    wrapper: Tag
    start_block: Tag
    owned_blocks: Tuple[Tag, ...]


class FootnoteExtractor:
    def __init__(self, documents: DocumentStore, graph: LinkGraph, detections: Iterable[Detection]):
        self.documents = documents
        self.graph = graph
        self.detections = list(detections)
        self.notes: Dict[FragmentTarget, ExtractedNote] = {}
        self.ambiguous: Dict[FragmentTarget, str] = {}
        self._incoming = self._group_incoming()
        self._accepted_noterefs = [
            detection
            for detection in self.detections
            if detection.accepted
            and detection.kind == "noteref"
            and detection.link.target_element is not None
        ]
        self._noteref_by_source_id = {}
        for detection in self._accepted_noterefs:
            source = detection.link.source_element
            if source is not None:
                self._noteref_by_source_id[id(source)] = detection
        self._backlinks_by_document = defaultdict(list)
        for detection in self.detections:
            if detection.kind == "backlink":
                self._backlinks_by_document[detection.link.source_document].append(
                    detection
                )
        self._accepted_by_container: Dict[int, List[Tag]] = {}
        self.target_index = order_tags_by_document(
            detection.link.target_element for detection in self._accepted_noterefs
        )
        (
            self._ordered_noteref_sources_by_document,
            self._noteref_source_enters_by_document,
        ) = order_tags_by_document(
            detection.link.source_element
            for detection in self._accepted_noterefs
            if detection.link.source_element is not None
        )
        self._ordered_backlinks_by_document: Dict[str, List] = {}
        self._backlink_enters_by_document: Dict[str, List[int]] = {}
        for document, detections in self._backlinks_by_document.items():
            ordered = sorted(
                detections,
                key=lambda item: tagged_enter(item.link.source_element) or 0,
            )
            self._ordered_backlinks_by_document[document] = ordered
            self._backlink_enters_by_document[document] = [
                tagged_enter(item.link.source_element) or 0 for item in ordered
            ]
        self._target_elements = {
            detection.link.target: detection.link.target_element
            for detection in self._accepted_noterefs
            if detection.link.target is not None
        }
        (
            self._ordered_resolved_sources_by_document,
            self._resolved_source_enters_by_document,
        ) = order_tags_by_document(
            link.source_element
            for link in self.graph.links
            if link.target is not None
        )
        (
            self._ordered_detection_targets_by_document,
            self._detection_target_enters_by_document,
        ) = order_tags_by_document(
            detection.link.target_element
            for detection in self.detections
            if detection.link.target is not None
            and detection.link.target_element is not None
        )
        self._target_by_element_id = {
            id(detection.link.target_element): detection.link.target
            for detection in self.detections
            if detection.link.target is not None
            and detection.link.target_element is not None
        }
        (
            self._ordered_detections_by_document,
            self._detection_source_enters_by_document,
        ) = self._index_detections_by_source_document()
        self._target_detections = self._group_target_detections()
        # Shared endnote wrappers have hundreds of sibling notes. Once a parent
        # is known not to be a single-child layout div, later notes skip it.
        self._layout_parents_with_multiple_children: Set[int] = set()
        self._target_start_index = self._build_target_start_index()
        self._multiblock_ranges: Dict[FragmentTarget, _MultiBlockRun] = {}
        self._multiblock_ambiguities: Dict[FragmentTarget, str] = {}
        self._build_multiblock_ranges()

    def extract_all(self) -> Dict[FragmentTarget, ExtractedNote]:
        for detection in self.detections:
            if not detection.accepted or detection.kind != "noteref":
                continue
            target = detection.link.target
            if target is None or target in self.notes or target in self.ambiguous:
                continue
            note = self.extract(target)
            if note is not None:
                self.notes[target] = note
        return dict(self.notes)

    def extract(self, target: FragmentTarget) -> Optional[ExtractedNote]:
        target_element = self.documents.find(target.document, target.fragment)
        if target_element is None:
            target_element = self._target_elements.get(target)
        if target_element is None:
            self.ambiguous[target] = "missing-target"
            return None

        if target in self._multiblock_ambiguities:
            self.ambiguous[target] = self._multiblock_ambiguities[target]
            return None

        multiblock = self._multiblock_ranges.get(target)
        if multiblock is not None:
            return self._extract_multiblock(target, target_element, multiblock)

        container = self._find_container(target_element)
        if container is None or container.name in ("body", "html"):
            self.ambiguous[target] = "ambiguous-container"
            logger.debug("Footnote target %s has no safe container", target)
            return None

        segmented = self._segment_required(target, target_element, container)
        if segmented is None:
            return None

        soup = self.documents.get_soup(target.document)
        if soup is None:
            self.ambiguous[target] = "missing-document"
            return None

        container_clone = copy.deepcopy(container)
        self._stamp_nested_references(container, container_clone)
        target_path = tag_path(container, target_element)
        target_clone = element_at_path(container_clone, target_path)
        if target_path is None or target_clone is None:
            self.ambiguous[target] = "clone-target-missing"
            return None

        next_target = self._next_target(target_element, container)
        next_path = tag_path(container, next_target) if next_target is not None else None
        next_clone = (
            element_at_path(container_clone, next_path)
            if next_path is not None
            else None
        )

        self._remove_backlinks(
            target.document, container, container_clone, target_element
        )
        marker_target = self._is_marker_target(target_element)
        if segmented:
            self._remove_before(target_clone, container_clone)
            if next_clone is not None:
                self._remove_after(next_clone, container_clone)

        if marker_target:
            self._remove_before(target_clone, container_clone)
            if not segmented and next_clone is not None:
                self._remove_after(next_clone, container_clone)
            self._remove_confirmed_label(target, target_element, container_clone, target_clone)
            popup_target = target_clone.parent
            target_clone.decompose()
        else:
            self._remove_confirmed_label(target, target_element, container_clone, target_clone)
            popup_target = target_clone

        popup = self._detach_popup_target(container_clone, popup_target)
        removed_text = remove_unspoken(container_clone)
        text, segments = self._note_content(container_clone)
        if popup is not None and not segments:
            removed_text |= remove_unspoken(popup)
            text, segments = self._note_content(popup)
        # A reciprocal link can prove an untagged standalone note too. Do not
        # extend this to sliced/shared containers or notes carrying media.
        standalone_empty_note = (
            target_element is container
            and (
                is_semantic_note(container)
                or (
                    self._target_has_reciprocal(target)
                    and len(self._accepted_targets(container)) == 1
                )
            )
            and not container.find(_MEDIA_TAGS)
        )
        if not text and not removed_text and not standalone_empty_note:
            self.ambiguous[target] = "empty-note"
            return None
        return ExtractedNote(
            target=target,
            container=container,
            text=text,
            removal_elements=(container,),
            removed_labels=self._removed_labels(target),
            segments=segments,
        )

    def _group_incoming(self):
        grouped = defaultdict(list)
        for detection in self.detections:
            if detection.link.target is not None:
                grouped[detection.link.target].append(detection)
        return grouped

    def _index_detections_by_source_document(self):
        grouped = defaultdict(list)
        for detection in self.detections:
            source = detection.link.source_element
            if source is None:
                continue
            document = tagged_document(source) or detection.link.source_document
            grouped[document].append(detection)
        ordered: Dict[str, List[Detection]] = {}
        enters: Dict[str, List[int]] = {}
        for document, members in grouped.items():
            members.sort(
                key=lambda item: tagged_enter(item.link.source_element) or 0
            )
            ordered[document] = members
            enters[document] = [
                tagged_enter(item.link.source_element) or 0 for item in members
            ]
        return ordered, enters

    def _slice_inside(self, container: Tag, ordered_by_document, enters_by_document, document=None):
        if document is None:
            document = tagged_document(container) or self._document_for(container)
        return items_inside(
            container,
            ordered_by_document.get(document, ()),
            enters_by_document.get(document, ()),
        )

    def _group_target_detections(self):
        grouped = defaultdict(list)
        for detection in self.detections:
            if (
                detection.accepted
                and detection.kind == "noteref"
                and detection.link.target is not None
                and detection.link.target_element is not None
            ):
                grouped[detection.link.target].append(detection)
        return grouped

    def _build_target_start_index(self):
        index = {}
        for target, target_element in self._target_elements.items():
            start_block = self._nearest_start_block(target_element)
            start_block = self._promote_single_child_layout_wrapper(start_block)
            wrapper = (
                start_block.parent
                if start_block is not None and isinstance(start_block.parent, Tag)
                else None
            )
            if start_block is None or wrapper is None:
                continue
            index[target] = _TargetStart(
                target=target,
                target_element=target_element,
                start_block=start_block,
                wrapper=wrapper,
            )
        return index

    def _build_multiblock_ranges(self) -> None:
        groups = defaultdict(list)
        wrappers = {}
        for entry in self._target_start_index.values():
            key = id(entry.wrapper)
            groups[key].append(entry)
            wrappers[key] = entry.wrapper

        for key, entries in groups.items():
            if not entries:
                continue
            wrapper = wrappers[key]
            ranges, reason = self._resolve_multiblock_group(wrapper, entries)
            if ranges is not None:
                self._multiblock_ranges.update(ranges)
            elif reason is not None:
                for entry in entries:
                    self._multiblock_ambiguities[entry.target] = reason

    def _resolve_multiblock_group(self, wrapper: Tag, entries: List[_TargetStart]):
        if wrapper.name in ("body", "html", "nav") or self._is_navigation_context(wrapper):
            return None, None

        start_blocks = {id(entry.start_block): entry.start_block for entry in entries}
        if not is_semantic_note(wrapper) and any(
            entry.target_element is entry.start_block for entry in entries
        ):
            return None, None
        if len(start_blocks) != len(entries):
            return self._failed_multiblock_resolution(wrapper, entries, "ambiguous-multiblock-boundary")

        if any(
            is_semantic_note(entry.target_element)
            or is_semantic_note(entry.start_block)
            for entry in entries
        ):
            return None, None

        wrapper_is_semantic = is_semantic_note(wrapper)
        if not wrapper_is_semantic and not all(
            self._target_has_reciprocal(entry.target) for entry in entries
        ):
            return None, None

        if all(self._target_has_reciprocal(entry.target) for entry in entries) and all(
            self._is_self_contained_marker_block(entry) for entry in entries
        ):
            resolution, ranges = self._ranges_from_reciprocal_continuations(
                wrapper, entries
            )
            if resolution is _ContinuationResolution.RESOLVED:
                return ranges, None
            if resolution is _ContinuationResolution.NO_CONTINUATION:
                return None, None
            # UNRESOLVED: fall through to the generic resolution below.

        entries_in_wrapper = [
            entry
            for entry in self._target_start_index.values()
            if is_descendant_or_self(entry.target_element, wrapper)
        ]
        if {entry.target for entry in entries_in_wrapper} != {
            entry.target for entry in entries
        }:
            return self._failed_multiblock_resolution(
                wrapper, entries, "ambiguous-multiblock-boundary"
            )
        if any(entry.wrapper is not wrapper for entry in entries_in_wrapper):
            return self._failed_multiblock_resolution(
                wrapper, entries, "ambiguous-multiblock-boundary"
            )

        children = list(wrapper.children)
        child_positions = {id(child): index for index, child in enumerate(children)}
        ordered = sorted(entries, key=lambda entry: child_positions.get(id(entry.start_block), -1))
        if any(
            child_positions.get(id(entry.start_block)) is None
            for entry in ordered
        ):
            return self._failed_multiblock_resolution(
                wrapper, entries, "ambiguous-multiblock-boundary"
            )

        first_position = child_positions[id(ordered[0].start_block)]
        # Headings can separate groups of independently removable note blocks.
        if not any(
            id(child) not in start_blocks
            and isinstance(child, Tag)
            and child.name in EXTRACTION_BLOCK_TAGS
            and self._is_significant_direct_child(child)
            for child in children[first_position:]
        ):
            return None, None

        fingerprints = {
            self._structural_fingerprint(entry.start_block, wrapper)
            for entry in entries
        }
        if len(fingerprints) != 1:
            return self._failed_multiblock_resolution(
                wrapper, entries, "ambiguous-multiblock-boundary"
            )

        if (
            not wrapper_is_semantic
            and not self._has_leading_separator(children[:first_position])
        ):
            return self._failed_multiblock_resolution(
                wrapper, entries, "ambiguous-multiblock-boundary"
            )
        for child in children[:first_position]:
            if self._is_significant_direct_child(child):
                return self._failed_multiblock_resolution(
                    wrapper, entries, "unowned-multiblock-note-content"
                )

        for child in children[first_position:]:
            if not self._is_significant_direct_child(child):
                continue
            if not isinstance(child, Tag) or child.name not in EXTRACTION_BLOCK_TAGS:
                return self._failed_multiblock_resolution(
                    wrapper, entries, "unowned-multiblock-note-content"
                )

        start_ids = {id(entry.start_block) for entry in ordered}
        ranges = self._assemble_owned_runs(
            wrapper,
            ordered,
            children,
            child_positions,
            start_ids,
            extend_last=is_semantic_note(wrapper) and len(ordered) == 1,
        )
        for entry in ordered:
            owned_blocks = ranges[entry.target].owned_blocks
            if not owned_blocks or owned_blocks[0] is not entry.start_block:
                return self._failed_multiblock_resolution(
                    wrapper, entries, "ambiguous-multiblock-boundary"
                )
        return ranges, None

    def _assemble_owned_runs(
        self,
        wrapper: Tag,
        ordered: List[_TargetStart],
        children,
        child_positions,
        start_ids,
        *,
        extend_last: bool,
    ) -> Dict[FragmentTarget, _MultiBlockRun]:
        ranges = {}
        for index, entry in enumerate(ordered):
            start_position = child_positions[id(entry.start_block)]
            if index + 1 < len(ordered):
                end_position = child_positions[id(ordered[index + 1].start_block)]
            elif extend_last:
                end_position = len(children)
            else:
                end_position = start_position + 1
            owned_blocks = self._owned_continuation_blocks(
                children, start_position, end_position, entry, start_ids
            )
            ranges[entry.target] = _MultiBlockRun(
                wrapper=wrapper,
                start_block=entry.start_block,
                owned_blocks=tuple(owned_blocks),
            )
        return ranges

    def _failed_multiblock_resolution(self, wrapper, entries, reason):
        if is_semantic_note(wrapper) or (
            all(self._target_has_reciprocal(entry.target) for entry in entries)
        ):
            return None, reason
        return None, None

    @staticmethod
    def _detach_popup_target(container: Tag, target: Optional[Tag]) -> Optional[Tag]:
        """Reserve only the linked text when the target or its wrapper is hidden."""
        node = target
        while node is not None and node is not container and node.parent is not None:
            if is_hidden(node):
                return target.extract()
            node = node.parent
        return None

    def _extract_multiblock(
        self,
        target: FragmentTarget,
        target_element: Tag,
        multiblock: _MultiBlockRun,
    ) -> Optional[ExtractedNote]:
        block_texts = []
        block_segments = []
        removed_text = False
        popup = None
        for block in multiblock.owned_blocks:
            if block is not multiblock.start_block and is_unspoken(block):
                removed_text = removed_text or bool(block.get_text(strip=True))
                continue
            block_clone = copy.deepcopy(block)
            self._stamp_nested_references(block, block_clone)
            self._remove_backlinks(target.document, block, block_clone, target_element)
            if block is multiblock.start_block:
                target_path = tag_path(block, target_element)
                target_clone = element_at_path(block_clone, target_path)
                if target_path is None or target_clone is None:
                    self.ambiguous[target] = "clone-target-missing"
                    return None
                marker_target = self._is_marker_target(target_element)
                if marker_target:
                    self._remove_before(target_clone, block_clone)
                    self._remove_confirmed_label(
                        target, target_element, block_clone, target_clone
                    )
                    popup_target = target_clone.parent
                    target_clone.decompose()
                else:
                    self._remove_confirmed_label(
                        target, target_element, block_clone, target_clone
                    )
                    popup_target = target_clone

                if is_hidden(block):
                    popup = block_clone
                    continue
                popup = self._detach_popup_target(block_clone, popup_target)

            removed_text |= remove_unspoken(block_clone)
            text, segments = self._note_content(block_clone)
            if text or any(
                isinstance(segment, NoteReferenceSegment) for segment in segments
            ):
                if block_texts or block_segments:
                    block_segments.append(NoteTextSegment("\n"))
                if text:
                    block_texts.append(text)
                block_segments.extend(segments)

        text = "\n".join(block_texts)
        if popup is not None and not block_segments:
            removed_text |= remove_unspoken(popup)
            text, block_segments = self._note_content(popup)
        if not text and not removed_text:
            self.ambiguous[target] = "empty-note"
            return None
        return ExtractedNote(
            target=target,
            container=multiblock.start_block,
            text=text,
            removal_elements=multiblock.owned_blocks,
            removed_labels=self._removed_labels(target),
            segments=tuple(block_segments),
        )

    def _target_has_reciprocal(self, target: FragmentTarget) -> bool:
        return any(
            detection.reciprocal
            for detection in self._target_detections.get(target, ())
        )

    def _ranges_from_reciprocal_continuations(
        self, wrapper: Tag, entries: List[_TargetStart]
    ) -> Tuple[
        _ContinuationResolution, Optional[Dict[FragmentTarget, _MultiBlockRun]]
    ]:
        children = list(wrapper.children)
        child_positions = {id(child): index for index, child in enumerate(children)}
        start_ids = {id(entry.start_block) for entry in entries}
        if any(id(entry.start_block) not in child_positions for entry in entries):
            return _ContinuationResolution.UNRESOLVED, None

        ordered = sorted(
            entries, key=lambda entry: child_positions[id(entry.start_block)]
        )
        extend_last = (
            is_semantic_note(wrapper) and len(ordered) == 1
        ) or self._is_legacy_note_wrapper(wrapper)

        ranges = self._assemble_owned_runs(
            wrapper,
            ordered,
            children,
            child_positions,
            start_ids,
            extend_last=extend_last,
        )
        has_continuation = False
        for entry in ordered:
            owned = ranges[entry.target].owned_blocks
            if not owned or owned[0] is not entry.start_block:
                return _ContinuationResolution.UNRESOLVED, None
            if len(owned) > 1:
                has_continuation = True
        if not has_continuation:
            return _ContinuationResolution.NO_CONTINUATION, None
        return _ContinuationResolution.RESOLVED, ranges

    @staticmethod
    def _is_legacy_note_wrapper(wrapper: Tag) -> bool:
        classes = {
            str(value).strip().lower() for value in wrapper.get("class", ())
        }
        return bool(classes & LEGACY_NOTE_WRAPPER_CLASSES)

    def _owned_continuation_blocks(
        self,
        children,
        start_position: int,
        end_position: int,
        entry: _TargetStart,
        start_ids,
    ) -> List[Tag]:
        owned: List[Tag] = []
        for child in children[start_position:end_position]:
            if not isinstance(child, Tag):
                continue
            if child is entry.start_block:
                owned.append(child)
                continue
            if id(child) in start_ids or child.name in HEADING_TAGS:
                break
            if self._block_stops_continuation(child, entry.target):
                break
            if self._is_layout_separator(child):
                continue
            if (
                child.name in EXTRACTION_BLOCK_TAGS
                and self._is_significant_direct_child(child)
            ):
                owned.append(child)
            elif self._is_significant_direct_child(child):
                break
        return owned

    def _block_contains_accepted_noteref(self, block: Tag) -> bool:
        inside = self._slice_inside(
            block,
            self._ordered_noteref_sources_by_document,
            self._noteref_source_enters_by_document,
        )
        if inside is None:
            return any(
                is_descendant_or_self(detection.link.source_element, block)
                for detection in self._accepted_noterefs
            )
        return bool(inside)

    def _block_stops_continuation(self, block: Tag, current_target: FragmentTarget) -> bool:
        if self._block_contains_accepted_noteref(block):
            return True
        other_targets = self._slice_inside(
            block,
            self._ordered_detection_targets_by_document,
            self._detection_target_enters_by_document,
        )
        sources = self._slice_inside(
            block,
            self._ordered_detections_by_document,
            self._detection_source_enters_by_document,
        )
        if other_targets is None or sources is None:
            return self._block_stops_continuation_scan(block, current_target)
        for element in other_targets:
            target = self._target_by_element_id.get(id(element))
            if target is not None and target != current_target:
                return True
        return any(self._source_stops_continuation(detection) for detection in sources)

    def _block_stops_continuation_scan(
        self, block: Tag, current_target: FragmentTarget
    ) -> bool:
        for detection in self.detections:
            target_el = detection.link.target_element
            target = detection.link.target
            if (
                target is not None
                and target != current_target
                and target_el is not None
                and is_descendant_or_self(target_el, block)
            ):
                return True
            source = detection.link.source_element
            if source is None or not is_descendant_or_self(source, block):
                continue
            if self._source_stops_continuation(detection):
                return True
        return False

    @staticmethod
    def _source_stops_continuation(detection: Detection) -> bool:
        if detection.kind == "backlink":
            return False
        if detection.suspicious:
            return True
        if detection.accepted:
            return False
        source = detection.link.source_element
        if source is None:
            return False
        marker_text = inline_marker_text(source)
        if MARKER_PATTERN.fullmatch(marker_text):
            return True
        return any(
            reason == "rejected: ambiguous-short-fragment-link"
            or reason.startswith("suspicious:")
            for reason in detection.reasons
        )

    def _is_self_contained_marker_block(self, entry: _TargetStart) -> bool:
        block = entry.start_block
        target = entry.target_element
        if block is None or target is None:
            return False
        if not is_descendant_or_self(target, block):
            return False
        if not self._is_marker_target(target):
            return False
        if not self._marker_at_block_start(target, block):
            return False
        marker = inline_marker_text(target)
        text = inline_marker_text(block)
        if marker and text.startswith(marker):
            text = text[len(marker):]
        return bool(text.strip())

    @staticmethod
    def _marker_at_block_start(element: Tag, container: Tag) -> bool:
        return preceding_text_is_blank(container, element)

    @staticmethod
    def _nearest_start_block(target: Tag) -> Optional[Tag]:
        current = target
        while isinstance(current, Tag) and current.name not in ("body", "html"):
            if current.name in EXTRACTION_BLOCK_TAGS:
                return current
            current = current.parent if isinstance(current.parent, Tag) else None
        return None

    def _promote_single_child_layout_wrapper(
        self, start_block: Optional[Tag]
    ) -> Optional[Tag]:
        current = start_block
        while isinstance(current, Tag):
            parent = current.parent if isinstance(current.parent, Tag) else None
            if (
                parent is None
                or parent.name != "div"
                or parent.name in ("body", "html", "nav")
                or self._is_navigation_context(parent)
                or is_semantic_note(parent)
                or self._is_legacy_note_wrapper(parent)
            ):
                return current
            parent_id = id(parent)
            if parent_id in self._layout_parents_with_multiple_children:
                return current
            # Promotion needs exactly one significant child. Stop at the second:
            # scanning every sibling for every note is O(notes × siblings).
            found = None
            for child in parent.children:
                if not self._is_significant_layout_promotion_child(child):
                    continue
                if found is not None:
                    self._layout_parents_with_multiple_children.add(parent_id)
                    return current
                found = child
            if found is not current:
                return current
            current = parent
        return current

    def _is_significant_layout_promotion_child(self, child) -> bool:
        if isinstance(child, Tag) and child.name in (
            "img",
            "audio",
            "video",
            "svg",
            "math",
            "object",
        ):
            return True
        return self._is_significant_direct_child(child)

    @staticmethod
    def _structural_fingerprint(block: Tag, wrapper: Tag):
        depth = 0
        current = block.parent
        while isinstance(current, Tag) and current is not wrapper:
            depth += 1
            current = current.parent
        return (
            block.name,
            depth,
            tuple(sorted(str(value) for value in block.get("class", []))),
        )

    @staticmethod
    def _is_layout_separator(child) -> bool:
        return isinstance(child, Tag) and child.name in ("br", "hr", "wbr")

    def _has_leading_separator(self, children) -> bool:
        return any(self._is_layout_separator(child) for child in children)

    def _is_significant_direct_child(self, child) -> bool:
        if isinstance(child, NavigableString):
            return bool(str(child).strip())
        if not isinstance(child, Tag) or self._is_layout_separator(child):
            return False
        if child.get_text(strip=True):
            return True
        if child.find(("img", "audio", "video", "svg", "math", "object")):
            return True
        inside = self._slice_inside(
            child,
            self._ordered_resolved_sources_by_document,
            self._resolved_source_enters_by_document,
        )
        if inside is not None:
            return bool(inside)
        return any(
            link.target is not None
            and is_descendant_or_self(link.source_element, child)
            for link in self.graph.links
        )

    @staticmethod
    def _is_navigation_context(wrapper: Tag) -> bool:
        current: Optional[Tag] = wrapper
        while current is not None and current.name not in ("body", "html"):
            if current.name in HEADING_TAGS or current.name == "nav":
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        return False

    def _removed_labels(self, target: FragmentTarget) -> Tuple[str, ...]:
        labels = []
        for detection in self._incoming.get(target, ()):
            if not detection.accepted:
                continue
            text = detection.target_label or inline_marker_text(detection.link.source_element)
            if text:
                labels.append(text)
        return tuple(labels)

    def _find_container(self, target: Tag) -> Optional[Tag]:
        if is_semantic_note(target):
            return target

        semantic_ancestor = self._semantic_ancestor(target)

        if semantic_ancestor is not None:
            if len(self._accepted_targets(semantic_ancestor)) == 1:
                return semantic_ancestor
            block = self._nearest_block_between(target, semantic_ancestor)
            return block or semantic_ancestor

        current = target
        while current is not None and current.name != "body":
            if current.name in EXTRACTION_BLOCK_TAGS:
                return current
            current = current.parent if isinstance(current.parent, Tag) else None
        return None

    @staticmethod
    def _nearest_block_between(target: Tag, ancestor: Tag) -> Optional[Tag]:
        current = target
        while current is not None and current is not ancestor:
            if current.name in EXTRACTION_BLOCK_TAGS:
                return current
            current = current.parent if isinstance(current.parent, Tag) else None
        return None

    def _segment_required(
        self, target: FragmentTarget, target_element: Tag, container: Tag
    ) -> Optional[bool]:
        targets = self._accepted_targets(container)
        if len(targets) <= 1:
            return False
        if not any(candidate is target_element for candidate in targets):
            return False
        if not self._has_semantic_context(container):
            self.ambiguous[target] = "shared-container-boundary"
            logger.debug("Footnote target %s has no safe shared-container boundary", target)
            return None
        return True

    def _accepted_targets(self, container: Tag) -> List[Tag]:
        cached = self._accepted_by_container.get(id(container))
        if cached is not None:
            return cached
        inside = self._slice_inside(
            container,
            *self.target_index,
        )
        if inside is None:
            targets: List[Tag] = []
            seen = set()
            for detection in self._accepted_noterefs:
                target = detection.link.target_element
                if target is None or id(target) in seen:
                    continue
                if not is_descendant_or_self(target, container):
                    continue
                seen.add(id(target))
                targets.append(target)
            targets.sort(key=self._tag_document_order)
        else:
            targets = list(inside)
        self._accepted_by_container[id(container)] = targets
        return targets

    def _semantic_ancestor(self, target: Tag) -> Optional[Tag]:
        current = target.parent if isinstance(target.parent, Tag) else None
        while current is not None and current.name != "body":
            if is_semantic_note(current):
                return current
            current = current.parent if isinstance(current.parent, Tag) else None
        return None

    def _has_semantic_context(self, container: Tag) -> bool:
        current: Optional[Tag] = container
        while current is not None and current.name != "body":
            if is_semantic_note(current):
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        return False

    def _next_target(self, target: Tag, container: Tag) -> Optional[Tag]:
        ordered = self._accepted_targets(container)
        for index, candidate in enumerate(ordered):
            if candidate is target:
                if index + 1 < len(ordered):
                    return ordered[index + 1]
                return None
        return None

    def _tag_document_order(self, element: Tag) -> Tuple[int, int]:
        order = tagged_order(element)
        if order is not None:
            return (0, order)
        soup = self.documents.get_soup(self._document_for(element))
        if soup is None:
            return (1, 0)
        scanned = self._document_tag_index(soup, element)
        return (1, scanned if scanned is not None else 0)

    def _document_for(self, element: Tag) -> str:
        document = tagged_document(element)
        if document:
            return document
        for name, soup in self.documents.iter_documents():
            if element is soup or is_descendant_or_self(element, soup):
                return name
        return ""

    @staticmethod
    def _document_tag_index(soup: BeautifulSoup, element: Tag) -> Optional[int]:
        for index, tag in enumerate(soup.find_all(True)):
            if tag is element:
                return index
        return None

    @staticmethod
    def _is_marker_target(target: Tag) -> bool:
        text = inline_marker_text(target)
        return not target.find("img") and (not text or bool(MARKER_PATTERN.fullmatch(text)))

    @staticmethod
    def _remove_before(element: Tag, root: Tag) -> None:
        current = element
        while current is not root:
            parent = current.parent
            if not isinstance(parent, Tag):
                return
            for sibling in list(current.previous_siblings):
                if isinstance(sibling, Tag) or isinstance(sibling, NavigableString):
                    sibling.extract()
            current = parent

    @staticmethod
    def _remove_after(element: Tag, root: Tag) -> None:
        current = element
        remove_current = True
        while current is not root:
            parent = current.parent
            if not isinstance(parent, Tag):
                return
            for sibling in list(current.next_siblings):
                if isinstance(sibling, Tag) or isinstance(sibling, NavigableString):
                    sibling.extract()
            if remove_current:
                current.extract()
                remove_current = False
            current = parent

    def _remove_backlinks(
        self, document: str, container: Tag, clone: Tag, target_element: Tag
    ) -> None:
        inside = self._slice_inside(
            container,
            self._ordered_backlinks_by_document,
            self._backlink_enters_by_document,
            document=document,
        )
        if inside is None:
            original_anchors = [
                detection.link
                for detection in self._backlinks_by_document.get(document, ())
                if is_descendant_or_self(detection.link.source_element, container)
            ]
        else:
            original_anchors = [detection.link for detection in inside]
        paths = []
        for link in original_anchors:
            path = tag_path(container, link.source_element)
            if path is None:
                continue
            paths.append((path, link))
        paths.sort(key=lambda item: item[0])
        for path, link in reversed(paths):
            if link.source_element is target_element:
                continue
            clone_link = element_at_path(clone, path)
            if clone_link is not None:
                if self._is_navigation_backlink(clone_link):
                    clone_link.decompose()
                else:
                    clone_link.unwrap()

    @staticmethod
    def _is_navigation_backlink(link: Tag) -> bool:
        text = inline_marker_text(link)
        return not text or bool(MARKER_PATTERN.fullmatch(text)) or bool(
            NAVIGATION_BACKLINK_PATTERN.fullmatch(text)
        )

    def _remove_confirmed_label(
        self,
        target: FragmentTarget,
        target_element: Tag,
        clone: Tag,
        target_clone: Optional[Tag],
    ) -> None:
        labels = self._removed_labels(target)
        if (
            not labels
            or target_clone is None
            or (target_clone is not clone and not target_clone.parent)
        ):
            return

        if self._is_marker_target(target_element):
            self._remove_leading_label_chars(clone, labels, after=target_clone)
            return
        self._remove_leading_label_chars(target_clone, labels)

    def _remove_leading_label_chars(
        self, root: Tag, labels: Iterable[str], *, after: Optional[Tag] = None
    ) -> bool:
        chars = []
        for node in self._iter_leading_text_nodes(root, after=after):
            value = str(node)
            for offset, char in enumerate(value):
                chars.append((node, offset, char))
        if not chars:
            return False

        start = 0
        while start < len(chars) and chars[start][2].isspace():
            start += 1
        joined = "".join(char for _node, _offset, char in chars[start:])
        for label in labels:
            if not label or not joined.startswith(label):
                continue
            remainder = joined[len(label):]
            if remainder and not self._remainder_allows_label(label, remainder):
                continue
            stripped = _LABEL_SEPARATOR_STRIP.sub("", remainder, count=1).lstrip()
            extra = len(remainder) - len(stripped)
            self._delete_char_range(chars, start, start + len(label) + extra)
            return True
        return False

    @staticmethod
    def _remainder_allows_label(label: str, remainder: str) -> bool:
        if not remainder:
            return True
        if is_numeric_label_continuation(label, remainder):
            return False
        if not has_ascii_digit(label):
            return True
        if remainder[0].isdigit() and label[-1].isdigit():
            return False
        if label.isdigit():
            return remainder[0].isspace() or remainder[0] in _LABEL_FOLLOW_CHARS
        return True

    def _iter_leading_text_nodes(self, root: Tag, after: Optional[Tag] = None):
        collected_visible = False
        if after is None:
            current = root.next_element
        else:
            current = self._last_descendant(after).next_element
        while current is not None:
            if not self._node_inside(current, root):
                break
            if isinstance(current, Tag):
                if current.name in _MEDIA_TAGS:
                    break
                if current.name in TEXT_BLOCK_TAGS and collected_visible:
                    break
            elif isinstance(current, NavigableString) and not isinstance(
                current, (Comment, ProcessingInstruction)
            ):
                if str(current).strip():
                    collected_visible = True
                yield current
            current = current.next_element

    @staticmethod
    def _last_descendant(node):
        current = node
        while isinstance(current, Tag) and current.contents:
            current = current.contents[-1]
        return current

    @staticmethod
    def _node_inside(node, root: Tag) -> bool:
        if node is root:
            return True
        parent = node if isinstance(node, Tag) else getattr(node, "parent", None)
        return parent is root or is_descendant_or_self(parent, root)

    @staticmethod
    def _delete_char_range(chars, start: int, end: int) -> None:
        by_node = {}
        for node, offset, _char in chars[start:end]:
            entry = by_node.setdefault(id(node), (node, set()))
            entry[1].add(offset)
        for node, offsets in by_node.values():
            value = str(node)
            new_value = "".join(
                char for index, char in enumerate(value) if index not in offsets
            )
            if new_value:
                node.replace_with(NavigableString(new_value))
            else:
                node.extract()

    def _stamp_nested_references(self, original: Tag, clone: Tag) -> None:
        inside = self._slice_inside(
            original,
            self._ordered_noteref_sources_by_document,
            self._noteref_source_enters_by_document,
        )
        if inside is None:
            sources = [
                detection.link.source_element
                for detection in self._accepted_noterefs
                if detection.link.source_element is not None
                and is_descendant_or_self(detection.link.source_element, original)
            ]
        else:
            sources = list(inside)
        for source in sources:
            detection = self._noteref_by_source_id.get(id(source))
            if detection is None:
                continue
            if source is original:
                setattr(clone, _ATTR_NESTED_DETECTION, detection)
                continue
            path = tag_path(original, source)
            clone_element = element_at_path(clone, path) if path is not None else None
            if clone_element is not None:
                setattr(clone_element, _ATTR_NESTED_DETECTION, detection)

    def _note_content(self, container: Tag) -> Tuple[str, Tuple]:
        tokens = self._content_tokens(container)
        text, segments = self._tokens_to_text_and_segments(tokens)
        # Strip navigation symbols only from extracted notes, never from the body.
        return NOTE_SYMBOL_PATTERN.sub("", text), self._scrub_symbol_segments(segments)

    def _content_tokens(self, node):
        if isinstance(node, Tag):
            detection = getattr(node, _ATTR_NESTED_DETECTION, None)
            if detection is not None:
                inner = "".join(
                    self._plain_text_tokens(child) for child in node.children
                )
                return [(detection, inner)]
        if isinstance(node, NavigableString):
            if isinstance(node, (Comment, ProcessingInstruction)):
                return []
            return [str(node)]
        if not isinstance(node, Tag):
            return []
        if node.name == "br":
            return [_BLOCK_TOKEN]
        tokens = []
        for child in node.children:
            tokens.extend(self._content_tokens(child))
        if node.name in TEXT_BLOCK_TAGS:
            return [_BLOCK_TOKEN, *tokens, _BLOCK_TOKEN]
        return tokens

    def _plain_text_tokens(self, node) -> str:
        if isinstance(node, NavigableString):
            if isinstance(node, (Comment, ProcessingInstruction)):
                return ""
            return str(node)
        if not isinstance(node, Tag):
            return ""
        if node.name == "br":
            return "\n"
        return "".join(self._plain_text_tokens(child) for child in node.children)

    def _tokens_to_text_and_segments(self, tokens) -> Tuple[str, Tuple]:
        lines = []
        current = []
        for token in tokens:
            if token is _BLOCK_TOKEN:
                if current:
                    lines.append(current)
                    current = []
                continue
            current.append(token)
        if current:
            lines.append(current)

        text_lines = []
        segments = []
        first_segment_line = True
        for line in lines:
            text_parts = []
            sentinel_parts = []
            refs = []
            for item in line:
                if isinstance(item, str):
                    text_parts.append(item)
                    sentinel_parts.append(item)
                    continue
                detection, inner = item
                text_parts.append(inner)
                sentinel_parts.append(f"{_REF_OPEN}{len(refs)}{_REF_CLOSE}")
                refs.append(detection)
            text_line = re.sub(r"\s+", " ", "".join(text_parts)).strip()
            sentinel_line = re.sub(r"\s+", " ", "".join(sentinel_parts)).strip()
            if not text_line and not refs:
                continue
            if text_line:
                text_lines.append(text_line)
            if not first_segment_line:
                segments.append(NoteTextSegment("\n"))
            first_segment_line = False
            segments.extend(self._parse_segment_line(sentinel_line, refs))

        return "\n".join(text_lines), tuple(segments)

    @staticmethod
    def _parse_segment_line(sentinel_line: str, refs) -> List:
        segments = []
        pattern = re.compile(
            re.escape(_REF_OPEN) + r"(\d+)" + re.escape(_REF_CLOSE)
        )
        position = 0
        for match in pattern.finditer(sentinel_line):
            if match.start() > position:
                piece = sentinel_line[position:match.start()]
                if piece:
                    segments.append(NoteTextSegment(piece))
            detection = refs[int(match.group(1))]
            target = detection.link.target
            if target is not None:
                segments.append(
                    NoteReferenceSegment(
                        identity=detection.link.identity,
                        target=target,
                        text=inline_marker_text(detection.link.source_element),
                    )
                )
            position = match.end()
        if position < len(sentinel_line):
            piece = sentinel_line[position:]
            if piece:
                segments.append(NoteTextSegment(piece))
        return segments

    @staticmethod
    def _scrub_symbol_segments(segments) -> Tuple:
        cleaned = []
        for segment in segments:
            if isinstance(segment, NoteTextSegment):
                text = NOTE_SYMBOL_PATTERN.sub("", segment.text)
                if text:
                    cleaned.append(NoteTextSegment(text))
                continue
            cleaned.append(segment)
        return tuple(cleaned)
