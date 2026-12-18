import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from mutagen.mp3 import MP3
from ebooklib import epub

import auto_ebook
import main
from audiobook_generator.core.summary_generator import AudioSummaryGenerator
from audiobook_generator.tts_providers import edge_tts_provider as edge


@pytest.fixture
def offline(monkeypatch):
    for key in list(os.environ):
        if key.startswith('SUM_') or key == 'E2AB_BATCH_REPORT':
            monkeypatch.delenv(key)
    monkeypatch.setenv('SUM_BASE_URL', 'https://example.invalid')
    monkeypatch.setenv('SUM_API_KEY', 'test')
    monkeypatch.setenv('SUM_LLM_MODEL', 'test')
    monkeypatch.setattr(edge.EdgeTTSProvider, 'validate_config', AsyncMock())
    monkeypatch.setattr(AudioSummaryGenerator, '_probe_sum_models', AsyncMock())
    llm = AsyncMock(return_value='摘要內容。')
    monkeypatch.setattr(AudioSummaryGenerator, '_get_summary_from_llm_async', llm)
    spoken = []

    async def speak(comm, output):
        spoken.append(comm.text)
        return comm.generate_silence()

    monkeypatch.setattr(edge.CommWithPauses, 'run_tts', speak)
    return spoken, llm


def convert(folder, monkeypatch, *options):
    monkeypatch.setattr(sys, 'argv', ['main.py', '--from_text', *options, str(folder), str(folder)])
    asyncio.run(main.main())


def snapshot(folder):
    return {f.name: (f.stat().st_mtime_ns, f.read_bytes()) for f in folder.iterdir()}


def test_scheduled_scan_and_resume(tmp_path, monkeypatch, offline):
    spoken, llm = offline
    folder = tmp_path / '書'
    folder.mkdir()
    chapter = folder / '0001_新章.txt'
    chapter.write_text('字' * 2001, encoding='utf-8')
    convert(folder, monkeypatch)
    original = snapshot(folder)
    assert set(original) == {'0001_新章.txt', '0001_新章.mp3', '0001S_新章.txt', '0001S_新章.mp3'}
    monkeypatch.setattr(auto_ebook.Config, '_get_base_path', lambda self: tmp_path)
    config = auto_ebook.Config()
    config.script_log_file = tmp_path / 'scan.log'
    monkeypatch.setattr(auto_ebook, 'setup_logging', Mock())
    run = Mock(return_value=({}, None))
    monkeypatch.setattr(auto_ebook, 'run_conversion', run)
    assert auto_ebook.run(config) == 0
    run.assert_not_called()
    marker = folder / '.chapters.json'
    assert json.loads(marker.read_text()) == {'skip_chapter_check': True}
    original[marker.name] = snapshot(folder)[marker.name]
    convert(folder, monkeypatch, '--voice_name', 'zh-TW-HsiaoChenNeural')
    assert snapshot(folder) == original
    spoken.clear()
    chapter.write_text('手動修訂。', encoding='utf-8')
    chapter.with_suffix('.mp3').unlink()
    assert auto_ebook.run(config) == 0
    run.assert_called_once_with(config, folder, folder, from_text=True)
    convert(folder, monkeypatch)
    assert spoken == ['手動修訂。']
    assert MP3(chapter.with_suffix('.mp3')).info.length > 0
    for name in ['0001S_新章.mp3', '0001S_新章.txt']:
        assert snapshot(folder)[name] == original[name]
    llm.assert_awaited_once()


def test_summary_retry_and_threshold(tmp_path, monkeypatch, offline):
    spoken, llm = offline
    llm.side_effect = ['', '摘要內容。']
    for idx, length in enumerate([2000, 2001], 1):
        (tmp_path / f'{idx:04d}_章.txt').write_text('甲' * length + ' abc', encoding='utf-8')
        (tmp_path / f'{idx:04d}_章.mp3').touch()
    with pytest.raises(RuntimeError, match='Summary failed'):
        convert(tmp_path, monkeypatch)
    assert not list(tmp_path.glob('*S_*'))
    convert(tmp_path, monkeypatch)
    assert llm.await_count == 2
    assert spoken == ['摘要內容。']
    assert (tmp_path / '0002S_章.mp3').is_file()
    assert not (tmp_path / '0001S_章.txt').exists()


def test_summary_audio_without_model(tmp_path, monkeypatch, offline):
    spoken, llm = offline
    monkeypatch.delenv('SUM_BASE_URL')
    (tmp_path / '0001S_章.txt').write_text('舊摘要。', encoding='utf-8')
    convert(tmp_path, monkeypatch, '--no_ai_summary')
    assert not spoken
    convert(tmp_path, monkeypatch)
    assert spoken == ['舊摘要。']
    llm.assert_not_awaited()


def test_failed_audio_is_not_published(tmp_path, monkeypatch, offline):
    (tmp_path / '0001_章.txt').write_text('部分內容。', encoding='utf-8')

    async def fail(comm, output):
        output.write(b'incomplete')
        raise OSError('interrupted')

    monkeypatch.setattr(edge.CommWithPauses, 'run_tts', fail)
    with pytest.raises(OSError, match='interrupted'):
        convert(tmp_path, monkeypatch)
    assert list(snapshot(tmp_path)) == ['0001_章.txt']


def test_concurrent_scan_lock(tmp_path):
    path = tmp_path / 'scan.lock'
    with auto_ebook.single_instance_lock(path):
        with pytest.raises(auto_ebook.AlreadyRunningError), auto_ebook.single_instance_lock(path):
            pytest.fail('second scan acquired lock')
    with auto_ebook.single_instance_lock(path):
        assert path.exists()


@pytest.fixture
def scheduled(tmp_path, monkeypatch, offline):
    monkeypatch.setattr(auto_ebook.Config, '_get_base_path', lambda self: tmp_path)
    config = auto_ebook.Config()
    config.script_log_file = tmp_path / 'scan.log'
    monkeypatch.setattr(auto_ebook, 'setup_logging', Mock())

    def run_cli(cmd, **kwargs):
        with monkeypatch.context() as child:
            child.setattr(sys, 'argv', cmd[1:])
            child.setenv('E2AB_BATCH_REPORT', kwargs['env']['E2AB_BATCH_REPORT'])
            asyncio.run(main.main())
        return Mock(returncode=0)

    monkeypatch.setattr(auto_ebook.subprocess, 'run', run_cli)
    monkeypatch.setattr('audiobook_generator.core.audio_files.shutil.which', lambda name: None)
    book = epub.EpubBook()
    book.set_identifier('book')
    book.set_title('試驗')
    book.set_language('zh-TW')
    book.spine = []
    for idx, title in enumerate(['開始', '過程', '結尾'], 1):
        item = epub.EpubHtml(file_name=f'{idx}.xhtml', title=title)
        item.content = f'<html><body><h1>{title}</h1><p>正文 {idx}</p></body></html>'
        book.add_item(item)
        book.spine.append(item)
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    epub.write_epub(str(tmp_path / 'book.epub'), book)
    assert auto_ebook.run(config) == 0
    folder = tmp_path / 'book'
    assert json.loads((folder / '.chapters.json').read_text()) == {
        'skip_chapter_check': False, 'chapters': ['0001', '0002', '0003']}
    offline[0].clear()
    return config, folder


@pytest.mark.parametrize('index', [1, 2, 3])
def test_restore_only_missing_pair(scheduled, offline, index):
    config, folder = scheduled
    txt = next(folder.glob(f'{index:04d}_*.txt'))
    content = txt.read_bytes()
    txt.unlink()
    txt.with_suffix('.mp3').unlink()
    (folder / txt.name.replace('_', 'S_', 1)).write_text('舊摘要', encoding='utf8')
    (folder / txt.name.replace('_', 'S_', 1)).with_suffix('.mp3').touch()
    before = snapshot(folder)
    assert auto_ebook.run(config) == 0
    assert auto_ebook.run(config) == 0
    assert txt.read_bytes() == content and txt.with_suffix('.mp3').is_file()
    assert len(offline[0]) == 1
    assert before.items() <= snapshot(folder).items()


@pytest.mark.parametrize('reason', ['skip', 'exclude', 'invalid', 'shift', 'audio', 'rename'])
def test_keep_existing_and_excluded(scheduled, offline, reason):
    config, folder = scheduled
    path = folder / '.chapters.json'
    txt = next(folder.glob('0002_*.txt'))
    if reason == 'rename':
        txt.rename(folder / '0002_自訂名稱.txt')
    else:
        txt.unlink()
        if reason != 'audio':
            txt.with_suffix('.mp3').unlink()
    if reason == 'skip':
        path.write_text('{"skip_chapter_check": true}')
    if reason == 'exclude':
        path.write_text('{"skip_chapter_check": false, "chapters": ["0001", "0003"]}')
    if reason == 'invalid':
        path.write_text('{')
    if reason == 'shift':
        next(folder.glob('0001_*.txt')).write_text('不同的章節', encoding='utf8')
    before = snapshot(folder)
    assert auto_ebook.run(config) == 0
    assert snapshot(folder) == before
    assert not offline[0]


@pytest.mark.parametrize('completed', [0, 1])
def test_resume_after_interrupted_text_output(scheduled, offline, completed):
    config, folder = scheduled
    for path in folder.glob('*.mp3'):
        path.unlink()
    for path in sorted(folder.glob('*.txt'))[completed:]:
        path.unlink()
    before = snapshot(folder)
    assert auto_ebook.run(config) == 0
    assert before.items() <= snapshot(folder).items()
    assert len(list(folder.glob('*.txt'))) == len(list(folder.glob('*.mp3'))) == 3
    assert len(offline[0]) == 3


def test_malformed_list_still_allows_audio_resume(scheduled, offline):
    config, folder = scheduled
    path = folder / '.chapters.json'
    path.write_text('{"skip_chapter_check": false, "chapters": [1]}')
    audio = next(folder.glob('0001_*.mp3'))
    audio.unlink()
    before = snapshot(folder)
    assert auto_ebook.run(config) == 0
    assert before.items() <= snapshot(folder).items()
    assert audio.is_file() and len(offline[0]) == 1


@pytest.mark.parametrize('summary_audio', ['原題', '另名', None])
def test_renamed_body_uses_original_summary(scheduled, offline, summary_audio, monkeypatch):
    config, folder = scheduled
    spoken, llm = offline
    next(folder.glob('0002_*.txt')).rename(folder / '0002_改名.txt')
    (folder / '0002_改名.txt').write_text('章' * 2001, encoding='utf8')
    (folder / '0002S_原題.txt').write_text('保留的摘要。', encoding='utf8')
    if summary_audio:
        (folder / f'0002S_{summary_audio}.mp3').touch()
    before = snapshot(folder)
    assert auto_ebook.run(config) == 0
    assert spoken == ([] if summary_audio else ['保留的摘要。'])
    convert(folder, monkeypatch)
    llm.assert_not_awaited()
    assert before.items() <= snapshot(folder).items()
    assert len(list(folder.glob('0002S_*.mp3'))) == 1
    assert not (folder / '0002S_改名.txt').exists()


@pytest.mark.parametrize('kind', ['txt', 'mp3', 'summary', 'summary_audio'])
def test_duplicate_files_skip_only_conflicting_chapter(scheduled, offline, kind, caplog):
    config, folder = scheduled
    if kind in ('txt', 'mp3'):
        (folder / f'0001_重複.{kind}').touch()
        if kind == 'txt':
            next(folder.glob('0001_*.mp3')).unlink()
    else:
        for path in folder.glob('0001_*'):
            path.unlink()
        ext = 'txt' if kind == 'summary' else 'mp3'
        for title in ['甲', '乙']:
            (folder / f'0001S_{title}.{ext}').write_text('摘要', encoding='utf8')
    next(folder.glob('0002_*.mp3')).unlink()
    before = snapshot(folder)
    assert auto_ebook.run(config) == 0
    assert '0001' in caplog.text
    assert len(offline[0]) == 1 and '正文 2' in offline[0][0]
    assert before.items() <= snapshot(folder).items()
    assert len(snapshot(folder)) == len(before) + 1


def test_model_fallback_and_validation(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from audiobook_generator.config.general_config import SumModelSlot
    from audiobook_generator.core.summary_client import SummaryClient, _LlmCallResult

    slots = [SumModelSlot(i, str(i), 'https://example.invalid', 'test') for i in (1, 2)]
    config = SimpleNamespace(sum_slots=slots, output_folder=str(tmp_path), log='INFO', capture_invalid_summaries=False)
    client = SummaryClient(config)
    valid = '中' * 201 + '\n\n結尾。'
    request = AsyncMock(side_effect=[_LlmCallResult(switch_reason='sensitive_words_detected'),
                                     _LlmCallResult(content='太短。'), _LlmCallResult(content=valid)])
    monkeypatch.setattr(client, '_post_chat_completion', request)
    monkeypatch.setattr(asyncio, 'sleep', AsyncMock())
    summary = asyncio.run(client._get_summary_from_llm_async(None, '正文', '0001_測試.txt'))
    assert [call.args[-1].index for call in request.await_args_list] == [1, 2, 2]
    assert summary == '(本章总结)' + '中' * 201 + '@BRK#結尾。(总结结束)'


def test_invalid_audio_format_fails_before_writing(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as error:
        convert(tmp_path, monkeypatch, '--output_format', 'wav')
    assert error.value.code == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('extension', ['txt', 'mp3'])
def test_ambiguous_gap_waits_for_resolution(scheduled, monkeypatch, extension):
    config, folder = scheduled
    for path in folder.glob('0001_*'):
        path.unlink()
    for title in ['甲', '乙']:
        (folder / f'0001S_{title}.{extension}').write_text('摘要內容。', encoding='utf8')
    launch = Mock(wraps=auto_ebook.run_conversion)
    monkeypatch.setattr(auto_ebook, 'run_conversion', launch)
    for _ in range(2):
        assert auto_ebook.run(config) == 0
    launch.assert_not_called()

    audio = next(folder.glob('0002_*.mp3'))
    audio.unlink()
    assert auto_ebook.run(config) == 0
    assert launch.call_args.kwargs == {'from_text': True} and audio.exists()

    for path in folder.glob('0003_*'):
        path.unlink()
    assert auto_ebook.run(config) == 0
    assert len(list(folder.glob('0003_*'))) == 2
    assert not list(folder.glob('0001_*'))

    (folder / f'0001S_乙.{extension}').unlink()
    assert auto_ebook.run(config) == 0
    assert len(list(folder.glob('0001_*'))) == 2
