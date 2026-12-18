"""Validate new audio before publishing it atomically."""

import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkstemp

from mutagen.mp3 import MP3


@contextmanager
def staged_file(destination):
    path = Path(destination)
    fd, name = mkstemp(dir=path.parent, suffix=".tmp")
    os.close(fd)
    try:
        yield Path(name)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def write_text(path, text):
    with staged_file(path) as staged:
        staged.write_text(text, encoding="utf-8")


def finish_audio(path, tags):
    from .utils import set_audio_tags

    set_audio_tags(path, tags)
    audio = MP3(path)
    if audio.info.length <= 0 or audio.info.sketchy:
        raise ValueError(f"Incomplete MP3: {path}")
    if shutil.which("ffmpeg"):
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-f", "mp3", "-i", str(path),
             "-map", "0:a:0", "-abort_on", "empty_output", "-f", "null", "-"],
            check=True, timeout=180, stderr=subprocess.PIPE,
        )
