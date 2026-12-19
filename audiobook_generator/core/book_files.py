"""Pair body and summary files by chapter number, independently of titles."""
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .summary_text import MIN_CHAPTER_CHARS_FOR_SUMMARY, count_chinese_chars, has_summary_body

TRACKS_PENDING = '.tracks_pending'


def book_files(folder):
    books, texts, audio = [], {}, set()
    with os.scandir(folder) as entries:
        for entry in entries:
            name = entry.name
            if not entry.is_file():
                continue
            if name.lower().endswith('.epub'):
                books.append(name)
            elif re.fullmatch(r'\d{4,}S?_.*\.(txt|mp3)', name):
                if name.endswith('.txt'):
                    texts[name] = entry.stat().st_size
                else:
                    audio.add(name[:-4])
    return books, texts, audio


@dataclass
class ChapterFiles:
    text: Optional[str] = None
    audio: Optional[str] = None
    summary: Optional[str] = None
    summary_audio: Optional[str] = None
    ambiguous: bool = False

    @property
    def needs_audio(self):
        return self.text is not None and not self.audio and not self.ambiguous

    def body_name(self):
        if self.text:
            return self.text
        if self.audio:
            return self.audio + '.txt'
        if self.summary:
            return self.summary.replace('S_', '_', 1)
        if self.summary_audio:
            return self.summary_audio.replace('S_', '_', 1) + '.txt'
        return None

    def summary_work(self, folder, models, source=None, size=None):
        """Return (summary to record, body to summarize). At most one is needed."""
        if self.ambiguous:
            return None, None
        eligible = bool(models) and (source is not None or self.text is not None)
        # Each counted Chinese character takes three UTF-8 bytes.
        if size is not None and size < 3 * (MIN_CHAPTER_CHARS_FOR_SUMMARY + 1):
            eligible = False
        if self.summary:
            if self.summary_audio and not eligible:
                return None, None
            content = (folder / self.summary).read_text(encoding='utf-8-sig')
            if has_summary_body(content):
                return (None if self.summary_audio else content), None
        elif self.summary_audio:
            return None, None
        if eligible:
            if source is None:
                source = (folder / self.text).read_text(encoding='utf-8-sig')
            if count_chinese_chars(source) > MIN_CHAPTER_CHARS_FOR_SUMMARY:
                return None, source
        return None, None


def chapter_index(texts, audio, folder):
    chapters = {}
    for names, body_field, summary_field in ((texts, 'text', 'summary'), (audio, 'audio', 'summary_audio')):
        for name in names:
            prefix = name.partition('_')[0]
            number = prefix.rstrip('S')
            if number not in chapters:
                chapters[number] = ChapterFiles()
            chapter = chapters[number]
            field = summary_field if prefix.endswith('S') else body_field
            if getattr(chapter, field) is not None:
                logging.warning('%s 第 %s 章有多個 %s 檔案，略過此章', folder, number, field)
                chapter.ambiguous = True
            else:
                setattr(chapter, field, name)
    return chapters


def needs_conversion(folder, texts, index, summaries, slots):
    folder = Path(folder)
    if (folder / TRACKS_PENDING).is_file():
        return True
    for chapter in index.values():
        if chapter.needs_audio:
            return True
        if summaries and any(chapter.summary_work(folder, slots, size=texts.get(chapter.text))):
            return True
    return False
