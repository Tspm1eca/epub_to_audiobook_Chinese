"""Validate reading order before EbookLib loads optional resources."""

import logging
import posixpath
from urllib.parse import unquote

from ebooklib import epub

logger = logging.getLogger(__name__)


class BookReader(epub.EpubReader):
    def _load_manifest(self):
        manifest = self.container.find('{*}manifest')
        spine = self.container.find('{*}spine')
        if manifest is None or spine is None:
            raise ValueError('EPUB 缺少 manifest 或 spine')
        required = {item.get('idref') for item in spine.findall('{*}itemref')}
        missing = required - {item.get('id') for item in manifest}
        if missing:
            raise ValueError(f'EPUB 正文缺少 manifest 引用：{missing}')
        members = set(self.zf.namelist())
        for item in manifest.findall('{*}item'):
            href = unquote(item.get('href', ''))
            path = posixpath.normpath(posixpath.join(self.opf_dir, href))
            if path in members:
                if 'nav' in item.get('properties', '').split():
                    item.set('href', href)
                continue
            mime = item.get('media-type', '')
            if item.get('id') in required:
                raise ValueError(f'EPUB 缺少正文：{href}')
            optional = mime.startswith(('image/', 'font/')) or mime in (
                'text/css', 'application/vnd.ms-opentype', 'application/font-woff', 'application/x-font-ttf')
            if optional and href.startswith('/'):
                relative = href.lstrip('/')
                if posixpath.join(self.opf_dir, relative) in members:
                    item.set('href', item.get('href').lstrip('/'))
                    continue
            if optional:
                logger.warning('略過缺少的排版資源 %s', href)
                manifest.remove(item)
            elif 'nav' in item.get('properties', '').split() or mime == 'application/x-dtbncx+xml':
                logger.warning('缺少目錄 %s，使用其他可用目錄或頁面標題', href)
                manifest.remove(item)
                if item.get('id') == spine.get('toc'):
                    spine.attrib.pop('toc', None)
            else:
                raise ValueError(f'EPUB 缺少檔案：{href} ({mime})')
        if spine.get('toc') and not any(item.get('id') == spine.get('toc') for item in manifest):
            logger.warning('EPUB 缺少導覽引用 %s', spine.get('toc'))
            spine.attrib.pop('toc')
        super()._load_manifest()


def read_book(path):
    reader = BookReader(path, {'ignore_ncx': True})
    try:
        book = reader.load()
        reader.process()
        return book
    finally:
        if getattr(reader, 'zf', None):
            reader.zf.close()
