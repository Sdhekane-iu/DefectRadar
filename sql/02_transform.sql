-- =====================================================================
-- DefectRadar - Milestone 2
-- 02_transform.sql : move cleaned staging rows into the normalized model.
-- Run by scripts/load_data.py after the staging tables are filled.
-- =====================================================================
SET search_path TO dr, public;

-- ---------------------------------------------------------------------
-- 1. Static reference data
-- ---------------------------------------------------------------------
INSERT INTO us_states (state_code, state_name) VALUES
 ('AL','Alabama'),('AK','Alaska'),('AZ','Arizona'),('AR','Arkansas'),('CA','California'),
 ('CO','Colorado'),('CT','Connecticut'),('DE','Delaware'),('DC','District of Columbia'),
 ('FL','Florida'),('GA','Georgia'),('HI','Hawaii'),('ID','Idaho'),('IL','Illinois'),
 ('IN','Indiana'),('IA','Iowa'),('KS','Kansas'),('KY','Kentucky'),('LA','Louisiana'),
 ('ME','Maine'),('MD','Maryland'),('MA','Massachusetts'),('MI','Michigan'),('MN','Minnesota'),
 ('MS','Mississippi'),('MO','Missouri'),('MT','Montana'),('NE','Nebraska'),('NV','Nevada'),
 ('NH','New Hampshire'),('NJ','New Jersey'),('NM','New Mexico'),('NY','New York'),
 ('NC','North Carolina'),('ND','North Dakota'),('OH','Ohio'),('OK','Oklahoma'),('OR','Oregon'),
 ('PA','Pennsylvania'),('RI','Rhode Island'),('SC','South Carolina'),('SD','South Dakota'),
 ('TN','Tennessee'),('TX','Texas'),('UT','Utah'),('VT','Vermont'),('VA','Virginia'),
 ('WA','Washington'),('WV','West Virginia'),('WI','Wisconsin'),('WY','Wyoming'),
 ('AS','American Samoa'),('GU','Guam'),('MP','Northern Mariana Islands'),('PR','Puerto Rico'),
 ('VI','U.S. Virgin Islands'),('FM','Federated States of Micronesia'),('MH','Marshall Islands'),
 ('PW','Palau'),('AA','Armed Forces Americas'),('AE','Armed Forces Europe'),('AP','Armed Forces Pacific');

INSERT INTO investigation_types (type_code, description) VALUES
 ('PE','Preliminary Evaluation'),
 ('EA','Engineering Analysis'),
 ('DP','Defect Petition'),
 ('RQ','Recall Query'),
 ('AQ','Audit Query'),
 ('EQ','Equipment Query'),
 ('RP','Recall Petition'),
 ('IR','Information Request');

-- ---------------------------------------------------------------------
-- 2. Manufacturers (union of every source)
-- ---------------------------------------------------------------------
INSERT INTO manufacturers (name)
SELECT DISTINCT n FROM (
    SELECT mfr_name         AS n FROM staging.complaint_rows
    UNION SELECT filer_name       FROM staging.recall_campaigns
    UNION SELECT vehicle_mfr_name FROM staging.recall_rows
    UNION SELECT mfr_name         FROM staging.investigation_rows
) s
WHERE n IS NOT NULL AND n <> '';

-- ---------------------------------------------------------------------
-- 3. Makes: each make is assigned to the manufacturer that appears with it
--    most often. Complaints are trusted first, then recalls, then
--    investigations (deliberate simplification - documented in report).
-- ---------------------------------------------------------------------
WITH pairs AS (
    SELECT make, mfr_name AS mfr, 1 AS priority FROM staging.complaint_rows
    UNION ALL SELECT make, vehicle_mfr_name, 2 FROM staging.recall_rows
    UNION ALL SELECT make, mfr_name, 3 FROM staging.investigation_rows
), ranked AS (
    SELECT make, mfr, min(priority) AS priority, count(*) AS n
    FROM pairs WHERE make IS NOT NULL AND make <> '' AND mfr IS NOT NULL AND mfr <> ''
    GROUP BY make, mfr
)
INSERT INTO makes (name, manufacturer_id)
SELECT DISTINCT ON (r.make) r.make, m.manufacturer_id
FROM ranked r JOIN manufacturers m ON m.name = r.mfr
ORDER BY r.make, r.priority, r.n DESC, r.mfr;

-- ---------------------------------------------------------------------
-- 4. Models and vehicle variants (model + model year)
-- ---------------------------------------------------------------------
WITH v AS (
    SELECT make, model, model_year FROM staging.complaint_rows
    UNION SELECT make, model, model_year FROM staging.recall_rows
    UNION SELECT make, model, model_year FROM staging.investigation_rows
)
INSERT INTO models (make_id, name)
SELECT DISTINCT mk.make_id, v.model
FROM v JOIN makes mk ON mk.name = v.make
WHERE v.model IS NOT NULL AND v.model <> '';

WITH v AS (
    SELECT make, model, model_year FROM staging.complaint_rows
    UNION SELECT make, model, model_year FROM staging.recall_rows
    UNION SELECT make, model, model_year FROM staging.investigation_rows
)
INSERT INTO vehicle_variants (model_id, model_year)
SELECT DISTINCT mo.model_id, v.model_year
FROM v
JOIN makes mk  ON mk.name = v.make
JOIN models mo ON mo.make_id = mk.make_id AND mo.name = v.model;

-- Convenience lookup used for the rest of the transform.
CREATE TEMP TABLE variant_lookup AS
SELECT mk.name AS make, mo.name AS model, vv.model_year, vv.variant_id
FROM vehicle_variants vv
JOIN models mo ON mo.model_id = vv.model_id
JOIN makes  mk ON mk.make_id  = mo.make_id;
CREATE INDEX ON variant_lookup (make, model, model_year);

-- ---------------------------------------------------------------------
-- 5. Components (group = text before first colon)
-- ---------------------------------------------------------------------
CREATE TEMP TABLE all_components AS
SELECT DISTINCT c AS name, btrim(split_part(c, ':', 1)) AS group_name FROM (
    SELECT component AS c FROM staging.complaint_rows
    UNION SELECT component FROM staging.recall_rows
    UNION SELECT component FROM staging.investigation_rows
) s WHERE c IS NOT NULL AND c <> '';

INSERT INTO component_groups (name, category)
SELECT g, CASE
    WHEN g = 'ENGINE AND ENGINE COOLING'                         THEN 'ENGINE'
    WHEN g LIKE 'SERVICE BRAKES%'                                THEN 'SERVICE BRAKES'
    WHEN g LIKE 'ELECTRONIC STABILITY CONTROL%'                  THEN 'ELECTRONIC STABILITY CONTROL'
    WHEN g LIKE 'FUEL SYSTEM%' OR g = 'FUEL/PROPULSION SYSTEM'   THEN 'FUEL/PROPULSION SYSTEM'
    WHEN g LIKE 'VISIBILITY%'                                    THEN 'VISIBILITY'
    WHEN g IN ('OTHER', 'NONE', 'OTHER/I AM NOT SURE', 'UNKNOWN OR OTHER') THEN 'UNKNOWN OR OTHER'
    WHEN g IN ('CARRY HANDLE, SHELL, BASE', 'CHEST CLIP, BUCKLE, HARNESS', 'CHILD SEAT',
               'HARNESS/BUCKLE/ADJUSTER', 'INSERT, PADDING',
               'TETHER, LOWER ANCHOR (ON CAR SEAT OR VEHICLE)',
               'I SUSPECT THE CAR SEAT IS COUNTERFEIT')          THEN 'CHILD SEAT'
    ELSE g END
FROM (SELECT DISTINCT group_name AS g FROM all_components) s
ORDER BY 1;

INSERT INTO components (name, group_id)
SELECT a.name, g.group_id
FROM all_components a JOIN component_groups g ON g.name = a.group_name
ORDER BY a.name;

-- ---------------------------------------------------------------------
-- 6. Complaints (one row per ODINO) + complaint_components bridge
-- ---------------------------------------------------------------------
INSERT INTO complaints (odino, variant_id, received_date, fail_date, crash, fire, injured, deaths,
                        police_report, medical_attention, towed, miles, vehicle_speed,
                        consumer_state, incident_state, complaint_source, description)
SELECT DISTINCT ON (s.odino)
       s.odino, vl.variant_id, s.received_date, s.fail_date,
       coalesce(s.crash, FALSE), coalesce(s.fire, FALSE),
       coalesce(s.injured, 0), coalesce(s.deaths, 0),
       s.police_report, s.medical_attention, s.towed, s.miles, s.vehicle_speed,
       s.consumer_state, s.incident_state, s.complaint_source, s.description
FROM staging.complaint_rows s
JOIN variant_lookup vl
  ON vl.make = s.make AND vl.model = s.model
 AND vl.model_year IS NOT DISTINCT FROM s.model_year
ORDER BY s.odino;

INSERT INTO complaint_components (odino, component_id)
SELECT DISTINCT s.odino, c.component_id
FROM staging.complaint_rows s
JOIN components c ON c.name = s.component;

-- ---------------------------------------------------------------------
-- 7. Recalls (one row per campaign) + recall_vehicles bridge
-- ---------------------------------------------------------------------
INSERT INTO recalls (campaign_no, manufacturer_id, mfr_campaign_no, report_received_date,
                     owner_notify_date, mfg_begin_date, mfg_end_date, potentially_affected,
                     influenced_by, fmvss, defect_summary, consequence_summary,
                     corrective_action, notes, do_not_drive, park_outside)
SELECT s.campaign_no, m.manufacturer_id, s.mfr_campaign_no, s.report_received_date,
       s.owner_notify_date, s.mfg_begin_date,
       CASE WHEN s.mfg_end_date >= s.mfg_begin_date OR s.mfg_begin_date IS NULL THEN s.mfg_end_date END,
       s.potentially_affected, s.influenced_by, s.fmvss,
       s.defect_summary, s.consequence_summary, s.corrective_action, s.notes,
       coalesce(s.do_not_drive, FALSE), coalesce(s.park_outside, FALSE)
FROM staging.recall_campaigns s
JOIN manufacturers m ON m.name = s.filer_name
WHERE s.report_received_date IS NOT NULL;

INSERT INTO recall_vehicles (campaign_no, variant_id, component_id)
SELECT DISTINCT s.campaign_no, vl.variant_id, c.component_id
FROM staging.recall_rows s
JOIN recalls r         ON r.campaign_no = s.campaign_no
JOIN variant_lookup vl ON vl.make = s.make AND vl.model = s.model
                      AND vl.model_year IS NOT DISTINCT FROM s.model_year
JOIN components c      ON c.name = s.component;

-- ---------------------------------------------------------------------
-- 8. Investigations + bridges to vehicles and to resulting recalls
-- ---------------------------------------------------------------------
INSERT INTO investigations (action_no, type_code, manufacturer_id, open_date, close_date, subject, summary)
SELECT s.action_no, left(s.action_no, 2), m.manufacturer_id, s.open_date, s.close_date,
       left(s.subject, 200), s.summary
FROM staging.investigation_actions s
LEFT JOIN manufacturers m ON m.name = s.mfr_name
WHERE left(s.action_no, 2) IN (SELECT type_code FROM investigation_types);

INSERT INTO investigation_vehicles (action_no, variant_id, component_id)
SELECT DISTINCT s.action_no, vl.variant_id, c.component_id
FROM staging.investigation_rows s
JOIN investigations i  ON i.action_no = s.action_no
JOIN variant_lookup vl ON vl.make = s.make AND vl.model = s.model
                      AND vl.model_year IS NOT DISTINCT FROM s.model_year
JOIN components c      ON c.name = s.component;

INSERT INTO investigation_recalls (action_no, campaign_no)
SELECT DISTINCT s.action_no, s.campaign_no
FROM staging.investigation_rows s
JOIN investigations i ON i.action_no = s.action_no
JOIN recalls r        ON r.campaign_no = s.campaign_no;

-- Log investigation -> recall links that point outside the loaded recall scope.
INSERT INTO staging.load_issues (source_file, source_key, field_name, raw_value, action)
SELECT DISTINCT 'FLAT_INV.txt', s.action_no, 'CAMPNO', s.campaign_no,
       'link skipped: campaign not in loaded recall scope (non-vehicle or pre-2010)'
FROM staging.investigation_rows s
WHERE s.campaign_no IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM recalls r WHERE r.campaign_no = s.campaign_no);

-- ---------------------------------------------------------------------
-- 9. Persist load issues
-- ---------------------------------------------------------------------
INSERT INTO load_issues (source_file, source_key, field_name, raw_value, action)
SELECT source_file, source_key, field_name, raw_value, action FROM staging.load_issues;

-- Staging rows are no longer needed once the normalized tables are filled.
DROP SCHEMA staging CASCADE;
