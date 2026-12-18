import argparse
import json
from collections import Counter
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import logging
import time
from contextlib import contextmanager

from dotenv import load_dotenv
from audiobook_generator.core.chapter_list import CHAPTER_LIST, expected_chapters, missing_chapters
from audiobook_generator.core.book_files import book_files, chapter_index, needs_conversion
from audiobook_generator.config.general_config import (
    SUM_PROBE_CACHE_ENV,
    parse_sum_slots_from_env,
)

PROJECT_DIR = Path(__file__).resolve().parent
load_dotenv(PROJECT_DIR / '.env')

# 總開關：目前為 True，批次處理會用 LLM 生成章節總結與對應音檔。
# 設為 False 即關閉。啟動時傳入 --no_ai_summary 也會關閉本次批次。
GENERATE_AI_SUMMARIES = True
BREAK_DURATION_SECONDS = 0.5
VOICE = 'zh-CN-YunxiNeural'
LANGUAGE = 'zh-TW'

# --- 配置 ---
class Config:
    """集中管理所有配置"""
    def __init__(self, capture_invalid_summaries=False, generate_ai_summaries=True):
        self.base_path = self._get_base_path()
        self.e2ab_script_path = PROJECT_DIR / 'main.py'

        self.llm_slots = parse_sum_slots_from_env()

        self.subprocess_log_file = self.base_path / 'output.log'
        self.script_log_file = PROJECT_DIR / 'auto_ebook.log'
        self.log_size_limit = 100 * 1024 * 1024  # 100MB
        self.capture_invalid_summaries = capture_invalid_summaries
        self.generate_ai_summaries = generate_ai_summaries

    def _get_base_path(self):
        location = os.getenv('EBOOK_LIBRARY_PATH', '').strip() or 'books'
        return (PROJECT_DIR / Path(location).expanduser()).resolve()


class AlreadyRunningError(RuntimeError):
    pass


PROBE_CACHE_FILE_PREFIX = "epub_to_audiobook_probe_"
PROBE_CACHE_MAX_AGE_SECONDS = 24 * 3600


def _cleanup_stale_probe_caches():
    """Remove leftover unique probe files older than a day (force-killed runs)."""
    cutoff = time.time() - PROBE_CACHE_MAX_AGE_SECONDS
    temp_dir = Path(tempfile.gettempdir())
    for path in temp_dir.glob(f"{PROBE_CACHE_FILE_PREFIX}*.json*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass


@contextmanager
def summary_probe_cache_session():
    """Share one probe result file among main.py children for this auto_ebook run."""
    _cleanup_stale_probe_caches()
    path = os.path.join(
        tempfile.gettempdir(),
        f"{PROBE_CACHE_FILE_PREFIX}{os.getpid()}_{time.time_ns()}.json",
    )
    os.environ[SUM_PROBE_CACHE_ENV] = path
    try:
        yield path
    finally:
        os.environ.pop(SUM_PROBE_CACHE_ENV, None)
        for leftover in (path, path + ".tmp"):
            try:
                os.remove(leftover)
            except FileNotFoundError:
                pass
            except OSError as e:
                logging.warning(f"Could not remove summary probe cache {leftover}: {e}")


@contextmanager
def single_instance_lock(lock_path):
    """Prevent multiple auto_ebook processes from using the same library."""
    lock_file = open(lock_path, 'a+b')
    if os.fstat(lock_file.fileno()).st_size == 0:
        lock_file.write(b'\0')
        lock_file.flush()
    lock_file.seek(0)

    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        lock_file.close()
        raise AlreadyRunningError from e

    try:
        yield
    finally:
        lock_file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        finally:
            lock_file.close()



# --- 日誌 ---
def check_and_clear_log_file(log_file, size_limit):
    """檢查日誌文件大小，如果超過限制則清空"""
    if log_file.exists() and log_file.stat().st_size > size_limit:
        try:
            log_file.unlink()
            print(f"日誌文件 {log_file} 已超過 {size_limit // 1024 // 1024}MB，已清空。")
        except OSError as e:
            print(f"清空日誌文件 {log_file} 失敗: {e}")

def setup_logging(log_file):
    """設置日誌記錄器"""
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler(log_file, encoding='utf-8'),
            # logging.StreamHandler(sys.stdout)           #NOTE REMOVE ME
        ]
    )

# --- 核心功能 ---
def run_conversion(config, epub_path, output_dir, **kwargs):
    """
    統一的轉換命令執行函數
    :param config: Config 對象
    :param epub_path: EPUB 文件路徑
    :param output_dir: 輸出目錄
    :param kwargs: 其他傳遞給 main.py 的參數
    """
    base_cmd = [
        sys.executable, str(config.e2ab_script_path),
        '--skip_existing',
        '--tts', 'edge',
        '--voice_name', VOICE,
        '--language', LANGUAGE,
        '--break_duration', str(round(BREAK_DURATION_SECONDS * 1000)),
        '--voice_volume', '100',
        '--output_text',
        str(epub_path),
        str(output_dir)
    ]

    # 根據 kwargs 動態添加參數
    if kwargs.get('from_text'):
        base_cmd.append('--from_text')
    if kwargs.get('fnote_transplant'):
        base_cmd.extend(['--fnote_transplant', '--chapter_list'])
    if not config.generate_ai_summaries:
        base_cmd.append('--no_ai_summary')
    elif config.capture_invalid_summaries:
        base_cmd.append('--capture_invalid_summaries')

    logging.info(f"執行命令: {' '.join(base_cmd)}")

    child_env = os.environ.copy()
    child_env["PYTHONIOENCODING"] = "utf-8"

    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / 'report.json'
        child_env['E2AB_BATCH_REPORT'] = str(report)
        try:
            with open(config.subprocess_log_file, 'a', encoding='utf-8') as log_f:
                result = subprocess.run(base_cmd, stdout=log_f, stderr=subprocess.STDOUT, env=child_env)
            data = json.loads(report.read_text(encoding='utf-8')) if report.exists() else {}
            error = data.get('error')
            if result.returncode and not error:
                error = f'exit {result.returncode}'
            return data.get('counts', {}), error
        except (OSError, ValueError) as exc:
            return {}, str(exc)


def run(config):
    """主執行函數"""
    start_time = time.time()

    # 檢查並清理兩個日誌文件
    check_and_clear_log_file(config.subprocess_log_file, config.log_size_limit)
    check_and_clear_log_file(config.script_log_file, config.log_size_limit)

    # 設置腳本自身日誌
    setup_logging(config.script_log_file)

    if not config.e2ab_script_path.exists():
        logging.error(f"核心腳本 'main.py' 未在預期路徑找到: {config.e2ab_script_path}")
        return 1

    base_path = config.base_path
    if config.generate_ai_summaries:
        logging.info("AI 章節總結：開啟")
    else:
        logging.info("AI 章節總結：關閉")
    logging.info(f"--- 開始掃描工作目錄: {base_path} ---")

    counts = Counter()
    failures = {}
    completed = 0
    skipped = 0
    for item in base_path.glob('*.epub'):
        book_dir = base_path / item.stem
        try:
            book_dir.mkdir(exist_ok=True)
            destination = book_dir / item.name
            if destination.exists():
                raise FileExistsError(f'已有同名 EPUB：{destination}')
            if (book_dir / CHAPTER_LIST).exists() or any(book_files(book_dir)):
                raise FileExistsError(f'同名資料夾已有書籍：{book_dir}')
            shutil.move(str(item), str(destination))
        except OSError as exc:
            failures[item.name] = str(exc)
            continue

    for folder in base_path.iterdir():
        if not folder.is_dir() or folder.name.startswith(('.', '@')):
            continue
        try:
            books, texts, audio = book_files(folder)
            if len(books) > 1:
                raise ValueError('同一輸出資料夾有多本 EPUB')
            if not books and not texts and not audio:
                continue
            book = folder / books[0] if books else folder
            if book.name in failures:
                continue
            expected = expected_chapters(folder, texts, audio)
            index = chapter_index(texts, audio, folder)
            missing = missing_chapters(expected, texts, audio, index=index)
            if missing and not books:
                logging.warning('%s 缺少 EPUB，無法補回章節 %s', folder, sorted(missing))
            if expected is None or (missing and books):
                stats, error = run_conversion(config, book, folder, fnote_transplant=True)
            elif needs_conversion(folder, texts, audio, config.generate_ai_summaries, config.llm_slots, index=index):
                stats, error = run_conversion(config, book, folder, from_text=True)
            else:
                skipped += 1
                completed += 1
                continue
            counts.update(stats)
            if error:
                failures[folder.name] = error
            else:
                completed += 1
        except (OSError, ValueError) as exc:
            failures[folder.name] = str(exc)

    lines = [
        f"批次完成，共 {completed + len(failures)} 本，成功 {completed} 本（快速跳過 {skipped} 本），失敗 {len(failures)} 本，耗時 {time.time() - start_time:.3f} 秒",
        f"正文：沿用 {counts['reused']}，新增 {counts['generated']}",
        f"摘要：沿用 {counts['summary_reused']}，新增 {counts['summary_generated']}",
    ]
    lines.extend(f"失敗：{name} — {error}" for name, error in failures.items())
    report = '\n'.join(lines)
    logging.info(report)
    print(report)
    return int(bool(failures))


def main():
    parser = argparse.ArgumentParser(description='批次處理 EPUB 有聲書')
    parser.add_argument(
        '--capture_invalid_summaries',
        action='store_true',
        help='將未通過驗證的 LLM 摘要原始回覆寫入各書籍資料夾的 invalid_llm_summaries.log',
    )
    parser.add_argument(
        '--no_ai_summary',
        action='store_true',
        help='本次批次不生成 AI 章節總結與對應音檔',
    )
    args = parser.parse_args()

    capture = os.getenv('EBOOK_CAPTURE_INVALID_SUMMARIES', '').strip().lower()
    config = Config(
        capture_invalid_summaries=(
            capture in {'true', '1', 'on', 'yes'} or args.capture_invalid_summaries
        ),
        generate_ai_summaries=GENERATE_AI_SUMMARIES and not args.no_ai_summary,
    )
    config.base_path.mkdir(parents=True, exist_ok=True)
    lock_path = config.base_path / '.auto_ebook.lock'

    try:
        with single_instance_lock(lock_path):
            if config.generate_ai_summaries and config.llm_slots:
                with summary_probe_cache_session():
                    return run(config)
            else:
                return run(config)
    except AlreadyRunningError:
        print(f"已有 auto_ebook 程序正在處理書庫：{config.base_path}")


if __name__ == '__main__':
    sys.exit(main())
