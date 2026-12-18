"""Shared URL handling for spoken text and footnote selection."""

import re
from urllib.parse import quote, unquote


# ASCII boundaries allow a URL immediately after Chinese prose. Only extend
# into non-ASCII text for dotted hosts, never for an ambiguous plain-text path.
# Stop at the first plausible suffix. A period may begin the next sentence.
_HOST = r"(?:[\w-]+\.)+?(?:[a-z0-9-]+|中國|中国|香港|台灣|台湾|測試|测试|公司|網絡|网络)"
# A publisher may split the scheme from its host. Never cross a paragraph marker.
_PREFIX = rf"(?:(?:https?|ftps?|gopher|telnet|nntp)[:：]//(?:\s+(?={_HOST}))?|mailto:|news:|www\.)"
_CHARS = r"(?:[a-z0-9._~:/?#\[\]@!$&'()*+,;=%-]|？(?=[a-z0-9_-]+=)|＃(?=[！!a-z0-9])|！(?=/))"
_URL = re.compile(
    rf"(?<![a-z0-9_@]){_PREFIX}(?:{_HOST}{_CHARS}*|{_CHARS}+)",
    re.IGNORECASE,
)
_PUNCTUATION = ".,!?;:。．，、；：！？"
_PAIRS = {
    "(": ")", "[": "]", "（": "）", "【": "】", "<": ">",
    "'": "'", '"': '"', "「": "」", "“": "”",
}


def encode_linked_urls(soup):
    """Preserve the known end of a Chinese URL before flattening EPUB markup."""
    for link in soup.find_all("a", href=True):
        label = link.string
        if not label or label.isascii():
            continue
        url = label.strip()
        href = link["href"].strip()
        if _URL.match(url) and url in (href, unquote(href)):
            encoded = quote(url.replace("：//", "://", 1), safe=":/")
            label.replace_with(label.replace(url, encoded))


def remove_urls(text):
    """Return cleaned text and the URL count used by the footnote filter."""
    parts = []
    cursor = count = 0
    for match in _URL.finditer(text):
        start, end = match.span()
        url = match.group()
        # Keep sentence punctuation and closing brackets belonging to the prose.
        extra = {
            ")": url.count(")") - url.count("("),
            "]": url.count("]") - url.count("["),
        }
        punctuation = _PUNCTUATION
        if start and text[start - 1] == "'":
            punctuation += "'"
        while end > start:
            last = text[end - 1]
            if extra.get(last, 0) > 0:
                extra[last] -= 1
            elif last not in punctuation:
                break
            end -= 1

        # Drop a pair only if the URL was its entire contents.
        if start > cursor and end < len(text) and _PAIRS.get(text[start - 1]) == text[end]:
            start -= 1
            end += 1
        before = text[cursor:start]
        following = text[end:end + 1]
        if not following or following in _PUNCTUATION + " \t)]）】":
            before = before.rstrip(" \t")
        if following and following in _PUNCTUATION and before.endswith(("：", ":", "，")):
            before = before[:-1]
        parts.append(before)
        cursor = end
        count += 1

    parts.append(text[cursor:])
    return "".join(parts), count
