"""Chapter numbers for scheduled EPUB conversions."""
import json
import logging
import re
from bisect import bisect_left
from collections import defaultdict

from .audio_files import write_text

CHAPTER_LIST = '.chapters.json'


def save_chapters(folder, count=None):
    data = {'skip_chapter_check': count is None}
    if count is not None:
        data['chapters'] = [f'{i:04d}' for i in range(1, count + 1)]
    write_text(folder / CHAPTER_LIST, json.dumps(data, indent=4) + '\n')


def expected_chapters(folder, texts, audio):
    """None denotes a new book. An empty set disables pair recovery."""
    path = folder / CHAPTER_LIST
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError('需要 JSON 物件')
        if data.get('skip_chapter_check') is True:
            return set()
        numbers = data.get('chapters')
        if data.get('skip_chapter_check') is not False or not isinstance(numbers, list):
            raise ValueError('請檢查 skip_chapter_check 和 chapters')
        for number in numbers:
            if (not isinstance(number, str) or number == '0000'
                    or not re.fullmatch(r'[0-9]{4}|[1-9][0-9]{4,}', number)):
                raise ValueError('章號應為從 0001 開始的字串')
        return set(numbers)
    except FileNotFoundError:
        if not texts and not audio:
            return None
        save_chapters(folder)
    except (OSError, ValueError) as exc:
        logging.warning('%s 讀取失敗，略過章節完整性檢查：%s', path, exc)
    return set()


def missing_chapters(expected, texts, audio, *, index=None):
    if not expected:
        return set()
    if index is not None:
        return expected.difference(number for number, files in index.items()
                                   if files.text or files.audio or files.ambiguous)
    # Summary prefixes such as 0001S cannot satisfy a body chapter number.
    return expected.difference(name.partition('_')[0] for name in (*texts, *audio))


def verified_chapters(folder, expected, texts, audio, chapters):
    missing = missing_chapters(expected, texts, audio)
    if not missing:
        return []
    available = defaultdict(list)
    for name in texts:
        number = name.partition('_')[0]
        if number.isdigit() and int(number) > 0:
            available[int(number)].append(name)
    positions = sorted(available)
    if max(map(int, expected)) > len(chapters) or (positions and positions[-1] > len(chapters)):
        logging.warning('%s EPUB 章數不足，略過缺章修復', folder)
        return []
    if not positions:
        # A new book can be interrupted before its first TXT is written.
        if texts or audio or len(chapters) != len(expected):
            logging.warning('%s 缺少可核對的正文 TXT，略過缺章修復', folder)
            return []
        return sorted(map(int, missing))

    def normalized(text):
        return ''.join(text.replace('@BRK#', '').split())

    checked = {}
    verified = []
    for index in sorted(map(int, missing)):
        pos = bisect_left(positions, index)
        neighbors = positions[max(0, pos - 1):pos + 1]
        for adjacent in neighbors:
            if adjacent not in checked:
                names = available[adjacent]
                try:
                    content = normalized((folder / names[0]).read_text(encoding='utf-8-sig'))
                except (OSError, UnicodeError) as exc:
                    logging.warning('%s 無法核對 %s：%s', folder, names[0], exc)
                    content = ''
                checked[adjacent] = (len(names) == 1 and bool(content)
                                     and content == normalized(chapters[adjacent - 1][1]))
        if all(checked[n] for n in neighbors):
            verified.append(index)
        else:
            logging.warning('%s 第 %04d 章相鄰正文不符，略過修復', folder, index)
    return verified
