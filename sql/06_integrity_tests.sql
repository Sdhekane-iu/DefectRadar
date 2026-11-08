-- =====================================================================
-- DefectRadar - Milestone 2
-- 06_integrity_tests.sql : realistic invalid-data cases. Each statement
-- MUST be rejected by a constraint or trigger. Everything runs inside a
-- transaction that is rolled back, so the database is not changed.
--   psql -d defectradar -f sql/06_integrity_tests.sql
-- =====================================================================
\pset footer off
SET search_path TO dr, public;
BEGIN;

CREATE TEMP TABLE test_results (n SERIAL, test TEXT, outcome TEXT, sqlstate TEXT, message TEXT);

-- expect_error(label, sql): runs sql, records PASS if the database rejects it.
-- (calls end in \gset only to suppress their empty result rows)
CREATE FUNCTION pg_temp.expect_error(p_label TEXT, p_sql TEXT) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    BEGIN
        EXECUTE p_sql;
        INSERT INTO test_results (test, outcome) VALUES (p_label, 'FAIL - accepted');
    EXCEPTION WHEN OTHERS THEN
        INSERT INTO test_results (test, outcome, sqlstate, message)
        VALUES (p_label, 'PASS - rejected', SQLSTATE, left(SQLERRM, 95));
    END;
END $$;

-- fixtures used by the tests (rolled back at the end)
SELECT min(variant_id) AS vid FROM complaints \gset
SELECT min(odino) AS existing_odino FROM complaints \gset
INSERT INTO users (email, display_name, role) VALUES ('fixture.owner@example.com', 'Fixture Owner', 'owner');
SELECT user_id AS owner_id FROM users WHERE email = 'fixture.owner@example.com' \gset

-- ---------------- complaints (raw-data problems seen while profiling) ----------
SELECT pg_temp.expect_error('1. complaint: failure date after received date',
  format($q$INSERT INTO complaints (odino, variant_id, received_date, fail_date, complaint_source, description)
            VALUES (999000001, %s, '2025-03-01', '2025-06-01', 'IVOQ', 'test')$q$, :vid)) \gset
SELECT pg_temp.expect_error('2. complaint: vehicle speed 999 mph',
  format($q$INSERT INTO complaints (odino, variant_id, received_date, vehicle_speed, complaint_source, description)
            VALUES (999000002, %s, '2025-03-01', 999, 'IVOQ', 'test')$q$, :vid)) \gset
SELECT pg_temp.expect_error('3. complaint: unknown state code ''UN''',
  format($q$INSERT INTO complaints (odino, variant_id, received_date, consumer_state, complaint_source, description)
            VALUES (999000003, %s, '2025-03-01', 'UN', 'IVOQ', 'test')$q$, :vid)) \gset
SELECT pg_temp.expect_error('4. complaint: vehicle variant does not exist',
  $q$INSERT INTO complaints (odino, variant_id, received_date, complaint_source, description)
     VALUES (999000004, -1, '2025-03-01', 'IVOQ', 'test')$q$) \gset
SELECT pg_temp.expect_error('5. complaint: duplicate ODINO',
  format($q$INSERT INTO complaints (odino, variant_id, received_date, complaint_source, description)
            VALUES (%s, %s, '2025-03-01', 'IVOQ', 'test')$q$, :existing_odino, :vid)) \gset
SELECT pg_temp.expect_error('6. complaint: unknown complaint source code',
  format($q$INSERT INTO complaints (odino, variant_id, received_date, complaint_source, description)
            VALUES (999000006, %s, '2025-03-01', 'XXX', 'test')$q$, :vid)) \gset
SELECT pg_temp.expect_error('7. complaint: empty narrative',
  format($q$INSERT INTO complaints (odino, variant_id, received_date, complaint_source, description)
            VALUES (999000007, %s, '2025-03-01', 'IVOQ', '')$q$, :vid)) \gset
SELECT pg_temp.expect_error('8. complaint: same component listed twice',
  format($q$INSERT INTO complaint_components SELECT odino, component_id FROM complaint_components WHERE odino = %s LIMIT 1$q$, :existing_odino)) \gset

-- ---------------- vehicles, recalls, investigations ---------------------------
SELECT pg_temp.expect_error('9. variant: second "unknown year" row for one model (NULLS NOT DISTINCT)',
  $q$INSERT INTO vehicle_variants (model_id, model_year)
     SELECT model_id, NULL FROM vehicle_variants WHERE model_year IS NULL LIMIT 1$q$) \gset
SELECT pg_temp.expect_error('10. variant: model year 1890',
  $q$INSERT INTO vehicle_variants (model_id, model_year) SELECT min(model_id), 1890 FROM models$q$) \gset
SELECT pg_temp.expect_error('11. recall: malformed campaign number',
  $q$INSERT INTO recalls (campaign_no, manufacturer_id, report_received_date)
     SELECT 'RECALL-1', min(manufacturer_id), DATE '2025-01-01' FROM manufacturers$q$) \gset
SELECT pg_temp.expect_error('12. recall: manufacturing end before begin',
  $q$INSERT INTO recalls (campaign_no, manufacturer_id, report_received_date, mfg_begin_date, mfg_end_date)
     SELECT '99V999999', min(manufacturer_id), DATE '2025-01-01', DATE '2024-05-01', DATE '2023-01-01' FROM manufacturers$q$) \gset
SELECT pg_temp.expect_error('13. investigation: closed before it was opened',
  $q$INSERT INTO investigations (action_no, type_code, open_date, close_date, subject)
     VALUES ('PE99001', 'PE', '2025-05-01', '2025-01-01', 'test')$q$) \gset
SELECT pg_temp.expect_error('14. investigation: prefix does not match type (EA number typed as PE)',
  $q$INSERT INTO investigations (action_no, type_code, open_date, subject)
     VALUES ('EA99001', 'PE', '2025-05-01', 'test')$q$) \gset
SELECT pg_temp.expect_error('15. delete a vehicle variant still referenced by complaints',
  format($q$DELETE FROM vehicle_variants WHERE variant_id = %s$q$, :vid)) \gset

-- ---------------- application data -------------------------------------------
SELECT pg_temp.expect_error('16. user: duplicate e-mail with different case',
  $q$INSERT INTO users (email, display_name) VALUES ('FIXTURE.Owner@Example.com', 'Copy')$q$) \gset
SELECT pg_temp.expect_error('17. user: malformed e-mail',
  $q$INSERT INTO users (email, display_name) VALUES ('not-an-email', 'Bad')$q$) \gset
SELECT pg_temp.expect_error('18. user: unknown role',
  $q$INSERT INTO users (email, display_name, role) VALUES ('x1@example.com', 'X', 'superuser')$q$) \gset
SELECT pg_temp.expect_error('19. alert: window of 0 days',
  format($q$INSERT INTO alert_rules (garage_id, window_days)
            SELECT add_garage_vehicle(%s, 'FORD', 'ESCAPE', 2017::smallint, 'T19'), 0$q$, :owner_id)) \gset
SELECT pg_temp.expect_error('20. annotation by a vehicle owner (trigger: analysts/admins only)',
  format($q$INSERT INTO annotations (odino, user_id, label) VALUES (%s, %s, 'needs_review')$q$, :existing_odino, :owner_id)) \gset
SELECT pg_temp.expect_error('21. annotation with an unknown label',
  format($q$INSERT INTO annotations (odino, user_id, label)
            SELECT %s, user_id, 'looks_bad' FROM users WHERE role = 'analyst' LIMIT 1$q$, :existing_odino)) \gset
SELECT pg_temp.expect_error('22. garage: add an 11th vehicle (trigger: max 10 per user)',
  format($q$SELECT count(add_garage_vehicle(%s, 'FORD', 'ESCAPE', 2017::smallint, 'Car ' || g))
            FROM generate_series(1, 11) g$q$, :owner_id)) \gset
SELECT pg_temp.expect_error('23. garage: same nickname twice for one user',
  format($q$SELECT add_garage_vehicle(%1$s, 'FORD', 'ESCAPE', 2017::smallint, 'Dup'),
                   add_garage_vehicle(%1$s, 'FORD', 'F-150', 2018::smallint, 'Dup')$q$, :owner_id)) \gset

-- ---------------- positive control: a valid record is accepted ----------------
INSERT INTO complaints (odino, variant_id, received_date, fail_date, vehicle_speed, consumer_state,
                        complaint_source, description)
VALUES (999000099, :vid, '2025-03-01', '2025-02-20', 45, 'IN', 'IVOQ',
        'Valid test complaint: engine stalled at 45 mph.');
INSERT INTO test_results (test, outcome) VALUES ('24. positive control: valid complaint accepted',
  CASE WHEN EXISTS (SELECT 1 FROM complaints WHERE odino = 999000099) THEN 'PASS - accepted' ELSE 'FAIL' END);

SELECT n AS "#", test, outcome, sqlstate, message FROM test_results ORDER BY n;
SELECT count(*) FILTER (WHERE outcome LIKE 'PASS%') AS passed, count(*) AS total FROM test_results;

ROLLBACK;
