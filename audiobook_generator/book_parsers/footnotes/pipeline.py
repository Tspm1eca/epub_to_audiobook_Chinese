"""Assemble detect → extract → render → unlinked/orphan cleanup."""

import logging
import re
from collections import defaultdict

from .orphan_notes import remove_orphan_note_blocks
from .visual_markers import remove_unlinked_note_markers
from .detector import FootnoteDetector
from .document_store import DocumentStore
from .extractor import FootnoteExtractor
from .link_graph import LinkGraph
from .marker_text import (
    SPOKEN_FOOTNOTE_NAVIGATION_PATTERN,
    is_marker_text,
    is_numeric_label_continuation,
)
from .models import FootnoteDiagnostic, NoteReferenceSegment, NoteTextSegment
from .renderer import FootnoteRenderer
from .unlinked_pairs import UNLINKED_PAIR_REASON, synthesize_unlinked_noterefs

logger = logging.getLogger(__name__)


class FootnoteStrictError(ValueError):
    """Raised when strict transplant cannot prove a footnote transformation."""

    def __init__(self, book, diagnostics):
        self.book = str(book)
        self.diagnostics = tuple(diagnostics)
        details = "; ".join(
            f"{item.source_document}#{item.source_fragment or '-'} "
            f"href={item.href!r} target="
            f"{item.target_document or '-'}#{item.target_fragment or '-'}: "
            f"{item.reason}"
            for item in self.diagnostics
        )
        super().__init__(
            f"strict footnote transplant failed for {self.book}: {details}"
        )


class FootnotePipeline:
    def __init__(
        self,
        store: DocumentStore,
        link_graph: LinkGraph,
        detector: FootnoteDetector,
        detections,
        extractor: FootnoteExtractor,
        notes,
        renderer: FootnoteRenderer,
        diagnostics=(),
        *,
        strict: bool = False,
        book_name: str = "",
    ):
        self.store = store
        self.link_graph = link_graph
        self.detector = detector
        self.detections = detections
        self.extractor = extractor
        self.notes = notes
        self.renderer = renderer
        self.diagnostics = list(diagnostics)
        self.strict = strict
        self.book_name = book_name
        self.rendered_references = []
        self.unlinked_marker_removals = []
        self.unlinked_marker_diagnostics = []
        self.orphan_note_removals = []
        self.footnotes_rendered = 0
        self._index_static_data()

    @classmethod
    def build(
        cls,
        store: DocumentStore,
        *,
        fnote_prefix: str,
        fnote_suffix: str,
        strict: bool = False,
        book_name: str = "",
    ) -> "FootnotePipeline":
        """Build graph / detect / extract / renderer. Raise on load-time strict diagnostics."""
        link_graph = LinkGraph(store)
        detector = FootnoteDetector(link_graph)
        detections = detector.detect()
        unlinked = synthesize_unlinked_noterefs(store, detections, detector)
        if unlinked:
            detections = list(detections) + unlinked
            detector.detections = detections
        extractor = FootnoteExtractor(store, link_graph, detections)
        notes = extractor.extract_all()
        renderer = FootnoteRenderer(
            store,
            detections,
            notes,
            fnote_prefix=fnote_prefix,
            fnote_suffix=fnote_suffix,
        )
        pipeline = cls(
            store,
            link_graph,
            detector,
            detections,
            extractor,
            notes,
            renderer,
            strict=strict,
            book_name=book_name,
        )
        pipeline.diagnostics = pipeline._strict_footnote_diagnostics()
        if strict and pipeline.diagnostics:
            raise FootnoteStrictError(book_name, pipeline.diagnostics)
        pipeline.log_summary()
        return pipeline

    def _index_static_data(self) -> None:
        """Index notes and detections once; they do not change after build()."""
        protected_ids = defaultdict(set)
        for link in getattr(self.link_graph, "links", ()) or ():
            target = getattr(link, "target", None)
            if target is None:
                continue
            fragment = getattr(target, "fragment", None)
            document = getattr(target, "document", None)
            if document is not None:
                protected_ids[document].add(fragment)
        self._protected_ids_by_document = dict(protected_ids)

        href_by_identity = {}
        first_accepted_by_target = {}
        accepted_noterefs_by_source = defaultdict(list)
        renderable_count_by_source = defaultdict(int)
        for detection in self.detections or ():
            link = detection.link
            identity = getattr(link, "identity", None)
            if identity is not None and identity not in href_by_identity:
                href_by_identity[identity] = link.href
            if not detection.accepted:
                continue
            target = link.target
            if target is not None:
                first_accepted_by_target.setdefault(target, detection)
            if (
                detection.kind == "noteref"
                and target in self.notes
            ):
                accepted_noterefs_by_source[link.source_document].append(detection)
                renderable_count_by_source[link.source_document] += 1
        self._href_by_identity = href_by_identity
        self._first_accepted_by_target = first_accepted_by_target
        self._accepted_noterefs_by_source = dict(accepted_noterefs_by_source)
        self._renderable_count_by_source = dict(renderable_count_by_source)

        notes_by_document = defaultdict(list)
        for target, note in (self.notes or {}).items():
            notes_by_document[target.document].append((target, note))
        self._notes_by_document = dict(notes_by_document)

    def process_document(self, document: str, mode: str):
        """render → (strict render checks) → unlinked markers → orphan blocks."""
        document = DocumentStore.canonical_key(document)
        rendered_soup = self.renderer.render(document, mode=mode)
        render_report = tuple(self.renderer.last_render_report)
        self.rendered_references.extend(render_report)
        if self.strict:
            render_diagnostics = self._render_footnote_diagnostics(
                document, render_report
            )
            if render_diagnostics:
                raise FootnoteStrictError(self.book_name, render_diagnostics)
        protected_ids = self._protected_ids_by_document.get(document, set())
        marker_report = remove_unlinked_note_markers(
            rendered_soup,
            document=document,
            protected_ids=protected_ids,
        )
        self.unlinked_marker_removals.extend(marker_report.records)
        self.unlinked_marker_diagnostics.extend(
            getattr(marker_report, "diagnostics", ()) or ()
        )
        raw_evidence = getattr(
            self.renderer, "last_removed_note_heading_evidence", ()
        )
        evidence = ()
        if isinstance(raw_evidence, (list, tuple)):
            evidence = tuple(
                item
                for item in raw_evidence
                if getattr(item, "document", None) == document
            )
        orphan_report = remove_orphan_note_blocks(
            rendered_soup,
            document=document,
            protected_ids=protected_ids,
            confirmed_marker_records=marker_report.records,
            analysis=getattr(marker_report, "analysis", None),
            renderer_heading_evidence=evidence,
            removed_note_ancestors=self.renderer.last_removed_note_ancestors,
        )
        self.orphan_note_removals.extend(orphan_report.records)
        self.footnotes_rendered += self._renderable_count_by_source.get(document, 0)
        return rendered_soup

    def log_summary(self) -> None:
        if self.detector is None:
            return
        stats = self.detector.stats
        unlinked_pairs = sum(
            1
            for detection in self.detections or ()
            if detection.accepted and UNLINKED_PAIR_REASON in detection.reasons
        )
        logger.debug(
            "footnotes: links=%d, accepted=%d, semantic=%d, reciprocal=%d, "
            "unresolved=%d, ambiguous=%d, reciprocal_tie=%d, "
            "reciprocal_near_tie=%d, reverse_only=%d, unlinked_pairs=%d, "
            "extracted=%d, rendered=%d",
            stats.get("links", 0),
            stats.get("accepted", 0),
            stats.get("semantic", 0),
            stats.get("reciprocal", 0),
            stats.get("unresolved", 0),
            stats.get("ambiguous", 0) + len(self.extractor.ambiguous),
            stats.get("reciprocal_tie", 0),
            stats.get("reciprocal_near_tie", 0),
            stats.get("reverse_only", 0),
            unlinked_pairs,
            len(self.notes),
            self.footnotes_rendered,
        )

    def _strict_footnote_diagnostics(self):
        diagnostics = list(self.detector.suspicious_diagnostics())
        accepted_targets = {
            detection.link.target
            for detection in self.detections
            if detection.accepted
            and detection.kind == "noteref"
            and detection.link.target is not None
        }
        for target in sorted(
            accepted_targets - set(self.notes),
            key=lambda item: (item.document, item.fragment),
        ):
            detection = self._first_accepted_by_target.get(target)
            if detection is None:
                continue
            source = detection.link.source_element
            diagnostics.append(
                FootnoteDiagnostic(
                    source_document=detection.link.source_document,
                    source_fragment=str(source.get("id")) if source.get("id") else None,
                    source_summary=f"<{source.name}> {' '.join(source.stripped_strings)[:160]!r}",
                    href=detection.link.href,
                    target_document=target.document,
                    target_fragment=target.fragment,
                    reason=self.extractor.ambiguous.get(
                        target, "accepted target was not extracted"
                    ),
                )
            )
        for target, note in self.notes.items():
            reason = self._spoken_note_cleanup_reason(note)
            if not reason:
                continue
            detection = self._first_accepted_by_target.get(target)
            if detection is None:
                continue
            source = detection.link.source_element
            diagnostics.append(
                FootnoteDiagnostic(
                    source_document=detection.link.source_document,
                    source_fragment=str(source.get("id")) if source.get("id") else None,
                    source_summary=f"<{source.name}> {' '.join(source.stripped_strings)[:160]!r}",
                    href=detection.link.href,
                    target_document=target.document,
                    target_fragment=target.fragment,
                    reason=reason,
                )
            )
        return diagnostics

    @staticmethod
    def _spoken_note_cleanup_reason(note):
        if SPOKEN_FOOTNOTE_NAVIGATION_PATTERN.search(note.text):
            return "spoken navigation/backlink text remains in extracted note"
        text = note.text.strip()
        for label in note.removed_labels:
            if not is_marker_text(label):
                continue
            if re.match(
                rf"^{re.escape(label)}(?:$|\s|[.:：、,，。\)\]）])",
                text,
            ) and not is_numeric_label_continuation(label, text[len(label):]):
                return "spoken reference marker remains at note start"
        return None

    def _render_footnote_diagnostics(self, document, render_report):
        nested_removed_with_parent = {
            id(detection)
            for parent_target, detections in self.renderer.nested_references.items()
            if parent_target in self.renderer.last_removed_targets
            for detection in detections
        }
        expected = [
            detection
            for detection in self._accepted_noterefs_by_source.get(document, ())
            if id(detection) not in nested_removed_with_parent
        ]
        rendered_keys = {(item.identity, item.target) for item in render_report}
        diagnostics = []
        for detection in expected:
            target = detection.link.target
            key = (detection.link.identity, target)
            source = detection.link.source_element
            if key not in rendered_keys:
                diagnostics.append(
                    FootnoteDiagnostic(
                        source_document=document,
                        source_fragment=(
                            str(source.get("id")) if source.get("id") else None
                        ),
                        source_summary=f"<{source.name}> {' '.join(source.stripped_strings)[:160]!r}",
                        href=detection.link.href,
                        target_document=target.document if target else None,
                        target_fragment=target.fragment if target else None,
                        reason="accepted reference was not rendered at source position",
                    )
                )

        for item in render_report:
            if not item.surrounding_text_preserved:
                diagnostics.append(
                    FootnoteDiagnostic(
                        source_document=item.source_document,
                        source_fragment=item.source_fragment,
                        source_summary="rendered reference changed adjacent source text",
                        href=self._href_for_link_identity(item.identity),
                        target_document=item.target.document,
                        target_fragment=item.target.fragment,
                        reason="正文 immediately around reference was not preserved",
                    )
                )

        for target, note in self._notes_by_document.get(document, ()):
            if target not in self.renderer.last_removed_targets:
                source = self.store.find(target.document, target.fragment)
                removal_reason = self.renderer.last_removal_issues.get(
                    target,
                    "extracted note source blocks were not fully removed"
                    if len(note.removal_elements) > 1
                    else "extracted note source container was not removed",
                )
                diagnostics.append(
                    FootnoteDiagnostic(
                        source_document=document,
                        source_fragment=(
                            str(source.get("id")) if source is not None and source.get("id") else None
                        ),
                        source_summary="extracted note source blocks remained in rendered output",
                        href="",
                        target_document=target.document,
                        target_fragment=target.fragment,
                        reason=removal_reason,
                    )
                )

        for item in render_report:
            note = self.notes.get(item.target)
            if (
                note is None
                or not self.renderer.should_transplant_note(note.text)
                or item.note_rendered
            ):
                continue
            diagnostics.append(
                FootnoteDiagnostic(
                    source_document=item.source_document,
                    source_fragment=item.source_fragment,
                    source_summary="reference replacement did not contain the complete extracted note",
                    href=self._href_for_link_identity(item.identity),
                    target_document=item.target.document,
                    target_fragment=item.target.fragment,
                    reason="complete extracted note was not rendered at source position",
                )
            )

        cache = dict(getattr(self.renderer, "last_expanded_cache", {}) or {})
        for item in render_report:
            diagnostics.extend(
                self._nested_render_diagnostics(item, cache)
            )
        return diagnostics

    def _nested_render_diagnostics(self, item, cache):
        note = self.notes.get(item.target)
        if note is None:
            return []
        stack = (item.target,)
        checks = list(self._parent_content_checks(note, item.target, cache, stack))
        if not checks:
            return []
        cursor = 0
        replacement = item.replacement or ""
        for kind, payload, nested_target, href in checks:
            if not payload:
                continue
            found = replacement.find(payload, cursor)
            if found < 0:
                if kind == "nested" or (
                    kind == "text" and any(check[0] == "nested" for check in checks)
                ):
                    nested = nested_target
                    nested_href = href
                    if nested is None:
                        for check_kind, _payload, check_target, check_href in checks:
                            if check_kind == "nested" and check_target is not None:
                                nested = check_target
                                nested_href = check_href
                                break
                    return [
                        FootnoteDiagnostic(
                            source_document=item.source_document,
                            source_fragment=item.source_fragment,
                            source_summary="parent replacement did not contain nested extracted note",
                            href=nested_href,
                            target_document=nested.document if nested else None,
                            target_fragment=nested.fragment if nested else None,
                            reason="nested extracted note was not rendered inside parent note",
                        )
                    ]
                return [
                    FootnoteDiagnostic(
                        source_document=item.source_document,
                        source_fragment=item.source_fragment,
                        source_summary="reference replacement did not contain the complete extracted note",
                        href=self._href_for_link_identity(item.identity),
                        target_document=item.target.document,
                        target_fragment=item.target.fragment,
                        reason="complete extracted note was not rendered at source position",
                    )
                ]
            cursor = found + len(payload)
        return []

    def _parent_content_checks(self, note, target, cache, stack):
        if self.renderer.should_transplant_note(note.text):
            if note.segments:
                has_nested = any(
                    isinstance(segment, NoteReferenceSegment)
                    for segment in note.segments
                )
                if not has_nested:
                    return
                for segment in note.segments:
                    if isinstance(segment, NoteTextSegment):
                        piece = segment.text.strip()
                        if piece:
                            yield ("text", piece, None, "")
                        continue
                    nested_repl = self.renderer._note_replacement(
                        segment.target, "fnote_transplant", cache, stack
                    )
                    if nested_repl:
                        yield (
                            "nested",
                            nested_repl,
                            segment.target,
                            self._href_for_link_identity(segment.identity),
                        )
                return
            for nested in self.renderer.nested_references.get(target, ()):
                nested_target = nested.link.target
                nested_note = self.notes.get(nested_target)
                if nested_note is None:
                    continue
                nested_repl = self.renderer._note_replacement(
                    nested_target, "fnote_transplant", cache, stack
                )
                if nested_repl:
                    yield ("nested", nested_repl, nested_target, nested.link.href)
            return

        for nested_target, href, identity in self._nested_delivery_targets(note, target):
            nested_repl = self.renderer._note_replacement(
                nested_target, "fnote_transplant", cache, stack
            )
            if nested_repl:
                yield (
                    "nested",
                    nested_repl,
                    nested_target,
                    href or self._href_for_link_identity(identity),
                )

    def _nested_delivery_targets(self, note, target):
        if note.segments:
            for segment in note.segments:
                if isinstance(segment, NoteReferenceSegment):
                    yield (segment.target, "", segment.identity)
            return
        for nested in self.renderer.nested_references.get(target, ()):
            if nested.link.target is not None:
                yield (nested.link.target, nested.link.href, nested.link.identity)

    def _href_for_link_identity(self, identity):
        return self._href_by_identity.get(identity, "")
