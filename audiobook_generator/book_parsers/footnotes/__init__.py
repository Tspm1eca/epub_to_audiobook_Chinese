"""Footnote discovery and rendering for EPUB documents.

Read this package in pipeline order. Each module owns one decision.

1. document_store.py parses spine documents and indexes id / a[name] fragments.
2. link_graph.py records every <a href> and where it resolves.
3. detector.py classifies a link as noteref, backlink, or neither.
4. unlinked_pairs.py synthesizes noterefs for styled markers that have no href
   but match one chapter-end note. FootnotePipeline.build runs this after detect.
5. extractor.py decides which blocks and spoken text belong to one note target.
6. renderer.py transplants or drops that text at the reference. It does not
   delete unlinked superscripts.
7. visual_markers.py classifies and removes unlinked visual superscripts.
8. orphan_notes.py removes a chapter-end run of unlinked note blocks, the body
   markers that match them, and an emptied notes heading. Heading cleanup stays
   in this module.
9. note_shapes.py holds the shared predicates: visual superscript, orphan note
   block, and the chapter-end run. visual_markers, orphan_notes, and
   unlinked_pairs import it. visual_markers must not import orphan_notes.
   orphan_notes may import visual_markers.
10. pipeline.py build() then process_document(): render, visual markers, orphan notes.
11. marker_text.py holds marker spellings and semantic tokens.
12. models.py holds Detection, LinkRecord, ExtractedNote, and the other records.
13. tree_index.py stamps document order so the extractor can avoid repeated scans.

Keep NAVIGATION_BACKLINK_PATTERN and SPOKEN_FOOTNOTE_NAVIGATION_PATTERN apart.
The first full-matches link text in the extractor. The second searches extracted
note body for spoken navigation words.

Keep MARKER_PATTERN apart from the citation patterns in note_shapes.py.
They accept different strings.
"""

from .orphan_notes import OrphanNoteRemoval, remove_orphan_note_blocks
from .visual_markers import (
    MarkerRemovalReport,
    UnlinkedMarkerDiagnostic,
    UnlinkedMarkerRemoval,
    UnlinkedVisualMarkerAnalysis,
    VisualMarkerVerdict,
    analyze_unlinked_visual_markers,
    remove_unlinked_note_markers,
)
from .detector import FootnoteDetector
from .document_store import DocumentStore
from .extractor import FootnoteExtractor
from .link_graph import LinkGraph
from .models import (
    Detection,
    ExtractedNote,
    FootnoteDiagnostic,
    FragmentTarget,
    LinkRecord,
    RenderedReference,
)
from .pipeline import FootnotePipeline, FootnoteStrictError
from .renderer import FootnoteRenderer
from .unlinked_pairs import synthesize_unlinked_noterefs

__all__ = [
    "Detection",
    "DocumentStore",
    "ExtractedNote",
    "FootnoteDiagnostic",
    "RenderedReference",
    "FootnoteDetector",
    "FootnoteExtractor",
    "FootnotePipeline",
    "FootnoteRenderer",
    "FootnoteStrictError",
    "FragmentTarget",
    "LinkGraph",
    "LinkRecord",
    "MarkerRemovalReport",
    "OrphanNoteRemoval",
    "UnlinkedMarkerDiagnostic",
    "UnlinkedMarkerRemoval",
    "UnlinkedVisualMarkerAnalysis",
    "VisualMarkerVerdict",
    "analyze_unlinked_visual_markers",
    "remove_orphan_note_blocks",
    "remove_unlinked_note_markers",
    "synthesize_unlinked_noterefs",
]
