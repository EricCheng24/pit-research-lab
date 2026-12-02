CREATE SCHEMA pitlab;
CREATE TABLE pitlab.schema_version (
    version integer PRIMARY KEY CHECK (version = 1)
);
INSERT INTO pitlab.schema_version VALUES (1);

CREATE TABLE pitlab.source_artifact (
    digest text PRIMARY KEY CHECK (digest ~ '^[0-9a-f]{64}$'),
    raw bytea NOT NULL CHECK (octet_length(raw) BETWEEN 1 AND 8388608),
    CHECK (encode(sha256(raw), 'hex') = digest)
);

CREATE TABLE pitlab.source_snapshot (
    occurrence_id uuid PRIMARY KEY,
    digest text NOT NULL REFERENCES pitlab.source_artifact,
    profile text NOT NULL CHECK (profile IN ('OD-01', 'OD-02')),
    source_scope text NOT NULL CHECK (source_scope IN ('SYNTHETIC', 'TWSE_REPORTED')),
    parser_version text NOT NULL DEFAULT 'twse-csv-v1' CHECK (parser_version = 'twse-csv-v1'),
    source_locator text NOT NULL CHECK (length(source_locator) BETWEEN 1 AND 2048),
    observed_at timestamptz,
    observation_ref text CHECK (length(observation_ref) BETWEEN 1 AND 2048),
    rights_state text GENERATED ALWAYS AS (
        CASE source_scope WHEN 'SYNTHETIC' THEN 'SYNTHETIC_FIXTURE' ELSE 'UNVERIFIED' END
    ) STORED,
    ingest_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    row_count integer NOT NULL CHECK (row_count BETWEEN 1 AND 2000),
    CHECK (observed_at IS NULL OR observation_ref IS NOT NULL),
    UNIQUE (occurrence_id, profile, source_scope)
);

CREATE TABLE pitlab.reported_version (
    version_id text PRIMARY KEY CHECK (version_id ~ '^[0-9a-f]{64}$'),
    profile text NOT NULL CHECK (profile IN ('OD-01', 'OD-02')),
    source_scope text NOT NULL CHECK (source_scope IN ('SYNTHETIC', 'TWSE_REPORTED')),
    issuer_code text NOT NULL CHECK (issuer_code ~ '^([0-9]{4}|[0-9]{6})$'),
    period_start date,
    period_end date,
    period_key date GENERATED ALWAYS AS (coalesce(period_start, DATE '0001-01-01')) STORED,
    reported_amount numeric CHECK (
        reported_amount = trunc(reported_amount) AND abs(reported_amount) < 1e30
    ),
    incorporated date,
    listed date,
    attributes jsonb NOT NULL CHECK (jsonb_typeof(attributes) = 'object'),
    financial_semantics text GENERATED ALWAYS AS (
        CASE profile WHEN 'OD-02' THEN 'AS_REPORTED_UNRESOLVED' END
    ) STORED,
    amount_state text GENERATED ALWAYS AS (
        CASE WHEN profile = 'OD-01' THEN 'NOT_APPLICABLE'
             WHEN reported_amount IS NULL THEN 'MISSING' ELSE 'PRESENT' END
    ) STORED,
    currency text CHECK (currency IS NULL),
    unit text CHECK (unit IS NULL),
    multiplier numeric CHECK (multiplier IS NULL),
    reporting_scope text CHECK (reporting_scope IS NULL),
    accounting_basis text CHECK (accounting_basis IS NULL),
    normalized_amount numeric CHECK (normalized_amount IS NULL),
    CHECK (
        (profile = 'OD-01' AND period_start IS NULL AND period_end IS NULL
         AND reported_amount IS NULL AND incorporated IS NOT NULL AND listed IS NOT NULL)
        OR
        (profile = 'OD-02' AND period_start IS NOT NULL AND period_end IS NOT NULL
         AND extract(day FROM period_start) = 1
         AND period_end = (period_start + interval '1 month')::date
         AND incorporated IS NULL AND listed IS NULL AND attributes = '{}'::jsonb)
    ),
    UNIQUE (version_id, profile, source_scope, issuer_code, period_key)
);
CREATE INDEX reported_measurement ON pitlab.reported_version
    (profile, source_scope, issuer_code, period_start);

CREATE TABLE pitlab.source_row (
    occurrence_id uuid NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 2000),
    first_line integer NOT NULL CHECK (first_line >= 2),
    last_line integer NOT NULL CHECK (last_line >= first_line),
    profile text NOT NULL,
    source_scope text NOT NULL,
    issuer_code text NOT NULL,
    period_key date NOT NULL,
    version_id text NOT NULL,
    raw_fields jsonb NOT NULL CHECK (jsonb_typeof(raw_fields) = 'array'),
    report_date date NOT NULL,
    publication_at timestamptz CHECK (publication_at IS NULL),
    available_at timestamptz CHECK (available_at IS NULL),
    qualification text NOT NULL DEFAULT 'UNQUALIFIED' CHECK (qualification = 'UNQUALIFIED'),
    PRIMARY KEY (occurrence_id, ordinal),
    UNIQUE (occurrence_id, issuer_code, period_key),
    FOREIGN KEY (occurrence_id, profile, source_scope)
        REFERENCES pitlab.source_snapshot (occurrence_id, profile, source_scope),
    FOREIGN KEY (version_id, profile, source_scope, issuer_code, period_key)
        REFERENCES pitlab.reported_version (version_id, profile, source_scope, issuer_code, period_key),
    CHECK (jsonb_array_length(raw_fields) = CASE profile WHEN 'OD-01' THEN 33 ELSE 14 END)
);
