import asyncio
from functools import lru_cache
import logging
import time
from io import BytesIO

from mutagen.mp3 import MP3
import lameenc
import regex as re
import os

from edge_tts import Communicate, list_voices

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.audio_tags import AudioTags
from audiobook_generator.core.audio_files import finish_audio, staged_file
from audiobook_generator.core.utils import normalize_tts_pronunciation
from audiobook_generator.tts_providers.base_tts_provider import BaseTTSProvider

logger = logging.getLogger(__name__)

MAX_RETRIES = 3  # Max_retries constant for network errors
SEGMENT_TIMEOUT = 120
EDGE_TTS_CONCURRENCY = 40
EDGE_TTS_CHARACTER_LIMIT = 3000
_RETRY_BACKOFF_SECONDS = (1, 2, 4)
_BREAKS = [
    re.compile(r'''(?:[。！？!?…]+|(?<!\b[A-Za-z])\.(?![A-Za-z0-9]))[」』”’）】"')\]]*(?![」』”’）】"')\]])'''),
    re.compile(r'[；;：]|:(?!\d)'),
    re.compile(r'[，、]|,(?!\d)'),
    re.compile(r'\s+'),
]
_TOKEN = re.compile(r'[A-Za-z0-9_./%％:~～+\-–年月日]+$')
_SIGNED_NUMBER = r"(?P<sign>[+-])?(?P<number>\d+(?:\.\d+)?)"
# Edge closes the socket without audio when a segment has no letters or digits.
_SPEAKABLE = re.compile(r"[\p{L}\p{N}]")
# One semaphore per running loop. A semaphore is bound to the loop that first uses it.
_request_semaphores = {}


def _request_semaphore():
    loop = asyncio.get_running_loop()
    closed = [key for key in _request_semaphores if key.is_closed()]
    for key in closed:
        del _request_semaphores[key]
    semaphore = _request_semaphores.get(loop)
    if semaphore is None:
        semaphore = asyncio.Semaphore(EDGE_TTS_CONCURRENCY)
        _request_semaphores[loop] = semaphore
    return semaphore


def normalize_edge_prosody(value, *, unit, default=0):
    """Keep signed values with units; add + and unit to bare numbers."""
    if value is None:
        value = default
    text = str(value).strip()
    if not text:
        text = str(default)
    match = re.fullmatch(
        rf"{_SIGNED_NUMBER}(?:{re.escape(unit)})?",
        text,
        flags=re.IGNORECASE,
    )
    if match is None:
        return text
    sign = match.group("sign") or "+"
    return f"{sign}{match.group('number')}{unit}"


async def get_supported_voices(proxy=None):
    # List all available voices and their attributes.
    # This pulls data from the URL used by Microsoft Edge to return a list of
    # all available voices.
    # Returns:
    #     dict: A dictionary of voice attributes.
    voices = await list_voices(proxy=proxy)
    voices = sorted(voices, key=lambda voice: voice["ShortName"])

    result = {}

    for voice in voices:
        result[voice["ShortName"]] = voice["Locale"]

    return result


class CommWithPauses:
    def __init__(
        self,
        text: str,
        voice_name: str,
        break_string: str,
        break_duration: int = 500,
        **kwargs,
    ) -> None:
        # @BRK# -> [pause=500]
        self.text = normalize_tts_pronunciation(text).replace(
            break_string, f"[pause={break_duration}]"
        )
        self.voice = voice_name
        self.volume = normalize_edge_prosody(kwargs.get("volume", 0), unit="%")
        self.rate = normalize_edge_prosody(kwargs.get("rate", 0), unit="%")
        self.pitch = normalize_edge_prosody(kwargs.get("pitch", 0), unit="Hz")
        self.break_duration = break_duration
        self.proxy = kwargs.get("proxy")

    def _split_text(self, text: str):
        limit = EDGE_TTS_CHARACTER_LIMIT
        chunks = []
        while len(text) > limit:
            cut = 0
            for pattern in _BREAKS:
                for match in pattern.finditer(text, 0, limit + 1):
                    if match.end() <= limit:
                        cut = match.end()
                if cut:
                    break
            if not cut:
                # Keep a number, date, percentage or Latin word together at a hard cut.
                token = _TOKEN.search(text[:limit])
                cut = token.start() if token and token.start() else limit
            chunks.append(text[:cut])
            text = text[cut:]
        if text:
            chunks.append(text)
        return chunks

    async def _request_audio(self, segment):
        communicate = Communicate(
            segment, self.voice, rate=self.rate, volume=self.volume,
            pitch=self.pitch, proxy=self.proxy,
        )
        chunks = []
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                chunks.append(chunk["data"])
        data = b"".join(chunks)
        if not data:
            raise ValueError("Edge TTS returned empty audio")
        info = MP3(BytesIO(data)).info
        if info.length <= 0 or info.sketchy:
            raise ValueError("Edge TTS returned invalid audio")
        return data

    async def process_segment(self, segment):
        if re.match(r'\[pause=\d+\]', segment):
            return self.generate_silence()
        if _SPEAKABLE.search(segment) is None:
            return b""

        last_error = None
        for i in range(MAX_RETRIES):
            try:
                async with _request_semaphore():
                    return await asyncio.wait_for(self._request_audio(segment), SEGMENT_TIMEOUT)
            except Exception as exc:
                last_error = exc
                logger.error(
                    "[%d] Edge TTS segment failed (%s: %s); %s",
                    i, type(exc).__name__, exc,
                    "retrying..." if i + 1 < MAX_RETRIES else "retries exhausted",
                )
                if i + 1 < MAX_RETRIES:
                    await asyncio.sleep(_RETRY_BACKOFF_SECONDS[i])
        if last_error is not None:
            raise last_error
        raise RuntimeError("Edge TTS segment failed without an error")

    async def run_tts(self, output=None):
        stream = output if output is not None else BytesIO()
        pending = []
        for segment in re.split(r'(\[pause=\d+\])', self.text):
            if not segment.strip():
                continue
            for chunk in self._split_text(segment):
                if chunk == "[pause=0]":
                    continue
                pending.append(chunk)
                if len(pending) == EDGE_TTS_CONCURRENCY:
                    await self._write_batch(stream, pending)
                    pending.clear()
        if pending:
            await self._write_batch(stream, pending)
        if output is None:
            return stream.getvalue()

    async def _write_batch(self, stream, segments):
        # Gather preserves text order even if later requests finish first.
        results = await asyncio.gather(*(self.process_segment(s) for s in segments), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
            stream.write(result)

    def generate_silence(self, sample_rate=24000, bit_depth=16):
        return _silence(self.break_duration, sample_rate, bit_depth)


@lru_cache(maxsize=8)
def _silence(duration, sample_rate, bit_depth):
    if duration == 0:
        return b""
    # LAME adds two 576-sample frames at 24 kHz. Round to the nearest MP3 frame.
    frames = max(0, round(sample_rate * duration / 1000 / 576) - 2)
    encoder = lameenc.Encoder()
    encoder.set_channels(1)
    encoder.set_in_sample_rate(sample_rate)
    encoder.set_bit_rate(128)
    encoder.set_out_sample_rate(sample_rate)
    encoder.set_quality(2)
    return encoder.encode(bytes(frames * 576 * (bit_depth // 8))) + encoder.flush()


class EdgeTTSProvider(BaseTTSProvider):
    def __init__(self, config: GeneralConfig):
        logger.setLevel(config.log)
        # TTS provider specific config
        config.voice_name = config.voice_name or "en-US-GuyNeural"
        config.output_format = config.output_format or "audio-24khz-48kbitrate-mono-mp3"
        config.voice_rate = config.voice_rate or 0
        config.voice_volume = config.voice_volume or 0
        config.voice_pitch = config.voice_pitch or 0
        config.proxy = config.proxy or None

        super().__init__(config)
        self._validation_lock = asyncio.Lock()
        self._validated = False

    def __str__(self) -> str:
        return f"{self.config}"

    async def validate_config(self):
        supported_voices = await get_supported_voices(proxy=self.config.proxy)
        # logger.debug(f"Supported voices: {supported_voices}")
        if self.config.voice_name not in supported_voices:
            raise ValueError(
                f"EdgeTTS: Unsupported voice name: {self.config.voice_name}")

    async def async_text_to_speech(
            self,
            text: str,
            output_file: str,
            audio_tags: AudioTags,
            *,
            skip_existing=False,
    ):
        if skip_existing and os.path.isfile(output_file):
            return "reused"
        start = time.time()
        communicate = CommWithPauses(
            text=text,
            voice_name=self.config.voice_name,
            break_string=self.get_break_string().strip(),
            break_duration=int(self.config.break_duration),
            rate=self.config.voice_rate,
            volume=self.config.voice_volume,
            pitch=self.config.voice_pitch,
            proxy=self.config.proxy,
        )

        async with self._validation_lock:
            if not self._validated:
                await self.validate_config()
                self._validated = True
        with staged_file(output_file) as staged:
            with staged.open("wb") as output:
                data = await communicate.run_tts(output)
                if data:
                    output.write(data)
            await asyncio.to_thread(finish_audio, staged, audio_tags)
        logger.info(f"{os.path.basename(output_file)} Proceed Time: {round(time.time() - start, 2)}s")
        return "generated"

    def get_break_string(self):
        return " @BRK#"

    def get_output_file_extension(self):
        if self.config.output_format.endswith("mp3"):
            return "mp3"
        else:
            # Only mp3 supported in edge-tts https://github.com/rany2/edge-tts/issues/179
            raise NotImplementedError(
                f"Unknown file extension for output format: {self.config.output_format}. Only mp3 supported in edge-tts. See https://github.com/rany2/edge-tts/issues/179."
            )
