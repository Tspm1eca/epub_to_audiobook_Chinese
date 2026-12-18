"""Shared summary-text helpers used by the generator and batch runner."""

import re

SUMMARY_END_PUNCTUATION = ("。", "！", "？", "…")
SUMMARY_TRAILING_CLOSERS = "」』”’）》】〕〗〉》\"')"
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


def format_summary(text):
    text = re.sub(r'(?:\r\n|\r|\n)+', '@BRK#', text.strip())
    return f'{SUMMARY_START_MARKER}{text}{SUMMARY_END_MARKER}' if text else ''


def summary_validation_error(text):
    body = summary_body(text)
    count = count_chinese_chars(body)
    if count <= 200:
        return f"summary is too short ({count} Chinese characters, expected > 200)"
    if not body.rstrip(SUMMARY_TRAILING_CLOSERS).endswith(SUMMARY_END_PUNCTUATION):
        return "summary does not end with Chinese sentence-ending punctuation"
    return ""


# Compatibility for callers using the original module.
def book_files(folder):
    from .book_files import book_files as scan
    return scan(folder)


def needs_conversion(folder, texts, audio, summaries, slots):
    from .book_files import needs_conversion as check
    return check(folder, texts, audio, summaries, slots)
