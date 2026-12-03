-- marktplaats-monitor 2.0 schema.
--
-- Conventions: timestamps are INTEGER epoch seconds (offeredSince windows are kept in
-- milliseconds, as Marktplaats takes them, and say so in their name); money is INTEGER
-- cents; booleans are INTEGER 0/1 with a CHECK; Marktplaats ids are TEXT ('m2472871848').
-- A listing's identity is its dedup key, 'nl:<id>' or 'be:<id>': 2dehands and 2ememain
-- are one Belgian index, so the same ad on both is one ad.
-- No triggers and no views: every statement that touches these tables lives in db/.

-- --- Searches -----------------------------------------------------------------------

CREATE TABLE searches (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    site TEXT NOT NULL CHECK (site IN ('nl', 'be-nl', 'be-fr')),
    -- The link it came from, to open it on the site.
    source_url TEXT NOT NULL,
    -- The SearchSpec as JSON, and the same in canonical form: searches with equal keys
    -- fetch the same results, so one request serves them all, and adding a second one is
    -- refused unless it is a deliberate duplicate.
    spec_json TEXT NOT NULL,
    spec_key TEXT NOT NULL,
    interval_s INTEGER NOT NULL DEFAULT 5 CHECK (interval_s >= 2),
    paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),
    -- Why the app paused it by itself (Marktplaats refused the search), for the dashboard.
    paused_reason TEXT,
    -- rules.SearchFilters as JSON: a new filter is a new field, not a table rebuild.
    filters_json TEXT NOT NULL DEFAULT '{}',
    color TEXT,
    notes TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]',
    ai_wish TEXT,
    ai_mode TEXT NOT NULL DEFAULT 'off' CHECK (ai_mode IN ('off', 'annotate', 'gate')),
    ai_photos INTEGER NOT NULL DEFAULT 0 CHECK (ai_photos IN (0, 1)),
    first_run_sample INTEGER NOT NULL DEFAULT 0 CHECK (first_run_sample IN (0, 1)),
    -- 1: every active destination, including ones added later. 0: only the ones in
    -- search_destinations, which may be none. An empty list used to mean "everywhere".
    route_all INTEGER NOT NULL DEFAULT 1 CHECK (route_all IN (0, 1)),
    -- Announce nothing until then (a mute button on an alert).
    muted_until INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE INDEX idx_searches_spec_key ON searches (spec_key);

CREATE TABLE search_state (
    search_id INTEGER PRIMARY KEY REFERENCES searches (id) ON DELETE CASCADE,
    last_check_at INTEGER,
    -- NULL until a check has completed: that is what makes the first check silent.
    last_success_at INTEGER,
    last_error TEXT,
    -- network, blocked, rate_limited, invalid, api_changed, malformed, crashed
    last_error_kind TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    backoff_until INTEGER,
    -- The offeredSince bound of the last successful request, epoch milliseconds.
    last_window_from_ms INTEGER,
    -- When a check last turned up a listing this search had not seen.
    last_new_at INTEGER,
    checks_total INTEGER NOT NULL DEFAULT 0,
    listings_seen_total INTEGER NOT NULL DEFAULT 0,
    blocks INTEGER NOT NULL DEFAULT 0,
    rate_limits INTEGER NOT NULL DEFAULT 0,
    -- Typical prices only count listings seen after this: changing what a search fetches
    -- starts its price history again.
    history_from INTEGER NOT NULL DEFAULT 0,
    -- Seconds between checks as actually scheduled: longer than interval_s when the
    -- searches together would ask more of a site than the request budget allows.
    effective_interval_s REAL
);

-- --- Destinations and routing -------------------------------------------------------

CREATE TABLE destinations (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('telegram', 'discord', 'ntfy', 'webhook', 'apprise', 'rss')),
    name TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    notify_status INTEGER NOT NULL DEFAULT 0 CHECK (notify_status IN (0, 1)),
    failure_count INTEGER NOT NULL DEFAULT 0,
    deactivated_reason TEXT,
    paused_until INTEGER,
    paused_reason TEXT,
    -- When an alert or a test last got through, for "Laatst gelukt" on the Meldingen page.
    last_success_at INTEGER,
    created_at INTEGER NOT NULL
);

CREATE TABLE search_destinations (
    search_id INTEGER NOT NULL REFERENCES searches (id) ON DELETE CASCADE,
    destination_id INTEGER NOT NULL REFERENCES destinations (id) ON DELETE CASCADE,
    PRIMARY KEY (search_id, destination_id)
);
CREATE INDEX idx_search_destinations_destination ON search_destinations (destination_id);

-- --- Listings -----------------------------------------------------------------------

-- Listings someone was told about (or is watching): what an alert, the feed and an export
-- render from. Listings a search only recorded as seen live in search_listings alone.
CREATE TABLE listings (
    dedup_key TEXT PRIMARY KEY,
    site TEXT NOT NULL CHECK (site IN ('nl', 'be-nl', 'be-fr')),
    item_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    description TEXT,
    price_cents INTEGER,
    price_type TEXT NOT NULL DEFAULT 'UNKNOWN',
    l1_category_id INTEGER,
    category_id INTEGER,
    city TEXT,
    country_code TEXT,
    latitude REAL,
    longitude REAL,
    date_label TEXT,
    seller_id INTEGER,
    seller_name TEXT,
    seller_verified INTEGER NOT NULL DEFAULT 0 CHECK (seller_verified IN (0, 1)),
    seller_business INTEGER NOT NULL DEFAULT 0 CHECK (seller_business IN (0, 1)),
    photo_urls_json TEXT NOT NULL DEFAULT '[]',
    attributes_json TEXT NOT NULL DEFAULT '{}',
    condition TEXT,
    delivery TEXT,
    promoted INTEGER NOT NULL DEFAULT 0 CHECK (promoted IN (0, 1)),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved IN (0, 1)),
    traits_json TEXT NOT NULL DEFAULT '[]',
    raw_json TEXT,
    -- From the listing's own page, when something needed it.
    posted_at INTEGER,
    seller_since INTEGER,
    bid_count INTEGER,
    highest_bid_cents INTEGER,
    -- The followed seller watch that turned it up, if that is how it was found.
    watch_id INTEGER REFERENCES watches (id) ON DELETE SET NULL,
    first_seen_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    -- The live feed's cursor: rises with every new listing and is never reused.
    seq INTEGER NOT NULL UNIQUE
);
CREATE INDEX idx_listings_first_seen ON listings (first_seen_at);
CREATE INDEX idx_listings_seller ON listings (seller_id);

-- Every price a listing was seen at, so an alert can say what it used to cost.
CREATE TABLE listing_prices (
    dedup_key TEXT NOT NULL REFERENCES listings (dedup_key) ON DELETE CASCADE,
    price_cents INTEGER,
    price_type TEXT NOT NULL,
    seen_at INTEGER NOT NULL
);
CREATE INDEX idx_listing_prices_key ON listing_prices (dedup_key, seen_at);

-- What each search decided about each listing it saw: its seen-set (a listing it has
-- decided about is never judged again) and its history (typical price, stats, feed).
-- No foreign key to listings: most rows are listings nobody was told about.
CREATE TABLE search_listings (
    search_id INTEGER NOT NULL REFERENCES searches (id) ON DELETE CASCADE,
    dedup_key TEXT NOT NULL,
    -- seeded: on the first check, recorded silently. sent: alerted (or queued). skipped:
    -- turned down, see rejections. quiet: matched during quiet hours, waiting for the
    -- morning summary. summarized: included in one.
    verdict TEXT NOT NULL CHECK (verdict IN ('seeded', 'sent', 'skipped', 'quiet', 'summarized')),
    reason TEXT,
    price_cents INTEGER,
    price_type TEXT NOT NULL DEFAULT 'UNKNOWN',
    -- Relative to this search's postcode: the same ad is a different distance from each.
    distance_m INTEGER,
    -- The search's typical price when this was judged, for the deal badge.
    typical_price_cents INTEGER,
    -- pending, done, failed: where the AI verdict for this listing stands.
    ai_state TEXT CHECK (ai_state IN ('pending', 'done', 'failed')),
    ai_verdict_id INTEGER REFERENCES ai_verdicts (id) ON DELETE SET NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (search_id, dedup_key)
);
CREATE INDEX idx_search_listings_key ON search_listings (dedup_key);
CREATE INDEX idx_search_listings_created ON search_listings (search_id, created_at);

CREATE TABLE ai_verdicts (
    id INTEGER PRIMARY KEY,
    dedup_key TEXT NOT NULL REFERENCES listings (dedup_key) ON DELETE CASCADE,
    -- rules.SearchDraft.wish_hash: the question asked.
    wish_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    decision TEXT NOT NULL,
    verdict_json TEXT NOT NULL,
    cost_usd REAL,
    created_at INTEGER NOT NULL,
    UNIQUE (dedup_key, wish_hash, model)
);
CREATE INDEX idx_ai_verdicts_created ON ai_verdicts (created_at);

-- What the AI cost, booked per answer as it arrives, including answers that ended in an
-- error: the daily budget sums this. A verdict's own cost_usd is for showing.
CREATE TABLE ai_spend (
    id INTEGER PRIMARY KEY,
    cost_usd REAL NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX idx_ai_spend_created ON ai_spend (created_at);

-- "Not sent, and why", newest per search; capped per search by housekeeping.
CREATE TABLE rejections (
    id INTEGER PRIMARY KEY,
    search_id INTEGER NOT NULL REFERENCES searches (id) ON DELETE CASCADE,
    dedup_key TEXT NOT NULL,
    -- A code (engine.judge.Reason) and its values as JSON, so the dashboard can say it in
    -- the reader's language.
    reason TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    title TEXT,
    price_cents INTEGER,
    price_type TEXT,
    photo_url TEXT,
    url TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE (search_id, dedup_key)
);
CREATE INDEX idx_rejections_search ON rejections (search_id, created_at);

CREATE TABLE listing_marks (
    dedup_key TEXT NOT NULL REFERENCES listings (dedup_key) ON DELETE CASCADE,
    mark TEXT NOT NULL CHECK (mark IN ('saved', 'hidden', 'seen')),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (dedup_key, mark)
);

CREATE TABLE blocked_sellers (
    -- 'nl' or 'be': seller ids are per index, like listing ids.
    market TEXT NOT NULL CHECK (market IN ('nl', 'be')),
    seller_id INTEGER NOT NULL,
    name TEXT,
    reason TEXT,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (market, seller_id)
);

-- --- Watches ------------------------------------------------------------------------

CREATE TABLE watches (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('listing', 'seller')),
    site TEXT NOT NULL CHECK (site IN ('nl', 'be-nl', 'be-fr')),
    -- 'nl' or 'be', so the same target watched through 2dehands and 2ememain is one watch.
    market TEXT NOT NULL CHECK (market IN ('nl', 'be')),
    -- An item id ('m123') or a seller id ('456').
    target_id TEXT NOT NULL,
    label TEXT NOT NULL,
    last_price_cents INTEGER,
    last_price_type TEXT,
    -- active, reserved, gone
    last_status TEXT,
    last_checked_at INTEGER,
    next_check_at INTEGER NOT NULL,
    last_error TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    route_all INTEGER NOT NULL DEFAULT 1 CHECK (route_all IN (0, 1)),
    created_at INTEGER NOT NULL,
    UNIQUE (kind, market, target_id)
);
CREATE INDEX idx_watches_due ON watches (active, next_check_at);

CREATE TABLE watch_destinations (
    watch_id INTEGER NOT NULL REFERENCES watches (id) ON DELETE CASCADE,
    destination_id INTEGER NOT NULL REFERENCES destinations (id) ON DELETE CASCADE,
    PRIMARY KEY (watch_id, destination_id)
);

-- A followed seller's listings already seen, so each is announced once.
CREATE TABLE watch_seen (
    watch_id INTEGER NOT NULL REFERENCES watches (id) ON DELETE CASCADE,
    item_id TEXT NOT NULL,
    seen_at INTEGER NOT NULL,
    PRIMARY KEY (watch_id, item_id)
);

-- --- Delivery -----------------------------------------------------------------------

-- Written in the same transaction as the find, so a crash never loses or repeats an alert.
CREATE TABLE outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN (
        'listing', 'ai_update', 'price_drop', 'reserved', 'unreserved', 'gone',
        'seller_upload', 'summary'
    )),
    -- NULL only for a summary, which is about several listings (see payload_json).
    dedup_key TEXT REFERENCES listings (dedup_key) ON DELETE CASCADE,
    search_id INTEGER REFERENCES searches (id) ON DELETE SET NULL,
    watch_id INTEGER REFERENCES watches (id) ON DELETE SET NULL,
    destination_id INTEGER NOT NULL REFERENCES destinations (id) ON DELETE CASCADE,
    -- An ai_update edits the alert it points at.
    reply_to INTEGER REFERENCES outbox (id) ON DELETE SET NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    silent INTEGER NOT NULL DEFAULT 0 CHECK (silent IN (0, 1)),
    -- Held for the end of quiet hours; expiry counts from then.
    held_until INTEGER,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    lease_expires_at INTEGER,
    last_error TEXT,
    -- The destination's own id for the message (a Telegram message id, a Discord message
    -- id), so an AI verdict can be added to it afterwards.
    sent_ref TEXT,
    created_at INTEGER NOT NULL,
    sent_at INTEGER
);
CREATE UNIQUE INDEX idx_outbox_once ON outbox (dedup_key, destination_id) WHERE kind = 'listing';
CREATE UNIQUE INDEX idx_outbox_ai_once ON outbox (reply_to) WHERE kind = 'ai_update';
CREATE INDEX idx_outbox_claim ON outbox (destination_id, status, next_attempt_at);
CREATE INDEX idx_outbox_status ON outbox (status, next_attempt_at);
CREATE INDEX idx_outbox_search ON outbox (search_id);
CREATE INDEX idx_outbox_key ON outbox (dedup_key);

CREATE TABLE status_notices (
    id INTEGER PRIMARY KEY,
    destination_id INTEGER NOT NULL REFERENCES destinations (id) ON DELETE CASCADE,
    message TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL,
    last_error TEXT,
    created_at INTEGER NOT NULL
);
CREATE INDEX idx_status_notices_due ON status_notices (next_attempt_at);

-- --- Settings, state and sessions ---------------------------------------------------

-- Preferences people change from the dashboard: db.settings.AppSettings, one row per
-- field, the value as JSON.
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

-- The app's own bookkeeping: heartbeat, update and telemetry state, the Telegram token.
CREATE TABLE state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE web_sessions (
    -- sha256 of the cookie value: a copy of the database does not log anyone in.
    token_hash TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX idx_web_sessions_expires ON web_sessions (expires_at);

-- --- Statistics ---------------------------------------------------------------------

-- Per search per UTC day, counted as it happens: the outbox and search_listings are
-- pruned, and the stats page should still show last quarter.
CREATE TABLE search_daily (
    day TEXT NOT NULL,
    search_id INTEGER NOT NULL REFERENCES searches (id) ON DELETE CASCADE,
    checks INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    new_listings INTEGER NOT NULL DEFAULT 0,
    matches INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, search_id)
);
