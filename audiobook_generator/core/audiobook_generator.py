import logging
import json
from collections import Counter
import os
import asyncio
from string import Formatter
from pathlib import Path

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.utils import book_tags, renumber_mp3_track_tags
from audiobook_generator.core.audio_files import write_text
from audiobook_generator.core.chapter_list import expected_chapters, save_chapters, verified_chapters
from audiobook_generator.core.summary_text import book_files, is_chapter_txt_filename
from audiobook_generator.tts_providers.base_tts_provider import get_async_tts_provider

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


def get_total_chars(chapters):
    total_characters = 0
    for title, text in chapters:
        total_characters += len(text)
    return total_characters


class AudiobookGenerator:
    def __init__(self, config: GeneralConfig):
        self.config = config
        logger.setLevel(config.log)

    def __str__(self) -> str:
        return f"{self.config}"

    async def run(self):
        logger.info(f"🟢 Start - {os.path.basename(self.config.input_file)}")
        folder = Path(self.config.output_folder)
        if not self.config.preview or self.config.output_text:
            folder.mkdir(parents=True, exist_ok=True)
        provider = await get_async_tts_provider(self.config)
        self.config.chapter_titles = {}
        self.config.chapter_texts = {}
        self.config.new_tracks = set()
        semaphore = asyncio.Semaphore(5)
        if getattr(self.config, 'chapter_list', False) and not self.config.from_text and not self.config.preview:
            _, texts, audio = book_files(folder)
            expected = expected_chapters(folder, texts, audio)
            parser = get_book_parser(self.config)
            chapters = parser.get_chapters(provider.get_break_string())
            self.validate_chapters(len(chapters))
            if expected is None:
                save_chapters(folder, len(chapters))
                indices = range(1, len(chapters) + 1)
            else:
                indices = verified_chapters(folder, expected, texts, audio, chapters)
            author, album = parser.get_book_author(), parser.get_book_title()
            summaries = {name[:-4] for name in texts} | audio
            original_names = {stem.partition('_')[0][:-1]: stem.replace('S_', '_', 1) + '.txt'
                              for stem in sorted(summaries) if stem.partition('_')[0].endswith('S')}
            for idx in indices:
                title, text = chapters[idx - 1]
                name = original_names.get(f'{idx:04d}')
                if not name:
                    name = chapter_filename(parser, self.config.filename_template, idx, title, author, album)
                write_text(folder / name, text)
                self.config.chapter_titles[name] = title
            self.config.from_text = True
            self.config.book_tags = author, album
        if getattr(self.config, 'from_text', False):
            _, texts, audio = book_files(folder)
            author, album = getattr(self.config, 'book_tags', None) or book_tags(folder)
            audio_numbers = {stem.partition('_')[0] for stem in audio}
            for name in sorted(texts):
                if not is_chapter_txt_filename(name):
                    continue
                if name.partition('_')[0] in audio_numbers:
                    self.config.counts['reused'] += 1
                    continue
                self.config.chapter_titles.setdefault(name, name[:-4].split('_', 1)[1])
                self.config.chapter_texts[name] = (folder / name).read_text(encoding='utf-8-sig')
        else:
            parser = get_book_parser(self.config)
            chapters = parser.get_chapters(provider.get_break_string())
            self.validate_chapters(len(chapters))
            author, album = parser.get_book_author(), parser.get_book_title()
            existing = {}
            if self.config.skip_existing and folder.is_dir():
                _, texts, audio = book_files(folder)
                for stem in audio | {name[:-4] for name in texts}:
                    number = stem.split('_', 1)[0]
                    if number.isdigit():
                        existing.setdefault(int(number), set()).add(stem)
            selected = chapters[self.config.chapter_start - 1:self.config.chapter_end]
            logger.info('Chapters: %s, selected characters: %s', len(chapters), get_total_chars(selected))
            template = getattr(self.config, 'filename_template', '{title}')
            filenames = {}
            for idx, (title, text) in enumerate(selected, self.config.chapter_start):
                logger.info('Chapter %s: %s, characters: %s', idx, title, len(text))
                name = chapter_filename(parser, template, idx, title, author, album)
                candidates = existing.get(idx, set())
                if len(candidates) == 1:
                    name = next(iter(candidates)) + '.txt'
                filenames[idx] = name
                path = folder / name
                keep_audio = (self.config.preview or self.config.skip_existing) and path.with_suffix('.mp3').is_file()
                if self.config.skip_existing and path.is_file():
                    text = path.read_text(encoding='utf-8-sig')
                elif self.config.output_text and not keep_audio:
                    write_text(path, text)
                self.config.chapter_titles[name] = title
                self.config.chapter_texts[name] = text

        if self.config.preview:
            self.show_preview(parser, chapters, filenames)
            return

        self.config.book_tags = author, album

        async def synthesize(name, text):
            async with semaphore:
                output = (folder / name).with_suffix('.mp3')
                if not text.strip():
                    raise ValueError(f'Empty chapter: {name}')
                tags = AudioTags(self.config.chapter_titles[name], author, album, int(name.split('_', 1)[0]))
                result = await provider.async_text_to_speech(
                    text, str(output), tags, skip_existing=self.config.skip_existing
                )
                if result == 'generated':
                    self.config.new_tracks.add(output.name)
                if hasattr(self.config, 'counts'):
                    self.config.counts[result] += 1

        results = await asyncio.gather(
            *(synthesize(name, text) for name, text in self.config.chapter_texts.items()),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

        if getattr(self.config, 'no_ai_summary', False) and self.config.new_tracks:
            renumber_mp3_track_tags(folder, self.config.new_tracks)

    def show_preview(self, parser, chapters, filenames):
        titles = Counter(title for title, _ in chapters)
        selected = []
        for idx, (title, text) in enumerate(chapters, 1):
            if self.config.chapter_start <= idx <= self.config.chapter_end:
                selected.append(dict(idx=idx, title=title, filename=filenames[idx], char_count=len(text),
                                     repeated=titles[title] > 1, **parser.chapter_info[idx - 1]))
        counts = Counter(item['source'] for item in selected)
        report = dict(book=parser.get_book_title(), author=parser.get_book_author(),
                      chapter_count=len(chapters), selected_chapters=len(selected),
                      total_chars=sum(item['char_count'] for item in selected),
                      sources=counts, repeated_titles=[t for t, n in titles.items() if n > 1],
                      chapters=selected)
        if getattr(self.config, 'json', False):
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return
        print(f"《{report['book']}》共 {len(chapters)} 章，選取 {len(selected)} 章，{report['total_chars']} 字")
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

