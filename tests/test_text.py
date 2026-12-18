import pytest
from bs4 import BeautifulSoup

from audiobook_generator.book_parsers.epub_book_parser import EpubBookParser
from audiobook_generator.book_parsers.url_cleanup import remove_urls, encode_linked_urls
from audiobook_generator.core.utils import normalize_tts_pronunciation
from audiobook_generator.tts_providers.edge_tts_provider import CommWithPauses


@pytest.mark.parametrize('start,end', [(1946, 1954), (2000, 2024), (1990, 1999), (2012, 2023)])
@pytest.mark.parametrize('separator', ['～', '-', '~'])
def test_year_range(start, end, separator):
    normalize = EpubBookParser._normalize_numeric_expressions_for_tts
    assert normalize(f'{start}{separator}{end}年') == f'{start}至{end}年'


@pytest.mark.parametrize('text', ['2123-4567', '3.14159', '一心一意', '一個天才', 'x²', '第十二章',
                                  '第十二頁', '三分之一', '五分之三', '三十公斤', '十公里', '十一個人'])
def test_keep_expressions(text):
    assert EpubBookParser._normalize_numeric_expressions_for_tts(text) == text


@pytest.mark.parametrize('text,expected', [('十二點三％', '12.3%'), ('七○％', '70%'), ('1,200%', '1200%')])
def test_percentages(text, expected):
    assert EpubBookParser._normalize_numeric_expressions_for_tts(text) == expected


@pytest.mark.parametrize('link', ['https://example.com', 'http：//example.com', 'https:// example.com',
                                  'www.example.com', 'https://example.com/a?q=1', 'https://範例.台灣'])
@pytest.mark.parametrize('left,right', [('（', '）'), ('【', '】'), ('', ''), ('「', '」')])
def test_urls(link, left, right):
    assert remove_urls(f'資料{left}{link}{right}。下一句') == ('資料。下一句', 1)


def test_chinese_link_and_pronunciation():
    node = BeautifulSoup('<a href="https://example.com/路徑">https://example.com/路徑</a>牠長一公釐', 'html.parser')
    encode_linked_urls(node)
    assert normalize_tts_pronunciation(remove_urls(node.text)[0]) == '它長一毫米'


@pytest.mark.parametrize('boundary', ['。」', '？', '！', '；', '，', '、', ' '])
def test_long_sentences(boundary):
    text = '甲' * 2980 + boundary + '乙' * 100
    chunks = CommWithPauses(text, 'voice', '@BRK#')._split_text(text)
    assert chunks == ['甲' * 2980 + boundary, '乙' * 100]


@pytest.mark.parametrize('token', ['3.14159%', '2020-12-01', 'OpenAI', '2024年10月1日'])
def test_keep_token(token):
    text = '字' * 2998 + token + '乙' * 3001
    parts = CommWithPauses(text, 'voice', '@BRK#')._split_text(text)
    assert ''.join(parts) == text
    assert max(map(len, parts)) <= 3000
    assert any(token in part for part in parts)
