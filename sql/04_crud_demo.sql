-- =====================================================================
-- DefectRadar - Milestone 2
-- 04_crud_demo.sql : Create / Read / Update / Delete operations that the
-- application will run (garage, alerts, annotations), with before/after
-- evidence and the audit trail they produce.
--
-- Run with psql (re-runnable; uses safe demo accounts on example.com):
--   psql -d defectradar -f sql/04_crud_demo.sql
-- =====================================================================
\set ON_ERROR_STOP off
\pset footer off
SET search_path TO dr, public;
SET app.actor = 'crud_demo';

-- clean slate in case the demo was run before
DELETE FROM users WHERE email IN ('demo.owner@example.com', 'demo.analyst@example.com');
-- remember where the audit log stands so the final report shows only this run
SELECT coalesce(max(audit_id), 0) AS audit_start FROM audit_log \gset

\echo
\echo '=================== CREATE ==================='
\echo '-- C1. Sign-up: create a vehicle owner and an analyst account'
INSERT INTO users (email, display_name, role, home_state)
VALUES ('demo.owner@example.com',   'Demo Owner',   'owner',   'IN'),
       ('demo.analyst@example.com', 'Demo Analyst', 'analyst', 'IN')
RETURNING user_id, email, role, home_state, created_at::timestamp(0);

SELECT user_id AS owner_id   FROM users WHERE email = 'demo.owner@example.com'   \gset
SELECT user_id AS analyst_id FROM users WHERE email = 'demo.analyst@example.com' \gset

\echo '-- C2. Add a 2017 Ford Escape to the owner''s garage. add_garage_vehicle() looks up'
\echo '--     the vehicle and creates the garage row + 2 default alert rules in ONE transaction.'
SELECT add_garage_vehicle(:owner_id, 'ford', 'escape', 2017::smallint, 'Demo Escape', 84000) AS new_garage_id \gset
SELECT :new_garage_id AS new_garage_id;

\echo '-- C3. Invalid request: a vehicle that does not exist. The function raises an error'
\echo '--     and NOTHING is written (no orphan garage row, no orphan alerts).'
SELECT add_garage_vehicle(:owner_id, 'FORD', 'ESCAPE', 1890::smallint, 'Bad year');
SELECT count(*) AS garage_rows_for_owner FROM garage_vehicles WHERE user_id = :owner_id;

\echo '-- C4. Analyst tags a 2017 Escape complaint about loss of power for follow-up'
SELECT c.odino AS demo_odino
FROM complaints c JOIN v_vehicle v ON v.variant_id = c.variant_id
WHERE v.make = 'FORD' AND v.model = 'ESCAPE' AND v.model_year = 2017
  AND c.search_vector @@ to_tsquery('english', 'loss & power')
ORDER BY c.received_date DESC, c.odino LIMIT 1 \gset
SET app.actor = 'demo.analyst@example.com';
INSERT INTO annotations (odino, user_id, label, note)
VALUES (:demo_odino, :analyst_id, 'needs_review', 'Stalling at highway speed - compare with recent PTU recalls')
RETURNING annotation_id, odino, label, note, created_at::timestamp(0);

\echo
\echo '==================== READ ===================='
\echo '-- R1. Garage dashboard for the owner (vehicle, recent complaints, recalls, active alerts)'
SELECT nickname, make, model, model_year, complaints_last_90d, recalls_total, active_alerts
FROM v_garage_dashboard WHERE user_id = :owner_id;

\echo '-- R2. The alert rules that were created with the vehicle'
SELECT a.alert_id, coalesce(g.name, '(any component)') AS component_group,
       a.min_complaints, a.window_days, a.severe_only, a.is_active
FROM alert_rules a LEFT JOIN component_groups g ON g.group_id = a.group_id
WHERE a.garage_id = :new_garage_id ORDER BY a.alert_id;

\echo '-- R3. Vehicle page: 5 most recent severe complaints (crash / fire / injury) for this vehicle'
SELECT c.odino, c.received_date, c.crash, c.fire, c.injured,
       left(c.description, 90) || '...' AS narrative
FROM complaints c
JOIN garage_vehicles gv ON gv.variant_id = c.variant_id
WHERE gv.garage_id = :new_garage_id AND (c.crash OR c.fire OR c.injured > 0)
ORDER BY c.received_date DESC, c.odino LIMIT 5;

\echo '-- R4. Recalls that cover the garage vehicle'
SELECT DISTINCT r.campaign_no, r.report_received_date, left(r.defect_summary, 80) || '...' AS defect
FROM recall_vehicles rv
JOIN recalls r ON r.campaign_no = rv.campaign_no
JOIN garage_vehicles gv ON gv.variant_id = rv.variant_id
WHERE gv.garage_id = :new_garage_id
ORDER BY r.report_received_date DESC LIMIT 5;

\echo
\echo '=================== UPDATE ==================='
SET app.actor = 'demo.owner@example.com';
\echo '-- U1. Owner makes the general alert more sensitive: 5 -> 3 complaints, 30 -> 60 days'
\echo '-- before:'
SELECT alert_id, min_complaints, window_days FROM alert_rules
WHERE garage_id = :new_garage_id AND NOT severe_only;
UPDATE alert_rules SET min_complaints = 3, window_days = 60
WHERE garage_id = :new_garage_id AND NOT severe_only AND group_id IS NULL
RETURNING alert_id, min_complaints, window_days;

\echo '-- U2. Owner updates the odometer reading'
UPDATE garage_vehicles SET odometer = 86250 WHERE garage_id = :new_garage_id
RETURNING garage_id, nickname, odometer;

\echo '-- U3. Analyst upgrades the annotation label; trigger refreshes updated_at'
SET app.actor = 'demo.analyst@example.com';
SELECT pg_sleep(1);
UPDATE annotations SET label = 'possible_pattern',
       note = note || ' | escalated: compare with similar narratives from last 60 days'
WHERE odino = :demo_odino AND user_id = :analyst_id
RETURNING annotation_id, label, created_at::timestamp(0), updated_at::timestamp(0);

\echo '-- U4. Invalid update: a vehicle owner (not an analyst) tries to take over the annotation.'
\echo '--     Rejected by trigger trg_annotation_role.'
UPDATE annotations SET user_id = :owner_id WHERE odino = :demo_odino AND user_id = :analyst_id;

\echo
\echo '=================== DELETE ==================='
\echo '-- D1. Analyst removes the annotation'
DELETE FROM annotations WHERE odino = :demo_odino AND user_id = :analyst_id
RETURNING annotation_id, label;

\echo '-- D2. Owner removes the vehicle from the garage; its alert rules cascade-delete'
SELECT (SELECT count(*) FROM garage_vehicles WHERE garage_id = :new_garage_id) AS garage_rows_before,
       (SELECT count(*) FROM alert_rules     WHERE garage_id = :new_garage_id) AS alert_rows_before;
SET app.actor = 'demo.owner@example.com';
DELETE FROM garage_vehicles WHERE garage_id = :new_garage_id RETURNING garage_id, nickname;
SELECT (SELECT count(*) FROM garage_vehicles WHERE garage_id = :new_garage_id) AS garage_rows_after,
       (SELECT count(*) FROM alert_rules     WHERE garage_id = :new_garage_id) AS alert_rows_after;

\echo '-- D3. Invalid delete: removing a vehicle variant that complaints still reference (FK RESTRICT)'
DELETE FROM vehicle_variants WHERE variant_id = (SELECT variant_id FROM complaints WHERE odino = :demo_odino);

\echo '-- D4. Account deletion removes the demo users (and anything they still own)'
SET app.actor = 'crud_demo';
DELETE FROM users WHERE user_id IN (:owner_id, :analyst_id) RETURNING user_id, email;

\echo
\echo '================= AUDIT TRAIL ================'
\echo '-- Every change above was written to audit_log by trigger fn_audit()'
SELECT audit_id, table_name, operation, row_pk, changed_by,
       CASE WHEN operation = 'UPDATE' THEN
            (SELECT string_agg(k || ': ' || coalesce(old_row ->> k, 'null') || ' -> ' || coalesce(new_row ->> k, 'null'), '; ')
             FROM jsonb_object_keys(new_row) k
             WHERE old_row -> k IS DISTINCT FROM new_row -> k AND k <> 'updated_at')
       END AS changed_fields
FROM audit_log
WHERE audit_id > :audit_start
  AND changed_by IN ('crud_demo', 'demo.owner@example.com', 'demo.analyst@example.com')
ORDER BY audit_id;
