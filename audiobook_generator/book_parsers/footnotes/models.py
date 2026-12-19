"""Data structures shared by the footnote pipeline."""

from dataclasses import dataclass
from typing import Literal, Optional, Tuple, Union

from bs4 import Tag

DocumentKey = str
DetectionKind = Literal["noteref", "backlink", "other"]
# (source document, anchor position, synthetic id). Exactly one of the last two
# is set; read it through LinkRecord.identity rather than the fields directly.
LinkIdentity = Tuple[DocumentKey, Optional[int], Optional[int]]


@dataclass(frozen=True)
class FragmentTarget:
    document: DocumentKey
    fragment: str


@dataclass(frozen=True)
class LinkRecord:
    source_document: DocumentKey
    source_element: Tag
    href: str
    target: Optional[FragmentTarget]
    target_element: Optional[Tag]
    # Link identity, read it through `identity` instead of inspecting these two
    # fields directly. A real anchor carries the position of its <a href> in
    # its document; a record synthesized by the detector has no position at all
    # and carries a unique `synthetic_id` instead. Exactly one is set, so a
    # synthesized record can never collide with a real anchor.
    source_index: Optional[int]
    synthetic_id: Optional[int] = None
    resolution_reason: Optional[str] = None

    def __post_init__(self) -> None:
        if (self.source_index is None) == (self.synthetic_id is None):
            raise ValueError(
                "LinkRecord requires exactly one of source_index or synthetic_id"
            )

    @property
    def is_synthetic(self) -> bool:
        return self.synthetic_id is not None

    @property
    def identity(self) -> LinkIdentity:
        """Key that is unique to this link across the whole book."""
        return (self.source_document, self.source_index, self.synthetic_id)

    @property
    def sort_key(self) -> Tuple[int, int]:
        """Order used when several references share one note container.

        Synthesized records keep sorting ahead of real anchors, which is the
        order the negative placeholders they used to carry produced.
        """
        if self.synthetic_id is not None:
            return (0, -self.synthetic_id)
        return (1, self.source_index or 0)


@dataclass(frozen=True)
class Detection:
    link: LinkRecord
    kind: DetectionKind
    accepted: bool
    reasons: Tuple[str, ...]
    suspicious: bool = False
    reciprocal: bool = False
    target_label: Optional[str] = None


@dataclass(frozen=True)
class FootnoteDiagnostic:
    """A location-rich explanation for a strict-mode rejection."""

    source_document: DocumentKey
    source_fragment: Optional[str]
    source_summary: str
    href: str
    target_document: Optional[DocumentKey]
    target_fragment: Optional[str]
    reason: str


@dataclass(frozen=True)
class RenderedReference:
    source_document: DocumentKey
    source_index: Optional[int]
    source_fragment: Optional[str]
    target: FragmentTarget
    replacement: str
    note_rendered: bool
    surrounding_text_preserved: bool
    original_before: str = ""
    original_after: str = ""
    rendered_before: str = ""
    rendered_after: str = ""
    synthetic_id: Optional[int] = None

    @property
    def identity(self) -> LinkIdentity:
        """Same shape as LinkRecord.identity, so one lookup can key both."""
        return (self.source_document, self.source_index, self.synthetic_id)


@dataclass(frozen=True)
class NoteTextSegment:
    """Spoken text from an extracted note, in document order."""

    text: str


@dataclass(frozen=True)
class NoteReferenceSegment:
    """An accepted nested noteref at its original position in the note.

    ``text`` is the visible marker, used only when the nested target cannot be
    expanded. It is ordinary marker text, not an encoded identity.
    """

    identity: LinkIdentity
    target: FragmentTarget
    text: str = ""


NoteSegment = Union[NoteTextSegment, NoteReferenceSegment]


@dataclass(frozen=True)
class ExtractedNote:
    target: FragmentTarget
    container: Tag
    text: str
    removal_elements: Tuple[Tag, ...]
    removed_labels: Tuple[str, ...] = ()
    # An empty tuple means extraction removed all content, including hidden links.
    segments: Optional[Tuple[NoteSegment, ...]] = None
