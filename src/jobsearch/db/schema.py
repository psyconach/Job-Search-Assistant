"""SQLite schema. Timestamps are ISO 8601 strings in UTC."""

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS postings (
    id                    INTEGER PRIMARY KEY,
    source                TEXT NOT NULL,
    external_id           TEXT,
    url                   TEXT NOT NULL,
    canonical_url         TEXT NOT NULL,
    title                 TEXT NOT NULL,
    title_key             TEXT NOT NULL,
    company               TEXT NOT NULL,
    company_key           TEXT NOT NULL,
    content_key           TEXT NOT NULL,  -- sha256 of normalized company, title, description
    description           TEXT NOT NULL DEFAULT '',
    location              TEXT,
    modality              TEXT CHECK (modality IN ('remote', 'hybrid', 'onsite')),
    salary_min            INTEGER,
    salary_max            INTEGER,
    currency              TEXT,
    salary_period         TEXT CHECK (salary_period IN ('hour', 'month', 'year')),
    skills                TEXT NOT NULL DEFAULT '[]',  -- JSON array
    language              TEXT,
    published_at          TEXT,
    fetched_at            TEXT NOT NULL,
    first_seen_at         TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'new',
    times_seen            INTEGER NOT NULL DEFAULT 1,  -- fetches that returned this row
    expires_at            TEXT,  -- when the source says the job closes (JOB-028)
    possible_duplicate_of INTEGER REFERENCES postings (id) ON DELETE SET NULL,
    reposted_from         INTEGER REFERENCES postings (id) ON DELETE SET NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_postings_source_external_id
    ON postings (source, external_id) WHERE external_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_postings_source_canonical_url
    ON postings (source, canonical_url);
CREATE INDEX IF NOT EXISTS ix_postings_company_title
    ON postings (company_key, title_key);
CREATE INDEX IF NOT EXISTS ix_postings_source_content
    ON postings (source, content_key);

CREATE TABLE IF NOT EXISTS matches (
    id          INTEGER PRIMARY KEY,
    posting_id  INTEGER NOT NULL REFERENCES postings (id) ON DELETE CASCADE,
    score       REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    details     TEXT NOT NULL DEFAULT '{}',  -- JSON object
    computed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_matches_posting ON matches (posting_id);

CREATE TABLE IF NOT EXISTS applications (
    id         INTEGER PRIMARY KEY,
    posting_id INTEGER NOT NULL REFERENCES postings (id) ON DELETE CASCADE,
    applied_at TEXT NOT NULL,
    cv_path    TEXT,
    notes      TEXT
);
CREATE INDEX IF NOT EXISTS ix_applications_posting ON applications (posting_id);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY,
    posting_id  INTEGER NOT NULL REFERENCES postings (id) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (
        status IN ('new', 'discarded', 'applied', 'response', 'interview', 'rejected')
    ),
    occurred_at TEXT NOT NULL,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_posting ON events (posting_id, occurred_at);
"""

# Steps that bring an existing database from version N-1 to N.
MIGRATIONS: dict[int, str] = {
    2: "ALTER TABLE postings ADD COLUMN times_seen INTEGER NOT NULL DEFAULT 1;",
    3: "ALTER TABLE postings ADD COLUMN expires_at TEXT;",
}
