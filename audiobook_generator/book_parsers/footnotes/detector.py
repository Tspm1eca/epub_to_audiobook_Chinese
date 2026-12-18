"""Explainable semantic and legacy footnote link detection."""

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Dict, Iterable, List, Optional, Set, Tuple

from bs4 import NavigableString, Tag

from .document_store import DocumentStore
from .link_graph import LinkGraph
from .marker_text import (
    BIBLIOGRAPHY_PATTERN,
    BACKLINK_ROLE_TOKENS,
    BACKLINK_TYPE_TOKENS,
    EXCLUDED_ROLE_TOKENS,
    EXCLUDED_TYPE_TOKENS,
    FIGURE_TABLE_LABEL_PATTERN,
    LEGACY_NOTE_WRAPPER_CLASSES,
    MARKER_PATTERN,
    NOTE_LIKE_PATTERN,
    NOTE_ROLE_TOKENS,
    NOTE_TARGET_ID_PATTERN,
    NOTE_TYPE_TOKENS,
    NOTEREF_ID_PATTERN,
    NOTEREF_ROLE_TOKENS,
    NOTEREF_TYPE_TOKENS,
    attr_tokens,
    has_token,
    inline_marker_text,
    is_semantic_note,
    marker_token_ordinal,
    one_way_label,
    preceding_text_is_blank,
    split_leading_label,
    strip_leading_label,
)
from .models import (
    Detection,
    FootnoteDiagnostic,
    FragmentTarget,
    LinkIdentity,
    LinkRecord,
)
from .orphan_notes import _is_notes_heading_word, _normalize_notes_heading_text
from .tree_index import is_descendant_or_self

logger = logging.getLogger(__name__)


BLOCK_TAGS = frozenset(("aside", "div", "li", "p", "section", "td", "dd", "blockquote"))
HEADING_TAGS = frozenset(("h1", "h2", "h3", "h4", "h5", "h6"))
# Same set the extractor uses to refuse empty notes that still carry media.
# A figure wrapper such as <div class="pic"><img alt=""><span class="caption">
# has no preceding text, so the first caption marker looks like a note label
# opening its block unless this media is noticed.
_MEDIA_TAGS = frozenset(("audio", "img", "math", "object", "svg", "video"))
# Inline content TOCs (Calibre 目次 / Kindle "Table of Contents") often lack
# <nav epub:type="toc">. Match the document's first visible heading instead.
# Compact CJK ("目 次") and spaced English titles are both accepted.
_TOC_TITLE_PATTERN = re.compile(
    r"^(?:目[次錄录]|table of contents|contents|toc)$",
    re.IGNORECASE,
)
# A reciprocal pair whose direction scores differ by less than this is treated as
# undecidable and left alone: the two links keep their current roles instead of
# risking a body noteref being swapped with a note backlink. Raising the margin
# abstains more often (safer); lowering it orients more pairs (riskier).
NEAR_TIE_MARGIN = 3

# Weights for FootnoteDetector._reciprocal_direction_score(). A pair is only
# oriented when the two totals differ by NEAR_TIE_MARGIN or more.
# test_direction_score_uses_real_weights pins the exact totals of its fixture
# (69, -23), which locks the weights that fixture triggers: SCORE_ID_PATTERN,
# SCORE_SUPERSCRIPT_TAG, SCORE_MARKER_AT_BLOCK_START, SCORE_TARGET_IS_MARKER,
# SCORE_BACKLINK_INSIDE_TARGET and SCORE_TARGET_IS_BACKLINK_SOURCE. The other
# seven are NOT covered by any test (SCORE_MARKER_SIGNAL cancels out because it
# is added to one side and subtracted from the other; the rest never fire on
# the fixture), so editing them passes the suite: re-check the direction probes
# by hand when you do.
SCORE_EXPLICIT_SEMANTICS = 100  # role/epub:type noteref (or doc-backlink) on one side
SCORE_SEMANTIC_CONTAINER = 40  # target or backlink inside a semantic note
SCORE_SPINE_ORDER = 20  # source appears earlier in the spine than target
SCORE_MARKER_AT_BLOCK_START = 20  # note labels open their block; body markers do not
SCORE_TARGET_IS_MARKER = 20  # target is itself a short marker element
SCORE_TARGET_IS_BACKLINK_SOURCE = 20  # target element *is* the other link's element
SCORE_SUPERSCRIPT_TAG = 18  # <sup> wrapper around the link text
SCORE_BACKLINK_INSIDE_TARGET = 15  # backlink element lives inside the target
SCORE_MARKER_SIGNAL = 12  # short-marker / image / superscript-style signal
SCORE_NOTE_LIKE_PATTERN = 10  # id/class/role mentions note/footnote/endnote
SCORE_ID_PATTERN = 8  # "ref1" / "note1" style ids
SCORE_IN_SPINE_ONLY = 8  # source in the spine, target outside it
SCORE_TARGET_IS_OTHER_ELEMENT = 3  # target anchor is a different element


@dataclass(frozen=True)
class _AbstainedPair:
    """A mutually linked pair whose direction was too close to call."""

    first_document: str
    first_href: str
    second_document: str
    second_href: str
    first_score: int
    second_score: int

    @property
    def difference(self) -> int:
        return abs(self.first_score - self.second_score)

    @property
    def is_tie(self) -> bool:
        return self.first_score == self.second_score


class FootnoteDetector:
    def __init__(self, graph: LinkGraph):
        self.graph = graph
        self.detections: List[Detection] = []
        # Link identity is LinkRecord.identity: LinkGraph assigns it for real
        # anchors, the synthesizer below for records the detector makes up. Do
        # not switch these to id(): an element id only stays meaningful while
        # every parsed Tag is alive, so a refactor that releases documents
        # between chapters would let stale ids collide with fresh objects.
        self._reverse_links: Set[LinkIdentity] = set()
        self._reciprocal_links: Set[LinkIdentity] = set()
        self._abstained_pairs: List[_AbstainedPair] = []
        # A synthesized reverse-only noteref has no anchor position, so it
        # carries this unique id instead and its identity can never collide
        # with a real anchor or with another synthetic record. detect() resets
        # the counter on every run.
        self._synthetic_id = 0
        self.stats: Dict[str, int] = {}
        self._toc_like_documents: Dict[str, bool] = {}

    @staticmethod
    def _link_identity(link: LinkRecord) -> LinkIdentity:
        return link.identity

    def detect(self) -> List[Detection]:
        self._toc_like_documents = {}
        self._index_reciprocal_links()
        self._synthetic_id = 0
        detections = [self._detect_link(link) for link in self.graph.links]
        detections = self._promote_consistent_legacy_groups(detections)
        self._promote_one_way_notes(detections)
        detections = [
            replace(detection, reciprocal=self.reciprocal_for(detection.link))
            for detection in detections
        ]
        reverse_only = []
        for index, detection in enumerate(detections):
            synthetic = self._reverse_only_noteref(detection.link)
            if synthetic is None:
                continue
            # This rule rewrites the link into a note-to-body backlink and
            # synthesizes the body noteref below. Keep the verdict it replaces
            # as "overridden:" history instead of dropping it. The prefixes
            # must stay namespaced: _build_stats and FootnoteExtractor match on
            # live prefixes ("ambiguous", "suspicious:", "accepted: ...").
            history = tuple(f"overridden: {reason}" for reason in detection.reasons)
            detections[index] = Detection(
                detection.link,
                "backlink",
                False,
                ("rejected: reverse-only-note-to-body",) + history,
            )
            reverse_only.append(synthetic)
        self.detections = detections + reverse_only
        self.stats = self._build_stats(
            self.detections, reverse_only=len(reverse_only)
        )
        for detection in self.detections:
            logger.debug(
                "footnote candidate: source=%s href=%r target=%s kind=%s "
                "accepted=%s reasons=%s",
                detection.link.source_document,
                detection.link.href,
                detection.link.target,
                detection.kind,
                detection.accepted,
                ", ".join(detection.reasons),
            )
        return list(self.detections)

    def _promote_one_way_notes(self, detections: List[Detection]) -> None:
        """Only move a standalone note if every link to it is a matching citation."""
        groups = defaultdict(list)
        for index, detection in enumerate(detections):
            if detection.reasons and detection.reasons[0] in (
                "rejected: ambiguous-short-fragment-link", "rejected: no-note-signal",
            ) and detection.link.identity not in self._reciprocal_links:
                groups[detection.link.target].append(index)

        duplicates = set(self.graph.documents.duplicate_ids)
        for target, indices in groups.items():
            if len(indices) != len(self.graph.incoming[target]):
                continue
            if (target.document, target.fragment) in duplicates:
                continue
            sources = [detections[i].link.source_element for i in indices]
            numbers = [self._one_way_marker(source) for source in sources]
            if not all(numbers):
                continue
            element = detections[indices[0]].link.target_element
            if not self._is_one_way_note_block(element):
                continue
            if any(FragmentTarget(target.document, tag["id"]) in self.graph.incoming
                   for tag in element.find_all(id=True)):
                continue
            text = inline_marker_text(element)
            ordinal, label = one_way_label(text)
            if not ordinal or not text[len(label):].strip(" \t.:：、，,。"):
                continue
            if any(number != ordinal for number in numbers):
                for index in indices:
                    detections[index] = replace(
                        detections[index], reasons=("rejected: conflicting-note-numbers",),
                    )
                continue
            for index in indices:
                detections[index] = Detection(
                    detections[index].link, "noteref", True,
                    ("accepted: one-way-note", "accepted: matched-reference-number"),
                    target_label=label,
                )

    def _one_way_marker(self, source: Tag) -> Optional[int]:
        marker = inline_marker_text(source)
        number, label = one_way_label(marker)
        if not number or label != marker or not self._has_inline_source_context(source):
            return None
        if marker.isdecimal() and not self._has_superscript_tag(source):
            if "accepted: superscript-style" not in self._marker_signals(source):
                return None
        if source.find_parent(("figure", "figcaption", "table")) or source.find(_MEDIA_TAGS):
            return None
        return number

    @staticmethod
    def _is_one_way_note_block(element: Tag) -> bool:
        if element.name not in ("p", "li", "div", "aside", "dd"):
            return False
        if element.find_parent(("figure", "figcaption", "table")):
            return False
        if element.find(BLOCK_TAGS | HEADING_TAGS | _MEDIA_TAGS | {"table", "figure", "nav"}):
            return False
        if element.find("a", href=re.compile(r"#")):
            return False
        if re.fullmatch(r"(?:fn|ftn|footnote|endnote|note)[-_:]?\d+", element.get("id", ""), re.I):
            return True
        classes = LEGACY_NOTE_WRAPPER_CLASSES | {"note-text"}
        if has_token(element, "class", classes) or element.find_parent(class_=classes):
            return True
        heading = element.find_previous_sibling(HEADING_TAGS)
        if heading is None:
            return False
        return _is_notes_heading_word(_normalize_notes_heading_text(heading.get_text()))

    def _promote_consistent_legacy_groups(
        self, detections: List[Detection]
    ) -> List[Detection]:
        """Accept repeated, self-consistent endnote links without EPUB semantics."""
        groups = defaultdict(list)
        headings = defaultdict(list)
        for index, detection in enumerate(detections):
            if self._is_legacy_group_candidate(detection):
                groups[self._legacy_group_key(detection.link)].append((index, detection))
            elif self._is_heading_citation(detection):
                headings[self._legacy_group_key(detection.link)].append((index, detection))

        promoted = list(detections)
        for key, members in groups.items():
            if not self._is_consistent_legacy_group(members):
                continue
            # Headings may follow an established body pattern, never establish it.
            if key in headings:
                prefixes = {
                    item.link.target.fragment.rstrip("0123456789") for _, item in members
                }
                for index, item in headings[key]:
                    if item.link.target.fragment.rstrip("0123456789") in prefixes:
                        members.append((index, item))
            for index, detection in members:
                promoted[index] = Detection(
                    detection.link,
                    "noteref",
                    True,
                    (
                        "accepted: consistent-legacy-link-group",
                        "accepted: matched-reference-number",
                    ),
                )
        return promoted

    def _is_heading_citation(self, detection: Detection) -> bool:
        if "rejected: navigation-or-heading" not in detection.reasons:
            return False
        link = detection.link
        source = link.source_element
        heading = source.find_parent(HEADING_TAGS)
        return bool(
            heading is not None
            and self._has_superscript_tag(source)
            and inline_marker_text(heading) != inline_marker_text(source)
            and not self._is_excluded_context(source, allow_heading=True)
            and not self._is_excluded_context(link.target_element)
            and link.source_document != link.target.document
            and NOTE_TARGET_ID_PATTERN.fullmatch(link.target.fragment)
            and (link.target.document, link.target.fragment) not in self.graph.documents.duplicate_ids
            and self._is_one_way_note_block(link.target_element)
            and not self._is_toc_like_document(link.source_document)
            and not self._is_bibliography_or_glossary(source)
            and not self._is_bibliography_or_glossary(link.target_element)
            and self._marker_matches_target(link)
            and self._has_legacy_note_payload(link)
        )

    def _is_legacy_group_candidate(self, detection: Detection) -> bool:
        link = detection.link
        return bool(
            not detection.accepted
            and detection.kind == "other"
            and "rejected: ambiguous-short-fragment-link" in detection.reasons
            and link.target is not None
            and link.target_element is not None
            and link.source_document != link.target.document
            and not self._is_excluded_context(link.source_element)
            and not self._is_excluded_context(link.target_element)
            and not self._is_toc_like_document(link.source_document)
            and not self._is_bibliography_or_glossary(link.source_element)
            and not self._is_bibliography_or_glossary(link.target_element)
            and self._has_inline_source_context(link.source_element)
        )

    def _legacy_group_key(self, link: LinkRecord) -> Tuple[object, ...]:
        source = link.source_element
        target = link.target_element
        source_parent = source.parent if isinstance(source.parent, Tag) else None
        target_parent = target.parent if isinstance(target.parent, Tag) else None
        return (
            link.target.document,
            self._element_signature(source),
            source_parent.name if source_parent is not None else None,
            self._element_signature(target),
            self._element_signature(target_parent),
        )

    @staticmethod
    def _element_signature(element: Optional[Tag]) -> Tuple[object, ...]:
        if element is None:
            return ()
        return (
            element.name,
            tuple(sorted(str(value).lower() for value in element.get("class", ()))),
        )

    def _is_consistent_legacy_group(self, members) -> bool:
        links = [detection.link for _, detection in members]
        targets = {link.target for link in links}
        if len(targets) < 3:
            return False
        return all(
            self._marker_matches_target(link)
            and self._has_legacy_note_payload(link)
            for link in links
        )

    @staticmethod
    def _marker_label(element: Tag) -> str:
        return " ".join(element.stripped_strings).strip()

    @staticmethod
    def _marker_ordinal(element: Tag) -> Optional[int]:
        text = " ".join(element.stripped_strings).strip()
        return marker_token_ordinal(text)

    @staticmethod
    def _leading_label_ordinal(text: str) -> Optional[int]:
        return split_leading_label(text)[0]

    @classmethod
    def _strip_note_label(cls, text: str, label: str, ordinal: Optional[int]) -> str:
        """Remove the note label opening ``text`` and return the payload left.

        The marker spelling is tried first ("[1]" in "[1] 內容"). When the note
        spells its label differently ("1." under a "[1]" marker) the ordinal
        decides instead, so a container holding nothing but its label counts as
        empty rather than looking like it carries payload.
        """
        payload = strip_leading_label(text, label)
        if payload == text and ordinal is not None:
            found, remainder = split_leading_label(text)
            if found == ordinal:
                return remainder
        return payload

    def _marker_matches_target(self, link: LinkRecord) -> bool:
        marker = self._marker_ordinal(link.source_element)
        if marker is None or link.target is None or link.target_element is None:
            return False
        fragment_numbers = re.findall(r"\d{1,5}", link.target.fragment)
        fragment_matches = bool(fragment_numbers) and int(fragment_numbers[-1]) == marker
        target_text = " ".join(link.target_element.stripped_strings).strip()
        return fragment_matches and self._leading_label_ordinal(target_text) == marker

    def _has_legacy_note_payload(self, link: LinkRecord) -> bool:
        container = self._related_container(link.target_element)
        if container is None or container.name in ("body", "html", "nav"):
            return False
        marker = self._marker_ordinal(link.source_element)
        if marker is None:
            return False
        text = " ".join(container.stripped_strings).strip()
        label = self._marker_label(link.source_element)
        return bool(self._strip_note_label(text, label, marker))

    def _has_inline_source_context(self, source: Tag) -> bool:
        block = source.parent if isinstance(source.parent, Tag) else None
        while block is not None and block.name not in BLOCK_TAGS:
            block = block.parent if isinstance(block.parent, Tag) else None
        if block is None:
            return False
        block_text = " ".join(block.stripped_strings).strip()
        marker_text = self._marker_label(source)
        # The marker sits mid-sentence here ("text[1]more text"), so it cannot
        # be stripped from the start: remove its first occurrence instead.
        context = block_text.replace(marker_text, "", 1).strip()
        return any(char.isalnum() for char in context)

    def _reverse_only_noteref(self, backlink: LinkRecord) -> Optional[Detection]:
        if backlink.target is None or backlink.target_element is None:
            return None
        if self._link_identity(backlink) in self._reverse_links:
            return None

        body_marker = backlink.target_element
        if body_marker.name != "img" or body_marker.find_parent("sup") is None:
            return None
        if self._is_excluded_context(body_marker) or self._is_bibliography_or_glossary(
            body_marker
        ):
            return None

        marker_text = " ".join(backlink.source_element.stripped_strings).strip()
        if not MARKER_PATTERN.fullmatch(marker_text):
            return None
        if (
            backlink.source_element.find_parent("li") is None
            and not self._is_within_semantic_note(backlink.source_element)
        ):
            return None

        note_container = self._related_container(backlink.source_element)
        if note_container is None:
            return None
        payload = note_container.get_text(" ", strip=True)
        if marker_text:
            # Same anchored strip as the other payload checks: the marker opens
            # the note, so only its leading occurrence is the label.
            payload = strip_leading_label(payload, marker_text)
        if not payload.strip():
            return None

        note_fragment = str(backlink.source_element.get("id", ""))
        if not note_fragment:
            # Real anchors have a position, synthesized ones an id; either way
            # the synthesized note fragment has to stay unique.
            position = (
                backlink.source_index
                if backlink.source_index is not None
                else backlink.synthetic_id
            )
            note_fragment = f"__reverse_only_note_{position}"
        note_target = FragmentTarget(backlink.source_document, note_fragment)
        synthetic_link = LinkRecord(
            source_document=backlink.target.document,
            source_element=body_marker,
            href=f"{backlink.source_document}#{note_fragment}",
            target=note_target,
            target_element=backlink.source_element,
            source_index=None,
            synthetic_id=self._next_synthetic_id(),
        )
        reasons = ["accepted: reverse-only-backlink"]
        reasons.extend(self._marker_signals(body_marker))
        return Detection(synthetic_link, "noteref", True, tuple(reasons))

    def _next_synthetic_id(self) -> int:
        """Next unique identity id for a synthesized noteref (always > 0)."""
        self._synthetic_id += 1
        return self._synthetic_id

    def _detect_link(self, link: LinkRecord) -> Detection:
        reasons: List[str] = []
        source_strong, source_reasons = self._source_semantics(link.source_element)
        target_semantic, target_reason = self._target_semantics(link)
        explicit_doc_link = bool(
            has_token(link.source_element, "role", ("doc-link",))
            or has_token(link.source_element, "epub:type", ("link",))
        )
        explicit_backlink = bool(
            has_token(link.source_element, "role", BACKLINK_ROLE_TOKENS)
            or has_token(link.source_element, "epub:type", BACKLINK_TYPE_TOKENS)
        )

        if explicit_backlink:
            reasons.append("rejected: backlink")
            if link.target is None:
                reasons.append("rejected: explicit-backlink")
                reasons.append("rejected: unresolved-target")
            if link.resolution_reason:
                reasons.append(f"rejected: {link.resolution_reason}")
            return Detection(
                link,
                "backlink",
                False,
                tuple(reasons),
            )

        if link.target is None:
            reasons.append("rejected: unresolved-target")
            if link.resolution_reason:
                reasons.append(f"rejected: {link.resolution_reason}")
            suspicious = source_strong or (
                not self._is_within_note_like_container(link.source_element)
                and self._has_note_like_pattern(link.source_element)
            )
            if suspicious:
                reasons.append("suspicious: unresolved-noteref")
            return Detection(link, "other", False, tuple(reasons), suspicious=suspicious)

        if explicit_doc_link and not source_strong:
            return Detection(link, "other", False, ("rejected: explicit-doc-link",))

        if not source_strong and self._link_identity(link) in self._reverse_links:
            return Detection(
                link,
                "backlink",
                False,
                ("rejected: reciprocal-note-to-body",),
            )

        if (
            not source_strong
            and self._is_within_semantic_note(link.source_element)
            and not target_semantic
        ):
            # A section/page citation is not a backlink without return evidence.
            return Detection(
                link,
                "other",
                False,
                ("rejected: semantic-note-to-body-link",),
            )

        # NOTE: the source-side exclusion below has a reciprocal+marker escape
        # hatch while the target-side check has none. Keep that asymmetry: a
        # link whose target sits in a heading or navigation chunk is never
        # accepted on structural evidence alone. Change it only together with
        # a repro book and regression tests.
        if (
            self._is_excluded_context(link.source_element)
            and not source_strong
            and not (
                self._link_identity(link) in self._reciprocal_links
                and self._marker_signals(link.source_element)
            )
        ):
            return Detection(link, "other", False, ("rejected: navigation-or-heading",))

        if self._is_excluded_context(link.target_element) and not source_strong:
            return Detection(link, "other", False, ("rejected: navigation-or-heading",))

        # Calibre/Kindle content TOCs are regular spine chapters (no <nav>).
        # Their entries point at other chapters' opening headings and must not
        # be transplanted as notes, even when the link text looks like a marker.
        if not source_strong and self._is_toc_like_document(link.source_document):
            return Detection(link, "other", False, ("rejected: toc-navigation",))

        if source_strong:
            reasons.extend(source_reasons)
            if target_reason:
                reasons.append(target_reason)
            reasons.append("accepted: explicit-noteref")
            return Detection(link, "noteref", True, tuple(reasons))

        if target_semantic:
            if target_reason:
                reasons.append(target_reason)
            reasons.append("accepted: target-semantic-note")
            return Detection(link, "noteref", True, tuple(reasons))

        if self._is_bibliography_or_glossary(link.source_element) or self._is_bibliography_or_glossary(
            link.target_element
        ):
            return Detection(
                link,
                "other",
                False,
                ("rejected: bibliography-or-glossary",),
            )

        marker_reasons = self._marker_signals(link.source_element)
        reciprocal = self._link_identity(link) in self._reciprocal_links
        if reciprocal and marker_reasons and self._has_reciprocal_note_payload(link):
            reasons.append("accepted: short-marker+reciprocal-backlink")
            reasons.extend(marker_reasons)
            return Detection(link, "noteref", True, tuple(reasons))

        target_note_like = self._has_note_like_pattern(link.target_element)
        source_note_like = self._has_note_like_pattern(link.source_element)
        if marker_reasons and target_note_like and source_note_like:
            reasons.append("accepted: legacy-structure")
            reasons.extend(marker_reasons)
            reasons.append("accepted: note-like-source-and-target")
            return Detection(link, "noteref", True, tuple(reasons))

        if marker_reasons:
            suspicious = self._is_suspicious_candidate(link)
            reasons = ["rejected: ambiguous-short-fragment-link"]
            if suspicious:
                reasons.append("suspicious: unresolved-footnote-candidate")
            return Detection(link, "other", False, tuple(reasons), suspicious=suspicious)

        return Detection(link, "other", False, ("rejected: no-note-signal",))

    def _source_semantics(self, source: Tag) -> Tuple[bool, List[str]]:
        current: Optional[Tag] = source
        while current is not None:
            if current.name in ("body", "html", "nav"):
                break
            if current is not source and current.name in BLOCK_TAGS:
                break
            reasons: List[str] = []
            role = has_token(current, "role", NOTEREF_ROLE_TOKENS)
            epub_type = has_token(current, "epub:type", NOTEREF_TYPE_TOKENS)
            if role:
                reasons.append(f"accepted: source-role-{role}")
            if epub_type:
                reasons.append(f"accepted: source-epub-type-{epub_type}")
            if reasons:
                return True, reasons
            current = current.parent if isinstance(current.parent, Tag) else None
        return False, []

    def _target_semantics(self, link: LinkRecord) -> Tuple[bool, Optional[str]]:
        target = link.target_element
        if target is None:
            return False, None
        current: Optional[Tag] = target
        while current is not None and current.name != "body":
            role = has_token(current, "role", NOTE_ROLE_TOKENS)
            if role:
                return True, f"accepted: target-role-{role}"
            epub_type = has_token(current, "epub:type", NOTE_TYPE_TOKENS)
            if epub_type:
                return True, f"accepted: target-epub-type-{epub_type}"
            current = current.parent if isinstance(current.parent, Tag) else None
        return False, None

    def _index_reciprocal_links(self) -> None:
        self._reverse_links.clear()
        self._reciprocal_links.clear()
        self._abstained_pairs.clear()
        seen_pairs = set()
        for link in self.graph.links:
            if link.target is None:
                continue
            for fragment in self._reciprocal_target_fragments(link):
                expected = FragmentTarget(link.source_document, fragment)
                for reverse in self.graph.links_to(expected):
                    if reverse.source_document != link.target.document:
                        continue
                    if link.target.fragment not in self._reciprocal_target_fragments(
                        reverse
                    ):
                        continue
                    # Identity pair, not raw object addresses: the same stable
                    # key the rest of the detector uses, so de-duplication
                    # survives a refactor that releases parsed documents.
                    pair = frozenset(
                        (self._link_identity(link), self._link_identity(reverse))
                    )
                    if len(pair) != 2 or pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    oriented = self._orient_reciprocal_pair(link, reverse)
                    if oriented is None:
                        continue
                    forward, backlink = oriented
                    note_container = self._related_container(forward.target_element)
                    if not self._is_reverse_source(backlink.source_element, note_container):
                        continue
                    self._reciprocal_links.add(self._link_identity(forward))
                    self._reverse_links.add(self._link_identity(backlink))

    def _element_fragments(self, element: Tag) -> Set[str]:
        fragments: Set[str] = set()
        element_id = DocumentStore._fragment_attr(element.get("id"))
        if element_id:
            fragments.add(element_id)
        if element.name == "a":
            element_name = DocumentStore._fragment_attr(element.get("name"))
            if element_name:
                fragments.add(element_name)
        return fragments

    def _reciprocal_target_fragments(self, link: LinkRecord) -> Set[str]:
        fragments: Set[str] = set()
        fragments.update(self._element_fragments(link.source_element))
        fragments.update(
            self._adjacent_named_anchor_fragments(link.source_element)
        )
        for descendant in link.source_element.find_all(True):
            if self._is_marker_element(descendant):
                fragments.update(self._element_fragments(descendant))
        # The note id normally sits on a block above the backlink
        # (<li id="fn1">, <p id="ref1-001">) and sometimes higher still
        # (<div id="n1"> wrapping the paragraph). The backlink <a> itself
        # carries no id, so the pair only becomes visible when every ancestor
        # id up to (but not including) the spine boundaries joins the set.
        # Stopping at the first block misses the wrapper; stopping only at
        # <body> would let navigation ids in, so nav/html close the walk too.
        current = link.source_element.parent
        while isinstance(current, Tag) and current.name not in ("body", "html", "nav"):
            fragments.update(self._element_fragments(current))
            current = current.parent
        return fragments

    def _adjacent_named_anchor_fragments(self, element: Tag) -> Set[str]:
        fragments: Set[str] = set()
        for attribute in ("previous_sibling", "next_sibling"):
            sibling = getattr(element, attribute, None)
            while isinstance(sibling, NavigableString) and not str(sibling).strip():
                sibling = getattr(sibling, attribute, None)
            if (
                not isinstance(sibling, Tag)
                or sibling.name != "a"
                or sibling.get("href")
                or sibling.get_text(strip=True)
                or sibling.find(("audio", "img", "math", "object", "svg", "video"))
            ):
                continue
            fragments.update(self._element_fragments(sibling))
        return fragments

    @staticmethod
    def _is_marker_element(element: Tag) -> bool:
        text = " ".join(element.stripped_strings).strip()
        return bool(MARKER_PATTERN.fullmatch(text)) or bool(
            element.find("img") is not None and not text
        )

    def _orient_reciprocal_pair(
        self, first: LinkRecord, second: LinkRecord
    ) -> Optional[Tuple[LinkRecord, LinkRecord]]:
        first_score = self._reciprocal_direction_score(first, second)
        second_score = self._reciprocal_direction_score(second, first)
        if first_score <= 0 and second_score <= 0:
            return None
        difference = abs(first_score - second_score)
        if difference < NEAR_TIE_MARGIN:
            # Abstain rather than risk swapping a body noteref with a note
            # backlink: direction rests only on this score, there is no second
            # independent check that would catch a wrong pick.
            self._abstained_pairs.append(
                _AbstainedPair(
                    first_document=first.source_document,
                    first_href=first.href,
                    second_document=second.source_document,
                    second_href=second.href,
                    first_score=first_score,
                    second_score=second_score,
                )
            )
            logger.debug(
                "unoriented-reciprocal-pair (%s): %s href=%r <-> %s href=%r "
                "first_score=%s second_score=%s",
                "tie" if difference == 0 else f"near-tie:{difference}",
                first.source_document,
                first.href,
                second.source_document,
                second.href,
                first_score,
                second_score,
            )
            return None
        return (first, second) if first_score > second_score else (second, first)

    def _reciprocal_direction_score(
        self, forward: LinkRecord, backlink: LinkRecord
    ) -> int:
        score = 0
        forward_noteref, _ = self._source_semantics(forward.source_element)
        backlink_noteref, _ = self._source_semantics(backlink.source_element)
        forward_backlink = bool(
            has_token(forward.source_element, "role", BACKLINK_ROLE_TOKENS)
            or has_token(forward.source_element, "epub:type", BACKLINK_TYPE_TOKENS)
        )
        backlink_explicit = bool(
            has_token(backlink.source_element, "role", BACKLINK_ROLE_TOKENS)
            or has_token(backlink.source_element, "epub:type", BACKLINK_TYPE_TOKENS)
        )
        if forward_noteref:
            score += SCORE_EXPLICIT_SEMANTICS
        if backlink_explicit:
            score += SCORE_EXPLICIT_SEMANTICS
        if forward_backlink:
            score -= SCORE_EXPLICIT_SEMANTICS
        if backlink_noteref:
            score -= SCORE_EXPLICIT_SEMANTICS

        target_semantic, _ = self._target_semantics(forward)
        if target_semantic:
            score += SCORE_SEMANTIC_CONTAINER
        if self._is_within_semantic_note(backlink.source_element):
            score += SCORE_SEMANTIC_CONTAINER
        if self._has_note_like_pattern(forward.target_element):
            score += SCORE_NOTE_LIKE_PATTERN
        if self._has_note_like_pattern(backlink.source_element):
            score += SCORE_NOTE_LIKE_PATTERN

        source_id = str(forward.source_element.get("id", ""))
        target_id = forward.target.fragment if forward.target is not None else ""
        if NOTEREF_ID_PATTERN.fullmatch(source_id):
            score += SCORE_ID_PATTERN
        if NOTE_TARGET_ID_PATTERN.fullmatch(target_id):
            score += SCORE_ID_PATTERN
        if self._marker_signals(forward.source_element):
            score += SCORE_MARKER_SIGNAL
        if self._marker_signals(backlink.source_element):
            score -= SCORE_MARKER_SIGNAL
        if self._has_superscript_tag(forward.source_element):
            score += SCORE_SUPERSCRIPT_TAG
        if self._has_superscript_tag(backlink.source_element):
            score -= SCORE_SUPERSCRIPT_TAG

        forward_at_start = self._marker_at_block_start(forward.source_element)
        backlink_at_start = self._marker_at_block_start(backlink.source_element)
        if not forward_at_start and backlink_at_start:
            score += SCORE_MARKER_AT_BLOCK_START
        elif forward_at_start and not backlink_at_start:
            score -= SCORE_MARKER_AT_BLOCK_START

        source_in_spine = forward.source_document in self.graph.documents.spine_order
        target_in_spine = bool(
            forward.target and forward.target.document in self.graph.documents.spine_order
        )
        if source_in_spine and not target_in_spine:
            score += SCORE_IN_SPINE_ONLY
        if forward.target_element is not backlink.source_element:
            score += SCORE_TARGET_IS_OTHER_ELEMENT

        if self._is_marker_element(forward.target_element):
            score -= SCORE_TARGET_IS_MARKER
        if is_descendant_or_self(backlink.source_element, forward.target_element):
            score += SCORE_BACKLINK_INSIDE_TARGET
        if forward.target_element is backlink.source_element:
            score += SCORE_TARGET_IS_BACKLINK_SOURCE

        source_position = self._spine_position(forward.source_document)
        target_position = self._spine_position(
            forward.target.document if forward.target is not None else None
        )
        if source_position is not None and target_position is not None:
            if source_position < target_position:
                score += SCORE_SPINE_ORDER
            elif source_position > target_position:
                score -= SCORE_SPINE_ORDER
        return score

    def _spine_position(self, document: Optional[str]) -> Optional[int]:
        if document is None:
            return None
        try:
            return self.graph.documents.spine_order.index(document)
        except ValueError:
            return None

    def _has_reciprocal_note_payload(self, link: LinkRecord) -> bool:
        target = link.target_element
        if target is None:
            return False
        source_text = link.source_element.get_text(" ", strip=True)
        target_text = target.get_text(" ", strip=True)
        if target_text and source_text and target_text.startswith(source_text):
            if target_text[len(source_text):].strip():
                return True
        container = target if target.name in BLOCK_TAGS else self._related_container(target)
        if container is None:
            return False

        payload = container.get_text(" ", strip=True)
        if target is container:
            if any(
                not self._is_marker_element(anchor)
                for anchor in container.find_all("a", href=True)
            ):
                return True
            for anchor in container.find_all("a", href=True):
                anchor_text = anchor.get_text(" ", strip=True)
                if anchor_text:
                    # Anchored like the other payload checks: a marker opens
                    # the note, so only the leading occurrence is a label.
                    payload = strip_leading_label(payload, anchor_text)
        else:
            target_text = target.get_text(" ", strip=True)
            if target_text:
                payload = strip_leading_label(payload, target_text)
        return bool(payload.strip())

    def _is_within_semantic_note(self, element: Optional[Tag]) -> bool:
        current = element
        while current is not None and current.name != "body":
            if is_semantic_note(current):
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        return False

    def _is_reverse_source(self, source: Tag, note_container: Optional[Tag]) -> bool:
        if has_token(source, "role", BACKLINK_ROLE_TOKENS) or has_token(
            source, "epub:type", BACKLINK_TYPE_TOKENS
        ):
            return True
        return is_descendant_or_self(source, note_container)

    def _related_container(self, target: Optional[Tag]) -> Optional[Tag]:
        if target is None:
            return None
        current: Optional[Tag] = target
        while current is not None and current.name != "body":
            if is_semantic_note(current):
                return current
            current = current.parent if isinstance(current.parent, Tag) else None

        current = target
        while current is not None and current.name != "body":
            if current.name in BLOCK_TAGS:
                return current
            current = current.parent if isinstance(current.parent, Tag) else None
        return None

    @staticmethod
    def _has_superscript_tag(element: Optional[Tag]) -> bool:
        if element is None:
            return False
        if element.name == "sup" or element.find_parent("sup") is not None:
            return True
        text = " ".join(element.stripped_strings).strip()
        # Short markers may wrap <sup> as a child, e.g. <a><sup>1</sup></a>.
        return bool(MARKER_PATTERN.fullmatch(text) and element.find("sup") is not None)

    def _marker_at_block_start(self, element: Optional[Tag]) -> bool:
        if element is None:
            return False
        container = self._related_container(element)
        if container is None or container is element:
            return False
        # Note labels open a text block. A caption sitting after <img alt="">
        # is the first visible text in a figure div, which is body content.
        if self._preceding_media_in_container(container, element):
            return False
        return preceding_text_is_blank(container, element)

    @staticmethod
    def _preceding_media_in_container(container: Tag, element: Tag) -> bool:
        for descendant in container.descendants:
            if descendant is element:
                return False
            if isinstance(descendant, Tag) and descendant.name in _MEDIA_TAGS:
                return True
        return False

    def _marker_signals(self, source: Tag) -> List[str]:
        text = " ".join(source.stripped_strings).strip()
        if FIGURE_TABLE_LABEL_PATTERN.fullmatch(" ".join(text.split())):
            return []
        signals: List[str] = []
        if source.find("img") is not None and not text:
            signals.append("accepted: image-marker")
        if MARKER_PATTERN.fullmatch(text):
            signals.append("accepted: short-marker")
        if self._has_superscript_tag(source):
            signals.append("accepted: superscript-marker")
        style = str(source.get("style", "")).lower()
        if source.find_parent(style=re.compile(r"vertical-align\s*:\s*(?:super|text-top)", re.I)):
            signals.append("accepted: superscript-style")
        elif re.search(r"(?:vertical-align\s*:\s*(?:super|text-top)|font-size\s*:\s*(?:smaller|70%))", style):
            signals.append("accepted: superscript-style")
        return signals

    @staticmethod
    def _attr_identity_values(tag: Tag) -> Tuple[str, str, str]:
        """id / class / role of a tag as separate searchable strings."""
        return (
            str(tag.get("id", "")),
            " ".join(str(value) for value in tag.get("class", [])),
            str(tag.get("role", "")),
        )

    def _has_attr_pattern_up_tree(self, element: Optional[Tag], pattern) -> bool:
        current = element
        while current is not None and current.name != "body":
            if any(
                pattern.search(value) for value in self._attr_identity_values(current)
            ):
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        return False

    def _has_note_like_pattern(self, element: Optional[Tag]) -> bool:
        return self._has_attr_pattern_up_tree(element, NOTE_LIKE_PATTERN)

    def _is_within_note_like_container(self, element: Optional[Tag]) -> bool:
        current = element.parent if isinstance(element, Tag) else None
        while current is not None and current.name != "body":
            if is_semantic_note(current):
                return True
            if any(
                NOTE_LIKE_PATTERN.search(value)
                for value in self._attr_identity_values(current)
            ):
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        return False

    def _is_suspicious_candidate(self, link: LinkRecord) -> bool:
        if self._has_note_like_pattern(link.source_element):
            return True
        if self._has_note_like_pattern(link.target_element):
            return True
        if self._link_identity(link) in self._reciprocal_links:
            return True
        if self._has_legacy_note_payload(link):
            return True
        return self._has_nonempty_note_container(link)

    def _has_nonempty_note_container(self, link: LinkRecord) -> bool:
        target = link.target_element
        if target is None:
            return False
        if target.name in ("img", "small") or target.find("img") is not None:
            return False
        if self._is_excluded_context(target) or self._is_bibliography_or_glossary(target):
            return False
        container = self._related_container(target)
        if container is None or container.name in ("body", "html", "nav"):
            return False
        marker = self._marker_label(link.source_element)
        payload = " ".join(container.stripped_strings).strip()
        if marker:
            # Same label strip as _has_legacy_note_payload: a note label opens
            # its container, so only the leading occurrence is a label, and a
            # container holding nothing but the label counts as empty.
            payload = self._strip_note_label(
                payload, marker, self._marker_ordinal(link.source_element)
            )
        return bool(payload)

    def _is_excluded_context(self, element: Tag, *, allow_heading=False) -> bool:
        current: Optional[Tag] = element
        while current is not None:
            if current.name == "nav" or (not allow_heading and current.name in HEADING_TAGS):
                return True
            if has_token(current, "role", EXCLUDED_ROLE_TOKENS):
                return True
            if has_token(current, "epub:type", EXCLUDED_TYPE_TOKENS):
                return True
            current = current.parent if isinstance(current.parent, Tag) else None
        return False

    def _is_toc_like_document(self, document: Optional[str]) -> bool:
        """True when the document opens with a table-of-contents heading."""
        if not document:
            return False
        cached = self._toc_like_documents.get(document)
        if cached is not None:
            return cached
        result = self._detect_toc_like_document(document)
        self._toc_like_documents[document] = result
        return result

    def _detect_toc_like_document(self, document: str) -> bool:
        soup = self.graph.documents.get_soup(document)
        if soup is None:
            return False
        body = soup.find("body") or soup
        first = ""
        for text in body.stripped_strings:
            compact = str(text).strip("\xa0 \t")
            if compact:
                first = " ".join(compact.split())
                break
        if not first:
            return False
        return bool(
            _TOC_TITLE_PATTERN.fullmatch(first)
            or _TOC_TITLE_PATTERN.fullmatch(first.replace(" ", ""))
        )

    def _is_bibliography_or_glossary(self, element: Optional[Tag]) -> bool:
        return self._has_attr_pattern_up_tree(element, BIBLIOGRAPHY_PATTERN)

    @staticmethod
    def _current_reasons(detection: Detection) -> Tuple[str, ...]:
        """Reasons for the link's current verdict, excluding override history."""
        return tuple(
            reason
            for reason in detection.reasons
            if not reason.startswith("overridden:")
        )

    def _build_stats(
        self, detections: Iterable[Detection], *, reverse_only: int = 0
    ) -> Dict[str, int]:
        detections = list(detections)
        # Statistics describe the current verdict only: "overridden:" entries
        # are history kept by detect() and must not inflate the counters.
        current = [self._current_reasons(item) for item in detections]
        semantic = sum(
            detection.accepted
            and any(
                reason.startswith("accepted: source-")
                or reason.startswith("accepted: target-")
                for reason in reasons
            )
            for detection, reasons in zip(detections, current)
        )
        reciprocal = sum(
            detection.accepted
            and any("reciprocal-backlink" in reason for reason in reasons)
            for detection, reasons in zip(detections, current)
        )
        unresolved = sum(
            any(reason == "rejected: unresolved-target" for reason in reasons)
            for reasons in current
        )
        ambiguous = sum(
            any("ambiguous" in reason for reason in reasons) for reasons in current
        )
        suspicious = sum(detection.suspicious for detection in detections)
        reciprocal_tie = sum(pair.is_tie for pair in self._abstained_pairs)
        reciprocal_near_tie = len(self._abstained_pairs) - reciprocal_tie
        unique_targets = {
            detection.link.target
            for detection in detections
            if detection.accepted
            and detection.kind == "noteref"
            and detection.link.target is not None
        }
        return {
            # Real anchors in the link graph; "detections" additionally counts
            # the synthesized reverse-only records.
            "links": len(self.graph.links),
            "detections": len(detections),
            "reverse_only": reverse_only,
            "accepted": sum(detection.accepted for detection in detections),
            "accepted_references": sum(
                detection.accepted and detection.kind == "noteref"
                for detection in detections
            ),
            "unique_targets": len(unique_targets),
            "semantic": semantic,
            "reciprocal": reciprocal,
            "unresolved": unresolved,
            "ambiguous": ambiguous,
            "suspicious": suspicious,
            "reciprocal_tie": reciprocal_tie,
            "reciprocal_near_tie": reciprocal_near_tie,
        }

    def reciprocal_for(self, link: LinkRecord) -> bool:
        return self._link_identity(link) in self._reciprocal_links

    def suspicious_diagnostics(self) -> List[FootnoteDiagnostic]:
        diagnostics = []
        for detection in self.detections:
            if not detection.suspicious:
                continue
            link = detection.link
            target = link.target
            source_id = link.source_element.get("id")
            summary = (
                f"<{link.source_element.name} id={source_id!r} "
                f"class={link.source_element.get('class', [])!r}> "
                f"{' '.join(link.source_element.stripped_strings)[:160]!r}"
            )
            diagnostics.append(
                FootnoteDiagnostic(
                    source_document=link.source_document,
                    source_fragment=str(source_id) if source_id else None,
                    source_summary=summary,
                    href=link.href,
                    target_document=target.document if target else None,
                    target_fragment=target.fragment if target else None,
                    reason="; ".join(
                        reason
                        for reason in detection.reasons
                        if reason.startswith("suspicious:")
                    )
                    or "suspicious footnote candidate",
                )
            )
        return diagnostics
