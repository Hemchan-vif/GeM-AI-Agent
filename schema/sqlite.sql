PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS opportunities (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_tender_id TEXT NOT NULL,
    canonical_url TEXT NOT NULL,
    title TEXT NOT NULL,
    department TEXT,
    location TEXT,
    estimated_value REAL,
    emd REAL,
    published_at TEXT,
    deadline_at TEXT,
    status TEXT,
    description TEXT,
    matched_products_json TEXT NOT NULL DEFAULT '[]',
    score REAL,
    eligibility TEXT,
    technical_gaps_json TEXT NOT NULL DEFAULT '[]',
    explanation TEXT,
    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
    mandatory_warnings_json TEXT NOT NULL DEFAULT '[]',
    ai_match_status TEXT NOT NULL DEFAULT 'pending',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    UNIQUE(source, source_tender_id)
);

CREATE INDEX IF NOT EXISTS idx_opportunities_deadline ON opportunities(deadline_at);
CREATE INDEX IF NOT EXISTS idx_opportunities_last_seen ON opportunities(last_seen_at);

CREATE TABLE IF NOT EXISTS opportunity_snapshots (
    opportunity_id TEXT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    record_json TEXT NOT NULL,
    PRIMARY KEY(opportunity_id, content_hash)
);

CREATE TABLE IF NOT EXISTS collection_runs (
    id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    sources_json TEXT NOT NULL DEFAULT '{}',
    discovered_count INTEGER NOT NULL DEFAULT 0,
    modified_count INTEGER NOT NULL DEFAULT 0,
    error_summary TEXT
);

CREATE TABLE IF NOT EXISTS email_deliveries (
    report_date TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    delivered_at TEXT,
    error_summary TEXT
);

CREATE TABLE IF NOT EXISTS tender_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opportunity_id TEXT NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
    document_url TEXT NOT NULL,
    downloaded_at TEXT,
    extracted_text TEXT,
    extraction_status TEXT NOT NULL DEFAULT 'pending',
    extraction_error TEXT,
    UNIQUE(opportunity_id, document_url)
);
