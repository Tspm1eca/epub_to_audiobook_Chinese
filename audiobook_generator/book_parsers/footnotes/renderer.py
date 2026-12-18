"""Render footnote changes against a clone of an analyzed document."""

import copy
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Dict, Iterable, List, Optional, Set, Tuple

from bs4 import BeautifulSoup, NavigableString, Tag

from ..url_cleanup import remove_urls
from .orphan_notes import (
    CHAPTER_CONTAINER_TAGS,
    _iter_notes_heading_candidates,
    _locally_following_note_containers,
    _tag_is_descendant_or_self,
)
from .document_store import DocumentStore
from .models import (
    Detection,
    ExtractedNote,
    FragmentTarget,
    NoteReferenceSegment,
    NoteTextSegment,
    RenderedReference,
)
from .tree_index import (
    element_at_path,
    index_tree,
    is_descendant_or_self,
    items_inside,
    order_tags_by_document,
    tag_path,
)

logger = logging.getLogger(__name__)

# After stripping URLs, leftover Chinese is what TTS would actually speak.
# Two characters is "同上"/"同前": the language filter still sees Chinese, so
# the note would be read as "（註解：同上。 回到正文）". Drop those the same way
# English-dominated notes are dropped. Three characters ("見上文") still pass.
MIN_CHINESE_CHARS = 3
# A note that is little more than a bare link has nothing left to read once the
# body text drops URLs, so it must not be transplanted as "（註解：譯註： 回到正文）".
# This many Chinese characters after removing the URL keeps "譯註：https://…" out
# while still admitting a real Chinese note that happens to carry a citation.
MIN_CHINESE_CHARS_WITH_URL = 4


@dataclass
class RemovedNoteHeadingEvidence:
    """Local heading-to-removed-note relation from one render pass."""

    document: str
    heading: Tag
    targets: tuple


class FootnoteRenderer:
    def __init__(
        self,
        documents: DocumentStore,
        detections: Iterable[Detection],
        notes: Dict[FragmentTarget, ExtractedNote],
        *,
        fnote_prefix: str = "",
        fnote_suffix: str = "",
    ):
        self.documents = documents
        self.detections = list(detections)
        self.notes = notes
        self.fnote_prefix = fnote_prefix
        self.fnote_suffix = fnote_suffix
        self._accepted_noterefs = [
            detection
            for detection in self.detections
            if detection.accepted
            and detection.kind == "noteref"
            and detection.link.target is not None
        ]
        self._noterefs_by_target_document = defaultdict(list)
        for detection in self._accepted_noterefs:
            if detection.link.target is not None:
                self._noterefs_by_target_document[
                    detection.link.target.document
                ].append(detection)
        self._ordered_targets_by_document, self._target_enters_by_document = (
            order_tags_by_document(
                detection.link.target_element
                for detection in self._accepted_noterefs
                if detection.link.target_element is not None
            )
        )
        self._fragment_for_element = {
            id(detection.link.target_element): detection.link.target
            for detection in self._accepted_noterefs
            if detection.link.target_element is not None
            and detection.link.target is not None
        }
        self._nested_references = self._index_nested_references()
        self._overlapping_targets = self._overlapping_removal_targets(self.notes)
        self._notes_by_document = defaultdict(list)
        for target, note in self.notes.items():
            self._notes_by_document[target.document].append((target, note))
        self._references_by_source_document = defaultdict(list)
        for detection in self._accepted_noterefs:
            if detection.link.target in self.notes:
                self._references_by_source_document[
                    detection.link.source_document
                ].append(detection)
        self.last_render_report: List[RenderedReference] = []
        self.last_removed_targets: Set[FragmentTarget] = set()
        self.last_removed_note_heading_evidence: Tuple[RemovedNoteHeadingEvidence, ...] = ()
        self.last_removed_note_ancestors: Tuple[Tag, ...] = ()
        self.last_removal_issues: Dict[FragmentTarget, str] = {}
        self.last_expanded_cache: Dict[FragmentTarget, str] = {}

    @property
    def nested_references(self):
        return self._nested_references

    def render(
        self,
        document: str,
        mode: Optional[str] = None,
        *,
        remove_endnotes: bool = False,
        fnote_transplant: bool = False,
    ) -> BeautifulSoup:
        if mode is None:
            if remove_endnotes and fnote_transplant:
                raise ValueError("Only one footnote rendering mode can be enabled")
            if remove_endnotes:
                mode = "remove_endnotes"
            elif fnote_transplant:
                mode = "fnote_transplant"
        if mode not in (None, "remove_endnotes", "fnote_transplant"):
            raise ValueError(f"Unknown footnote rendering mode: {mode}")

        original = self.documents.get_soup(document)
        if original is None:
            raise KeyError(document)
        rendered = copy.deepcopy(original)
        canonical = self.documents.canonical_key(document)
        index_tree(rendered, document=canonical)
        self.last_render_report = []
        self.last_removed_targets = set()
        self.last_removed_note_heading_evidence = ()
        self.last_removed_note_ancestors = ()
        self.last_removal_issues = {}
        self.last_expanded_cache = {}
        if mode is None:
            return rendered

        references = list(self._references_by_source_document.get(canonical, ()))
        rendered_anchors = rendered.find_all("a", href=True)
        rendered_sources = {}
        for detection in references:
            source_index = detection.link.source_index
            if source_index is not None and 0 <= source_index < len(rendered_anchors):
                source = rendered_anchors[source_index]
            else:
                source = self._clone_container(
                    rendered,
                    detection.link.source_element,
                    detection.link.source_document,
                )
            rendered_sources[id(detection)] = source
        original_reference_elements = {
            id(detection.link.source_element) for detection in references
        }
        rendered_reference_elements = {
            id(source) for source in rendered_sources.values() if source is not None
        }
        rendered_replacement_nodes = set()
        replacement_nodes: List[NavigableString] = []
        expanded_note_cache: Dict[FragmentTarget, str] = {}
        containers: List[Tag] = []
        overlapping_targets = self._overlapping_targets

        removal_candidates: Dict[FragmentTarget, List[Tag]] = {}
        clone_by_original: Dict[int, Tag] = {}
        original_by_clone: Dict[int, int] = {}
        for target, note in self._notes_by_document.get(canonical, ()):
            if target in overlapping_targets:
                self.last_removal_issues[target] = "overlapping-removal-elements"
                continue
            candidate_containers = []
            valid = True
            seen_in_note: Set[int] = set()
            pending: List[Tuple[int, Tag]] = []
            for original_element in note.removal_elements:
                if not self._is_safe_removal_boundary(
                    original_element, note.target.document
                ):
                    self.last_removal_issues[target] = "unsafe-removal-boundary"
                    valid = False
                    break
                original_id = id(original_element)
                removal_element = clone_by_original.get(original_id)
                if removal_element is None:
                    removal_element = self._clone_container(
                        rendered, original_element, note.target.document
                    )
                    if removal_element is None:
                        self.last_removal_issues[target] = (
                            "source-block-not-found-in-rendered-document"
                        )
                        valid = False
                        break
                    clone_id = id(removal_element)
                    taken = original_by_clone.get(clone_id)
                    pending_taken = next(
                        (
                            pending_id
                            for pending_id, pending_tag in pending
                            if id(pending_tag) == clone_id
                        ),
                        None,
                    )
                    if (taken is not None and taken != original_id) or (
                        pending_taken is not None and pending_taken != original_id
                    ):
                        self.last_removal_issues[target] = "duplicate-rendered-mapping"
                        valid = False
                        break
                    pending.append((original_id, removal_element))
                clone_id = id(removal_element)
                if clone_id in seen_in_note:
                    self.last_removal_issues[target] = "duplicate-rendered-mapping"
                    valid = False
                    break
                seen_in_note.add(clone_id)
                candidate_containers.append(removal_element)
            if valid:
                for original_id, removal_element in pending:
                    clone_by_original[original_id] = removal_element
                    original_by_clone[id(removal_element)] = original_id
                removal_candidates[target] = candidate_containers
                containers.extend(candidate_containers)
        for detection in references:
            source = rendered_sources.get(id(detection))
            note = self.notes.get(detection.link.target)
            if source is None or note is None:
                continue
            # Nested noterefs live inside another note that this pass removes.
            # In-place replacement cannot survive that decompose(); the nested
            # text is delivered through the parent via _expanded_note_text().
            if any(
                is_descendant_or_self(source, container) for container in containers
            ):
                continue

            replacement = self._note_replacement(
                detection.link.target,
                mode,
                expanded_note_cache,
            )
            original_parent = detection.link.source_element.parent
            original_before = self._sibling_text(
                original_parent,
                detection.link.source_element,
                before=True,
                ignored_ids=original_reference_elements,
            )
            original_after = self._sibling_text(
                original_parent,
                detection.link.source_element,
                before=False,
                ignored_ids=original_reference_elements,
            )
            rendered_parent = source.parent
            replacement_node = NavigableString(replacement)
            source.replace_with(replacement_node)
            rendered_replacement_nodes.add(id(replacement_node))
            rendered_before = self._sibling_text(
                rendered_parent,
                replacement_node,
                before=True,
                ignored_ids=rendered_reference_elements | rendered_replacement_nodes,
            )
            rendered_after = self._sibling_text(
                rendered_parent,
                replacement_node,
                before=False,
                ignored_ids=rendered_reference_elements | rendered_replacement_nodes,
            )
            self.last_render_report.append(
                RenderedReference(
                    source_document=detection.link.source_document,
                    source_index=detection.link.source_index,
                    synthetic_id=detection.link.synthetic_id,
                    source_fragment=(
                        str(detection.link.source_element.get("id"))
                        if detection.link.source_element.get("id")
                        else None
                    ),
                    target=detection.link.target,
                    replacement=replacement,
                    note_rendered=False,
                    surrounding_text_preserved=(
                        original_before == rendered_before
                        and original_after == rendered_after
                    ),
                    original_before=original_before,
                    original_after=original_after,
                    rendered_before=rendered_before,
                    rendered_after=rendered_after,
                )
            )
            replacement_nodes.append(replacement_node)

        self.last_expanded_cache = dict(expanded_note_cache)
        pending_heading_evidence = self._pending_note_heading_evidence(
            rendered, removal_candidates
        )
        # Keep clone identities before decompose() detaches the note blocks.
        pending_ancestors = {}
        for target, candidates in removal_candidates.items():
            for candidate in candidates:
                for ancestor in candidate.parents:
                    if (
                        ancestor.name in CHAPTER_CONTAINER_TAGS
                        or ancestor.name == "[document]"
                    ):
                        break
                    if ancestor.name == "div":
                        _, targets = pending_ancestors.setdefault(
                            id(ancestor), (ancestor, set())
                        )
                        targets.add(target)
        self._remove_containers(containers)
        for target, candidates in removal_candidates.items():
            if all(candidate.parent is None for candidate in candidates):
                self.last_removed_targets.add(target)
            else:
                self.last_removal_issues[target] = "source-blocks-were-not-fully-removed"
        self.last_removed_note_ancestors = tuple(
            ancestor
            for ancestor, targets in pending_ancestors.values()
            if ancestor.parent is not None and targets & self.last_removed_targets
        )
        self.last_removed_note_heading_evidence = (
            self._confirmed_note_heading_evidence(
                pending_heading_evidence, canonical
            )
        )
        self._update_final_render_status(rendered, replacement_nodes)
        return rendered

    @staticmethod
    def _overlapping_removal_targets(notes):
        element_sets = {
            target: frozenset(id(element) for element in note.removal_elements)
            for target, note in notes.items()
        }
        removal_owners = {}
        overlapping = set()
        for target, note in notes.items():
            target_ids = element_sets[target]
            for original_element in note.removal_elements:
                owner = removal_owners.setdefault(id(original_element), target)
                if owner == target:
                    continue
                owner_ids = element_sets[owner]
                if owner_ids == target_ids:
                    continue
                if len(owner_ids) > 1 or len(target_ids) > 1:
                    overlapping.add(owner)
                    overlapping.add(target)
        return overlapping

    def _index_nested_references(self):
        container_targets = defaultdict(list)
        for target, note in self.notes.items():
            for element in note.removal_elements:
                owners = container_targets[id(element)]
                if target not in owners:
                    owners.append(target)
        nested = {}
        for detection in self.detections:
            if (
                not detection.accepted
                or detection.kind != "noteref"
                or detection.link.target not in self.notes
            ):
                continue
            current = detection.link.source_element.parent
            while isinstance(current, Tag):
                parent_targets = container_targets.get(id(current))
                if parent_targets:
                    for parent_target in parent_targets:
                        if parent_target == detection.link.target:
                            continue
                        bucket = nested.setdefault(parent_target, [])
                        if detection not in bucket:
                            bucket.append(detection)
                    break
                current = current.parent
        for detections in nested.values():
            detections.sort(key=lambda item: item.link.sort_key)
        return nested

    def _note_replacement(self, target, mode, cache, stack=()):
        note = self.notes.get(target)
        if note is None or mode != "fnote_transplant":
            return ""
        if self.should_transplant_note(note.text):
            text = self._expanded_note_text(target, cache, stack)
            return f"{self.fnote_prefix}{text.strip()}{self.fnote_suffix}"
        if target in stack:
            return ""
        # Parent note is not spoken; still deliver nested notes that should be.
        chunks = []
        for nested_target in self._nested_targets_in_order(note, target):
            nested = self._note_replacement(
                nested_target,
                mode,
                cache,
                stack + (target,),
            )
            if nested:
                chunks.append(nested)
        return "".join(chunks)

    def _nested_targets_in_order(self, note, target):
        if note.segments:
            return [
                segment.target
                for segment in note.segments
                if isinstance(segment, NoteReferenceSegment)
            ]
        return [
            detection.link.target
            for detection in self._nested_references.get(target, ())
            if detection.link.target is not None
        ]

    @staticmethod
    def should_transplant_note(text):
        # URLs are stripped before counting: one long link can contribute more
        # ASCII words than the note has Chinese characters, which used to make a
        # Chinese note with a citation ("說明：……，參見 https://……") look
        # English-dominated and get dropped instead of spoken.
        without_urls, url_count = remove_urls(text)
        chinese_count = sum(
            1 for char in without_urls if "\u4e00" <= char <= "\u9fff"
        )
        min_chars = MIN_CHINESE_CHARS_WITH_URL if url_count else MIN_CHINESE_CHARS
        if chinese_count < min_chars:
            # Too little spoken content remains after stripping URLs.
            return False
        english_word_count = len(re.findall(r"\b[a-zA-Z]+\b", without_urls))
        return english_word_count <= chinese_count

    def _expanded_note_text(self, target, cache, stack):
        if target in cache:
            return cache[target]
        note = self.notes[target]
        if target in stack:
            return note.text

        if note.segments:
            pieces = []
            for segment in note.segments:
                if isinstance(segment, NoteTextSegment):
                    pieces.append(segment.text)
                    continue
                nested_target = segment.target
                if nested_target not in self.notes:
                    pieces.append(segment.text)
                    continue
                pieces.append(
                    self._note_replacement(
                        nested_target,
                        "fnote_transplant",
                        cache,
                        stack + (target,),
                    )
                )
            text = "".join(pieces)
            text = "\n".join(line for line in text.splitlines() if line.strip())
        else:
            text = note.text
        cache[target] = text
        return text

    def _update_final_render_status(self, rendered, replacement_nodes):
        if len(self.last_render_report) != len(replacement_nodes):
            raise RuntimeError(
                "footnote render report length "
                f"{len(self.last_render_report)} != replacement node length "
                f"{len(replacement_nodes)}"
            )
        updated = []
        for item, node in zip(self.last_render_report, replacement_nodes):
            retained = (
                bool(item.replacement)
                and str(node) == item.replacement
                and self._node_in_tree(node, rendered)
            )
            updated.append(replace(item, note_rendered=retained))
        self.last_render_report = updated

    @staticmethod
    def _node_in_tree(node, root) -> bool:
        current = node
        while current is not None:
            if current is root:
                return True
            current = getattr(current, "parent", None)
        return False

    def _is_safe_removal_boundary(self, boundary: Tag, document: str) -> bool:
        inside = items_inside(
            boundary,
            self._ordered_targets_by_document.get(document, ()),
            self._target_enters_by_document.get(document, ()),
        )
        if inside is None:
            for detection in self._noterefs_by_target_document.get(document, ()):
                if not is_descendant_or_self(
                    detection.link.target_element, boundary
                ):
                    continue
                if detection.link.target not in self.notes:
                    return False
            return True
        for tag in inside:
            target = self._fragment_for_element.get(id(tag))
            if target is not None and target not in self.notes:
                return False
        return True

    def render_text(self, document: str, mode: Optional[str] = None, **kwargs) -> str:
        return self.render(document, mode, **kwargs).get_text()

    @staticmethod
    def _sibling_text(
        parent: Optional[Tag], child, *, before: bool, ignored_ids=()
    ) -> str:
        if not isinstance(parent, Tag):
            return ""
        children = list(parent.children)
        index = next((index for index, item in enumerate(children) if item is child), None)
        if index is None:
            return ""
        selected = children[:index] if before else children[index + 1 :]
        selected = reversed(selected) if before else iter(selected)
        ignored_ids = set(ignored_ids)
        for item in selected:
            if id(item) in ignored_ids:
                continue
            text = item.get_text() if isinstance(item, Tag) else str(item)
            if text.strip():
                return text
        return ""

    def _clone_container(
        self, rendered: BeautifulSoup, original_container: Tag, document: str
    ) -> Optional[Tag]:
        original_soup = self.documents.get_soup(document)
        if original_soup is None:
            return None
        path = tag_path(original_soup, original_container)
        if path is None:
            return None
        return element_at_path(rendered, path)

    @staticmethod
    def _remove_containers(containers: Iterable[Tag]) -> None:
        unique: List[Tag] = []
        for container in containers:
            if any(
                container is existing or is_descendant_or_self(container, existing)
                for existing in unique
            ):
                continue
            unique = [
                existing
                for existing in unique
                if not is_descendant_or_self(existing, container)
            ]
            unique.append(container)
        for container in unique:
            if container.parent is not None:
                container.decompose()

    def _pending_note_heading_evidence(self, rendered, removal_candidates):
        if not removal_candidates:
            return []
        containers = []
        seen = set()
        for tags in removal_candidates.values():
            for tag in tags:
                if tag is None or id(tag) in seen:
                    continue
                seen.add(id(tag))
                containers.append(tag)
        pending = []
        for heading in _iter_notes_heading_candidates(rendered):
            if any(
                heading is container
                or _tag_is_descendant_or_self(heading, container)
                for container in containers
            ):
                continue
            following = _locally_following_note_containers(heading, containers)
            if not following:
                continue
            following_ids = {id(tag) for tag in following}
            targets = []
            seen_targets = set()
            for target, tags in removal_candidates.items():
                if target in seen_targets:
                    continue
                if any(id(tag) in following_ids for tag in tags):
                    seen_targets.add(target)
                    targets.append(target)
            if targets:
                pending.append((heading, tuple(targets)))
        return pending

    def _confirmed_note_heading_evidence(self, pending, canonical):
        confirmed = []
        for heading, targets in pending:
            if heading.parent is None:
                continue
            kept = tuple(
                target for target in targets if target in self.last_removed_targets
            )
            if not kept:
                continue
            confirmed.append(
                RemovedNoteHeadingEvidence(
                    document=canonical,
                    heading=heading,
                    targets=kept,
                )
            )
        return tuple(confirmed)
