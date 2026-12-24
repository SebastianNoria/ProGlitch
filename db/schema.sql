-- Radar de Glitches MX - Esquema SQLite (100% compatible con Cloudflare D1)

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    sku TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    current_price REAL NOT NULL,
    list_price REAL,
    currency TEXT NOT NULL DEFAULT 'MXN',
    in_stock INTEGER NOT NULL DEFAULT 1,
    url TEXT NOT NULL,
    image_url TEXT,
    ean TEXT,
    specs_text TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE(store, sku)
);

CREATE INDEX IF NOT EXISTS idx_products_store_cat ON products(store, category);
CREATE INDEX IF NOT EXISTS idx_products_price ON products(current_price);
CREATE INDEX IF NOT EXISTS idx_products_ean ON products(ean);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    sku TEXT NOT NULL,
    price REAL NOT NULL,
    list_price REAL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    scraped_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_price_history_lookup ON price_history(store, sku, scraped_at DESC);

CREATE TABLE IF NOT EXISTS anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    sku TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    detected_price REAL NOT NULL,
    reference_price REAL,
    discount_pct REAL,
    math_score INTEGER NOT NULL,
    math_reasons TEXT NOT NULL,
    url TEXT NOT NULL,
    image_url TEXT,
    -- Fase 2: Filtro semántico IA + Telegram + Escudo Profeco
    ai_evaluated INTEGER NOT NULL DEFAULT 0,
    ai_is_glitch INTEGER,
    ai_confidence INTEGER,
    ai_estimated_market_price REAL,
    ai_reason TEXT,
    notified_at TEXT,
    evidence_dir TEXT,
    evidence_hash TEXT,
    detected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anomalies_dedup ON anomalies(store, sku, detected_price, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_anomalies_detected ON anomalies(detected_at DESC);

CREATE TABLE IF NOT EXISTS store_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store TEXT NOT NULL,
    platform TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    http_status INTEGER,
    ok INTEGER NOT NULL DEFAULT 0,
    items_extracted INTEGER NOT NULL DEFAULT 0,
    response_ms INTEGER,
    error_message TEXT,
    checked_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_store_health_latest ON store_health(store, checked_at DESC);

-- Fase 3: Vuelos Error Fares desde México
CREATE TABLE IF NOT EXISTS flight_deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    guid TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    summary TEXT,
    url TEXT NOT NULL,
    origin_airports TEXT,
    published_at TEXT,
    ai_is_deal INTEGER,
    ai_confidence INTEGER,
    ai_reason TEXT,
    notified_at TEXT,
    scraped_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_flight_deals_scraped ON flight_deals(scraped_at DESC);
