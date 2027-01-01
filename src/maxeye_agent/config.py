from pathlib import Path
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "sqlite:///data/maxeye_tenders.db"
    log_level: str = "INFO"
    timezone: str = "Asia/Kolkata"

    # GeM Portal Settings
    gem_enabled: bool = False
    gem_search_url: str = "https://bidplus.gem.gov.in/all-bids"
    gem_request_timeout_seconds: int = 60
    gem_max_pages: int = 5000
    gem_max_crawl_minutes: int = 210
    gem_request_delay_seconds: float = 1.0
    gem_connection_retries: int = 3
    gem_browser_fallback: bool = True
    gem_block_resources: bool = True
    gem_resume_enabled: bool = True
    gem_checkpoint_path: str = "data/crawl_checkpoint.json"
    gem_temp_db_path: str = "data/temp_collection.db"

    # Hybrid Keyword Matching Settings
    keywords_path: str = "knowledge/search_keywords.yml"
    fuzzy_match_threshold: float = 0.82
    semantic_match_enabled: bool = True
    semantic_model_name: str = "sentence-transformers/all-MiniLM-L6-v2"
    semantic_similarity_threshold: float = 0.58
    semantic_batch_size: int = 64

    # Legacy optional Gemini / Google Sheets settings
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.8-flash"
    ai_match_enabled: bool = False
    ai_match_batch_size: int = 30
    google_sheet_id: str | None = None
    google_sheet_tab: str = "Bids"
    google_service_account_json: str | None = None
    google_apps_script_url: str | None = None

    # Excel Workbook Settings
    excel_workbook_path: str = "reports/MaxEye_GeM_Tenders.xlsx"
    excel_worksheet_name: str = "Bids"

    # Logging & Scheduling Settings
    log_dir: str = "logs"
    schedule_cron_ist: str = "0 10,15 * * *"

    @property
    def effective_gem_search_url(self) -> str:
        """Use a configurable public GeM listing page on an approved GeM host."""
        configured = (self.gem_search_url or "").strip()
        parsed = urlparse(configured)
        allowed_hosts = {"bidplus.gem.gov.in", "bidplus-global.gem.gov.in"}
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in allowed_hosts:
            return "https://bidplus-global.gem.gov.in/"
        return configured

    @property
    def sqlite_path(self) -> Path:
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            raise ValueError("This initial increment supports SQLite only; configure a remote adapter in deployment phase.")
        return Path(self.database_url[len(prefix):])
