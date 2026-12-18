"""Offline comparison of real EPUBs. Keep private snapshots out of Git."""
import argparse
import difflib
import json
import logging
import sys
from collections import Counter
from itertools import zip_longest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
from audiobook_generator.book_parsers.url_cleanup import remove_urls
from audiobook_generator.core.audio_files import write_text


def parse(path):
    config = SimpleNamespace(input_file=str(path), log='WARNING', language='zh-TW',
                             voice_name='zh-CN-YunxiNeural', test_mode=False, title_mode='auto',
                             remove_endnotes=False, fnote_transplant=True)
    parser = EpubBookParser(config)
    chapters = parser.get_chapters(' @BRK#')
    titles = Counter(title for title, _ in chapters)
    text = '\n'.join(body for _, body in chapters)
    return dict(chapters=[dict(title=title, text=body, **info)
                          for (title, body), info in zip(chapters, parser.chapter_info)],
                chars=len(text), urls=remove_urls(text)[1], notes=text.count('注解：'),
                orphan_removals=len(parser.orphan_note_removals),
                marker_removals=len(parser.unlinked_marker_removals),
                references=len(parser.rendered_references),
                diagnostics=len(parser.unlinked_marker_diagnostics),
                repeated_titles=[t for t, n in titles.items() if n > 1],
                short=sum(len(body) < 200 for _, body in chapters),
                empty=sum(not body.strip() for _, body in chapters))


def compare(old, new):
    changed = 0
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) == new.get(name):
            continue
        changed += 1
        if name not in old or name not in new:
            print('新增' if name in new else '缺少', name)
            continue
        before, after = old[name], new[name]
        print(f"{name} 章數 {len(before['chapters'])} → {len(after['chapters'])}")
        for key in after:
            if key != 'chapters' and before.get(key) != after[key]:
                print(f'  {key} {before.get(key)} → {after[key]}')
        for idx, (a, b) in enumerate(zip_longest(before['chapters'], after['chapters']), 1):
            if a is None or b is None:
                change = '新增' if a is None else '缺少'
                print(f"  {idx:04d} {change} {(a or b)['title']}")
                continue
            if a == b:
                continue
            print(f"  {idx:04d} {a['document']} {a['title']} ({a['source']}) → "
                  f"{b['document']} {b['title']} ({b['source']})")
            if a['text'] != b['text']:
                lines = difflib.unified_diff(a['text'].split(' @BRK# '), b['text'].split(' @BRK# '), n=0, lineterm='')
                for line in lines:
                    print(line)
    return changed


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('library', type=Path)
    cli.add_argument('--baseline', type=Path, default=Path(__file__).parent / '.local' / 'baseline.json')
    cli.add_argument('--update', action='store_true', help='明確建立或更新本機基準')
    args = cli.parse_args()
    paths = sorted(args.library.rglob('*.epub'))
    if not paths:
        cli.error('找不到 EPUB')
    if not args.update and not args.baseline.is_file():
        cli.error('請先使用 --update 建立本機基準')
    current = {}
    for path in paths:
        try:
            current[path.relative_to(args.library).as_posix()] = parse(path)
        except Exception:
            logging.exception('解析失敗 %s', path)
    print(f"成功 {len(current)}/{len(paths)} 本，共 {sum(len(v['chapters']) for v in current.values())} 章")
    if len(current) != len(paths):
        return 2
    if args.update:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        write_text(args.baseline, json.dumps(current, ensure_ascii=False))
        print('已建立基準', args.baseline)
        return 0
    changed = compare(json.loads(args.baseline.read_text(encoding='utf-8')), current)
    print(f'差異 {changed} 本')
    return int(bool(changed))


if __name__ == '__main__':
    sys.exit(main())
