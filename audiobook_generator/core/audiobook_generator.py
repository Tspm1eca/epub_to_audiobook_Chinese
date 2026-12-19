import logging
import json
from collections import Counter
import os
from string import Formatter
from pathlib import Path

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.utils import book_tags
from audiobook_generator.core.audio_files import write_text
from audiobook_generator.core.chapter_list import expected_chapters, save_chapters, verified_chapters
from .book_files import ChapterFiles, book_files, chapter_index
from .recording import TrackRecorder

logger = logging.getLogger(__name__)


def chapter_filename(parser, template, idx, title, author, book_title):
    fields = dict(idx=idx, title=title, author=author, book_title=book_title)
    for _, field, spec, conversion in Formatter().parse(template):
        if field is not None and (field not in fields or conversion or spec):
            raise ValueError(f'無效的檔名欄位：{field}')
    label = template.format(**fields).strip()
    if not label:
        raise ValueError('章節檔名不可為空')
    return f'{idx:04d}_{parser.filename_title(label)}.txt'


class AudiobookGenerator:
    def __init__(self, config: GeneralConfig):
        self.config = config
        logger.setLevel(config.log)

    def __str__(self) -> str:
        return f"{self.config}"

    async def run(self, recorder=None):
        logger.info(f"🟢 Start - {os.path.basename(self.config.input_file)}")
        folder = Path(self.config.output_folder)
        if not self.config.preview or self.config.output_text:
            folder.mkdir(parents=True, exist_ok=True)
        tracks = recorder or TrackRecorder(self.config)
        self.config.chapter_titles = {}
        self.config.chapter_texts = {}
        config = self.config
        _, texts, audio = book_files(folder) if folder.is_dir() else ([], {}, set())
        config.chapter_files = chapter_index(texts, audio, folder)
        if config.from_text:
            config.book_tags = book_tags(folder)
        else:
            self._prepare_epub(folder, tracks.provider.get_break_string(), texts)
            if config.preview:
                return
        if config.from_text or config.chapter_list:
            self._resume_text(folder)
        recordings = {}
        for name, text in config.chapter_texts.items():
            files = config.chapter_files.get(name.partition('_')[0])
            if config.skip_existing and files and files.audio:
                config.counts['reused'] += 1
            else:
                recordings[name] = (folder / name, text)
        await tracks.record_tracks(recordings)
        if recorder is None and config.no_ai_summary:
            tracks.finish()

    def _prepare_epub(self, folder, break_string, texts):
        config = self.config
        parser = get_book_parser(config)
        chapters = parser.get_chapters(break_string)
        self.validate_chapters(len(chapters))
        config.book_tags = parser.get_book_author(), parser.get_book_title()
        batch = config.chapter_list and not config.preview
        indices = range(config.chapter_start, config.chapter_end + 1)
        if batch:
            indices = range(1, len(chapters) + 1)
            expected = expected_chapters(folder, config.chapter_files)
            if expected is None:
                save_chapters(folder, len(chapters))
            else:
                indices = verified_chapters(folder, expected, texts, config.chapter_files, chapters)

        selected = []
        titles = Counter(title for title, _ in chapters) if config.preview else None
        for idx in indices:
            title, text = chapters[idx - 1]
            number = f'{idx:04d}'
            files = config.chapter_files.get(number, ChapterFiles())
            if config.skip_existing and files.ambiguous:
                continue
            name = chapter_filename(parser, config.filename_template, idx, title, *config.book_tags)
            if config.skip_existing:
                name = files.body_name() or name
            reuse_audio = config.skip_existing and files.audio and not config.preview
            if config.skip_existing and files.text:
                text = (folder / files.text).read_text(encoding='utf-8-sig')
            elif (batch or config.output_text) and not reuse_audio:
                write_text(folder / name, text)
            config.chapter_titles[name] = title
            config.chapter_texts[name] = text
            if config.preview:
                selected.append(dict(idx=idx, title=title, filename=name, char_count=len(text),
                                     repeated=titles[title] > 1, **parser.chapter_info[idx - 1]))
        if config.preview:
            self.show_preview(selected, titles, len(chapters))

    def _resume_text(self, folder):
        config = self.config
        for _, files in sorted(config.chapter_files.items()):
            if files.ambiguous or not files.text:
                continue
            if not files.needs_audio:
                config.counts['reused'] += 1
                continue
            name = files.text
            config.chapter_titles[name] = Path(name).stem.split('_', 1)[1]
            config.chapter_texts[name] = (folder / name).read_text(encoding='utf-8-sig')

    def show_preview(self, selected, titles, chapter_count):
        author, book = self.config.book_tags
        counts = Counter(item['source'] for item in selected)
        report = dict(book=book, author=author,
                      chapter_count=chapter_count, selected_chapters=len(selected),
                      total_chars=sum(item['char_count'] for item in selected),
                      sources=counts, repeated_titles=[t for t, n in titles.items() if n > 1],
                      chapters=selected)
        if getattr(self.config, 'json', False):
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return
        print(f"《{report['book']}》共 {chapter_count} 章，選取 {len(selected)} 章，{report['total_chars']} 字")
        for item in selected:
            flag = ' [重複標題]' if item['repeated'] else ''
            print(f"{item['idx']:04d}  {item['source']:10} {item['char_count']:6} 字  {item['title']}{flag}")
        print(f"重複標題 {len(report['repeated_titles'])} 個，正文取名 {counts['text']} 章，錨點分章 {counts['toc-anchor']} 章")

    def validate_chapters(self, num_chapters):
        if self.config.chapter_start < 1 or self.config.chapter_start > num_chapters:
            raise ValueError(f"Chapter start index {self.config.chapter_start} is out of range.")
        if self.config.chapter_end == -1:
            self.config.chapter_end = num_chapters
        if self.config.chapter_end > num_chapters:
            raise ValueError(f"Chapter end index {self.config.chapter_end} is out of range.")
        if self.config.chapter_start > self.config.chapter_end:
            raise ValueError("Chapter start index cannot be larger than chapter end index.")

