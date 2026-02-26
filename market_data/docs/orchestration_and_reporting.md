# Market Data Orchestration & Reporting System

**Last Updated:** February 10, 2026
**System:** QuantModels / Market Data

## 1. Overview
This module serves as the central nervous system for `QuantModels`. It is responsible for:
1.  **Ingestion:** Pulling raw data from external sources (FactSet Emails, Manual Excel Drops, APIs).
2.  **Orchestration:** Scheduling and executing tasks at specific frequencies (Hourly, Daily, Weekly, Monthly).
3.  **Reporting:** Generating intelligent, LLM-summarized intelligence reports and delivering them via Email.

---

## 2. Architecture

### A. The Orchestrator
*   **Script:** `market_data/scripts/run_all.py`
*   **Role:** The single entry point for all automation. It replaces disjointed cron jobs with a centralized logic controller.
*   **Scheduling:** Designed to be run **Hourly** via `crontab`.
*   **Logic:**
    *   **Hourly Bucket:** Runs every execution (e.g., FactSet Email Ingest).
    *   **Daily Bucket:** Runs only at **18:00 (6 PM)** local time.
    *   **Weekly Bucket:** Runs **Saturdays at 02:00**.
    *   **Monthly Bucket:** Runs **1st of Month at 04:00**.

**Command:**
```bash
python3 market_data/scripts/run_all.py
# Or force a specific bucket manually:
python3 market_data/scripts/run_all.py --force daily
```

### B. Email Ingestion (FactSet)
*   **Source:** Local **Apple Mail** App (Account: `Bocconi`).
*   **Script:** `market_data/scripts/ingest_factset_emails.py`
*   **Logic:**
    *   Connects to Mail.app via AppleScript.
    *   Scrapes emails from `FactSet_Alerts@factset.com`.
    *   Extracts tickers and metadata.
    *   Saves to **Central Repository**: `market_data/raw/news/emails/factset_alerts_master.parquet`.
*   **Integration:** `LeapFrog` reads directly from this central repository, ensuring a Single Source of Truth.

### C. OHLCV Data Pipeline
*   **Script:** `market_data/scripts/ohlcv/02b_daily_pull_ohlcv.py`
*   **Providers:**
    1.  **Tiingo** (Primary)
    2.  **Alpha Vantage** (Secondary)
    3.  **Yahoo Finance** (Tertiary / Fallback)
*   **Efficiency:** Checks local parquet files first and only fetches the missing date delta.

### D. Automated Intelligence Reporting
*   **Script:** `utilities/generate_automated_report.py`
*   **Function:** Turns raw signals into executive summaries.
*   **The "Brain":** Uses the local **Gemini CLI** (`gemini --prompt`) in headless mode.
*   **System Prompt:** `market_data/utilities/gemini_report_prompt.txt` (Editable text file defining the persona/format).
*   **Delivery:** Sends emails via **Apple Mail** using the `Gmail@365` account to `bhim.mishra365@gmail.com`.

---

## 3. Configuration

### Environment Variables (`.env`)
*   `QM_WORKERS`: Default worker count for concurrent downloads (e.g., 4).
*   `TIINGO_TOKEN`: API Token for primary data.
*   `ALPHA_VANTAGE_API_KEY`: API Token for secondary data.

### Automation (Crontab)
The system is scheduled as follows:
```bash
# Run Orchestrator every hour at minute 0
0 * * * * /path/to/python3 /path/to/QuantModels/market_data/scripts/run_all.py >> .../orchestrator.log 2>&1
```

---

## 4. Maintenance

*   **Adding New Tasks:** Open `market_data/scripts/run_all.py` and uncomment/add the script path to the appropriate frequency bucket (Daily/Weekly/etc.).
*   **Changing Report Tone:** Edit `market_data/utilities/gemini_report_prompt.txt`. No code changes required.
*   **Checking Status:** Review `market_data/logs/orchestrator.log`.
