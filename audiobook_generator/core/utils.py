import logging
import json
import os
import shutil
import re
from pathlib import Path
from mutagen.id3._frames import TIT2, TPE1, TALB, TRCK
from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError
from .audio_files import staged_file

logger = logging.getLogger(__name__)

WORD_REPLACEMENTS = json.loads(
    (Path(__file__).resolve().parent.parent / "book_parsers" / "word_replacements.json")
    .read_text(encoding="utf-8")
)


def normalize_tts_pronunciation(text: str) -> str:
    for original, replacement in WORD_REPLACEMENTS.items():
        text = text.replace(original, replacement)
    return text


def book_tags(directory):
    """Read existing chapter tags only when a missing track needs recording."""
    folder = Path(directory)
    author = album = ''
    for path in sorted(folder.glob('*.mp3')):
        if not re.match(r'^\d{4,}_', path.name):
            continue
        try:
            tags = ID3(path)
        except (OSError, MutagenError):
            continue
        author = author or str(tags.get('TPE1', '')).strip()
        album = album or str(tags.get('TALB', '')).strip()
        if author and album:
            return author, album
    try:
        data = json.loads((folder / 'metadata.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        authors = data.get('authors') or data.get('author') or ''
        if isinstance(authors, list):
            authors = '、'.join(name for name in authors if isinstance(name, str))
        author = author or (authors if isinstance(authors, str) else '')
        album = album or str(data.get('title') or '')
    return author, album or folder.name


def set_audio_tags(output_file, audio_tags):
    try:
        try:
            tags = ID3(output_file)
        except ID3NoHeaderError:
            logger.debug(f"handling ID3NoHeaderError: {output_file}")
            tags = ID3()
        tags.add(TIT2(encoding=3, text=audio_tags.title))
        tags.add(TPE1(encoding=3, text=audio_tags.author))
        tags.add(TALB(encoding=3, text=audio_tags.book_title))
        tags.add(TRCK(encoding=3, text=str(audio_tags.idx)))
        tags.save(output_file)
    except Exception as e:
        logger.error(f"Error while setting audio tags: {e}, {output_file}")
        raise e  # TODO: use this raise to catch unknown errors for now


def renumber_mp3_track_tags(directory, new_tracks):
    """Assign playback order only to recordings made during this run."""
    sorted_files = sorted(
        name for name in os.listdir(directory) if re.fullmatch(r"\d{4,}S?_.+\.mp3", name)
    )
    sorted_files.sort(key=lambda name: (int(name.split('_', 1)[0].rstrip('S')), 'S' in name.split('_', 1)[0]))

    occupied = set()
    for filename in sorted_files:
        if filename in new_tracks:
            continue
        try:
            existing = ID3(Path(directory) / filename)
            occupied.add(int(str(existing.get('TRCK', '')).split('/')[0]))
        except (OSError, MutagenError, ValueError):
            continue

    updated_count = 0
    next_track = 1
    for idx, filename in enumerate(sorted_files, 1):
        if filename not in new_tracks:
            continue
        idx = max(idx, next_track)
        while idx in occupied:
            idx += 1
        next_track = idx + 1
        path = os.path.join(directory, filename)
        try:
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()

            if str(tags.get("TRCK", "")) == str(idx):
                continue
            tags.delall("TRCK")
            tags.add(TRCK(encoding=3, text=str(idx)))
            with staged_file(path) as staged:
                shutil.copyfile(path, staged)
                tags.save(staged)
            updated_count += 1
        except Exception as e:
            logger.error(f"Error while renumbering MP3 track tag: {e}, {path}")

    return updated_count
