from typing import TYPE_CHECKING

from audiobook_generator.config.general_config import GeneralConfig

if TYPE_CHECKING:
    from .epub_book_parser import EpubBookParser


class BaseBookParser:
    def __init__(self, config: GeneralConfig):
        self.config = config
        self.validate_config()

    def __str__(self) -> str:
        return f"{self.config}"

    def validate_config(self):
        raise NotImplementedError


def get_book_parser(config) -> 'EpubBookParser':
    if config.input_file and not config.input_file.lower().endswith('.epub'):
        raise NotImplementedError(f"Unsupported file format: {config.input_file}")
    from .epub_book_parser import EpubBookParser
    return EpubBookParser(config)
