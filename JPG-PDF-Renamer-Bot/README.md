# 🧰 JPG → PDF + Merge PDFs + File Renamer Telegram Bot

One Telegram bot with a small PDF/file tools suite:

- **JPG → PDF:** collect photos over multiple batches, keep appending until **Finish & Create PDF** is pressed, then create one ordered PDF.
- **Merge PDFs:** send multiple PDF files, then merge them into one combined PDF in the order you sent them.
- **File Renamer:** receive a document/media file, ask for a new filename, preview it, then deliver the renamed copy.

Built for Railway using Python, Telethon/MTProto, Pillow, pypdf, and a **plain JSON file store**. It uses **no database, no SQLite, and no external database service**.

## Features

- Modern inline menus, PDF-job dashboard, and merge dashboard.
- Handles batches of 100 photos per send/forward (or whatever batch size Telegram allows) and adds them to the same active job.
- Supports up to `MAX_IMAGES_PER_PDF` images per job (default 2,000), subject to Telegram and hosting limits.
- Preserves order by Telegram message ID, not the order in which downloads finish.
- JPG/JPEG, PNG, WEBP, GIF, BMP, TIFF and image formats Pillow can decode.
- A4 PDF page layout with image orientation correction; animated images use their first frame.
- **Merge PDFs:** combine up to `MAX_PDFS_PER_MERGE` PDFs (default 100) into one PDF, keeping pages and sizes exactly as the sources, in send order.
- Each PDF is validated on download (signature + real page count); corrupt or password-protected PDFs are skipped with a clear reason.
- Merge progress dashboard with page counts, view-list, remove-last-PDF, retry and cancel options.
- JSON metadata saved atomically to `/data/state.json`; input files are stored in per-job folders on the same persistent volume.
- **Instant button responses:** every button press is acknowledged before any slow work, so the Telegram loading spinner never hangs (even during downloads/uploads).
- **Live progress cards** with percent + progress bar for every upload; collection counters update continuously without edit-flooding Telegram (updates are auto-coalesced).
- Progress messages for collection and upload; remove-last-photo, cancel and retry options.
- File rename with safe filename validation, extension preservation, confirmation and duplicate-name protection.
- User usage counts (including merges and merged pages) and admin statistics stored in the JSON state file.
- Temporary files are cleaned after successful delivery or cancellation; expired merge sessions are removed by scheduled cleanup.
- Secrets and session files are excluded by `.gitignore`.

## File tree

```text
JPG-PDF-Renamer-Bot/
├── app.py
├── config.py
├── requirements.txt
├── Procfile
├── railpack.json
├── .python-version
├── .env.example
├── .gitignore
├── README.md
├── TEST-REPORT.md
├── handlers/
│   ├── start.py
│   ├── media_handler.py
│   ├── pdf_handler.py
│   ├── merge_handler.py
│   ├── rename_handler.py
│   └── callback_handler.py
├── keyboards/
│   └── menus.py
├── services/
│   ├── file_state.py       # Plain JSON state; no DB
│   ├── file_validation.py
│   ├── pdf_service.py      # Images → PDF (Pillow)
│   ├── pdf_merge_service.py # PDF merge + validation (pypdf)
│   ├── cleanup.py
│   └── ui.py
└── tests/
    ├── test_file_validation.py
    ├── test_pdf_service.py
    ├── test_pdf_merge_service.py
    └── test_file_state.py
```

## How batch collection works

1. Open the bot in a private chat and send `/start`.
2. Tap **JPG → PDF** to create or resume the active job.
3. Send/forward photos in any number of batches. Example: 100 + 100 + 100 + 100 + 100. The bot adds each new photo to the same job and shows the updated count.
4. Wait until the last batch is fully delivered to the bot, then tap **Finish & Create PDF**.
5. The bot validates each image, creates one PDF in message order, uploads the document, and cleans the temporary inputs after successful delivery.

If you press Finish before a batch finishes arriving, those not-yet-delivered photos cannot be included.

## How Merge PDFs works

1. Open the bot in a private chat and send `/start`.
2. Tap **Merge PDFs** to open the merge dashboard.
3. Send the PDF files one by one, or forward them in batches. The bot downloads and validates each PDF (signature + page count) and keeps them in Telegram message order.
4. Tap **Merge & Send** after the last PDF. The bot joins every page in send order into one PDF and uploads it as a document.
5. Temporary PDFs are removed after successful delivery; **Remove Last PDF**, **Cancel Merge**, and **Retry Merge** handle mistakes and failures.

Notes:

- Password-protected PDFs cannot be merged — send an unlocked copy.
- **Finish & Create PDF** (photos) and **Merge & Send** (PDFs) are separate tools; starting one does not disturb the other, and `/cancel` cancels the active rename/collect/merge flow.
- The output file is named `Merged-N-PDFs.pdf`, where N is the number of source PDFs.

## Telegram credentials

- `API_ID` and `API_HASH`: obtain from [my.telegram.org](https://my.telegram.org).
- `BOT_TOKEN`: create/get it from [@BotFather](https://t.me/BotFather).
- `ADMIN_IDS`: numeric Telegram user ID(s); multiple IDs can be comma-separated.

All three credentials (`API_ID`, `API_HASH`, and `BOT_TOKEN`) are required. Keep them private.

## Railway deployment

1. Extract this ZIP and upload the **contents** of the project folder to the root of a new GitHub repository. Do not upload only the ZIP.
2. Connect the repository to a Railway service.
3. In Railway, attach a **Volume** mounted at `/data`.
4. Add the variables below to the Railway service.
5. Deploy; `railpack.json` specifies Python 3.12 and `python app.py` as the start command.

| Variable | Suggested value |
|---|---|
| `API_ID` | Your numeric API ID |
| `API_HASH` | Your API hash |
| `BOT_TOKEN` | BotFather token |
| `ADMIN_IDS` | Your Telegram numeric user ID |
| `DATA_DIR` | `/data` |
| `JOBS_DIR` | `/data/jobs` |
| `TEMP_DIR` | `/data/temp` |
| `STATE_PATH` | `/data/state.json` |
| `MAX_FILE_SIZE_MB` | `1945` (hard cap: 1.9 GB) |
| `MAX_OUTPUT_SIZE_MB` | `1945` (hard cap: 1.9 GB) |
| `MAX_IMAGES_PER_PDF` | `2000` |
| `MAX_PDFS_PER_MERGE` | `100` |
| `PROGRESS_UPDATE_EVERY` | `10` (legacy; collection updates are auto-coalesced now) |
| `JOB_RETENTION_DAYS` | `7` |
| `RENAME_RETENTION_HOURS` | `24` |
| `LOG_LEVEL` | `INFO` |

Do not add a `DB_PATH` variable. This version does not use a database.

### Why `/data` is important

The JSON file and active photo files live on the Railway Volume so they can survive a deployment/restart. Without a persistent volume, active batches and the Telethon session may be lost. A JSON state file is not a database, but it is still a file that must be writable and preserved. Do not run multiple replicas of this bot against the same JSON state file; this file store is designed for one worker instance.

## Run locally

```bash
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill in actual credentials in .env, then:
python app.py
```

## Tests

After dependencies are installed, run:

```bash
python -m unittest discover -s tests -v
python -m compileall -q .
```

Automated unit tests cover filename validation, PDF output, PDF merge/validation, JSON state persistence, duplicate message protection, batch ordering, merge collect/undo/recovery flows, job cancellation/recovery metadata, UI helpers (progress bars, debounced status edits), and usage counters. A live Telegram integration test requires your own credentials and a running bot; never put credentials in GitHub or share them in chat.

## Size limits and caveats

- **Hard size cap: 1.9 GB (1,945 MiB).** Each individual input file (photo, PDF, rename file) and every output PDF/document must stay ≤ 1.9 GB. Environment variables can only lower these limits, never raise them.
- The final PDF must fit `MAX_OUTPUT_SIZE_MB` and Telegram's applicable upload limit. The bot does not split an oversized PDF automatically.
- A merged PDF must also fit `MAX_OUTPUT_SIZE_MB`; the bot refuses a merge up front when the combined PDF size would exceed the limit — remove some PDFs and retry.
- 500+ images are collected in batches, but all input images and the output PDF need enough disk space during conversion.
- Merging keeps each page exactly as-is (sizes and content); password-protected PDFs are rejected before merging.
- The JSON file tracks metadata only; image/document bytes are held in ordinary files and removed after successful delivery/cancellation or scheduled cleanup.
- The bot processes files only in private chats. It does not modify the original message or file stored in Telegram; renaming sends a new copy.

## License

MIT. See `LICENSE`.
