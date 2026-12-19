import logging
import posixpath
from collections import Counter, defaultdict
from urllib.parse import unquote, urlsplit
from itertools import islice
import regex as re
import opencc
from bs4.element import Comment, Declaration, Doctype, NavigableString, ProcessingInstruction
# import concurrent.futures
import warnings
from pathlib import Path
from ebooklib import epub
from .epub_reader import read_book
from .numeric_normalizer import NumericNormalizer
from .chapter_layout import ChapterLayout, NUMBER, is_caption, remove_unspoken, title_key

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser
from audiobook_generator.book_parsers.url_cleanup import encode_linked_urls, remove_urls
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.utils import normalize_tts_pronunciation
from audiobook_generator.book_parsers.footnotes import (
    DocumentStore,
    FootnotePipeline,
)

logger = logging.getLogger(__name__)
converter = opencc.OpenCC('t2s')
warnings.filterwarnings("ignore", category=FutureWarning)


class EpubBookParser(BaseBookParser, NumericNormalizer):
    FILL_BLANK_UNDERSCORE_PATTERN = re.compile(r"_{2,}")
    TTS_DECORATIVE_SQUARE = "▫"
    # These tags always pause. Class names are ignored.
    _HARD_SPEECH_BLOCKS = {
        "address", "blockquote", "caption", "dd", "dt", "figcaption",
        "h1", "h2", "h3", "h4", "h5", "h6", "li", "p", "pre", "td", "th",
    }
    # Pause only when the parent has no text of its own, so a div around one
    # word stays in the sentence while a div used as a paragraph still pauses.
    _CONTAINER_SPEECH_TAGS = {
        "article", "aside", "div", "figure", "footer", "header", "main", "nav",
        "section",
    }
    _SKIPPED_SPEECH_TAGS = {
        "annotation", "annotation-xml", "head", "script", "style", "svg",
    }

    def __init__(self, config: GeneralConfig):
        super().__init__(config)

        logger.setLevel(config.log)

        self.book = read_book(self.config.input_file)
        self.chapter_info = []

        self.files = {}
        self.t2sed = False

        if self.config.language == "zh-CN":
            self.fnote_prefix = " （注解："
            self.fnote_suffix = " 回到正文） "
        elif self.config.language in ["zh-TW", "zh-HK"]:
            self.fnote_prefix = " （註解："
            self.fnote_suffix = " 回到正文） "
        else:
            self.fnote_prefix = " (Note: "
            self.fnote_suffix = " Note End.) "

        self.strict_fnote_transplant = bool(
            getattr(
                config,
                "strict_fnote_transplant",
                getattr(config, "fnote_transplant", False)
                and not getattr(config, "test_mode", False),
            )
        )
        self._load_files()
        book_title = self.get_book_title()
        self.book_prefixes = (book_title, re.split(r"[：:]", book_title, 1)[0])
        self.toc = self._toc_entries()
        self.page_titles = Counter(self._clean_title(doc.title.get_text()) for doc in self.files.values() if doc.title)

    def validate_config(self):
        if self.config.input_file is None:
            raise ValueError("Epub Parser: Input file cannot be empty")
        if not self.config.input_file.lower().endswith(".epub"):
            raise ValueError(
                f"Epub Parser: Unsupported file format: {self.config.input_file}")
        if getattr(self.config, "remove_endnotes", False) and getattr(
            self.config, "fnote_transplant", False
        ):
            raise ValueError(
                "--remove_endnotes and --fnote_transplant cannot be used together"
            )

    def get_book(self):
        return self.book

    def get_book_title(self) -> str:
        if self.book.get_metadata('DC', 'title'):
            return self.book.get_metadata("DC", "title")[0][0]
        return "Untitled"

    def get_book_author(self) -> str:
        if self.book.get_metadata('DC', 'creator'):
            return self.book.get_metadata("DC", "creator")[0][0]
        return "Unknown"

    def get_chapters(self, break_string):
        self.break_string = break_string

        chapters = []
        try:
            for file_name in self.document_store.spine_order:
                soup = self.files.get(file_name)
                if soup is not None:
                    for title, text, source in self._chapter_process(file_name, soup):
                        if title and text and text.strip():
                            chapters.append((title, text))
                            self.chapter_info.append(dict(source=source, document=file_name))
        finally:
            self._release_files()

        return chapters

    @property
    def unlinked_marker_removals(self):
        if self.footnote_pipeline is None:
            return []
        return self.footnote_pipeline.unlinked_marker_removals

    @property
    def unlinked_marker_diagnostics(self):
        if self.footnote_pipeline is None:
            return []
        return self.footnote_pipeline.unlinked_marker_diagnostics

    @property
    def orphan_note_removals(self):
        if self.footnote_pipeline is None:
            return []
        return self.footnote_pipeline.orphan_note_removals

    @property
    def rendered_references(self):
        if self.footnote_pipeline is None:
            return []
        return self.footnote_pipeline.rendered_references

    def _footnote_pipeline_enabled(self):
        return bool(
            getattr(self.config, "remove_endnotes", False)
            or getattr(self.config, "fnote_transplant", False)
        )

    def _load_files(self):
        """Load spine documents; analyze footnotes only when a footnote mode is on."""
        self.document_store = DocumentStore(self.book)
        self.files = {
            document: self.document_store.get_soup(document)
            for document in self.document_store.spine_order
            if self.document_store.get_soup(document) is not None
        }
        if self.document_store.missing_documents:
            raise ValueError(f'無法讀取 EPUB 正文章節：{self.document_store.missing_documents}')
        self.footnote_pipeline = None
        if not self._footnote_pipeline_enabled():
            return
        for _, soup in self.document_store.iter_documents():
            encode_linked_urls(soup)
        self.footnote_pipeline = FootnotePipeline.build(
            self.document_store,
            fnote_prefix=self.fnote_prefix,
            fnote_suffix=self.fnote_suffix,
            strict=self.strict_fnote_transplant,
            book_name=Path(self.config.input_file).stem,
        )

    def _release_files(self):
        for file_name, soup in list(self.document_store.iter_documents()):
            if soup is not None:
                soup.decompose()
        for file_name in self.files:
            self.files[file_name] = None
        if self.footnote_pipeline is not None:
            self.footnote_pipeline.log_summary()

    def _chapter_process(self, file_name, soup):

        if self.footnote_pipeline is not None:
            mode = (
                "remove_endnotes"
                if self.config.remove_endnotes
                else "fnote_transplant"
            )
            soup = self.footnote_pipeline.process_document(file_name, mode)
        remove_unspoken(soup)
        layout = ChapterLayout(soup.body or soup, self._clean_title)
        entries = self._chapter_starts(file_name, layout)
        label = entries[0][1] if entries else ''
        if len(entries) > 1 and not self.config.test_mode:
            boundaries = {id(tag) for tag, _ in entries[1:]}
            sections = []
            tail = self._speech_text(soup, boundaries, sections)
            sections.append(tail)
            if len(sections) == len(entries) and all(
                self._clean_title(text.replace(self._break_marker(), ' ')) not in ('', title)
                for (_, title), text in zip(entries, sections)
            ):
                for (_, title), text in zip(entries, sections):
                    yield title, self._prepare_text(text), 'toc-anchor'
                return
        title, source = self._title_find(soup, label, layout)
        if title:
            text = self._body_text(soup) if self.config.test_mode else self._speech_text(soup)
            yield title, self._prepare_text(text), source

    def _prepare_text(self, text_soup):
        if self.footnote_pipeline is not None:
            text_soup, _ = remove_urls(text_soup)

        if not self.config.test_mode:
            cleaned_text = self._text_cleanup(text_soup.strip())

            # 如果文本是繁體中文，但輸出語音為簡體中文，則把文本轉換為簡體中文
            if self.config.language in ["zh-TW", "zh-HK"] and self.config.voice_name.startswith("zh-CN"):
                # 繁轉簡
                cleaned_text = self._t2s(cleaned_text)
        else:
            cleaned_text = text_soup.strip()

        return cleaned_text

    @staticmethod
    def _body_text(soup):
        body = soup.find("body")
        return body.get_text() if body is not None else soup.get_text()

    def _break_marker(self):
        return (getattr(self, "break_string", None) or "").strip()

    @staticmethod
    def _parent_has_direct_text(node):
        parent = getattr(node, "parent", None)
        if parent is None:
            return False
        ignored = (Comment, Declaration, Doctype, ProcessingInstruction)
        for child in getattr(parent, "children", ()):
            if isinstance(child, ignored):
                continue
            if isinstance(child, NavigableString) and str(child).strip():
                return True
        return False

    def _speech_text(self, soup, boundaries=None, sections=None):
        """Join block-level pieces with one pause, ignoring publisher class names."""
        root = soup.find("body") or soup
        parts = []
        buf = []

        def flush():
            text = "".join(buf).strip()
            buf.clear()
            if text:
                parts.append(text)

        def append_text(text, in_pre):
            if not in_pre:
                buf.append(text)
                return
            lines = text.split("\n")
            for index, line in enumerate(lines):
                if index:
                    flush()
                line = line.replace("\r", "")
                if line:
                    buf.append(line)

        marker = self._break_marker()
        separator = f" {marker} " if marker else " "

        def walk(node, in_pre=False):
            if boundaries and id(node) in boundaries:
                flush()
                sections.append(separator.join(parts))
                parts.clear()
            if isinstance(node, (Comment, Declaration, Doctype, ProcessingInstruction)):
                return
            if isinstance(node, NavigableString):
                append_text(str(node), in_pre)
                return
            name = getattr(node, "name", None)
            if name in self._SKIPPED_SPEECH_TAGS:
                return
            if name in ("br", "hr"):
                flush()
                return
            is_block = name in self._HARD_SPEECH_BLOCKS or (
                name in self._CONTAINER_SPEECH_TAGS
                and not self._parent_has_direct_text(node)
            )
            if is_block:
                flush()
            child_pre = in_pre or name == "pre"
            for child in getattr(node, "children", ()):
                walk(child, child_pre)
            if is_block:
                flush()

        walk(root)
        flush()
        return separator.join(parts)

    def _strip_transplanted_notes(self, text):
        """Remove inlined fnote_prefix/suffix wrappers from title source text."""
        prefix = self.fnote_prefix
        suffix = self.fnote_suffix
        if not text or not prefix or not suffix:
            return text
        while True:
            start = text.find(prefix)
            if start < 0:
                return text
            inner_start = start
            search_from = start + len(prefix)
            while True:
                next_prefix = text.find(prefix, search_from)
                next_suffix = text.find(suffix, search_from)
                if next_suffix < 0:
                    return text
                if next_prefix >= 0 and next_prefix < next_suffix:
                    inner_start = next_prefix
                    search_from = next_prefix + len(prefix)
                    continue
                text = text[:inner_start] + text[next_suffix + len(suffix):]
                break

    def _toc_entries(self):
        entries = defaultdict(list)
        ncx = next((item for item in self.book.items if isinstance(item, epub.EpubNcx)), None)
        # EbookLib has already resolved EPUB 3 nav paths relative to the OPF.
        nav = any(isinstance(item, epub.EpubNav) for item in self.book.items)
        base = posixpath.dirname(ncx.get_name()) if ncx and not nav else ''

        def visit(items, depth=0):
            for entry in items:
                children = []
                if isinstance(entry, tuple):
                    entry, children = entry
                href = getattr(entry, 'href', '') or ''
                try:
                    link = urlsplit(href.replace('\\', '/'))
                except ValueError:
                    visit(children, depth + 1)
                    continue
                if link.scheme or link.netloc or not link.path:
                    visit(children, depth + 1)
                    continue
                key = DocumentStore.canonical_key(posixpath.join(base, link.path))
                if key not in self.files:
                    key = DocumentStore.canonical_key(link.path)
                fragment = link.fragment
                title = self._clean_title(getattr(entry, 'title', '') or '')
                if title and key in self.files:
                    entries[key].append((depth, unquote(fragment), title))
                visit(children, depth + 1)

        visit(self.book.toc)
        return entries

    def _chapter_starts(self, file_name, layout):
        entries = self.toc.get(file_name, [])
        if not entries or getattr(self.config, 'title_mode', 'auto') != 'auto':
            return []
        depth = min(level for level, _, _ in entries)
        peers = [(fragment, title) for level, fragment, title in entries if level == depth]
        peers = list(dict.fromkeys(peers))
        if len(peers) == 1:
            return [(None, peers[0][1])]

        numbered = all(re.match(r'^(?:第\s*[零〇一二三四五六七八九十百千兩\d]+\s*[章回卷]|chapter\s+\w+)', title, re.I)
                       for _, title in peers)
        if depth and not numbered:
            return []
        if any(re.fullmatch(r'(?:作者|譯者|译者)[簡简]介|版权页|版權頁|目錄|目录', title) for _, title in peers):
            return []
        # Only split peers at distinct, ordered anchors. A nested TOC stays with its parent.
        starts = []
        last_position = -1
        for fragment, title in peers:
            # A known anchor that disappeared during cleanup was deliberately excluded.
            if fragment and fragment not in layout.anchors and self.document_store.find(file_name, fragment) is not None:
                return []
            tag = layout.locate(fragment, title)
            if tag is None or layout.order[id(tag)] <= last_position:
                return []
            if not numbered and tag is not layout.body and tag.name not in ('h1', 'h2', 'section', 'article'):
                return []
            last_position = layout.order[id(tag)]
            starts.append((tag, title))
        return starts

    def _clean_title(self, title):
        title = " ".join(self._strip_transplanted_notes(title).split())
        for prefix in self.book_prefixes:
            if prefix and title.startswith(prefix):
                rest = title[len(prefix):]
                if not rest:
                    return ""
                if re.match(r"^\s*[-—–－:：|｜]", rest):
                    title = rest.lstrip(" -—–－:：|｜")
                    break
        if not any(c.isalnum() for c in title) or re.fullmatch(
            r"(?:\d+|untitled|unknown|document|無標題|无标题|未命名|正文|"
            r"(?:chapter|section|part|split|text|page|file|index_split)[-_]?\d+(?:\.x?html)?)",
            title, re.I,
        ):
            return ""
        return title

    def _title_find(self, soup, label, layout):
        mode = getattr(self.config, 'title_mode', 'auto')
        root = layout.body
        heading = ''
        if layout.opening:
            _, heading, _ = min(layout.opening, key=lambda item: item[0])
            label_key = title_key(label)
            heading_key = title_key(heading)
            if NUMBER.fullmatch(label) and heading_key.startswith(label_key) and heading_key != label_key:
                label = ''
        paragraphs = (self._strip_transplanted_notes(p.get_text()).strip() for p in root.find_all('p')
                      if not is_caption(p))
        fallback = heading or ' '.join(islice(filter(None, paragraphs), 2))[:20].strip()
        if not re.search(r"\w", fallback):
            body = soup.body or soup
            content = self._speech_text(soup).replace(self._break_marker(), " ")
            content = " ".join(self._strip_transplanted_notes(content).split())
            if not any(char.isalnum() for char in content):
                return None, None
            page = label or (self._clean_title(soup.title.get_text()) if soup.title else '')
            if body.find('nav') and not any(t.strip() for t in body.find_all(string=True) if not t.find_parent('nav')):
                return None, None
            if page in {'扉頁', '扉页', '版權頁', '版权页', '目錄', '目录', '目次'}:
                return None, None
            if (re.match(r'^(?:目\s*[錄录次]|contents|版權頁|版权页|圖書在版編目|图书在版编目)(?:\s|[（(]|$)', content, re.I)
                    or re.search(r'(?:作者|著\s*者|譯\s*者|译\s*者)[：:]', content[:80])
                    or (len(content) < 180 and ('出版社' in content or re.search(r'\s[譯译著]$', content)))):
                return None, None
            fallback = content[:20].strip()
        if mode == 'first_few':
            text = self._strip_transplanted_notes(self._speech_text(soup))
            return ' '.join(text.replace(self._break_marker(), ' ').split())[:60] or fallback, 'first_few'
        if label:
            return label, 'toc'
        page_title = self._clean_title(soup.title.get_text()) if soup.title else ''
        if mode == 'tag_text' and page_title:
            return page_title, 'title'
        if heading:
            return heading, 'heading'
        if page_title and self.page_titles[page_title] == 1:
            return page_title, 'title'
        return fallback, 'text'

    @staticmethod
    def filename_title(title):
        safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', title)
        # Leave room for track numbers, the summary suffix and the extension.
        return safe.encode('utf-8')[:230].decode('utf-8', 'ignore').rstrip(' .') or 'Untitled'

    def _text_cleanup(self, text):
        """Normalize whitespace and non-speech symbols. Pauses come from block boundaries."""
        cleaned_text = self._strip_non_speech_symbols_for_tts(text.strip())
        cleaned_text = normalize_tts_pronunciation(cleaned_text)
        cleaned_text = re.sub(r"\s+", " ", cleaned_text).strip()
        logger.debug(f"Cleaned text step 1: <{cleaned_text[:100]}>")
        cleaned_text = self._normalize_numeric_expressions_for_tts(
            cleaned_text, self._break_marker()
        )
        cleaned_text = self._collapse_repeated_breaks(cleaned_text)
        logger.debug(f"Cleaned text step 2: <{cleaned_text[:100]}>")

        return cleaned_text

    def _collapse_repeated_breaks(self, text):
        """Keep one pause when a block disappears after URL or symbol removal."""
        marker = self._break_marker()
        if not marker or marker not in text:
            return text
        doubled = f"{marker} {marker}"
        while doubled in text:
            text = text.replace(doubled, marker)
        text = text.strip()
        if text == marker:
            return ""
        prefix = f"{marker} "
        suffix = f" {marker}"
        if text.startswith(prefix):
            text = text[len(prefix):]
        if text.endswith(suffix):
            text = text[: -len(suffix)]
        return text.strip()

    @classmethod
    def _strip_non_speech_symbols_for_tts(cls, text):
        """Drop fill-in blanks and decorative squares that TTS would read aloud."""
        text = cls.FILL_BLANK_UNDERSCORE_PATTERN.sub("", text)
        return text.replace(cls.TTS_DECORATIVE_SQUARE, "")

    def _t2s(self, text):
        """ 繁轉簡 """

        if not self.t2sed:
            logger.info("繁 -> 簡")
            self.t2sed = True  # 繁 -> 简 標是

        # 转换为简体中文，防止語音出現問題，例如：為什麼，金額...
        return converter.convert(text)
