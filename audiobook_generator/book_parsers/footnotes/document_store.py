"""Load and index every XHTML document in an EPUB."""

import logging
import posixpath
import warnings
from typing import Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import unquote

import ebooklib
from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning

from .models import DocumentKey
from .tree_index import index_tree

logger = logging.getLogger(__name__)


DOCUMENT_MEDIA_TYPES = frozenset(("application/xhtml+xml", "text/html"))


class DocumentStore:
    """Keep the original parsed documents until footnote analysis is complete."""

    def __init__(
        self,
        book=None,
        *,
        documents: Optional[Mapping[str, BeautifulSoup]] = None,
        spine_order: Optional[Iterable[str]] = None,
    ):
        self.documents: Dict[DocumentKey, BeautifulSoup] = {}
        self.spine_order: List[DocumentKey] = []
        self.id_index: Dict[Tuple[DocumentKey, str], Tag] = {}
        self._fragment_sources: Dict[Tuple[DocumentKey, str], str] = {}
        self.duplicate_ids: List[Tuple[DocumentKey, str]] = []
        self.duplicate_documents: List[DocumentKey] = []
        self.missing_documents: List[str] = []
        self.parse_errors: List[Tuple[str, str]] = []

        if documents is not None:
            for name, soup in documents.items():
                self._add_document(self.canonical_key(name), soup)
            self.spine_order = [
                self.canonical_key(name)
                for name in (spine_order or documents.keys())
                if self.canonical_key(name) in self.documents
            ]
        elif book is not None:
            self._load_book(book)

    @staticmethod
    def canonical_key(path: str) -> DocumentKey:
        """Return an unquoted, normalized POSIX path relative to the OPF."""
        decoded = unquote(str(path)).replace("\\", "/")
        normalized = posixpath.normpath(decoded)
        if normalized in ("", "."):
            return ""
        return normalized.lstrip("/")

    @classmethod
    def from_book(cls, book):
        return cls(book)

    def _load_book(self, book) -> None:
        for item in book.get_items():
            if not self._is_document(item):
                continue

            name = self.canonical_key(item.get_name())
            if not name:
                self.parse_errors.append((str(item.get_name()), "empty-document-key"))
                continue

            try:
                content = getattr(item, "content", None)
                if content is None and hasattr(item, "get_content"):
                    content = item.get_content()
                soup = self._parse_document(content)
            except Exception as exc:  # malformed individual files should not lose the book
                self.parse_errors.append((name, str(exc)))
                logger.warning("Unable to parse EPUB document %s: %s", name, exc)
                continue

            self._add_document(name, soup)

        for spine_entry in getattr(book, "spine", ()):
            item_id = spine_entry[0] if isinstance(spine_entry, (tuple, list)) else spine_entry
            item = book.get_item_with_id(item_id)
            if item is None:
                self.missing_documents.append(str(item_id))
                continue
            name = self.canonical_key(item.get_name())
            if name in self.documents and name not in self.spine_order:
                self.spine_order.append(name)
            elif name not in self.documents:
                self.missing_documents.append(name)

    @staticmethod
    def _is_document(item) -> bool:
        try:
            if item.get_type() == ebooklib.ITEM_DOCUMENT:
                return True
        except AttributeError:
            pass
        return getattr(item, "media_type", None) in DOCUMENT_MEDIA_TYPES

    @classmethod
    def _parse_document(cls, content) -> BeautifulSoup:
        raw = content or b""
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
            return BeautifulSoup(raw, "lxml")

    def _add_document(self, name: DocumentKey, soup: BeautifulSoup) -> None:
        if name in self.documents:
            self.duplicate_documents.append(name)
            logger.warning("Duplicate canonical EPUB document key: %s", name)
            return

        self.documents[name] = soup
        for tag in soup.find_all(True):
            self._register_fragment(
                name, self._fragment_attr(tag.get("id")), tag, source="id"
            )
        for tag in soup.find_all("a"):
            self._register_fragment(
                name, self._fragment_attr(tag.get("name")), tag, source="name"
            )
        index_tree(soup, document=name)

    def _register_fragment(
        self,
        document: DocumentKey,
        fragment: Optional[str],
        tag: Tag,
        source: str,
    ) -> None:
        if not fragment:
            return
        key = (document, fragment)
        existing = self.id_index.get(key)
        if existing is tag:
            return
        if existing is not None:
            existing_source = self._fragment_sources.get(key, "id")
            if existing_source == "id" and source == "name":
                logger.debug(
                    "name fragment %s in %s is shadowed by existing id",
                    fragment,
                    document,
                )
                return
            if existing_source == "name" and source == "id":
                logger.debug(
                    "id fragment %s in %s replaces existing name",
                    fragment,
                    document,
                )
                self.id_index[key] = tag
                self._fragment_sources[key] = "id"
                return
            if source == "id" and existing_source == "id":
                self.duplicate_ids.append(key)
                logger.warning("Duplicate ID in %s: %s", document, fragment)
                return
            logger.warning("Duplicate name fragment in %s: %s", document, fragment)
            return
        self.id_index[key] = tag
        self._fragment_sources[key] = source

    @staticmethod
    def _fragment_attr(value) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, (list, tuple)):
            for part in value:
                text = str(part).strip()
                if text:
                    return text
            return None
        text = str(value).strip()
        return text or None

    def has_document(self, name: DocumentKey) -> bool:
        return self.canonical_key(name) in self.documents

    def get_soup(self, name: DocumentKey) -> Optional[BeautifulSoup]:
        return self.documents.get(self.canonical_key(name))

    def find(self, document: DocumentKey, fragment: str) -> Optional[Tag]:
        return self.id_index.get((self.canonical_key(document), str(fragment)))

    def iter_documents(self):
        return self.documents.items()
