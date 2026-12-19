import argparse
import os
import json
from collections import Counter
import logging
import asyncio
import sys
import shutil
import tempfile
from importlib import metadata
from pathlib import Path

from dotenv import load_dotenv

from audiobook_generator.config.general_config import GeneralConfig, MP3_FORMATS
from audiobook_generator.tts_providers.base_tts_provider import get_supported_tts_providers

load_dotenv(Path(__file__).resolve().parent / ".env")


def _reconfigure_stdio_utf8() -> None:
    """Write UTF-8 when stdout/stderr are redirected (e.g. auto_ebook output.log)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if stream.isatty():
                continue
        except OSError:
            pass
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


_reconfigure_stdio_utf8()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)


def doctor(args):
    from audiobook_generator.config.general_config import parse_sum_slots_from_env

    packages = {}
    for name in ('edge-tts', 'ebooklib', 'beautifulsoup4', 'lxml', 'opencc', 'cn2an',
                 'mutagen', 'lameenc', 'aiohttp', 'aiofiles', 'python-dotenv', 'babel', 'regex'):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    folder = Path(args.output_folder or args.input_file or '.').resolve()
    try:
        with tempfile.TemporaryFile(dir=folder):
            writable = True
    except OSError:
        writable = False
    report = dict(python=sys.version.split()[0], packages=packages, ffmpeg=shutil.which('ffmpeg'),
                  llm_slots=len(parse_sum_slots_from_env()), output=str(folder), writable=writable)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for key, value in report.items():
            if key == 'packages':
                for name, version in value.items():
                    print(name, version or '缺少套件')
            else:
                print(key, value)
    return 0 if writable and all(packages.values()) else 1


def handle_args():
    parser = argparse.ArgumentParser(
        description="Convert text book to audiobook")
    parser.add_argument('--doctor', action='store_true', help='離線檢查環境及指定的輸出目錄')
    parser.add_argument('--json', action='store_true', help='以 JSON 輸出診斷或預覽')
    parser.add_argument("input_file", nargs='?', help="EPUB file, or existing folder for --from_text / --sum_only")
    parser.add_argument("output_folder", nargs="?", help="Path to the output folder")
    providers = get_supported_tts_providers()
    parser.add_argument(
        "--tts",
        choices=providers,
        default=providers[0],
        help="Choose TTS provider. Only edge is supported.",
    )
    parser.add_argument(
        "--log",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default="INFO",
        help="Log level (default: INFO), can be DEBUG, INFO, WARNING, ERROR, CRITICAL",
    )
    parser.add_argument(
        "--skip_existing",
        action="store_true",
        help="沿用現有 MP3，僅合成缺少的音檔。",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Enable preview mode. In preview mode, the script will not convert the text to speech and will skip Edge TTS voice-list validation. Instead, it will print the chapter index, titles, and character counts.",
    )
    parser.add_argument(
        "--language",
        default="en-US",
        help="Language for text splitting and book-specific handling (default: en-US). For Chinese books, use zh-CN, zh-TW, or zh-HK.",
    )
    parser.add_argument(
        "--title_mode",
        choices=["auto", "tag_text", "first_few"],
        default="auto",
        help="Choose the parse mode for chapter title, 'tag_text' search 'title','h1','h2','h3' tag for title, 'first_few' set first 60 characters as title, 'auto' auto apply the best mode for current chapter.",
    )
    parser.add_argument(
        "--chapter_start",
        default=1,
        type=int,
        help="Chapter start index (default: 1, starting from 1)",
    )
    parser.add_argument(
        "--chapter_end",
        default=-1,
        type=int,
        help="Chapter end index (default: -1, meaning to the last chapter)",
    )
    parser.add_argument(
        "--output_text",
        action="store_true",
        help="Enable Output Text. This will export a plain text file for each chapter specified and write the files to the output folder specified.",
    )
    parser.add_argument(
        "--remove_endnotes",
        action="store_true",
        help="把註腳標誌刪除（Only for Chinese book），不可與--fnote_transplant共用。",
    )

    parser.add_argument(
        "--fnote_transplant",
        action="store_true",
        help="用註腳內容取代註腳標誌（Only for Chinese book），不可與--remove_endnotes共用。",
    )

    parser.add_argument(
        "--voice_name",
        help="Edge TTS voice name.",
    )

    parser.add_argument(
        "--output_format",
        type=str.lower, choices=MP3_FORMATS,
        help="Edge TTS output format. Only mp3 output is supported.",
    )

    parser.add_argument(
        "--sum_only",
        action="store_true",
        help="只處理資料夾中的章節摘要和摘要音檔",
    )

    parser.add_argument(
        "--no_ai_summary",
        action="store_true",
        help="不生成 AI 章節總結與對應音檔",
    )

    parser.add_argument(
        "--capture_invalid_summaries",
        action="store_true",
        help="將未通過驗證的 LLM 摘要原始回覆寫入輸出資料夾的 invalid_llm_summaries.log",
    )

    parser.add_argument(
        "--test_mode",
        action="store_true",
        help="For Compare Test.",
    )

    edge_tts_group = parser.add_argument_group(title="edge specific")
    edge_tts_group.add_argument(
        "--voice_rate",
        help="""
            Speaking rate of the text. Valid relative values range from -50%%(--xxx='-50%%') to +100%%.
            For negative value use format --arg=value,
        """,
    )

    edge_tts_group.add_argument(
        "--voice_volume",
        help="""
            Volume level of the speaking voice. Valid relative values floor to -100%%.
            For negative value use format --arg=value,
        """,
    )

    edge_tts_group.add_argument(
        "--voice_pitch",
        help="""
            Baseline pitch for the text.Valid relative values like -80Hz,+50Hz, pitch changes should be within 0.5 to 1.5 times the original audio.
            For negative value use format --arg=value,
        """,
    )

    edge_tts_group.add_argument(
        "--proxy",
        help="Proxy server for Edge TTS. Example: http://proxy.example.com:8080",
    )

    edge_tts_group.add_argument(
        "--break_duration",
        default="1250",
        help="Break duration in milliseconds for different paragraphs or sections (default: 1250, means 1.25 s).",
    )

    parser.add_argument('--filename_template', default='{title}', help='章號後的檔名模板，支援 {title}、{author}、{book_title}、{idx}')
    parser.add_argument('--from_text', action='store_true', help='直接使用輸出資料夾的章節 TXT 補錄缺少的 MP3')
    parser.add_argument('--chapter_list', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.doctor:
        parser.exit(doctor(args))
    if args.json and not args.preview:
        parser.error('--json 需要 --preview 或 --doctor')
    if args.preview and (args.from_text or args.sum_only):
        parser.error('--preview 需要 EPUB 解析模式')
    if (args.from_text or args.sum_only) and not args.output_folder:
        if not args.input_file or not Path(args.input_file).is_dir():
            parser.error('--from_text 或 --sum_only 需要現有的章節資料夾')
        args.output_folder = args.input_file
    if not args.input_file or (not args.output_folder and (not args.preview or args.output_text)):
        parser.error('請提供 EPUB 和輸出資料夾。純預覽可省略輸出資料夾。')
    args.output_folder = args.output_folder or '.'
    return GeneralConfig(args)


async def main():
    config = handle_args()
    from audiobook_generator.core.audiobook_generator import AudiobookGenerator
    from audiobook_generator.core.summary_generator import AudioSummaryGenerator
    from audiobook_generator.core.recording import TrackRecorder

    logger.setLevel(config.log)

    config.counts = Counter()
    report = os.getenv('E2AB_BATCH_REPORT')
    error = None
    try:
        with TrackRecorder(config) as recorder:
            if not config.sum_only:
                await AudiobookGenerator(config).run(recorder)
            if not config.preview and not config.no_ai_summary:
                await AudioSummaryGenerator(config).run(recorder)
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:240]}"
        raise
    finally:
        if report:
            Path(report).write_text(json.dumps(dict(counts=config.counts, error=error)), encoding='utf-8')


if __name__ == "__main__":
    asyncio.run(main())
