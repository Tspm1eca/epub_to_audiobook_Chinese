"""Record chapter and summary tracks for a single conversion."""
import asyncio
import logging
from collections import Counter
from functools import cached_property
from pathlib import Path

from audiobook_generator.tts_providers.base_tts_provider import get_tts_provider
from .audio_tags import AudioTags
from .book_files import TRACKS_PENDING
from .summary_text import count_chinese_chars
from .utils import book_tags, renumber_mp3_track_tags

logger = logging.getLogger(__name__)


class TrackRecorder:
    def __init__(self, config):
        self.config = config
        if not hasattr(config, 'counts'):
            config.counts = Counter()
        self.folder = Path(config.output_folder)
        self.pending = self.folder / TRACKS_PENDING

    @cached_property
    def provider(self):
        return get_tts_provider(self.config)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.finish()

    def finish(self):
        if not self.config.preview and self.pending.is_file():
            renumber_mp3_track_tags(self.folder)
            self.pending.unlink()

    async def record_tracks(self, recordings, *, summary=False):
        """Map body filenames to (text path, content). Return failed summary names."""
        if not recordings:
            return set()
        config = self.config
        tags = getattr(config, 'book_tags', None) or book_tags(self.folder)
        titles = getattr(config, 'chapter_titles', {})
        provider = self.provider
        semaphore = asyncio.Semaphore(5)
        prefix = 'summary_' if summary else ''
        # A crash after publishing the last MP3 must still trigger a retry.
        self.pending.touch()

        async def record(name, path, text):
            async with semaphore:
                if not text.strip():
                    raise ValueError(f'Empty chapter: {name}')
                number, label = Path(name).stem.split('_', 1)
                title = titles.get(name, label)
                output = path.with_suffix('.' + provider.get_output_file_extension())
                if summary:
                    title += '（摘要）'
                    logger.info('Converting summary (%s Chinese characters): %s', count_chinese_chars(text), output.name)
                result = await provider.async_text_to_speech(
                    text, str(output), AudioTags(title, *tags, int(number)),
                    skip_existing=summary or config.skip_existing,
                )
                config.counts[prefix + result] += 1

        results = await asyncio.gather(
            *(record(name, path, text) for name, (path, text) in recordings.items()),
            return_exceptions=True,
        )
        failed = set()
        for name, result in zip(recordings, results):
            if isinstance(result, BaseException):
                if not summary or not isinstance(result, Exception):
                    raise result
                failed.add(name)
                logger.error('Could not record %s: %s', recordings[name][0], result)
        return failed
