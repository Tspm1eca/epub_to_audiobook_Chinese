"""Resolve fragment links and build a bidirectional document graph."""

import logging
import posixpath
from collections import defaultdict
from typing import DefaultDict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

from bs4 import Tag

from .document_store import DocumentStore
from .models import DocumentKey, FragmentTarget, LinkRecord

logger = logging.getLogger(__name__)


class LinkGraph:
    def __init__(self, documents: DocumentStore):
        self.documents = documents
        self.links: List[LinkRecord] = []
        self.outgoing: DefaultDict[DocumentKey, List[LinkRecord]] = defaultdict(list)
        self.incoming: DefaultDict[FragmentTarget, List[LinkRecord]] = defaultdict(list)
        self._build()

    def _build(self) -> None:
        for document, soup in self.documents.iter_documents():
            for source_index, anchor in enumerate(soup.find_all("a", href=True)):
                href = str(anchor.get("href", ""))
                target, target_element, reason = self.resolve(document, href)
                link = LinkRecord(
                    source_document=document,
                    source_element=anchor,
                    href=href,
                    target=target,
                    target_element=target_element,
                    source_index=source_index,
                    resolution_reason=reason,
                )
                self.links.append(link)
                self.outgoing[document].append(link)
                if target is not None:
                    self.incoming[target].append(link)

    def resolve(
        self, source_document: DocumentKey, href: str
    ) -> Tuple[Optional[FragmentTarget], Optional[Tag], Optional[str]]:
        try:
            parsed = urlsplit(href)
        except ValueError:
            return None, None, "invalid-url"

        if parsed.scheme or parsed.netloc or href.startswith("//"):
            return None, None, "external-url"

        fragment = unquote(parsed.fragment)
        if not fragment:
            return None, None, "empty-fragment"

        source_document = self.documents.canonical_key(source_document)
        path = unquote(parsed.path).replace("\\", "/")
        if path:
            resolved = posixpath.normpath(
                posixpath.join(posixpath.dirname(source_document), path)
            )
        else:
            resolved = source_document
        resolved = resolved.lstrip("/")

        if resolved == ".." or resolved.startswith("../"):
            return None, None, "outside-archive"
        if not self.documents.has_document(resolved):
            return None, None, "missing-document"

        target = FragmentTarget(resolved, fragment)
        target_element = self.documents.find(resolved, fragment)
        if target_element is None:
            return None, None, "missing-fragment"
        return target, target_element, None

    def links_from(self, document: DocumentKey) -> List[LinkRecord]:
        return list(self.outgoing.get(self.documents.canonical_key(document), ()))

    def links_to(self, target: FragmentTarget) -> List[LinkRecord]:
        return list(self.incoming.get(target, ()))

    def unresolved(self) -> List[LinkRecord]:
        return [link for link in self.links if link.target is None]
