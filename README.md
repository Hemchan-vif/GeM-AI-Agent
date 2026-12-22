# MaxEye GeM Tender Monitoring System

Automated, incremental GeM BidPlus tender monitoring and local hybrid AI keyword matching system for MaxEye Technologies.

## Architecture Overview

1. **GeM BidPlus Collector (`src/maxeye_agent/collectors/gem.py`)**: Uses Playwright to systematically traverse publicly accessible GeM BidPlus listing pages, blocking unnecessary media/image/font assets, extracting the 5 required fields (`GeM Bid ID`, `Bid Title`, `Dept Name`, `Open Date`, `Close Date`), respecting rate limits and retries with exponential backoff, and stopping safely if CAPTCHA/access restrictions appear.
2. **Isolated Temporary Store (`src/maxeye_agent/temp_store.py`)**: Buffers extracted listings in a temporary SQLite store (`data/temp_collection.db`) with page-level checkpointing (`data/crawl_checkpoint.json`), deduplicating by `GeM Bid ID` and enabling safe resume after interruptions without risking Excel corruption. Temporary unmatched records are cleared upon completed runs.
3. **Hybrid 3-Level Keyword Matcher (`src/maxeye_agent/matching.py`)**:
   - **Level 1 (Exact)**: Case-insensitive, punctuation/whitespace-normalized, word-boundary-safe matching against `knowledge/search_keywords.yml`.
   - **Level 2 (Fuzzy)**: Abbreviation-expanded token/phrase similarity matching with generic-word filtering to prevent false positives.
   - **Level 3 (Semantic AI)**: Local `sentence-transformers` (`all-MiniLM-L6-v2` by default) cosine similarity matching with a configurable `SEMANTIC_SIMILARITY_THRESHOLD` (no mandatory paid LLM API).
4. **Strict Excel Integration (`src/maxeye_agent/excel_store.py`)**: Incrementally updates `EXCEL_WORKBOOK_PATH` (worksheet `EXCEL_WORKSHEET_NAME`) with exact columns:
   `Today Date | S.No | GeM Bid ID | Bid Title | Dept Name | Open Date | Close Date`
   Enforces `GeM Bid ID` uniqueness, in-place updates preserving original discovery date and `S.No`, discovery-date grouping separated by **exactly one blank row**, file-based write locking, and atomic temp-file replacement.
5. **Scheduling & Logging (`src/maxeye_agent/cli.py`, `.github/workflows/hourly-collection.yml`)**: Runs every 3 hours in `Asia/Kolkata` (`00:00, 03:00, 06:00, 09:00, 12:00, 15:00, 18:00, 21:00` IST) via GitHub Actions cron (`30 0,3,6,9,12,15,18,21 * * *` UTC) with concurrency locking and structured run summaries in `logs/latest_run_summary.json` and `logs/gem_monitor.log`.

## Setup

Requires Python 3.11+.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install -e ".[dev,browser,matching]"
py -m playwright install chromium
Copy-Item .env.example .env
```

Edit `.env` and set `GEM_ENABLED=true` once you have verified portal terms and configuration.

## Configuration

- **Keywords**: Edit `knowledge/search_keywords.yml`.
- **Matching thresholds**: `FUZZY_MATCH_THRESHOLD` (default `0.82`), `SEMANTIC_MATCH_ENABLED` (`true`), `SEMANTIC_MODEL_NAME` (`sentence-transformers/all-MiniLM-L6-v2`), `SEMANTIC_SIMILARITY_THRESHOLD` (`0.58`).
- **Portal**: `GEM_SEARCH_URL` (`https://bidplus-global.gem.gov.in/` or `https://bidplus.gem.gov.in/all-bids`), `GEM_MAX_PAGES` (`5000`), `GEM_REQUEST_DELAY_SECONDS` (`1.0`).
- **Excel**: `EXCEL_WORKBOOK_PATH` (`reports/MaxEye_GeM_Tenders.xlsx`), `EXCEL_WORKSHEET_NAME` (`Bids`).

## Manual Execution

```powershell
# Standard run (resumes from checkpoint if previous run was interrupted)
py -m maxeye_agent.cli --action monitor

# Fresh run (ignores any prior incomplete checkpoint)
py -m maxeye_agent.cli --action fresh-monitor
```

## Testing

```powershell
py -m pytest
```
