"""Positions used for chapter naming and splitting, after footnote rendering."""
from collections import defaultdict
import re

from bs4 import Comment, NavigableString


HEADINGS = ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')
EXCLUDED = ('nav', 'figure', 'figcaption', 'svg', 'script', 'style')
NUMBER = re.compile(r'第\s*[零〇一二三四五六七八九十百千兩\d]+\s*[部篇章節回卷]')
CAPTION = re.compile(r'^(?:圖|图|表|插圖|插图|fig(?:ure)?\.?|table)\s*[〇一二三四五六七八九十\d]', re.I)


def is_hidden(tag):
    style = tag.get('style', '')
    displays = re.findall(r'(?:^|;)\s*display\s*:\s*([\w-]+)\s*(!\s*important)?\s*(?=;|$)', style, re.I) if style else []
    important = [value for value, flag in displays if flag]
    display = important[-1] if important else displays[-1][0] if displays else ''
    return (tag.has_attr('hidden') or display.lower() == 'none'
            or tag.get('aria-hidden', '').lower() == 'true')


def is_unspoken(tag):
    return (is_hidden(tag) or tag.name == 'noscript'
            or 'pagebreak' in tag.get('epub:type', '').split()
            or 'doc-pagebreak' in tag.get('role', '').split()
            or (tag.name in ('rt', 'rp') and tag.find_parent('ruby')))


def remove_unspoken(root):
    """Clean descendants, keeping the root of a popup note even when hidden."""
    removed_text = False
    for tag in reversed(root.find_all(True)):
        if is_unspoken(tag):
            removed_text = removed_text or bool(tag.get_text(strip=True))
            tag.decompose()
    return removed_text


def title_key(value):
    return re.sub(r'[\s：:｜|—–-]+', '', value).casefold()


def is_caption(tag):
    if tag.name in EXCLUDED or tag.find_parent(EXCLUDED):
        return True
    if tag.get('role') == 'caption' or any('caption' in name.lower() for name in tag.get('class', [])):
        return True
    previous = tag.find_previous_sibling()
    while previous and previous.name == 'br':
        previous = previous.find_previous_sibling()
    if previous and (previous.name in ('img', 'svg') or previous.find(['img', 'svg'])):
        return bool(CAPTION.match(tag.get_text(strip=True)))
    return False


class ChapterLayout:
    def __init__(self, body, clean):
        self.body = body
        self.order = {id(body): 0}
        self.anchors = defaultdict(list)
        self.headings = defaultdict(list)
        self.heading_start = {}
        self.opening = []
        previous = None
        preceding = 0
        for pos, node in enumerate(body.descendants, 1):
            if isinstance(node, NavigableString):
                preceding += len(node.strip())
                continue
            self.order[id(node)] = pos
            keys = {node.get('id')}
            if node.name == 'a':
                keys.add(node.get('name'))
            for key in keys - {None, ''}:
                self.anchors[key].append(node)
            if node.name not in HEADINGS or is_caption(node):
                continue
            # Preserve a visible line break, but join adjacent inline spans normally.
            parts = []
            for child in node.descendants:
                if child.name == 'br':
                    parts.append(' ')
                elif isinstance(child, NavigableString) and not isinstance(child, Comment):
                    parts.append(str(child))
            value = clean(''.join(parts))
            if not value:
                continue
            start = node
            if previous:
                last, number = previous
                if NUMBER.fullmatch(number) and len(value) <= 60 and not NUMBER.match(value):
                    gap = node.find_previous(string=lambda text: text.strip())
                    if gap is not None and gap.find_parent(HEADINGS) is last:
                        start = last
                        value = number + ' ' + value
                        if self.opening and self.opening[-1][2] is last:
                            self.opening.pop()
            self.heading_start[id(node)] = start
            self.headings[title_key(value)].append(start)
            if preceding <= 200:
                self.opening.append((start.name, value, start))
            previous = node, value

    def locate(self, fragment, title):
        if not fragment:
            return self.body
        targets = self.anchors.get(fragment)
        if not targets:
            targets = self.headings.get(title_key(title), [])
        if len(targets) != 1:
            return None
        target = targets[0]
        if is_caption(target):
            return None
        heading = target if target.name in HEADINGS else target.find_parent(HEADINGS)
        if heading is None:
            previous = target.find_previous(string=lambda text: text.strip())
            prior = previous.find_parent(HEADINGS) if previous else None
            matches = self.headings.get(title_key(title), [])
            if prior and self.heading_start.get(id(prior)) is not None and any(
                start is self.heading_start[id(prior)] for start in matches
            ):
                heading = prior
            elif not target.get_text(strip=True):
                following = target.find_next(string=lambda text: text.strip())
                heading = following.find_parent(HEADINGS) if following else None
                if heading is None:
                    heading = prior
        if heading is not None:
            return self.heading_start.get(id(heading))
        return target
