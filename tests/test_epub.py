import asyncio
import json
import sys
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from ebooklib import epub

import main
from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
from audiobook_generator.core.audiobook_generator import chapter_filename


def make_book(tmp_path, bodies, toc=(), *, ncx_only=False):
    path = tmp_path / 'sample.epub'
    book = epub.EpubBook()
    book.set_identifier('sample')
    book.set_language('zh-TW')
    book.set_title('試驗')
    book.spine = []
    for file, body in bodies.items():
        doc = epub.EpubHtml(file_name=file, title='無標題')
        doc.content = f'<html><body>{body}</body></html>'
        book.add_item(doc)
        book.spine.append(doc)
    book.toc = list(toc)
    if not ncx_only:
        book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx(file_name='nav/toc.ncx' if ncx_only else 'toc.ncx'))
    epub.write_epub(str(path), book)
    config = SimpleNamespace(input_file=str(path), language='zh-TW', voice_name='zh-TW-Test',
                             log='ERROR', test_mode=False, title_mode='auto',
                             remove_endnotes=False, fnote_transplant=True)
    return EpubBookParser(config)


@pytest.mark.parametrize('target', ['b', 'missing', '%E4%B9%99'])
def test_heading_recovery(tmp_path, target):
    parser = make_book(tmp_path, {'ch.xhtml': '<h1 id="a">第一章</h1><p>甲。</p>'
                        '<div><h1>第二章</h1></div><h2 id="乙">題目</h2><a id="b"></a><p>乙。</p>'},
                       [epub.Link('ch.xhtml#a', '第一章', 'a'), epub.Link('ch.xhtml#' + target, '第二章：題目', 'b')])
    chapters = parser.get_chapters(' @BRK#')
    assert len(chapters) == 2
    assert '第二章' not in chapters[0][1]
    assert chapters[1][1].startswith('第二章') and chapters[1][1].endswith('乙。')


def test_child_toc_and_encoded_path(tmp_path):
    parser = make_book(tmp_path, {'a/ch 1.xhtml': '<h1>首章</h1><p>首章文字</p>',
                                  'b/ch 1.xhtml': '<h1>次章</h1><p id="x">次章文字</p>'},
                       [(epub.Section('第二章 主題', href='b/ch%201.xhtml'), [epub.Link('b/ch%201.xhtml#x', '小節', 'x')])])
    assert [t for t, _ in parser.get_chapters(' @BRK#')] == ['首章', '第二章 主題']


@pytest.mark.parametrize('image', ['<img src="p.png"/><br/>', '<div><img src="pic"/></div>'])
def test_caption_is_not_title(tmp_path, image):
    parser = make_book(tmp_path, {'c.xhtml': image + '<h1>圖1 分布</h1><h2>正式標題</h2><p>內文</p>'})
    title, body = parser.get_chapters(' @BRK#')[0]
    assert title == '正式標題' and '圖1 分布' in body


def test_markup(tmp_path):
    parser = make_book(tmp_path, {'c.xhtml': '<h1>第一章<br/>美好生活</h1><p><ruby>銀<rt>注音</rt></ruby>行'
                       '<span hidden="hidden">藏</span><span role="doc-pagebreak">32</span></p>'})
    title, body = parser.get_chapters(' @BRK#')[0]
    assert title == '第一章 美好生活'
    assert '銀行' in body and all(t not in body for t in ['注音', '藏', '32'])


@pytest.mark.parametrize('back', ['', '<a href="c.xhtml#ref">返回</a>'])
def test_cross_document_footnote(tmp_path, back):
    parser = make_book(tmp_path, {'c.xhtml': '<p>文中<a id="ref" role="doc-noteref" href="note.xhtml#n">[1]</a>結尾。</p>',
                                  'note.xhtml': f'<aside id="n" role="doc-footnote"><p>補充說明文字。{back}</p></aside>'})
    text = ''.join(t for _, t in parser.get_chapters(' @BRK#'))
    assert text.count('補充說明文字') == 1
    assert text.index('文中') < text.index('補充說明文字') < text.index('結尾')


def test_filename():
    assert chapter_filename(EpubBookParser, '{author} - {title}', 1, '提問?', '甲/乙', '書') == '0001_甲_乙 - 提問_.txt'
    with pytest.raises(ValueError):
        chapter_filename(EpubBookParser, '{title.__class__}', 2, '甲', '乙', '丙')


@pytest.mark.parametrize('markup', [
    '<h2>第二章</h2><p>乙</p><h2>第二章</h2>',
    '<span hidden="hidden" id="b">隱藏</span><h2>第二章</h2>',
    '<figure><h2 id="b">第二章</h2></figure>',
    '<h2 id="b">第二章</h2><p id="b">乙</p>',
])
def test_ambiguous_or_excluded_anchor(tmp_path, markup):
    parser = make_book(tmp_path, {'c.xhtml': '<h1 id="a">第一章</h1><p>開頭。</p>' + markup + '<p>結尾。</p>'},
                       [epub.Link('c.xhtml#a', '第一章', 'a'), epub.Link('c.xhtml#b', '第二章', 'b')])
    chapters = parser.get_chapters(' @BRK#')
    assert len(chapters) == 1
    assert '開頭' in chapters[0][1] and '結尾' in chapters[0][1]


def test_ncx_relative_path(tmp_path):
    parser = make_book(tmp_path, {'c.xhtml': '<p>本文</p>', 'nav/c.xhtml': '<h1>其他</h1><p>另文</p>'},
                       [epub.Link('c.xhtml', '目標章節', 'a')], ncx_only=True)
    assert [t for t, _ in parser.get_chapters(' @BRK#')] == ['本文', '目標章節']


def test_missing_resources(tmp_path):
    parser = make_book(tmp_path, {'c.xhtml': '<p>本文</p>'})
    path = tmp_path / 'sample.epub'
    with ZipFile(path) as f:
        files = {name: f.read(name) for name in f.namelist()}
    css = b'<item id="css" href="missing.css" media-type="text/css"/>'
    files['EPUB/content.opf'] = files['EPUB/content.opf'].replace(b'</manifest>', css + b'</manifest>')
    for remove_body in (False, True):
        with ZipFile(path, 'w') as f:
            for name, content in files.items():
                if not (remove_body and name == 'EPUB/c.xhtml'):
                    f.writestr(name, content)
        if remove_body:
            with pytest.raises(ValueError, match='缺少正文'):
                EpubBookParser(parser.config)
        else:
            assert EpubBookParser(parser.config).get_chapters(' @BRK#')[0][0] == '本文'


def test_regular_links_and_math(tmp_path):
    parser = make_book(tmp_path, {'c.xhtml': '<p>公式 x<sup>2</sup>。請參考<a href="#part">下一節</a>。</p>'
                                  '<h2 id="part">實例</h2><p>一般內容。</p>'})
    text = parser.get_chapters(' @BRK#')[0][1]
    assert 'x2' in text and '下一節' in text and '註解' not in text
    assert text.count('一般內容') == 1


def test_preview_and_output_filenames(tmp_path, monkeypatch, capsys):
    make_book(tmp_path, {'c.xhtml': '<h1>新章</h1><p>內文</p>'})
    folder = tmp_path / 'out'
    monkeypatch.delenv('E2AB_BATCH_REPORT', raising=False)
    monkeypatch.setattr(sys, 'argv', ['main.py', '--preview', '--json', '--output_text',
                                    '--filename_template', '{book_title}-{title}',
                                    str(tmp_path / 'sample.epub'), str(folder)])
    asyncio.run(main.main())
    report = json.loads(capsys.readouterr().out)
    chapter = report['chapters'][0]
    assert chapter['filename'] == '0001_試驗-新章.txt'
    assert chapter['source'] == 'heading'
    assert (folder / chapter['filename']).is_file()
    assert not list(folder.glob('*.mp3'))


@pytest.mark.parametrize('skip', [False, True])
@pytest.mark.parametrize('has_text', [False, True])
def test_preview_exports_text_even_with_audio(tmp_path, monkeypatch, capsys, skip, has_text):
    make_book(tmp_path, {'c.xhtml': '<h1>新題</h1><p>匯出內容</p>'})
    folder = tmp_path / 'out'
    folder.mkdir()
    audio = folder / '0001_舊題.mp3'
    audio.write_bytes(b'original')
    if has_text:
        (folder / '0001_新題.txt').write_text('已有文字', encoding='utf8')
    args = ['main.py', '--preview', '--output_text', '--json']
    if skip:
        args.append('--skip_existing')
    monkeypatch.delenv('E2AB_BATCH_REPORT', raising=False)
    monkeypatch.setattr(sys, 'argv', [*args, str(tmp_path / 'sample.epub'), str(folder)])
    asyncio.run(main.main())
    name = json.loads(capsys.readouterr().out)['chapters'][0]['filename']
    text = (folder / name).read_text(encoding='utf8')
    assert ('已有文字' if skip and has_text else '匯出內容') in text
    assert len(list(folder.glob('*.txt'))) == 1
    assert audio.read_bytes() == b'original'
