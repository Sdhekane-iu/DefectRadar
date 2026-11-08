-- =====================================================================
-- DefectRadar - Milestone 2
-- 03_triggers_views.sql : business-rule triggers, audit trail,
-- application functions, views and the analytics materialized view.
-- =====================================================================
SET search_path TO dr, public;

-- ---------------------------------------------------------------------
-- Audit trail: every INSERT/UPDATE/DELETE on user-editable tables.
-- The application sets  SET app.actor = '<email>'  per session/transaction.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_audit() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    pk_col TEXT := TG_ARGV[0];
    who    TEXT := coalesce(nullif(current_setting('app.actor', true), ''), session_user);
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO audit_log (table_name, operation, row_pk, old_row, new_row, changed_by)
        VALUES (TG_TABLE_NAME, TG_OP, to_jsonb(NEW) ->> pk_col, NULL, to_jsonb(NEW), who);
        RETURN NEW;
    ELSIF TG_OP = 'UPDATE' THEN
        INSERT INTO audit_log (table_name, operation, row_pk, old_row, new_row, changed_by)
        VALUES (TG_TABLE_NAME, TG_OP, to_jsonb(NEW) ->> pk_col, to_jsonb(OLD), to_jsonb(NEW), who);
        RETURN NEW;
    ELSE
        INSERT INTO audit_log (table_name, operation, row_pk, old_row, new_row, changed_by)
        VALUES (TG_TABLE_NAME, TG_OP, to_jsonb(OLD) ->> pk_col, to_jsonb(OLD), NULL, who);
        RETURN OLD;
    END IF;
END $$;

CREATE TRIGGER trg_audit_users       AFTER INSERT OR UPDATE OR DELETE ON users
    FOR EACH ROW EXECUTE FUNCTION fn_audit('user_id');
CREATE TRIGGER trg_audit_garage      AFTER INSERT OR UPDATE OR DELETE ON garage_vehicles
    FOR EACH ROW EXECUTE FUNCTION fn_audit('garage_id');
CREATE TRIGGER trg_audit_alerts      AFTER INSERT OR UPDATE OR DELETE ON alert_rules
    FOR EACH ROW EXECUTE FUNCTION fn_audit('alert_id');
CREATE TRIGGER trg_audit_annotations AFTER INSERT OR UPDATE OR DELETE ON annotations
    FOR EACH ROW EXECUTE FUNCTION fn_audit('annotation_id');

-- ---------------------------------------------------------------------
-- Keep annotations.updated_at current.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;

CREATE TRIGGER trg_annotations_touch BEFORE UPDATE ON annotations
    FOR EACH ROW EXECUTE FUNCTION fn_touch_updated_at();

-- ---------------------------------------------------------------------
-- Business rule that a CHECK constraint cannot express (needs another
-- table): only analysts and admins may annotate complaints.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_annotation_role_check() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE r TEXT;
BEGIN
    SELECT role INTO r FROM users WHERE user_id = NEW.user_id;
    IF r IS NULL OR r NOT IN ('analyst','admin') THEN
        RAISE EXCEPTION 'user % has role %, only analyst/admin may annotate complaints', NEW.user_id, r
              USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_annotation_role BEFORE INSERT OR UPDATE OF user_id ON annotations
    FOR EACH ROW EXECUTE FUNCTION fn_annotation_role_check();

-- Business rule: at most 10 vehicles per garage.
CREATE OR REPLACE FUNCTION fn_garage_limit() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM garage_vehicles WHERE user_id = NEW.user_id) >= 10 THEN
        RAISE EXCEPTION 'user % already has 10 garage vehicles', NEW.user_id
              USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_garage_limit BEFORE INSERT ON garage_vehicles
    FOR EACH ROW EXECUTE FUNCTION fn_garage_limit();

-- ---------------------------------------------------------------------
-- Application function: add a vehicle to a garage together with its
-- default alert rules in ONE transaction (all-or-nothing).
-- Looks the vehicle up by make/model/year text so the UI can pass what
-- the user typed; raises a clear error if the vehicle is unknown.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION add_garage_vehicle(
    p_user_id INTEGER, p_make TEXT, p_model TEXT, p_year SMALLINT,
    p_nickname TEXT, p_odometer INTEGER DEFAULT NULL)
RETURNS INTEGER
LANGUAGE plpgsql AS $$
DECLARE
    v_variant INTEGER;
    v_garage  INTEGER;
BEGIN
    SELECT vv.variant_id INTO v_variant
    FROM vehicle_variants vv
    JOIN models mo ON mo.model_id = vv.model_id
    JOIN makes  mk ON mk.make_id  = mo.make_id
    WHERE mk.name = upper(btrim(p_make))
      AND mo.name = upper(btrim(p_model))
      AND vv.model_year = p_year;

    IF v_variant IS NULL THEN
        RAISE EXCEPTION 'unknown vehicle: % % %', p_year, p_make, p_model
              USING ERRCODE = 'foreign_key_violation';
    END IF;

    INSERT INTO garage_vehicles (user_id, variant_id, nickname, odometer)
    VALUES (p_user_id, v_variant, p_nickname, p_odometer)
    RETURNING garage_id INTO v_garage;

    -- default alerts: any component (>=5 in 30 days) and any severe complaint (>=1 in 30 days)
    INSERT INTO alert_rules (garage_id, group_id, min_complaints, window_days, severe_only)
    VALUES (v_garage, NULL, 5, 30, FALSE),
           (v_garage, NULL, 1, 30, TRUE);

    RETURN v_garage;
END $$;

-- ---------------------------------------------------------------------
-- Readable views used by the application and the demo queries
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_vehicle AS
SELECT vv.variant_id, mf.name AS manufacturer, mk.name AS make, mo.name AS model, vv.model_year
FROM vehicle_variants vv
JOIN models mo        ON mo.model_id = vv.model_id
JOIN makes mk         ON mk.make_id = mo.make_id
JOIN manufacturers mf ON mf.manufacturer_id = mk.manufacturer_id;

CREATE OR REPLACE VIEW v_complaint_detail AS
SELECT c.odino, v.make, v.model, v.model_year, c.received_date, c.fail_date,
       g.name AS component_group, g.category AS component_category, comp.name AS component,
       c.crash, c.fire, c.injured, c.deaths, c.consumer_state, c.description
FROM complaints c
JOIN v_vehicle v              ON v.variant_id = c.variant_id
JOIN complaint_components cc  ON cc.odino = c.odino
JOIN components comp          ON comp.component_id = cc.component_id
JOIN component_groups g       ON g.group_id = comp.group_id;

-- Garage dashboard: each saved vehicle with recent complaint and recall counts.
CREATE OR REPLACE VIEW v_garage_dashboard AS
SELECT gv.garage_id, gv.user_id, u.display_name, gv.nickname,
       v.make, v.model, v.model_year,
       (SELECT count(*) FROM complaints c
         WHERE c.variant_id = gv.variant_id
           AND c.received_date >= (SELECT max(received_date) FROM complaints) - 90) AS complaints_last_90d,
       (SELECT count(DISTINCT rv.campaign_no) FROM recall_vehicles rv
         WHERE rv.variant_id = gv.variant_id) AS recalls_total,
       (SELECT count(*) FROM alert_rules a WHERE a.garage_id = gv.garage_id AND a.is_active) AS active_alerts
FROM garage_vehicles gv
JOIN users u     ON u.user_id = gv.user_id
JOIN v_vehicle v ON v.variant_id = gv.variant_id;

-- ---------------------------------------------------------------------
-- Analytics fact (star-schema style): monthly complaint counts per
-- vehicle variant x component group. Dimensions are vehicle_variants
-- (-> models -> makes) and component_groups; month is the time grain.
-- Refreshed after each data load:  REFRESH MATERIALIZED VIEW mv_monthly_complaints;
-- ---------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS mv_monthly_complaints;
CREATE MATERIALIZED VIEW mv_monthly_complaints AS
SELECT date_trunc('month', c.received_date)::date AS month,
       c.variant_id,
       comp.group_id,
       count(DISTINCT c.odino)                                         AS complaints,
       count(DISTINCT c.odino) FILTER (WHERE c.crash)                  AS crashes,
       count(DISTINCT c.odino) FILTER (WHERE c.fire)                   AS fires,
       count(DISTINCT c.odino) FILTER (WHERE c.injured > 0)            AS injury_complaints,
       count(DISTINCT c.odino) FILTER (WHERE c.deaths > 0)             AS fatal_complaints
FROM complaints c
JOIN complaint_components cc ON cc.odino = c.odino
JOIN components comp         ON comp.component_id = cc.component_id
GROUP BY 1, 2, 3;

CREATE UNIQUE INDEX ux_mv_monthly ON mv_monthly_complaints (variant_id, group_id, month);
CREATE INDEX ix_mv_monthly_group  ON mv_monthly_complaints (group_id, month);
