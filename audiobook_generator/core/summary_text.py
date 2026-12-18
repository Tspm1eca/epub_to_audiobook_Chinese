"""Shared summary-text helpers used by the generator and batch runner."""

import os
import re

SUMMARY_START_MARKER = "(本章总结)"
SUMMARY_END_MARKER = "(总结结束)"
CHAPTER_TXT_PATTERN = re.compile(r"^\d{4,}_.*\.txt$")
MIN_CHAPTER_CHARS_FOR_SUMMARY = 2000
CHINESE_CHAR_PATTERN = re.compile(r"[\u4e00-\u9fff]")


def count_chinese_chars(text):
    return len(CHINESE_CHAR_PATTERN.findall(text or ""))


def summary_body(text):
    body = (text or "").strip()
    if body.startswith(SUMMARY_START_MARKER) and body.endswith(SUMMARY_END_MARKER):
        body = body[len(SUMMARY_START_MARKER) : -len(SUMMARY_END_MARKER)]
    return body.replace("@BRK#", "\n").strip()


def has_summary_body(text):
    return bool(summary_body(text))


def is_chapter_txt_filename(name):
    return bool(CHAPTER_TXT_PATTERN.match(name or ""))


def summary_txt_filename(chapter_filename):
    number, title = chapter_filename.split('_', 1)
    return f"{number}S_{title}"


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


def needs_conversion(folder, texts, audio, summaries, slots):
    audio_numbers = {stem.partition('_')[0] for stem in audio}
    for name, size in texts.items():
        if not is_chapter_txt_filename(name):
            if summaries and name[:-4] not in audio:
                if has_summary_body((folder / name).read_text(encoding='utf-8-sig')):
                    return True
            continue
        if name.partition('_')[0] not in audio_numbers:
            return True
        # Each Chinese character counted by CHINESE_CHAR_PATTERN uses three UTF-8 bytes.
        if not summaries or not slots or size < 3 * (MIN_CHAPTER_CHARS_FOR_SUMMARY + 1):
            continue
        summary = summary_txt_filename(name)
        if summary in texts:
            if has_summary_body((folder / summary).read_text(encoding='utf-8-sig')):
                continue
        elif summary[:-4] in audio:
            continue
        content = (folder / name).read_text(encoding='utf-8-sig')
        if count_chinese_chars(content) > MIN_CHAPTER_CHARS_FOR_SUMMARY:
            return True
    return False
