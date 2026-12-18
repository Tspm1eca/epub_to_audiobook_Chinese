"""Precomputed DFS intervals so descendant checks are O(1) on one tree.

Each Tag is stamped with enter/exit clocks and a stamp id. Two nodes from the
same indexing run can then answer "is A inside B?" by comparing numbers.

The stamps belong to one tree snapshot. After a node is detached, or when the
two nodes come from different trees (original vs deepcopy), ``indexed_descendant``
returns None and callers fall back to walking ``.parents``.
"""

import bisect
from collections import defaultdict
from itertools import count
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, TypeVar

from bs4 import BeautifulSoup, Tag

T = TypeVar("T")

_STAMP = count(1)

ATTR_ENTER = "_fn_enter"
ATTR_EXIT = "_fn_exit"
ATTR_ORDER = "_fn_order"
ATTR_STAMP = "_fn_stamp"
ATTR_DOCUMENT = "_fn_document"


def index_tree(root: Tag, *, document: Optional[str] = None) -> int:
    """Stamp every Tag under ``root`` with DFS intervals. Return the stamp id.

    ``ATTR_ORDER`` matches ``root.find_all(True)`` (descendants only, not the
    BeautifulSoup wrapper itself) so document-order comparisons stay compatible
    with the previous linear scan.
    """
    stamp = next(_STAMP)
    clock = 0
    order = 0
    stack = [(root, False)]
    while stack:
        node, exiting = stack.pop()
        if exiting:
            setattr(node, ATTR_EXIT, clock)
            clock += 1
            continue
        setattr(node, ATTR_ENTER, clock)
        setattr(node, ATTR_STAMP, stamp)
        if document is not None:
            setattr(node, ATTR_DOCUMENT, document)
        if not isinstance(node, BeautifulSoup):
            setattr(node, ATTR_ORDER, order)
            order += 1
        clock += 1
        stack.append((node, True))
        children = [child for child in node.children if isinstance(child, Tag)]
        for child in reversed(children):
            stack.append((child, False))
    return stamp


def tagged_order(element: Tag) -> Optional[int]:
    return getattr(element, ATTR_ORDER, None)


def tagged_document(element: Tag) -> Optional[str]:
    return getattr(element, ATTR_DOCUMENT, None)


def tagged_enter(element: Tag) -> Optional[int]:
    return getattr(element, ATTR_ENTER, None)


def order_tags_by_document(
    elements: Iterable[Tag],
) -> Tuple[Dict[str, List[Tag]], Dict[str, List[int]]]:
    """Deduplicate tags and sort them by DFS enter time within each document."""
    unique_by_document: Dict[str, List[Tag]] = defaultdict(list)
    seen = set()
    for element in elements:
        if element is None or id(element) in seen:
            continue
        seen.add(id(element))
        unique_by_document[tagged_document(element) or ""].append(element)
    ordered: Dict[str, List[Tag]] = {}
    enters: Dict[str, List[int]] = {}
    for document, tags in unique_by_document.items():
        tags.sort(key=lambda tag: tagged_enter(tag) or 0)
        ordered[document] = tags
        enters[document] = [tagged_enter(tag) or 0 for tag in tags]
    return ordered, enters


def items_inside(
    container: Tag, items: Sequence[T], enters: Sequence[int]
) -> Optional[Sequence[T]]:
    """Return the contiguous slice of ``items`` whose enter time sits in ``container``.

    ``items`` must be sorted by the parallel ``enters`` list, and both must
    come from the same document as ``container``. Returns None when the
    container is not indexed, so callers can fall back to a linear scan.
    """
    enter_c = getattr(container, ATTR_ENTER, None)
    exit_c = getattr(container, ATTR_EXIT, None)
    if enter_c is None or exit_c is None:
        return None
    lo = bisect.bisect_left(enters, enter_c)
    hi = bisect.bisect_right(enters, exit_c)
    return items[lo:hi]


def indexed_descendant(element: Tag, ancestor: Tag) -> Optional[bool]:
    """Return True/False from stamps, or None when the index cannot decide."""
    stamp_element = getattr(element, ATTR_STAMP, None)
    stamp_ancestor = getattr(ancestor, ATTR_STAMP, None)
    if stamp_element is None or stamp_element != stamp_ancestor:
        return None
    if not _is_attached(element) or not _is_attached(ancestor):
        return None
    enter_ancestor = getattr(ancestor, ATTR_ENTER, None)
    enter_element = getattr(element, ATTR_ENTER, None)
    exit_ancestor = getattr(ancestor, ATTR_EXIT, None)
    exit_element = getattr(element, ATTR_EXIT, None)
    if None in (enter_ancestor, enter_element, exit_ancestor, exit_element):
        return None
    return enter_ancestor <= enter_element and exit_element <= exit_ancestor


def _is_attached(tag: Tag) -> bool:
    return tag.parent is not None or isinstance(tag, BeautifulSoup)


def is_descendant_or_self(element: Optional[Tag], ancestor: Optional[Tag]) -> bool:
    if element is None or ancestor is None:
        return False
    if element is ancestor:
        return True
    indexed = indexed_descendant(element, ancestor)
    if indexed is not None:
        return indexed
    return any(parent is ancestor for parent in element.parents)


def tag_path(root: Tag, element: Optional[Tag]) -> Optional[Tuple[int, ...]]:
    """Return the child-index path from root to element.

    ``()`` means ``element`` is ``root``. ``None`` means the node is missing,
    detached, or not under ``root``. Identity (``is``) is used so identical
    sibling markup still receives distinct indexes.
    """
    if element is None:
        return None
    path: List[int] = []
    current = element
    while current is not root:
        parent = current.parent
        if not isinstance(parent, Tag):
            return None
        siblings = [
            child
            for child in parent.find_all(recursive=False)
            if isinstance(child, Tag)
        ]
        index = next(
            (position for position, sibling in enumerate(siblings) if sibling is current),
            None,
        )
        if index is None:
            return None
        path.append(index)
        current = parent
    return tuple(reversed(path))


def element_at_path(root: Tag, path: Optional[Tuple[int, ...]]) -> Optional[Tag]:
    if path is None:
        return None
    current = root
    for index in path:
        children = [child for child in current.find_all(recursive=False) if isinstance(child, Tag)]
        if index >= len(children):
            return None
        current = children[index]
    return current
