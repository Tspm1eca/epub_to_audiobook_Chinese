import asyncio
import logging
import os
from pathlib import Path

import aiohttp

from .audio_files import write_text
from .audio_tags import AudioTags
from .book_files import ChapterFiles, book_files, chapter_index
from .summary_client import SummaryClient, _format_slot_list
from .summary_text import count_chinese_chars, summary_txt_filename
from .utils import book_tags, renumber_mp3_track_tags
from audiobook_generator.tts_providers.base_tts_provider import get_async_tts_provider

logger = logging.getLogger(__name__)


class AudioSummaryGenerator(SummaryClient):
    def __init__(self, config):
        super().__init__(config)
        logger.setLevel(config.log)

    async def _process_llm_task(self, session: aiohttp.ClientSession, task: dict):
        """Process a single LLM task; model semaphores limit its API requests."""
        logger.info(
            f"Generating: {task['filename']} with models: "
            f"{_format_slot_list(await self._usable_sum_slots())}"
        )
        try:
            summary_content = await self._get_summary_from_llm_async(session, task['content'], task['filename'])
        except Exception:
            logger.exception(f"Unexpected error generating summary for {task['filename']}")
            summary_content = ""
        if summary_content:
            try:
                write_text(task['summary_txt_path'], summary_content)
                self.pending.discard(task['filename'])
                if not task['has_audio']:
                    self.recordings[task['filename']] = (task['summary_txt_path'], summary_content)
                logger.info(f"Successfully generated: {os.path.basename(task['summary_txt_path'])}")
            except Exception as e:
                logger.error(f"Could not write summary file {task['summary_txt_path']}: {e}")
        else:
            logger.warning(f"Failed to generate summary for {task['filename']}.")

    async def _run_llm_tasks(self, tasks_for_llm: list):
        """Run chapter summaries with independent API concurrency limits per slot."""
        async with aiohttp.ClientSession() as session:
            await self._probe_sum_models(session)
            if not await self._usable_sum_slots():
                logger.error("No usable summary models after probe; skipping all chapter summaries.")
                return
            async_tasks = [self._process_llm_task(session, task) for task in tasks_for_llm]
            await asyncio.gather(*async_tasks)

    async def run(self):
        output_folder = self.output_folder
        logger.info(f"Starting summary generation: {os.path.basename(self.config.input_file)}")

        if self.config.capture_invalid_summaries:
            logger.info(f"Invalid LLM summaries will be recorded in: {self.invalid_summary_log_path}")

        if not os.path.isdir(output_folder):
            logger.error(f"Output folder not found: {output_folder}")
            return

        self.pending = set()
        self.recordings = {}
        folder = Path(output_folder)
        sources = getattr(self.config, 'chapter_texts', {})
        files = getattr(self.config, 'chapter_files', None)
        if files is None:
            _, texts, audio = book_files(folder)
            files = chapter_index(texts, audio, folder)
        selected = {name.partition('_')[0]: name for name in sources}
        if self.config.from_text or self.config.chapter_list or self.config.sum_only:
            for number, chapter in files.items():
                selected.setdefault(number, chapter.body_name())

        tasks = []
        for number, name in sorted(selected.items()):
            chapter = files.get(number, ChapterFiles())
            if chapter.ambiguous:
                continue
            content, source = chapter.summary_work(folder, self.config.sum_slots, sources.get(name))
            path = folder / (chapter.summary or summary_txt_filename(name))
            if source:
                self.pending.add(name)
                tasks.append(dict(filename=name, content=source, summary_txt_path=path,
                                  has_audio=bool(chapter.summary_audio)))
            elif content:
                self.recordings[name] = (path, content)
            if chapter.summary_audio and chapter.summary:
                self.config.counts['summary_reused'] += 1
        if tasks:
            await self._run_llm_tasks(tasks)
        await self._run_tts_tasks(folder)
        if self.pending:
            raise RuntimeError(f"Summary failed: {', '.join(sorted(self.pending))}")

    async def _run_tts_tasks(self, folder):
        new_tracks = getattr(self.config, 'new_tracks', set())
        if self.recordings:
            provider = await get_async_tts_provider(self.config)
            tags = getattr(self.config, 'book_tags', None) or book_tags(folder)
            semaphore = asyncio.Semaphore(5)

            async def record(name, path, content):
                async with semaphore:
                    try:
                        number, label = Path(name).stem.split('_', 1)
                        title = getattr(self.config, 'chapter_titles', {}).get(name, label)
                        audio_tags = AudioTags(f"{title}（摘要）", *tags, int(number))
                        output = path.with_suffix('.mp3')
                        logger.info('Converting summary (%s Chinese characters): %s', count_chinese_chars(content), output.name)
                        result = await provider.async_text_to_speech(content, str(output), audio_tags, skip_existing=True)
                        self.config.counts['summary_' + result] += 1
                        if result == 'generated':
                            new_tracks.add(output.name)
                    except Exception as exc:
                        self.pending.add(name)
                        logger.error('Could not record %s: %s', path, exc)

            await asyncio.gather(*(record(name, *item) for name, item in self.recordings.items()))
        if new_tracks:
            renumber_mp3_track_tags(folder, new_tracks)
