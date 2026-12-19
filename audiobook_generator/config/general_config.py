import logging
import os
from dataclasses import dataclass
from typing import List, Mapping, Optional

logger = logging.getLogger(__name__)

EDGE_MP3_FORMAT = 'audio-24khz-48kbitrate-mono-mp3'
MP3_EXTENSION = 'mp3'
MP3_FORMATS = (MP3_EXTENSION, EDGE_MP3_FORMAT)
BREAK_MARKER = '@BRK#'
MAX_SUM_MODELS = 3
DEFAULT_SUM_MODEL = "book_sum"
DEFAULT_SUM_CONCURRENCY = 10
SUM_PROBE_CACHE_ENV = "SUM_PROBE_CACHE"


@dataclass(frozen=True)
class SumModelSlot:
    """One summary-model fallback slot, with its own URL, API key and concurrency."""

    index: int
    model: str
    url: str
    api: str
    concurrency: int = DEFAULT_SUM_CONCURRENCY

    @property
    def key(self) -> str:
        """Identity for disable/cache. Same model name on different gateways must not collide."""
        return f"{self.index}:{self.model}"

    def __str__(self) -> str:
        return f"[{self.index}] {self.model}"


def _strip_env(value: Optional[str]) -> str:
    return (value or "").strip()


def _sum_env_keys(index: int) -> tuple[str, str, str]:
    suffix = "" if index == 1 else f"_{index}"
    return (
        f"SUM_LLM_MODEL{suffix}",
        f"SUM_BASE_URL{suffix}",
        f"SUM_API_KEY{suffix}",
    )


def _sum_concurrency_from_env(source: Mapping[str, str], index: int) -> int:
    suffix = "" if index == 1 else f"_{index}"
    key = f"SUM_LLM_CONCURRENCY{suffix}"
    value = _strip_env(source.get(key))
    if not value:
        return DEFAULT_SUM_CONCURRENCY
    try:
        concurrency = int(value)
        if concurrency > 0:
            return concurrency
    except ValueError:
        pass
    logger.warning(
        f"Invalid {key}={value!r}; using default {DEFAULT_SUM_CONCURRENCY}."
    )
    return DEFAULT_SUM_CONCURRENCY


def parse_sum_slots_from_env(
    env: Optional[Mapping[str, str]] = None,
    *,
    default_model: Optional[str] = DEFAULT_SUM_MODEL,
) -> List[SumModelSlot]:
    """Build slots from SUM_* env vars. Slot 2/3 URL and API fall back to slot 1."""
    source = os.environ if env is None else env
    default_url = _strip_env(source.get("SUM_BASE_URL"))
    default_api = _strip_env(source.get("SUM_API_KEY"))
    slots: List[SumModelSlot] = []
    for index in range(1, MAX_SUM_MODELS + 1):
        model_key, url_key, api_key = _sum_env_keys(index)
        model = _strip_env(source.get(model_key))
        if not model:
            continue
        url = _strip_env(source.get(url_key)) or default_url
        api = _strip_env(source.get(api_key)) or default_api
        if not url or not api:
            logger.warning(
                f"Summary model slot {index} ({model}) is missing URL or API key; skipped."
            )
            continue
        slots.append(
            SumModelSlot(
                index=index,
                model=model,
                url=url,
                api=api,
                concurrency=_sum_concurrency_from_env(source, index),
            )
        )
    if not slots and default_model and default_url and default_api:
        slots.append(
            SumModelSlot(
                index=1,
                model=default_model,
                url=default_url,
                api=default_api,
                concurrency=_sum_concurrency_from_env(source, 1),
            )
        )
    return slots


class GeneralConfig:
    def __init__(self, args):
        # General arguments
        self.input_file = args.input_file
        self.output_folder = args.output_folder
        self.preview = args.preview
        self.from_text = getattr(args, 'from_text', False)
        self.json = getattr(args, 'json', False)
        self.chapter_list = getattr(args, 'chapter_list', False)
        self.skip_existing = self.from_text or self.chapter_list or getattr(args, 'skip_existing', False)
        self.output_text = args.output_text
        self.log = args.log
        self.title_mode = args.title_mode
        self.filename_template = getattr(args, 'filename_template', '{title}')
        self.test_mode = args.test_mode

        # Book parser specific arguments
        self.chapter_start = args.chapter_start
        self.chapter_end = args.chapter_end
        self.remove_endnotes = args.remove_endnotes
        self.fnote_transplant = args.fnote_transplant

        # TTS provider: common arguments
        self.tts = args.tts
        self.language = args.language
        self.voice_name = args.voice_name
        self.output_format = (args.output_format or EDGE_MP3_FORMAT).lower()

        # TTS provider: Edge specific arguments
        self.break_duration = args.break_duration
        self.voice_rate = args.voice_rate
        self.voice_volume = args.voice_volume
        self.voice_pitch = args.voice_pitch
        self.proxy = args.proxy

        self.sum_slots = parse_sum_slots_from_env()
        self.sum_only = args.sum_only
        self.no_ai_summary = args.no_ai_summary
        self.capture_invalid_summaries = args.capture_invalid_summaries

    def __str__(self):
        parts = []
        for key, value in self.__dict__.items():
            if key == "sum_slots" and value:
                value = [
                    f"{slot} url={slot.url} api={'***' if slot.api else ''}"
                    for slot in value
                ]
            parts.append(f"{key}={value}")
        return ", ".join(parts)
