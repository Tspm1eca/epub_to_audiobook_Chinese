# EPUB to Audiobook · 中文有聲書轉換工具

把繁體或簡體中文 EPUB 交給 Edge TTS，**每章輸出一個 MP3**。你可以先離線匯出 TXT 校對，選擇在引用處聽註腳，還能為長章節另外製作 **AI 摘要音檔**。

[快速開始](#快速開始) · [中文朗讀設定](#中文朗讀與章節標題) · [校對與補錄](#校對與補錄) · [批次與排程](#批次與排程) · [AI 摘要](#ai-摘要) · [Agent 呼叫指南](#agent-呼叫指南)

## 同一段文字，兩種聽法

> **原文**　1946～1954年，這座橋進行了三次大修。[1] 如今只供行人通行。
>
> **章末註腳**　[1] 第三次大修時換了橋面。`https://example.com/bridge`

| 選擇 | 送去朗讀的文字 |
| --- | --- |
| **聽註腳** | 1946至1954年，這座橋進行了三次大修。**（註解：第三次大修時換了橋面。回到正文）** 如今只供行人通行。 |
| **只聽正文** | 1946至1954年，這座橋進行了三次大修。如今只供行人通行。 |

兩種模式都會清理網址。選用 `--fnote_transplant` 可把註文帶回引用處，即使它在另一份章節檔案裡。想連續聽正文，就用 `--remove_endnotes`。

## 從一本書到整個書庫

- **按目錄分章**　讀取階層式目錄和錨點，將同一份 XHTML 裡的多章分開。先預覽章名、字數和重複標題，再選一章試聽。
- **調整中文讀法**　清理注音、頁碼及隱藏文字，處理年份與百分比。可自訂詞語替換，例如把「公釐」讀成「毫米」。
- **只重錄改過的章節**　校對 TXT 後移走對應的 MP3，補錄時就會讀取你改好的文字。
- **先聽摘要，再聽全文**　接上模型後，超過 2,000 個中文字的章節可另存摘要 TXT 和 MP3，方便挑選想細聽的章節。
- **定時掃描書庫**　排程自動轉換新書、補錄缺少的 MP3。新書若連 TXT 也遺失，可依章號清單核對 EPUB，補回缺章。

## 快速開始

準備 Python 3.9 以上版本與 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在專案根目錄執行以下指令。安裝完成後，環境檢查、章節預覽和匯出文字都能離線進行。合成 MP3 時需要連線至 Edge TTS。

```powershell
uv sync
uv run python main.py --doctor
```

使用一般 Python 虛擬環境時，啟用環境後執行 `python -m pip install -e .`，下方指令中的 `uv run python` 可換成 `python`。

**先看目錄。** 將 `book.epub` 換成你的檔案路徑。以下範例用繁體中文書搭配雲希語音，與批次設定一致。預覽會列出章號、標題來源、字元數和重複標題。

```powershell
uv run python main.py --preview --language zh-TW --voice_name zh-CN-YunxiNeural --fnote_transplant "book.epub"
```

**試聽一章。** 從預覽結果挑一個章號，將起訖設成同一個數字。章號從 1 開始，包含扉頁、序言等已解析的篇目。每本書使用獨立的輸出資料夾。

```powershell
uv run python main.py --language zh-TW --voice_name zh-CN-YunxiNeural --break_duration 500 --fnote_transplant --chapter_start 1 --chapter_end 1 --output_text --skip_existing --no_ai_summary "book.epub" "output/book"
```

**接著轉完整本。** 移除章節範圍，保留 `--skip_existing` 即可沿用試聽時生成的檔案。要同時製作摘要，先完成[模型設定](#ai-摘要)，再移除 `--no_ai_summary`。

```powershell
uv run python main.py --language zh-TW --voice_name zh-CN-YunxiNeural --break_duration 500 --fnote_transplant --output_text --skip_existing --no_ai_summary "book.epub" "output/book"
```

想讓排程日後自動找出整章遺失的情況，請讓 [`auto_ebook.py`](auto_ebook.py) 首次轉換新書。單書試聽與校對可使用書庫外的輸出目錄。

## 校對與補錄

`0001_前言.txt` 與 `0001_前言.mp3` 是正文。章號後加上 `S` 的 `0001S_前言.txt` 和 `0001S_前言.mp3` 是摘要。`@BRK#` 代表朗讀停頓，保留它即可維持段落節奏。

**只匯出文字。** `--preview` 單獨使用只列印結果。加上 `--output_text` 會寫入 TXT，適合在合成語音前檢查註腳、網址和數字。加上 `--skip_existing` 可以保留已校對的 TXT。

```powershell
uv run python main.py --preview --output_text --skip_existing --language zh-TW --voice_name zh-CN-YunxiNeural --fnote_transplant "book.epub" "output/book"
```

**重錄一章。** 修改該章的 UTF-8 TXT，移走該章 MP3，再執行下方指令。`--from_text` 會掃描整個輸出資料夾，使用現有 TXT 補錄所有缺少對應 MP3 的章節。傳入一個現有資料夾即可。舊版的雙參數寫法也可使用。

```powershell
uv run python main.py --from_text --language zh-TW --voice_name zh-CN-YunxiNeural --break_duration 500 --no_ai_summary "output/book"
```

正文與摘要分別按章號配對。例如更改正文標題後，`0001_新章名.txt` 仍會沿用 `0001S_原章名.txt` 和 `0001S_原章名.mp3`。若同一章號出現兩份同類檔案，排程會記錄警告並略過該章。請先確認要保留哪一份，再將其餘檔案移出書籍資料夾。

補錄時會從同書音檔、`metadata.json` 或資料夾名稱取得書籍資訊。已有 MP3 即使是空檔也會沿用。新音檔先寫入暫存檔，通過 Mutagen 檢查後才發佈。系統能找到 FFmpeg 時會額外解碼驗證。

## 批次與排程

在專案根目錄建立 `.env`，可從 [.env.example](.env.example) 複製設定。已有 `.env` 時只需加入以下兩行。系統環境變數優先。

```dotenv
EBOOK_LIBRARY_PATH=./books
EBOOK_CAPTURE_INVALID_SUMMARIES=false
```

`EBOOK_LIBRARY_PATH` 可填絕對路徑或相對於專案根目錄的路徑。預設為 `books/`，第一次執行時會自動建立。從舊版升級時，請在每台執行排程的電腦設定原書庫路徑。每次執行掃描一輪，定時執行可使用 Windows 工作排程器或 cron。

```powershell
uv run python auto_ebook.py
```

排程會將根目錄的 `書名.epub` **移到** `書名/書名.epub`，再逐一掃描第一層書籍資料夾。每個資料夾放一本 EPUB。名稱以 `.` 或 `@` 開頭的資料夾會略過。同一書庫已有批次執行時，第二個程序會提示並退出。

批次使用 `zh-TW`、`zh-CN-YunxiNeural`、註腳移植、輸出 TXT 和 `--skip_existing`。`BREAK_DURATION_SECONDS = 0.5` 代表停頓 500 毫秒。只處理正文時執行 `uv run python auto_ebook.py --no_ai_summary`。

### 新書與舊書的章節清單

**新書**首次解析成功後，排程會在寫入第一份 TXT 前建立 `.chapters.json`。序號用字串保存，改章名時能繼續按原章號辨識。

```json
{
  "skip_chapter_check": false,
  "chapters": ["0001", "0002", "0003"]
}
```

**舊書**已有可辨認的 TXT 或 MP3，且缺少清單時，排程會自動寫入以下標記。這也適用於先用 `main.py` 轉換、再放入書庫的書。

```json
{"skip_chapter_check": true}
```

| 同一正文章號的現況 | 排程行為 |
| --- | --- |
| TXT、MP3 都在 | 沿用已有檔案 |
| 只有 TXT | 用目前的 TXT 補錄 MP3，舊書也適用 |
| 只有 MP3 | 保留錄音 |
| 兩者都缺，清單啟用且列有該章 | 重新解析這本 EPUB，核對後補回 TXT 和 MP3 |
| 兩者都缺，已跳過檢查或移除了章號 | 略過該章的整對修復 |

修復時會核對缺口兩側最近的正文 TXT，忽略空白和 `@BRK#`。首章或末章可用單側核對。相鄰內容不符、章號有歧義或清單格式錯誤時，請查看警告。若首次轉換中斷於第一份 TXT 寫入前，完整章號清單與 EPUB 章數吻合即可接續。

刻意移除整章時，從 `chapters` 移除該序號。暫停整本書的整對修復時，保留序號並把 `skip_chapter_check` 改為 `true`。此標記只控制正文 TXT 與 MP3 同時缺失的情況，摘要仍依摘要設定處理。

## 中文朗讀與章節標題

| 需求 | 設定與效果 |
| --- | --- |
| 保留繁體文字 | `--language zh-TW --voice_name zh-TW-HsiaoChenNeural`。`zh-TW` 或 `zh-HK` 搭配 `zh-CN` 語音會把朗讀正文與匯出的 TXT 轉成簡體 |
| 朗讀註腳 | `--fnote_transplant` 把符合條件的註腳移到引用處，朗讀完再回到正文 |
| 略過註腳 | `--remove_endnotes` 移除已辨識的引用與章末註文。兩個註腳選項擇一使用 |
| 更換章名來源 | `--title_mode auto` 優先採用目錄，`tag_text` 優先取頁面標題，`first_few` 取開頭最多 60 個字元 |
| 自訂檔名 | `--filename_template "{author} - {title}"` 產生 `0001_作者 - 章名.txt`。預設 `{title}`，也支援 `{book_title}` 與 `{idx}`。程式會加上章號並替換檔名中的受限字元 |
| 調整聲音 | `--voice_rate=-10%`、`--voice_volume=+20%`、`--voice_pitch=+5Hz`。負值使用等號。單書 `--break_duration` 預設 1,250 毫秒，設為 `0` 可略過額外靜音 |

自動分章會讀取 EPUB 階層式目錄。指向同一份 XHTML 的同級章節有明確且順序一致的錨點時，程式可分開輸出。遇到失效錨點，會嘗試尋找唯一相符的標題。子目錄小節通常留在父章內。相鄰的章號和副標題可以合併，選取章名時會避開圖說。

註腳處理會檢查跨檔連結、返回連結、單向引用和無連結標記。兩種註腳模式都會清理網址。移植時，去掉網址後至少需有 3 個中文字，含網址的註腳至少需有 4 個，且英文詞數至多等於中文字數。已確認為註腳但未達朗讀條件時，程式會移除標記和註文。嚴格檢查失敗時，先用 `--preview --log DEBUG` 查看原因。`--test_mode` 適合檢查原始文字，會略過嚴格檢查及部分正式清理步驟。

程式會清理隱藏文字、注音及頁碼，並處理年份區間和百分比等讀法。Edge TTS 每段最多 3,000 個字元，優先在句末或其他標點切分。自訂讀法可編輯 [word_replacements.json](audiobook_generator/book_parsers/word_replacements.json)，例如將「公釐」換為「毫米」。程式按檔案順序逐項替換字串，重疊詞可把較長的放前面。摘要和補錄文字在送入語音服務前也會套用這份對照表。

## 隱私與資料傳送

- 預覽與匯出 TXT 可在本機完成。合成 MP3 時，程式會把待朗讀的正文、移植註腳或摘要文字傳送至 Microsoft Edge TTS。
- 啟用 AI 摘要並設定模型時，符合條件的章節文字會送到指定的模型服務。只需朗讀正文時，可加 `--no_ai_summary`。
- 原始摘要回覆記錄預設關閉。開啟後，`invalid_llm_summaries.log` 會包含書籍檔名、模型名稱、驗證原因及原始回覆。分享日誌前請檢查內容。金鑰請放在本機 `.env`，公開設定範本請留空。

## AI 摘要

Edge TTS 可直接合成正文。要產生摘要文字，請在專案根目錄的 `.env` 填入模型服務資料。既有環境變數優先。啟用後，程式會將符合條件的章節內容送交設定的模型服務。

```dotenv
SUM_BASE_URL=https://api.example.com/v1
SUM_API_KEY=your-api-key
SUM_LLM_MODEL=your-model
SUM_LLM_CONCURRENCY=10
```

- 程式使用 `/v1/chat/completions`。若只設定第一組網址和金鑰，預設模型為 `book_sum`。可為四個變數加上 `_2`、`_3` 設定備援，依序嘗試。備援組可沿用第一組網址和金鑰，每組並行請求數獨立設定，預設 10。
- 正文**超過 2,000 個中文字**才會請求新摘要。已有有效摘要 TXT 時可直接補錄。只有摘要 MP3 時會沿用錄音。既有摘要 TXT 只有空白或標記時可重新請求。
- 模型回覆須超過 200 個中文字，且以中文句末標點結尾。每個模型最多探測 3 次，每章每模型最多請求 5 次。同一批次共用模型探測結果。摘要失敗後可在下次排程重試。
- `--no_ai_summary` 同時跳過摘要文字與摘要音檔。批次預設啟用摘要。單次加 `--capture_invalid_summaries` 或在批次設定 `EBOOK_CAPTURE_INVALID_SUMMARIES=true` 可儲存驗證失敗的回覆。

只處理輸出資料夾中已有的章節文字與摘要時，使用 `--sum_only`。傳入一個現有資料夾即可掃描全部章節，也支援舊版的 EPUB 路徑加輸出資料夾寫法。

```powershell
uv run python main.py --sum_only --language zh-TW --voice_name zh-CN-YunxiNeural --break_duration 500 "output/book"
```

## Agent 呼叫指南

以專案根目錄為工作目錄。單本操作呼叫 [main.py](main.py)。只有要掃描整個已設定書庫、移動新 EPUB 和寫入章節清單時才呼叫 [auto_ebook.py](auto_ebook.py)。兩個入口都支援 `--help`。

| 任務 | 呼叫方式 | 輸出與副作用 |
| --- | --- | --- |
| 環境診斷 | `main.py --doctor --json .` | 檢查已存在的目錄，以暫存檔測試寫入權限 |
| 取得章節清單 | `main.py --preview --json book.epub` | stdout 輸出 JSON，純預覽可省略輸出目錄 |
| 匯出指定章節 | `main.py --preview --json --output_text --skip_existing --chapter_start 2 --chapter_end 4 book.epub out` | 寫入選定範圍的 TXT，兩個端點都包含在內 |
| 合成或續做單書 | `main.py --output_text --skip_existing --no_ai_summary book.epub out` | 寫入 TXT 和 MP3。省略 `--skip_existing` 可能覆寫既有輸出 |
| 用現有文字補錄 | `main.py --from_text --no_ai_summary out` | 掃描整個資料夾，自動沿用已有音檔 |

表內省略語音參數。中文書請明確指定語言、語音和註腳模式，並在預覽與轉換時使用相同設定。單書預設語言為 `en-US`。`--chapter_end -1` 表示直到最後一章。

### Python 呼叫範例

在已完成 `uv sync` 的專案根目錄，以專案虛擬環境執行下列 Python。傳入參數陣列可直接處理含空格的路徑。日誌走 stderr，JSON 從 stdout 以 UTF-8 讀取。

```python
import json
import subprocess
import sys
from pathlib import Path

root = Path.cwd()
book = root / "book.epub"
options = ["--language", "zh-TW", "--voice_name", "zh-CN-YunxiNeural",
           "--fnote_transplant", "--break_duration", "500"]


def read_report(*args):
    result = subprocess.run(
        [sys.executable, "main.py", *args], cwd=root,
        capture_output=True, encoding="utf-8", check=False,
    )
    if result.returncode:
        raise RuntimeError(f"exit {result.returncode}\
{result.stderr}\
{result.stdout}")
    return json.loads(result.stdout)


environment = read_report("--doctor", "--json", str(root))
preview = read_report("--preview", "--json", *options, str(book))
for chapter in preview["chapters"]:
    print(chapter["idx"], chapter["filename"], chapter["source"], chapter["char_count"])
```

確認選取範圍後，可接著執行以下程式碼製作第一章。轉換時以結束碼及實際輸出檔案驗收。`--json` 僅供 `--doctor` 和 `--preview` 使用。

```python
output = root / "output" / book.stem
subprocess.run(
    [sys.executable, "main.py", *options, "--chapter_start", "1", "--chapter_end", "1",
     "--output_text", "--skip_existing", "--no_ai_summary", str(book), str(output)],
    cwd=root, check=True,
)
```

### JSON 欄位與結束碼

| 報告 | 欄位 |
| --- | --- |
| `--doctor --json` | `python`、`packages`、`ffmpeg`、`llm_slots`、`output`、`writable`。`llm_slots` 計算已配置槽位，模型連線會在需要生成摘要時探測 |
| `--preview --json` | `book`、`author`、`chapter_count`（全書）、`selected_chapters`、`total_chars`、`sources`、`repeated_titles`、`chapters`。字元數與來源統計按選取範圍計算，沿用已校對的 TXT 時按該檔案的文字計算字元數，重複章名按全書判斷 |
| `chapters[]` | `idx`、`title`、`filename`、`char_count`、`source`、`document`、`repeated`。`filename` 是預計使用的 TXT 檔名，`document` 是 EPUB 內的來源文件 |

`source` 可能是 `toc`（目錄）、`toc-anchor`（錨點分章）、`heading`（正文標題）、`title`（頁面標題）、`text`（正文開頭）或 `first_few`（指定取開頭文字）。需要確認舊檔案配對時，預覽也要傳入 `--skip_existing` 和實際輸出目錄。此時預覽會從章節清單、選取章數和字元統計中排除檔案衝突的章節，`chapter_count` 仍為全書章數。

- `0` 表示程序正常結束。批次若已被另一個程序鎖定也會以 0 退出，請確認 stdout 是否有「批次完成」及成功、跳過、失敗本數。缺章核對警告可能需要另外查看日誌。
- `1` 常見於轉換失敗、批次有失敗書目，或診斷發現套件缺失、目錄無法寫入。診斷時仍可讀取 stdout 的 JSON。FFmpeg 和摘要模型為選配。
- `2` 表示 CLI 參數有誤。`--preview` 與 `--from_text`、`--sum_only` 互斥。先檢查 stderr 與 `--help`。

批次摘要寫入專案的 `auto_ebook.log`，各書轉換細節寫入書庫根目錄的 `output.log`。單書除錯可加 `--log DEBUG`。需要自動化統計時，單獨呼叫 `main.py` 可將環境變數 `E2AB_BATCH_REPORT` 指向獨立、可寫的 JSON 檔案。轉換流程結束時會寫入 `counts` 和 `error`。計數鍵包含 `generated`、`reused`、`summary_generated` 和 `summary_reused`，缺少的鍵以 0 處理。參數解析失敗時可能沒有報告，請先檢查結束碼。

## 測試與實書比對

執行 `uv run python -m pytest -q` 可用暫存 EPUB、TXT 和音檔測試解析、章節修復及排程。測試模擬 Edge TTS 和摘要服務。

修改解析規則前，用 [tests/regression.py](tests/regression.py) 建立一次基準。修改後執行第二行，逐章檢查標題、正文與註腳統計差異。將 `books` 換成 EPUB 書庫路徑。

```powershell
uv run python tests/regression.py "books" --update
uv run python tests/regression.py "books"
```

`--update` 會覆寫基準。預設的 `tests/.local/baseline.json` 含書名與全文，Git 已忽略此目錄。可用 `--baseline` 指定其他檔案。此比對工具的結束碼 0 表示相同或已建立基準，1 表示有差異，2 表示參數或 EPUB 解析錯誤。

本專案源自 [p0n1/epub_to_audiobook](https://github.com/p0n1/epub_to_audiobook)，採用 MIT 授權。
