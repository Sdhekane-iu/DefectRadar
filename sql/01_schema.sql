-- =====================================================================
-- DefectRadar - Milestone 2
-- 01_schema.sql : transactional schema (3NF) with integrity constraints
-- Target: PostgreSQL 15+ (uses UNIQUE NULLS NOT DISTINCT)
-- Re-runnable: drops and recreates the dr (DefectRadar) schema.
-- =====================================================================

DROP SCHEMA IF EXISTS dr CASCADE;
CREATE SCHEMA dr;
SET search_path TO dr, public;

-- ---------------------------------------------------------------------
-- Reference data
-- ---------------------------------------------------------------------

CREATE TABLE us_states (
    state_code   CHAR(2)      PRIMARY KEY CHECK (state_code ~ '^[A-Z]{2}$'),
    state_name   VARCHAR(60)  NOT NULL UNIQUE
);

CREATE TABLE manufacturers (
    manufacturer_id  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name             VARCHAR(100) NOT NULL UNIQUE CHECK (name = upper(btrim(name)) AND name <> '')
);

CREATE TABLE makes (
    make_id          INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    manufacturer_id  INTEGER      NOT NULL REFERENCES manufacturers(manufacturer_id),
    name             VARCHAR(50)  NOT NULL UNIQUE CHECK (name = upper(btrim(name)) AND name <> '')
);

CREATE TABLE models (
    model_id   INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    make_id    INTEGER      NOT NULL REFERENCES makes(make_id),
    name       VARCHAR(256) NOT NULL CHECK (name = upper(btrim(name)) AND name <> ''),
    UNIQUE (make_id, name)
);

-- One row per model + model year. NULL model_year = "unknown" (raw value 9999).
-- NULLS NOT DISTINCT keeps a single "unknown year" variant per model.
CREATE TABLE vehicle_variants (
    variant_id  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    model_id    INTEGER  NOT NULL REFERENCES models(model_id),
    model_year  SMALLINT CHECK (model_year BETWEEN 1949 AND 2030),
    CONSTRAINT uq_variant UNIQUE NULLS NOT DISTINCT (model_id, model_year)
);

-- category merges NHTSA's near-synonym group names across files
-- (e.g. 'SERVICE BRAKES' in complaints vs 'SERVICE BRAKES, HYDRAULIC' in recalls)
-- so complaints and recalls can be matched on the same concept.
CREATE TABLE component_groups (
    group_id  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name      VARCHAR(128) NOT NULL UNIQUE,
    category  VARCHAR(64)  NOT NULL
);

-- Full hierarchical component path, e.g. 'POWER TRAIN:DRIVELINE:DRIVESHAFT'.
-- group = text before the first colon ('POWER TRAIN').
CREATE TABLE components (
    component_id  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    group_id      INTEGER      NOT NULL REFERENCES component_groups(group_id),
    name          VARCHAR(256) NOT NULL UNIQUE
);

CREATE TABLE investigation_types (
    type_code    CHAR(2)     PRIMARY KEY,
    description  VARCHAR(60) NOT NULL
);

-- ---------------------------------------------------------------------
-- Complaints (NHTSA ODI owner complaints)
-- ---------------------------------------------------------------------

CREATE TABLE complaints (
    odino               BIGINT       PRIMARY KEY,            -- NHTSA reference number
    variant_id          INTEGER      NOT NULL REFERENCES vehicle_variants(variant_id),
    received_date       DATE         NOT NULL,
    fail_date           DATE,
    crash               BOOLEAN      NOT NULL DEFAULT FALSE,
    fire                BOOLEAN      NOT NULL DEFAULT FALSE,
    injured             SMALLINT     NOT NULL DEFAULT 0 CHECK (injured BETWEEN 0 AND 99),
    deaths              SMALLINT     NOT NULL DEFAULT 0 CHECK (deaths  BETWEEN 0 AND 99),
    police_report       BOOLEAN,
    medical_attention   BOOLEAN,
    towed               BOOLEAN,
    miles               INTEGER      CHECK (miles BETWEEN 1 AND 1500000),
    vehicle_speed       SMALLINT     CHECK (vehicle_speed BETWEEN 0 AND 200),
    consumer_state      CHAR(2)      REFERENCES us_states(state_code),
    incident_state      CHAR(2)      REFERENCES us_states(state_code),
    complaint_source    VARCHAR(4)   NOT NULL CHECK (complaint_source IN
                         ('CAG','CON','DP','EVOQ','EWR','INS','IVOQ','LETR','MAVQ',
                          'MIVQ','MVOQ','RC','RP','SVOQ','VOQ')),
    description         TEXT         NOT NULL CHECK (length(description) > 0),
    search_vector       TSVECTOR     GENERATED ALWAYS AS (to_tsvector('english', description)) STORED,
    CONSTRAINT ck_fail_before_received CHECK (fail_date IS NULL OR fail_date <= received_date),
    CONSTRAINT ck_fail_date_sane       CHECK (fail_date IS NULL OR fail_date >= DATE '1949-01-01')
);

-- A complaint can name several components (raw file repeats ODINO per component).
CREATE TABLE complaint_components (
    odino         BIGINT  NOT NULL REFERENCES complaints(odino) ON DELETE CASCADE,
    component_id  INTEGER NOT NULL REFERENCES components(component_id),
    PRIMARY KEY (odino, component_id)
);

-- ---------------------------------------------------------------------
-- Recalls and investigations
-- ---------------------------------------------------------------------

CREATE TABLE recalls (
    campaign_no            VARCHAR(12)  PRIMARY KEY CHECK (campaign_no ~ '^[0-9]{2}V[0-9A-Z]{6}$'),
    manufacturer_id        INTEGER      NOT NULL REFERENCES manufacturers(manufacturer_id), -- Part 573 filer
    mfr_campaign_no        VARCHAR(20),
    report_received_date   DATE         NOT NULL,
    owner_notify_date      DATE,
    mfg_begin_date         DATE,
    mfg_end_date           DATE,
    potentially_affected   INTEGER      CHECK (potentially_affected >= 0),
    influenced_by          VARCHAR(4)   CHECK (influenced_by IN ('MFR','ODI','OVSC')),
    fmvss                  VARCHAR(3),
    defect_summary         TEXT,
    consequence_summary    TEXT,
    corrective_action      TEXT,
    notes                  TEXT,
    do_not_drive           BOOLEAN      NOT NULL DEFAULT FALSE,
    park_outside           BOOLEAN      NOT NULL DEFAULT FALSE,
    CONSTRAINT ck_mfg_window CHECK (mfg_end_date IS NULL OR mfg_begin_date IS NULL OR mfg_end_date >= mfg_begin_date)
);

-- Which vehicle variants and components each recall covers (M:N:N).
CREATE TABLE recall_vehicles (
    campaign_no   VARCHAR(12) NOT NULL REFERENCES recalls(campaign_no) ON DELETE CASCADE,
    variant_id    INTEGER     NOT NULL REFERENCES vehicle_variants(variant_id),
    component_id  INTEGER     NOT NULL REFERENCES components(component_id),
    PRIMARY KEY (campaign_no, variant_id, component_id)
);

CREATE TABLE investigations (
    action_no    VARCHAR(10)  PRIMARY KEY CHECK (action_no ~ '^[A-Z]{2}[0-9]{5}$'),
    type_code    CHAR(2)      NOT NULL REFERENCES investigation_types(type_code),
    manufacturer_id INTEGER   REFERENCES manufacturers(manufacturer_id),
    open_date    DATE         NOT NULL,
    close_date   DATE,
    subject      VARCHAR(200) NOT NULL,
    summary      TEXT,
    CONSTRAINT ck_inv_type_prefix CHECK (left(action_no, 2) = type_code),
    CONSTRAINT ck_inv_dates CHECK (close_date IS NULL OR close_date >= open_date)
);

CREATE TABLE investigation_vehicles (
    action_no     VARCHAR(10) NOT NULL REFERENCES investigations(action_no) ON DELETE CASCADE,
    variant_id    INTEGER     NOT NULL REFERENCES vehicle_variants(variant_id),
    component_id  INTEGER     NOT NULL REFERENCES components(component_id),
    PRIMARY KEY (action_no, variant_id, component_id)
);

-- One investigation can lead to several recalls (profiling showed up to 8).
CREATE TABLE investigation_recalls (
    action_no    VARCHAR(10) NOT NULL REFERENCES investigations(action_no) ON DELETE CASCADE,
    campaign_no  VARCHAR(12) NOT NULL REFERENCES recalls(campaign_no) ON DELETE CASCADE,
    PRIMARY KEY (action_no, campaign_no)
);

-- ---------------------------------------------------------------------
-- Application (user-owned) data
-- ---------------------------------------------------------------------

CREATE TABLE users (
    user_id       INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email         VARCHAR(254) NOT NULL CHECK (email ~* '^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$'),
    display_name  VARCHAR(80)  NOT NULL CHECK (btrim(display_name) <> ''),
    role          VARCHAR(10)  NOT NULL DEFAULT 'owner'
                  CHECK (role IN ('owner','buyer','analyst','admin')),
    home_state    CHAR(2)      REFERENCES us_states(state_code),
    is_synthetic  BOOLEAN      NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
);
-- Case-insensitive uniqueness of e-mail addresses.
CREATE UNIQUE INDEX uq_users_email_ci ON users (lower(email));

CREATE TABLE garage_vehicles (
    garage_id     INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id       INTEGER     NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    variant_id    INTEGER     NOT NULL REFERENCES vehicle_variants(variant_id),
    nickname      VARCHAR(40) NOT NULL CHECK (btrim(nickname) <> ''),
    purchase_date DATE        CHECK (purchase_date >= DATE '1949-01-01'),
    odometer      INTEGER     CHECK (odometer BETWEEN 0 AND 1500000),
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, nickname)
);

CREATE TABLE alert_rules (
    alert_id         INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    garage_id        INTEGER  NOT NULL REFERENCES garage_vehicles(garage_id) ON DELETE CASCADE,
    group_id         INTEGER  REFERENCES component_groups(group_id),   -- NULL = any component
    min_complaints   INTEGER  NOT NULL DEFAULT 5  CHECK (min_complaints > 0),
    window_days      INTEGER  NOT NULL DEFAULT 30 CHECK (window_days BETWEEN 7 AND 365),
    severe_only      BOOLEAN  NOT NULL DEFAULT FALSE,                    -- crash/fire/injury only
    is_active        BOOLEAN  NOT NULL DEFAULT TRUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_alert UNIQUE NULLS NOT DISTINCT (garage_id, group_id, severe_only)
);

CREATE TABLE annotations (
    annotation_id  INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    odino          BIGINT      NOT NULL REFERENCES complaints(odino) ON DELETE CASCADE,
    user_id        INTEGER     NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    label          VARCHAR(30) NOT NULL CHECK (label IN
                   ('needs_review','possible_pattern','verified_pattern','duplicate','not_safety_related')),
    note           TEXT        CHECK (note IS NULL OR length(note) <= 2000),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (odino, user_id, label)
);

CREATE TABLE audit_log (
    audit_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    table_name  TEXT        NOT NULL,
    operation   CHAR(6)     NOT NULL CHECK (operation IN ('INSERT','UPDATE','DELETE')),
    row_pk      TEXT        NOT NULL,
    old_row     JSONB,
    new_row     JSONB,
    changed_by  TEXT        NOT NULL,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Data-quality issues found while loading (kept for transparency, not silently dropped).
CREATE TABLE load_issues (
    issue_id    BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_file TEXT    NOT NULL,
    source_key  TEXT    NOT NULL,
    field_name  TEXT    NOT NULL,
    raw_value   TEXT,
    action      TEXT    NOT NULL,
    logged_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- Indexes for the planned application queries
-- ---------------------------------------------------------------------
CREATE INDEX ix_models_make              ON models (make_id);
CREATE INDEX ix_variants_model           ON vehicle_variants (model_id);
CREATE INDEX ix_components_group         ON components (group_id);
CREATE INDEX ix_groups_category          ON component_groups (category);
CREATE INDEX ix_complaints_variant_recv  ON complaints (variant_id, received_date);
CREATE INDEX ix_complaints_received      ON complaints (received_date);
CREATE INDEX ix_complaints_severe        ON complaints (variant_id) WHERE crash OR fire OR injured > 0 OR deaths > 0;
CREATE INDEX ix_complaints_fts           ON complaints USING GIN (search_vector);
CREATE INDEX ix_cc_component             ON complaint_components (component_id);
CREATE INDEX ix_rv_variant               ON recall_vehicles (variant_id, component_id);
CREATE INDEX ix_recalls_received         ON recalls (report_received_date);
CREATE INDEX ix_iv_variant               ON investigation_vehicles (variant_id);
CREATE INDEX ix_ir_campaign              ON investigation_recalls (campaign_no);
CREATE INDEX ix_garage_user              ON garage_vehicles (user_id);
CREATE INDEX ix_garage_variant           ON garage_vehicles (variant_id);
CREATE INDEX ix_alerts_garage            ON alert_rules (garage_id);
CREATE INDEX ix_annotations_odino        ON annotations (odino);
CREATE INDEX ix_annotations_user         ON annotations (user_id);
CREATE INDEX ix_audit_table_time         ON audit_log (table_name, changed_at);

-- ---------------------------------------------------------------------
-- Staging schema: cleaned-but-denormalized rows written by load_data.py
-- ---------------------------------------------------------------------
DROP SCHEMA IF EXISTS staging CASCADE;
CREATE SCHEMA staging;

CREATE TABLE staging.complaint_rows (
    odino BIGINT, mfr_name TEXT, make TEXT, model TEXT, model_year SMALLINT,
    crash BOOLEAN, fire BOOLEAN, fail_date DATE, injured SMALLINT, deaths SMALLINT,
    component TEXT, consumer_state TEXT, received_date DATE, miles INTEGER,
    description TEXT, complaint_source TEXT, police_report BOOLEAN, vehicle_speed SMALLINT,
    medical_attention BOOLEAN, towed BOOLEAN, incident_state TEXT
);

-- Recall-level attributes (one row per campaign; long texts stored once).
CREATE TABLE staging.recall_campaigns (
    campaign_no TEXT, mfr_campaign_no TEXT, filer_name TEXT, mfg_begin_date DATE,
    mfg_end_date DATE, potentially_affected INTEGER, owner_notify_date DATE,
    influenced_by TEXT, report_received_date DATE, fmvss TEXT,
    defect_summary TEXT, consequence_summary TEXT, corrective_action TEXT, notes TEXT,
    do_not_drive BOOLEAN, park_outside BOOLEAN
);

-- Recall-vehicle-component rows (one per distinct campaign x vehicle x component).
CREATE TABLE staging.recall_rows (
    campaign_no TEXT, make TEXT, model TEXT, model_year SMALLINT,
    component TEXT, vehicle_mfr_name TEXT
);

CREATE TABLE staging.investigation_actions (
    action_no TEXT, mfr_name TEXT, open_date DATE, close_date DATE,
    subject TEXT, summary TEXT
);

CREATE TABLE staging.investigation_rows (
    action_no TEXT, make TEXT, model TEXT, model_year SMALLINT, component TEXT,
    mfr_name TEXT, campaign_no TEXT
);

CREATE TABLE staging.load_issues (
    source_file TEXT, source_key TEXT, field_name TEXT, raw_value TEXT, action TEXT
);
