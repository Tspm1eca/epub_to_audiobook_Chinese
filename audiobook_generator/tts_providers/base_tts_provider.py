from typing import TYPE_CHECKING

from audiobook_generator.config.general_config import BREAK_MARKER, MP3_EXTENSION, GeneralConfig

if TYPE_CHECKING:
    from .edge_tts_provider import EdgeTTSProvider

TTS_EDGE = "edge"


class BaseTTSProvider:
    def __init__(self, config: GeneralConfig):
        self.config = config

    def __str__(self) -> str:
        return f"{self.config}"

    def get_break_string(self):
        return ' ' + BREAK_MARKER

    def get_output_file_extension(self):
        return MP3_EXTENSION


def get_supported_tts_providers() -> list[str]:
    return [TTS_EDGE]


def get_tts_provider(config) -> 'EdgeTTSProvider':
    from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider

    # Voice-list validation is deferred until the first actual synthesis.
    return EdgeTTSProvider(config)
