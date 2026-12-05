CREATE TABLE pitlab.disclosure_observation (
    occurrence_id uuid PRIMARY KEY,
    dataset text NOT NULL CHECK (dataset = 'TWSE-18415'),
    digest text NOT NULL REFERENCES pitlab.source_artifact,
    source_scope text NOT NULL CHECK (source_scope IN ('SYNTHETIC', 'TWSE_REPORTED')),
    parser_version text NOT NULL CHECK (parser_version = 'twse-disclosure-csv-v1'),
    source_locator text NOT NULL CHECK (length(source_locator) BETWEEN 1 AND 2048),
    observed_at timestamptz CHECK (isfinite(observed_at)),
    observation_ref text CHECK (length(observation_ref) BETWEEN 1 AND 2048),
    acquisition_verified boolean NOT NULL,
    rights_ref text CHECK (length(rights_ref) BETWEEN 1 AND 2048),
    rights_state text GENERATED ALWAYS AS (
        CASE source_scope WHEN 'SYNTHETIC' THEN 'SYNTHETIC_FIXTURE'
                          ELSE 'LICENSE_EVIDENCE_RECORDED' END
    ) STORED,
    ingest_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(ingest_at)),
    row_count integer NOT NULL CHECK (row_count BETWEEN 0 AND 2000),
    CHECK (observed_at IS NULL OR observation_ref IS NOT NULL),
    CHECK (NOT acquisition_verified OR observation_ref IS NOT NULL),
    CHECK (row_count > 0 OR acquisition_verified),
    CHECK (
        (source_scope = 'SYNTHETIC' AND rights_ref IS NULL)
        OR (source_scope = 'TWSE_REPORTED' AND rights_ref IS NOT NULL AND observation_ref IS NOT NULL
            AND source_locator = 'https://mopsfin.twse.com.tw/opendata/t187ap04_L.csv')
    )
);

CREATE TABLE pitlab.disclosure_row (
    occurrence_id uuid NOT NULL REFERENCES pitlab.disclosure_observation,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 2000),
    first_line integer NOT NULL CHECK (first_line >= 2),
    last_line integer NOT NULL CHECK (last_line >= first_line),
    raw_fields text[] NOT NULL CHECK (
        array_ndims(raw_fields) = 1 AND array_lower(raw_fields, 1) = 1
        AND cardinality(raw_fields) = 9 AND array_position(raw_fields, NULL) IS NULL
    ),
    report_date date,
    report_date_status text NOT NULL,
    reported_date date,
    reported_date_status text NOT NULL,
    reported_time time without time zone,
    reported_time_status text NOT NULL,
    event_date date,
    event_date_status text NOT NULL,
    PRIMARY KEY (occurrence_id, ordinal),
    CHECK (
        (report_date_status = 'INTERPRETED' AND report_date IS NOT NULL)
        OR (report_date_status IN ('MISSING', 'INVALID', 'UNRESOLVED') AND report_date IS NULL)
    ),
    CHECK (
        (reported_date_status = 'INTERPRETED' AND reported_date IS NOT NULL)
        OR (reported_date_status IN ('MISSING', 'INVALID', 'UNRESOLVED') AND reported_date IS NULL)
    ),
    CHECK (
        (reported_time_status = 'INTERPRETED' AND reported_time IS NOT NULL)
        OR (reported_time_status IN ('MISSING', 'INVALID', 'UNRESOLVED') AND reported_time IS NULL)
    ),
    CHECK (
        (event_date_status = 'INTERPRETED' AND event_date IS NOT NULL)
        OR (event_date_status IN ('MISSING', 'INVALID', 'UNRESOLVED') AND event_date IS NULL)
    )
);

REVOKE ALL ON pitlab.disclosure_observation, pitlab.disclosure_row FROM PUBLIC;
ALTER TABLE pitlab.schema_version DROP CONSTRAINT schema_version_version_check;
UPDATE pitlab.schema_version SET version = 2 WHERE version = 1;
ALTER TABLE pitlab.schema_version ADD CONSTRAINT schema_version_version_check CHECK (version = 2);
