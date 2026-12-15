-- AgentWiKi 本地索引。对新数据库执行，应用每次连接都应启用外键。
PRAGMA foreign_keys = ON;
BEGIN;
PRAGMA user_version = 1;

CREATE TABLE cache_state (name TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;

CREATE TABLE sources (
    source_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    author TEXT,
    restrictions TEXT
) STRICT;

CREATE TABLE snapshots (
    source_id TEXT NOT NULL REFERENCES sources,
    snapshot_id TEXT NOT NULL,
    sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
    scope TEXT NOT NULL,
    path TEXT NOT NULL,
    PRIMARY KEY (source_id, snapshot_id),
    UNIQUE (source_id, sha256, scope)
) STRICT;

CREATE TABLE acquisitions (
    acquisition_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sources,
    acquired_at TEXT NOT NULL,
    locator TEXT NOT NULL,
    query TEXT,
    source_version TEXT,
    original_scope TEXT NOT NULL,
    snapshot_id TEXT,
    gap TEXT,
    CHECK (snapshot_id IS NOT NULL OR coalesce(length(trim(gap)), 0) > 0),
    FOREIGN KEY (source_id, snapshot_id) REFERENCES snapshots
) STRICT;
CREATE INDEX by_snapshot ON acquisitions(source_id, snapshot_id);

CREATE TABLE articles (
    article_id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    read_path TEXT NOT NULL UNIQUE
) STRICT;
CREATE TABLE aliases (
    article_id TEXT NOT NULL REFERENCES articles,
    alias TEXT NOT NULL,
    PRIMARY KEY(article_id, alias)
) STRICT;

-- 一次提交确认对应一份固定稿件。重建时从草稿或归档的同一份记录读取。
CREATE TABLE manuscripts (
    manuscript_id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles,
    base_seq INTEGER NOT NULL CHECK (base_seq >= 0),
    title TEXT NOT NULL,
    editor TEXT NOT NULL,
    prepared_at TEXT NOT NULL,
    purpose TEXT NOT NULL,
    digest TEXT NOT NULL CHECK (length(digest) = 64),
    UNIQUE (manuscript_id, digest),
    UNIQUE (article_id, manuscript_id, base_seq)
) STRICT;

CREATE TABLE decisions (
    manuscript_id TEXT NOT NULL REFERENCES manuscripts,
    ordinal INTEGER NOT NULL CHECK (ordinal > 0),
    acquisition_id TEXT NOT NULL REFERENCES acquisitions,
    source_location TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('keep','condense','merge','omit','add','correct','infer')),
    target TEXT,
    reason TEXT NOT NULL,
    contributor TEXT,
    PRIMARY KEY (manuscript_id, ordinal),
    CHECK ((action = 'omit' AND target IS NULL) OR
           (action <> 'omit' AND target IS NOT NULL AND length(trim(target)) > 0)),
    CHECK (action NOT IN ('add','correct','infer') OR coalesce(length(trim(contributor)),0) > 0)
) STRICT;
CREATE INDEX by_acquisition ON decisions(acquisition_id, manuscript_id);

CREATE TABLE reviews (
    review_id TEXT PRIMARY KEY,
    manuscript_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    findings TEXT NOT NULL,
    FOREIGN KEY (manuscript_id, digest) REFERENCES manuscripts(manuscript_id, digest)
) STRICT;

CREATE TABLE approvals (
    manuscript_id TEXT PRIMARY KEY,
    digest TEXT NOT NULL,
    confirmed_by TEXT NOT NULL CHECK (confirmed_by = 'owner'),
    confirmed_at TEXT NOT NULL,
    evidence TEXT NOT NULL CHECK (length(trim(evidence)) > 0),
    FOREIGN KEY (manuscript_id, digest) REFERENCES manuscripts(manuscript_id, digest)
) STRICT;

CREATE TABLE releases (
    article_id TEXT NOT NULL,
    seq INTEGER NOT NULL CHECK (seq > 0),
    base_seq INTEGER GENERATED ALWAYS AS (seq - 1) STORED,
    version TEXT GENERATED ALWAYS AS (
        printf('v%d.%d.%d', seq / 100, seq / 10 % 10, seq % 10)
    ) STORED,
    manuscript_id TEXT NOT NULL UNIQUE REFERENCES approvals,
    released_at TEXT NOT NULL,
    git_commit TEXT NOT NULL CHECK (length(git_commit) IN (40,64) AND git_commit NOT GLOB '*[^0-9a-f]*'),
    git_path TEXT NOT NULL,
    PRIMARY KEY(article_id, seq),
    FOREIGN KEY (article_id, manuscript_id, base_seq)
        REFERENCES manuscripts(article_id, manuscript_id, base_seq)
) STRICT;

-- 重建时按文章、发布次序依次载入。
CREATE TRIGGER consecutive_release BEFORE INSERT ON releases
WHEN NEW.seq <> 1 + coalesce((SELECT max(seq) FROM releases WHERE article_id = NEW.article_id), 0)
     OR NOT EXISTS (SELECT 1 FROM decisions WHERE manuscript_id = NEW.manuscript_id)
BEGIN
    SELECT RAISE(ABORT, 'missing previous release or decisions');
END;

CREATE TABLE events (
    article_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_no INTEGER NOT NULL CHECK(event_no > 0),
    kind TEXT NOT NULL CHECK(kind IN ('partial','invalid','archive')),
    affected TEXT NOT NULL,
    reason TEXT NOT NULL,
    evidence TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    read_digest TEXT,
    CHECK ((kind = 'partial' AND read_digest IS NOT NULL AND length(read_digest) = 64)
        OR (kind <> 'partial' AND read_digest IS NULL)),
    PRIMARY KEY (article_id, seq, event_no),
    FOREIGN KEY (article_id, seq) REFERENCES releases
) STRICT;

CREATE TRIGGER consecutive_event BEFORE INSERT ON events
WHEN NEW.event_no <> 1 + coalesce((SELECT max(event_no) FROM events
     WHERE article_id = NEW.article_id AND seq = NEW.seq), 0)
BEGIN
    SELECT RAISE(ABORT, 'missing previous event');
END;

-- 仅缓存已核对过的阅读正文。事件变化后旧缓存自动退出查询。
CREATE TABLE reading (
    article_id TEXT PRIMARY KEY,
    seq INTEGER NOT NULL,
    event_no INTEGER NOT NULL CHECK(event_no >= 0),
    digest TEXT NOT NULL CHECK(length(digest) = 64),
    body TEXT NOT NULL,
    FOREIGN KEY (article_id, seq) REFERENCES releases
) STRICT;

CREATE VIEW current_articles AS
SELECT a.article_id, a.topic, a.read_path, m.title, c.body
FROM articles a
JOIN reading c ON c.article_id = a.article_id
JOIN releases r ON r.article_id = a.article_id AND r.seq = c.seq
JOIN manuscripts m ON m.manuscript_id = r.manuscript_id
LEFT JOIN events e ON e.article_id = r.article_id AND e.seq = r.seq AND e.event_no = c.event_no
WHERE r.seq = (SELECT max(seq) FROM releases WHERE article_id = a.article_id)
  AND c.digest = coalesce(e.read_digest, m.digest)
  AND c.event_no = coalesce((SELECT max(event_no) FROM events
      WHERE article_id = a.article_id AND seq = r.seq), 0)
  AND NOT EXISTS (SELECT 1 FROM events WHERE article_id = a.article_id
      AND seq = r.seq AND kind IN ('invalid','archive'));

-- 审核使用。保留删减理由，通过 action 区分证据和未采用内容。
CREATE VIEW trace AS
SELECT m.article_id, m.manuscript_id, r.seq, r.version, d.ordinal, d.action,
       d.target, d.reason, d.source_location, g.acquisition_id,
       g.source_id, g.snapshot_id, g.locator, g.gap
FROM decisions d
JOIN acquisitions g USING (acquisition_id)
JOIN manuscripts m USING (manuscript_id)
LEFT JOIN releases r ON r.manuscript_id = m.manuscript_id;
COMMIT;
