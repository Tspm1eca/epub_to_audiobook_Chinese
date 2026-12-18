from audiobook_generator.config.general_config import GeneralConfig

TTS_EDGE = "edge"


class BaseTTSProvider:  # Base interface for TTS providers
    # Base provider interface
    def __init__(self, config: GeneralConfig):
        self.config = config

    def __str__(self) -> str:
        return f"{self.config}"

    async def validate_config(self):
        raise NotImplementedError

    async def async_text_to_speech(self, *args, **kwargs):
        raise NotImplementedError

    def get_break_string(self):
        raise NotImplementedError

    def get_output_file_extension(self):
        raise NotImplementedError


def get_supported_tts_providers() -> list[str]:
    return [TTS_EDGE]


async def get_async_tts_provider(config) -> BaseTTSProvider:
    if config.tts != TTS_EDGE:
        raise ValueError(f"Invalid TTS provider: {config.tts}")

    from audiobook_generator.tts_providers.edge_tts_provider import EdgeTTSProvider

    # Voice-list validation is deferred until the first actual synthesis.
    return EdgeTTSProvider(config)
