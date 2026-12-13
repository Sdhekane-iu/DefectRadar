"""SQL used by the DefectRadar app and by scripts/make_charts.py.

All statements run against schema dr (search_path is set on the connection).
Parameters use psycopg2 named placeholders: %(name)s. Values are always passed
as parameters, never formatted into the SQL text. A literal percent sign must
be written as %% in these strings.

Q1-Q8 are the application queries from sql/05_queries.sql, adapted to take a
vehicle_variant id instead of psql variables.
"""

# ---------------------------------------------------------------------------
# Reference lists (for pickers)
# ---------------------------------------------------------------------------
MAKES_WITH_COMPLAINTS = """
SELECT mk.name AS make
FROM makes mk
WHERE EXISTS (SELECT 1 FROM models mo
              JOIN vehicle_variants vv ON vv.model_id = mo.model_id
              JOIN complaints c        ON c.variant_id = vv.variant_id
              WHERE mo.make_id = mk.make_id)
ORDER BY mk.name
"""

MODELS_FOR_MAKE = """
SELECT mo.name AS model
FROM models mo
JOIN makes mk ON mk.make_id = mo.make_id
WHERE mk.name = %(make)s
  AND EXISTS (SELECT 1 FROM vehicle_variants vv
              JOIN complaints c ON c.variant_id = vv.variant_id
              WHERE vv.model_id = mo.model_id)
ORDER BY mo.name
"""

YEARS_FOR_MODEL = """
SELECT vv.model_year, vv.variant_id, count(c.odino) AS complaints
FROM vehicle_variants vv
JOIN models mo ON mo.model_id = vv.model_id
JOIN makes mk  ON mk.make_id  = mo.make_id
LEFT JOIN complaints c ON c.variant_id = vv.variant_id
WHERE mk.name = %(make)s AND mo.name = %(model)s AND vv.model_year IS NOT NULL
GROUP BY vv.model_year, vv.variant_id
HAVING count(c.odino) > 0
ORDER BY vv.model_year DESC
"""

COMPONENT_GROUPS = "SELECT group_id, name, category FROM component_groups ORDER BY name"

US_STATES = "SELECT state_code, state_name FROM us_states ORDER BY state_code"

USERS_FOR_PICKER = """
SELECT user_id, email, display_name, role
FROM users
ORDER BY CASE role WHEN 'owner' THEN 1 WHEN 'buyer' THEN 2 WHEN 'analyst' THEN 3 ELSE 4 END, user_id
"""

# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
OVERVIEW_KPIS = """
SELECT (SELECT count(*) FROM complaints)                                          AS complaints,
       (SELECT count(*) FROM complaints WHERE crash OR fire OR injured > 0 OR deaths > 0) AS severe_complaints,
       (SELECT count(*) FROM recalls)                                             AS recalls,
       (SELECT count(*) FROM investigations)                                      AS investigations,
       (SELECT count(*) FROM vehicle_variants)                                    AS vehicle_variants,
       (SELECT min(received_date) FROM complaints)                                AS first_complaint,
       (SELECT max(received_date) FROM complaints)                                AS last_complaint
"""

# Nationwide monthly complaints per component category (complete months only).
NATIONAL_MONTHLY_BY_CATEGORY = """
WITH bounds AS (
    SELECT (date_trunc('month', max(received_date)) - interval '1 month')::date AS last_full
    FROM complaints
)
SELECT m.month, g.category, sum(m.complaints)::int AS complaints
FROM mv_monthly_complaints m
JOIN component_groups g ON g.group_id = m.group_id
CROSS JOIN bounds b
WHERE m.month <= b.last_full AND g.category <> 'UNKNOWN OR OTHER'
GROUP BY m.month, g.category
ORDER BY m.month, g.category
"""

TOP_VEHICLES = """
SELECT v.make || ' ' || v.model || ' ' || coalesce(v.model_year::text, '(year unknown)') AS vehicle,
       count(*)                                                        AS complaints,
       count(*) FILTER (WHERE c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0) AS severe
FROM complaints c
JOIN v_vehicle v ON v.variant_id = c.variant_id
GROUP BY v.make, v.model, v.model_year
ORDER BY complaints DESC
LIMIT %(limit)s
"""

# ---------------------------------------------------------------------------
# Vehicle lookup
# ---------------------------------------------------------------------------
VEHICLE_SUMMARY = """
SELECT (SELECT count(*) FROM complaints c WHERE c.variant_id = %(variant_id)s) AS complaints,
       (SELECT count(*) FROM complaints c WHERE c.variant_id = %(variant_id)s
          AND (c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0))        AS severe,
       (SELECT count(*) FROM complaints c WHERE c.variant_id = %(variant_id)s
          AND c.received_date > (SELECT max(received_date) FROM complaints) - 90) AS last_90_days,
       (SELECT count(DISTINCT campaign_no) FROM recall_vehicles WHERE variant_id = %(variant_id)s) AS recalls,
       (SELECT count(DISTINCT action_no) FROM investigation_vehicles WHERE variant_id = %(variant_id)s) AS investigations
"""

# Q1. Vehicle risk profile per component category.
RISK_PROFILE = """
WITH cmp AS (
    SELECT cg.category,
           count(DISTINCT c.odino)                                  AS complaints,
           count(DISTINCT c.odino) FILTER (WHERE c.crash OR c.fire) AS crash_or_fire,
           count(DISTINCT c.odino) FILTER (WHERE c.injured > 0)     AS injury_complaints
    FROM complaints c
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    JOIN component_groups cg     ON cg.group_id = comp.group_id
    WHERE c.variant_id = %(variant_id)s
    GROUP BY cg.category
), rcl AS (
    SELECT cg.category, count(DISTINCT rv.campaign_no) AS recalls,
           max(r.report_received_date) AS latest_recall
    FROM recall_vehicles rv
    JOIN recalls r           ON r.campaign_no = rv.campaign_no
    JOIN components comp     ON comp.component_id = rv.component_id
    JOIN component_groups cg ON cg.group_id = comp.group_id
    WHERE rv.variant_id = %(variant_id)s
    GROUP BY cg.category
), inv AS (
    SELECT cg.category, count(DISTINCT iv.action_no) AS investigations
    FROM investigation_vehicles iv
    JOIN components comp     ON comp.component_id = iv.component_id
    JOIN component_groups cg ON cg.group_id = comp.group_id
    WHERE iv.variant_id = %(variant_id)s
    GROUP BY cg.category
)
SELECT g.category                         AS component_category,
       coalesce(cmp.complaints, 0)        AS complaints,
       round(100.0 * coalesce(cmp.complaints, 0)
             / nullif(sum(coalesce(cmp.complaints, 0)) OVER (), 0), 1) AS pct_of_complaints,
       coalesce(cmp.crash_or_fire, 0)     AS crash_or_fire,
       coalesce(cmp.injury_complaints, 0) AS injury_complaints,
       coalesce(rcl.recalls, 0)           AS recalls,
       rcl.latest_recall,
       coalesce(inv.investigations, 0)    AS investigations
FROM (SELECT DISTINCT category FROM component_groups) g
LEFT JOIN cmp ON cmp.category = g.category
LEFT JOIN rcl ON rcl.category = g.category
LEFT JOIN inv ON inv.category = g.category
WHERE cmp.category IS NOT NULL OR rcl.category IS NOT NULL OR inv.category IS NOT NULL
ORDER BY complaints DESC, recalls DESC
"""

# Q8. Monthly complaints for one vehicle, top-N component categories.
VEHICLE_MONTHLY_TREND = """
WITH top_n AS (
    SELECT g.category FROM mv_monthly_complaints m
    JOIN component_groups g ON g.group_id = m.group_id
    WHERE m.variant_id = %(variant_id)s AND g.category <> 'UNKNOWN OR OTHER'
    GROUP BY g.category ORDER BY sum(m.complaints) DESC LIMIT %(top_n)s
)
SELECT m.month, g.category AS component_category, sum(m.complaints)::int AS complaints
FROM mv_monthly_complaints m
JOIN component_groups g ON g.group_id = m.group_id
WHERE m.variant_id = %(variant_id)s
  AND g.category IN (SELECT category FROM top_n)
GROUP BY m.month, g.category
ORDER BY m.month, g.category
"""

VEHICLE_RECALLS = """
SELECT r.campaign_no, r.report_received_date, m.name AS filed_by,
       string_agg(DISTINCT cg.category, ', ') AS component_categories,
       r.potentially_affected, r.do_not_drive, r.park_outside,
       r.defect_summary, r.consequence_summary, r.corrective_action
FROM recall_vehicles rv
JOIN recalls r           ON r.campaign_no = rv.campaign_no
JOIN manufacturers m     ON m.manufacturer_id = r.manufacturer_id
JOIN components comp     ON comp.component_id = rv.component_id
JOIN component_groups cg ON cg.group_id = comp.group_id
WHERE rv.variant_id = %(variant_id)s
GROUP BY r.campaign_no, m.name
ORDER BY r.report_received_date DESC
"""

VEHICLE_INVESTIGATIONS = """
SELECT i.action_no, t.description AS type, i.open_date, i.close_date, i.subject,
       (SELECT string_agg(ir.campaign_no, ', ' ORDER BY ir.campaign_no)
        FROM investigation_recalls ir WHERE ir.action_no = i.action_no) AS led_to_recalls
FROM investigations i
JOIN investigation_types t ON t.type_code = i.type_code
WHERE EXISTS (SELECT 1 FROM investigation_vehicles iv
              WHERE iv.action_no = i.action_no AND iv.variant_id = %(variant_id)s)
ORDER BY i.open_date DESC
"""

VEHICLE_SEVERE_COMPLAINTS = """
SELECT c.odino, c.received_date, c.crash, c.fire, c.injured, c.deaths,
       c.consumer_state AS state,
       (SELECT string_agg(DISTINCT cg.category, ', ')
        FROM complaint_components cc
        JOIN components comp     ON comp.component_id = cc.component_id
        JOIN component_groups cg ON cg.group_id = comp.group_id
        WHERE cc.odino = c.odino) AS component_categories,
       c.description
FROM complaints c
WHERE c.variant_id = %(variant_id)s
  AND (c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0)
ORDER BY c.received_date DESC, c.odino
LIMIT %(limit)s
"""

# Model-year comparison for one make + model (buyer view and risk heatmap).
MODEL_YEAR_SUMMARY = """
SELECT vv.model_year,
       (SELECT count(*) FROM complaints c WHERE c.variant_id = vv.variant_id)           AS complaints,
       (SELECT count(*) FROM complaints c WHERE c.variant_id = vv.variant_id
          AND (c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0))                     AS severe,
       (SELECT count(DISTINCT campaign_no) FROM recall_vehicles rv
         WHERE rv.variant_id = vv.variant_id)                                           AS recalls,
       (SELECT count(DISTINCT action_no) FROM investigation_vehicles iv
         WHERE iv.variant_id = vv.variant_id)                                           AS investigations
FROM vehicle_variants vv
JOIN models mo ON mo.model_id = vv.model_id
JOIN makes mk  ON mk.make_id  = mo.make_id
WHERE mk.name = %(make)s AND mo.name = %(model)s AND vv.model_year IS NOT NULL
ORDER BY vv.model_year DESC
"""

MODEL_YEAR_HEATMAP = """
SELECT vv.model_year, g.category AS component_category, sum(m.complaints)::int AS complaints
FROM mv_monthly_complaints m
JOIN vehicle_variants vv ON vv.variant_id = m.variant_id
JOIN models mo           ON mo.model_id = vv.model_id
JOIN makes mk            ON mk.make_id = mo.make_id
JOIN component_groups g  ON g.group_id = m.group_id
WHERE mk.name = %(make)s AND mo.name = %(model)s
  AND vv.model_year IS NOT NULL AND g.category <> 'UNKNOWN OR OTHER'
GROUP BY vv.model_year, g.category
"""

# ---------------------------------------------------------------------------
# Complaint search (Q4 generalised): full-text search on the GIN-indexed
# search_vector. websearch_to_tsquery accepts what users type, e.g.
#   "loss of power" highway -recall
# ---------------------------------------------------------------------------
_SEARCH_FILTERS = """
WHERE c.search_vector @@ q
  AND (%(make)s::text     IS NULL OR v.make = %(make)s)
  AND (%(model)s::text    IS NULL OR v.model = %(model)s)
  AND (%(year)s::int      IS NULL OR v.model_year = %(year)s)
  AND (%(state)s::text    IS NULL OR c.consumer_state = %(state)s)
  AND (%(category)s::text IS NULL OR EXISTS (
          SELECT 1 FROM complaint_components cc
          JOIN components comp     ON comp.component_id = cc.component_id
          JOIN component_groups cg ON cg.group_id = comp.group_id
          WHERE cc.odino = c.odino AND cg.category = %(category)s))
  AND (NOT %(severe_only)s OR c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0)
  AND c.received_date BETWEEN %(date_from)s AND %(date_to)s
"""

COMPLAINT_SEARCH = """
SELECT c.odino, c.received_date, v.make, v.model, v.model_year,
       c.crash, c.fire, c.injured, c.deaths, c.consumer_state AS state,
       round(ts_rank(c.search_vector, q)::numeric, 3) AS rank,
       ts_headline('english', c.description, q,
                   'MaxWords=35, MinWords=15, MaxFragments=2, StartSel=⟦, StopSel=⟧') AS snippet
FROM complaints c
JOIN v_vehicle v ON v.variant_id = c.variant_id,
     websearch_to_tsquery('english', %(q)s) q
""" + _SEARCH_FILTERS + """
ORDER BY rank DESC, c.received_date DESC
LIMIT %(limit)s
"""

COMPLAINT_SEARCH_COUNT = """
SELECT count(*)
FROM complaints c
JOIN v_vehicle v ON v.variant_id = c.variant_id,
     websearch_to_tsquery('english', %(q)s) q
""" + _SEARCH_FILTERS

COMPONENT_CATEGORIES = "SELECT DISTINCT category FROM component_groups ORDER BY category"

COMPLAINT_DETAIL = """
SELECT c.odino, v.make, v.model, v.model_year, c.received_date, c.fail_date,
       c.crash, c.fire, c.injured, c.deaths, c.police_report, c.medical_attention, c.towed,
       c.miles, c.vehicle_speed, c.consumer_state, c.complaint_source, c.description,
       (SELECT string_agg(comp.name, ' | ' ORDER BY comp.name)
        FROM complaint_components cc JOIN components comp ON comp.component_id = cc.component_id
        WHERE cc.odino = c.odino) AS components
FROM complaints c
JOIN v_vehicle v ON v.variant_id = c.variant_id
WHERE c.odino = %(odino)s
"""

COMPLAINT_DATE_RANGE = "SELECT min(received_date) AS first, max(received_date) AS last FROM complaints"

# ---------------------------------------------------------------------------
# Garage (CRUD on garage_vehicles and alert_rules)
# ---------------------------------------------------------------------------
GARAGE_FOR_USER = """
SELECT d.garage_id, d.nickname, d.make, d.model, d.model_year,
       gv.odometer, gv.purchase_date,
       d.complaints_last_90d, d.recalls_total, d.active_alerts
FROM v_garage_dashboard d
JOIN garage_vehicles gv ON gv.garage_id = d.garage_id
WHERE d.user_id = %(user_id)s
ORDER BY d.garage_id
"""

# Q7 for one user: every alert rule, evaluated against the newest complaint date.
ALERTS_FOR_USER = """
WITH asof AS (SELECT max(received_date) AS d FROM complaints)
SELECT a.alert_id, gv.garage_id, gv.nickname,
       v.make || ' ' || v.model || ' ' || v.model_year AS vehicle,
       coalesce(g.name, '(any component)') AS component_group,
       a.severe_only, a.min_complaints, a.window_days, a.is_active,
       m.matched,
       a.is_active AND m.matched >= a.min_complaints AS triggered
FROM alert_rules a
JOIN garage_vehicles gv ON gv.garage_id = a.garage_id
JOIN v_vehicle v        ON v.variant_id = gv.variant_id
LEFT JOIN component_groups g ON g.group_id = a.group_id
CROSS JOIN asof
CROSS JOIN LATERAL (
    SELECT count(DISTINCT c.odino)::int AS matched
    FROM complaints c
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    WHERE c.variant_id = gv.variant_id
      AND c.received_date > asof.d - a.window_days
      AND (a.group_id IS NULL OR comp.group_id = a.group_id)
      AND (NOT a.severe_only OR c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0)
) m
WHERE gv.user_id = %(user_id)s
ORDER BY gv.garage_id, a.alert_id
"""

ADD_GARAGE_VEHICLE = """
SELECT add_garage_vehicle(%(user_id)s, %(make)s, %(model)s, %(year)s::smallint,
                          %(nickname)s, %(odometer)s) AS garage_id
"""

UPDATE_GARAGE_VEHICLE = """
UPDATE garage_vehicles
SET nickname = %(nickname)s, odometer = %(odometer)s, purchase_date = %(purchase_date)s
WHERE garage_id = %(garage_id)s AND user_id = %(user_id)s
RETURNING garage_id, nickname, odometer, purchase_date
"""

DELETE_GARAGE_VEHICLE = """
DELETE FROM garage_vehicles WHERE garage_id = %(garage_id)s AND user_id = %(user_id)s
RETURNING garage_id, nickname
"""

COUNT_ALERTS_FOR_GARAGE = "SELECT count(*) FROM alert_rules WHERE garage_id = %(garage_id)s"

INSERT_ALERT = """
INSERT INTO alert_rules (garage_id, group_id, min_complaints, window_days, severe_only)
SELECT %(garage_id)s, %(group_id)s, %(min_complaints)s, %(window_days)s, %(severe_only)s
WHERE EXISTS (SELECT 1 FROM garage_vehicles WHERE garage_id = %(garage_id)s AND user_id = %(user_id)s)
RETURNING alert_id
"""

UPDATE_ALERT = """
UPDATE alert_rules a
SET min_complaints = %(min_complaints)s, window_days = %(window_days)s,
    severe_only = %(severe_only)s, is_active = %(is_active)s
FROM garage_vehicles gv
WHERE a.alert_id = %(alert_id)s AND gv.garage_id = a.garage_id AND gv.user_id = %(user_id)s
RETURNING a.alert_id, a.min_complaints, a.window_days, a.severe_only, a.is_active
"""

DELETE_ALERT = """
DELETE FROM alert_rules a
USING garage_vehicles gv
WHERE a.alert_id = %(alert_id)s AND gv.garage_id = a.garage_id AND gv.user_id = %(user_id)s
RETURNING a.alert_id
"""

# ---------------------------------------------------------------------------
# Analyst workbench
# ---------------------------------------------------------------------------
# Q2. Early-warning spikes: last 3 complete months vs the 6 months before.
SPIKES = """
WITH bounds AS (
    SELECT (date_trunc('month', max(received_date)) - interval '1 month')::date AS last_full
    FROM complaints
), series AS (
    SELECT m.variant_id, cg.category, m.month, m.complaints,
           CASE WHEN m.month >  b.last_full - interval '3 months' THEN 'recent'
                WHEN m.month >  b.last_full - interval '9 months' THEN 'baseline' END AS period
    FROM mv_monthly_complaints m
    JOIN component_groups cg ON cg.group_id = m.group_id
    CROSS JOIN bounds b
    WHERE m.month <= b.last_full AND m.month > b.last_full - interval '9 months'
), agg AS (
    SELECT variant_id, category,
           sum(complaints) FILTER (WHERE period = 'recent')                   AS recent_3m,
           coalesce(sum(complaints) FILTER (WHERE period = 'baseline'), 0) / 6.0 AS baseline_avg_month
    FROM series GROUP BY variant_id, category
)
SELECT v.make, v.model, v.model_year, a.category AS component_category,
       a.recent_3m::int AS recent_3m,
       round(a.recent_3m / 3.0, 1)                                         AS recent_avg_month,
       round(a.baseline_avg_month, 1)                                      AS baseline_avg_month,
       round((a.recent_3m / 3.0) / greatest(a.baseline_avg_month, 1), 1)   AS spike_ratio
FROM agg a
JOIN v_vehicle v ON v.variant_id = a.variant_id
WHERE a.recent_3m >= %(min_recent)s
  AND a.category <> 'UNKNOWN OR OTHER'
ORDER BY spike_ratio DESC, a.recent_3m DESC
LIMIT %(limit)s
"""

# Q3. Unrecalled hotspots: many complaints, no recall and no investigation yet.
UNRECALLED_HOTSPOTS = """
WITH hot AS (
    SELECT c.variant_id, cg.category,
           count(DISTINCT c.odino) AS complaints,
           count(DISTINCT c.odino) FILTER (WHERE c.crash OR c.fire OR c.injured > 0) AS severe,
           min(c.received_date) AS first_seen, max(c.received_date) AS last_seen
    FROM complaints c
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    JOIN component_groups cg     ON cg.group_id = comp.group_id
    GROUP BY c.variant_id, cg.category
    HAVING count(DISTINCT c.odino) >= %(min_complaints)s
)
SELECT v.make, v.model, v.model_year, h.category AS component_category,
       h.complaints, h.severe, h.first_seen, h.last_seen
FROM hot h
JOIN v_vehicle v ON v.variant_id = h.variant_id
WHERE h.category <> 'UNKNOWN OR OTHER'
  AND NOT EXISTS (SELECT 1 FROM recall_vehicles rv
                  JOIN components rc ON rc.component_id = rv.component_id
                  JOIN component_groups rg ON rg.group_id = rc.group_id
                  WHERE rv.variant_id = h.variant_id AND rg.category = h.category)
  AND NOT EXISTS (SELECT 1 FROM investigation_vehicles iv
                  JOIN components ic ON ic.component_id = iv.component_id
                  JOIN component_groups ig ON ig.group_id = ic.group_id
                  WHERE iv.variant_id = h.variant_id AND ig.category = h.category)
ORDER BY h.complaints DESC
LIMIT %(limit)s
"""

# Q5. Investigation outcomes by type.
INVESTIGATION_OUTCOMES = """
SELECT t.type_code, t.description,
       count(*)                                                        AS opened,
       count(*) FILTER (WHERE ir.has_recall)                           AS led_to_recall,
       round(100.0 * count(*) FILTER (WHERE ir.has_recall) / count(*), 1) AS pct_led_to_recall,
       count(*) FILTER (WHERE i.close_date IS NULL)                    AS still_open,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY i.close_date - i.open_date)
           FILTER (WHERE i.close_date IS NOT NULL)                     AS median_days_open
FROM investigations i
JOIN investigation_types t ON t.type_code = i.type_code
CROSS JOIN LATERAL (SELECT EXISTS (SELECT 1 FROM investigation_recalls r
                                   WHERE r.action_no = i.action_no) AS has_recall) ir
WHERE i.open_date >= %(since)s
GROUP BY t.type_code, t.description
ORDER BY opened DESC
"""

# Q6. Recall lag: complaints about the same vehicle + category in the 60 days before a recall.
RECALL_LAG = """
WITH recent_recalls AS (
    SELECT r.campaign_no, r.report_received_date, rv.variant_id, cg.category
    FROM recalls r
    JOIN recall_vehicles rv  ON rv.campaign_no = r.campaign_no
    JOIN components comp     ON comp.component_id = rv.component_id
    JOIN component_groups cg ON cg.group_id = comp.group_id
    WHERE r.report_received_date >= %(since)s
    GROUP BY 1, 2, 3, 4
), signal AS (
    SELECT rr.campaign_no, rr.report_received_date, rr.category,
           count(DISTINCT c.odino)::int AS complaints_60d_before
    FROM recent_recalls rr
    JOIN complaints c            ON c.variant_id = rr.variant_id
                                AND c.received_date >= rr.report_received_date - 60
                                AND c.received_date <  rr.report_received_date
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    JOIN component_groups cg     ON cg.group_id = comp.group_id AND cg.category = rr.category
    GROUP BY 1, 2, 3
)
SELECT s.campaign_no, s.report_received_date, m.name AS filed_by,
       s.category AS component_category, s.complaints_60d_before,
       r.potentially_affected, r.consequence_summary
FROM signal s
JOIN recalls r       ON r.campaign_no = s.campaign_no
JOIN manufacturers m ON m.manufacturer_id = r.manufacturer_id
ORDER BY s.complaints_60d_before DESC
LIMIT %(limit)s
"""

# Annotations (CRUD)
ANNOTATIONS = """
SELECT a.annotation_id, a.odino, a.label, a.note, u.display_name AS analyst, u.email,
       v.make, v.model, v.model_year, a.created_at, a.updated_at,
       left(c.description, 160) AS complaint_excerpt
FROM annotations a
JOIN users u      ON u.user_id = a.user_id
JOIN complaints c ON c.odino = a.odino
JOIN v_vehicle v  ON v.variant_id = c.variant_id
WHERE (%(user_id)s::int IS NULL OR a.user_id = %(user_id)s)
ORDER BY a.updated_at DESC, a.annotation_id DESC
LIMIT %(limit)s
"""

INSERT_ANNOTATION = """
INSERT INTO annotations (odino, user_id, label, note)
VALUES (%(odino)s, %(user_id)s, %(label)s, %(note)s)
RETURNING annotation_id, odino, label
"""

UPDATE_ANNOTATION = """
UPDATE annotations SET label = %(label)s, note = %(note)s
WHERE annotation_id = %(annotation_id)s
RETURNING annotation_id, label, updated_at
"""

DELETE_ANNOTATION = """
DELETE FROM annotations WHERE annotation_id = %(annotation_id)s
RETURNING annotation_id, odino, label
"""

# ---------------------------------------------------------------------------
# Admin: users (CRUD), audit trail, load issues
# ---------------------------------------------------------------------------
USERS = """
SELECT u.user_id, u.email, u.display_name, u.role, u.home_state, u.is_synthetic,
       u.created_at,
       (SELECT count(*) FROM garage_vehicles g WHERE g.user_id = u.user_id) AS garage_vehicles,
       (SELECT count(*) FROM annotations a WHERE a.user_id = u.user_id)     AS annotations
FROM users u
WHERE (%(role)s::text IS NULL OR u.role = %(role)s)
ORDER BY u.user_id DESC
"""

INSERT_USER = """
INSERT INTO users (email, display_name, role, home_state)
VALUES (%(email)s, %(display_name)s, %(role)s, %(home_state)s)
RETURNING user_id, email, role
"""

UPDATE_USER = """
UPDATE users SET display_name = %(display_name)s, role = %(role)s, home_state = %(home_state)s
WHERE user_id = %(user_id)s
RETURNING user_id, email, display_name, role, home_state
"""

DELETE_USER = """
DELETE FROM users WHERE user_id = %(user_id)s
RETURNING user_id, email
"""

AUDIT_LOG = """
SELECT audit_id, changed_at, table_name, operation, row_pk, changed_by,
       CASE WHEN operation = 'UPDATE' THEN
            (SELECT string_agg(k || ': ' || coalesce(old_row ->> k, 'null') || ' → '
                               || coalesce(new_row ->> k, 'null'), '; ')
             FROM jsonb_object_keys(new_row) k
             WHERE old_row -> k IS DISTINCT FROM new_row -> k AND k <> 'updated_at')
       END AS changed_fields,
       coalesce(new_row, old_row)::text AS row_data
FROM audit_log
WHERE (%(table_name)s::text IS NULL OR table_name = %(table_name)s)
ORDER BY audit_id DESC
LIMIT %(limit)s
"""

LOAD_ISSUES_SUMMARY = """
SELECT source_file, field_name, action, count(*) AS rows
FROM load_issues
GROUP BY source_file, field_name, action
ORDER BY rows DESC
"""

TABLE_COUNTS = """
SELECT 'complaints' AS table_name, count(*) AS rows FROM complaints
UNION ALL SELECT 'complaint_components', count(*) FROM complaint_components
UNION ALL SELECT 'recalls', count(*) FROM recalls
UNION ALL SELECT 'recall_vehicles', count(*) FROM recall_vehicles
UNION ALL SELECT 'investigations', count(*) FROM investigations
UNION ALL SELECT 'investigation_vehicles', count(*) FROM investigation_vehicles
UNION ALL SELECT 'investigation_recalls', count(*) FROM investigation_recalls
UNION ALL SELECT 'manufacturers', count(*) FROM manufacturers
UNION ALL SELECT 'makes', count(*) FROM makes
UNION ALL SELECT 'models', count(*) FROM models
UNION ALL SELECT 'vehicle_variants', count(*) FROM vehicle_variants
UNION ALL SELECT 'components', count(*) FROM components
UNION ALL SELECT 'component_groups', count(*) FROM component_groups
UNION ALL SELECT 'users', count(*) FROM users
UNION ALL SELECT 'garage_vehicles', count(*) FROM garage_vehicles
UNION ALL SELECT 'alert_rules', count(*) FROM alert_rules
UNION ALL SELECT 'annotations', count(*) FROM annotations
UNION ALL SELECT 'audit_log', count(*) FROM audit_log
UNION ALL SELECT 'load_issues', count(*) FROM load_issues
"""

# ---------------------------------------------------------------------------
# Live integrity checks: (label, sql, params, should_succeed).
# They run in one transaction that is always rolled back (see
# database.run_rejection_checks). The fixture user is created first.
# ---------------------------------------------------------------------------
_FIXTURE_USER = "integrity.fixture@example.com"
_VID = "(SELECT min(variant_id) FROM complaints)"
_ODINO = "(SELECT min(odino) FROM complaints)"
_FIXTURE_ID = f"(SELECT user_id FROM users WHERE email = '{_FIXTURE_USER}')"

INTEGRITY_CASES = [
    ("setup: create a fixture owner account (valid)",
     "INSERT INTO users (email, display_name, role) VALUES (%(e)s, 'Fixture Owner', 'owner')",
     {"e": _FIXTURE_USER}, True),
    ("complaint: failure date after the date NHTSA received it",
     f"INSERT INTO complaints (odino, variant_id, received_date, fail_date, complaint_source, description) "
     f"VALUES (999000001, {_VID}, '2025-03-01', '2025-06-01', 'IVOQ', 'test')", None, False),
    ("complaint: vehicle speed of 999 mph",
     f"INSERT INTO complaints (odino, variant_id, received_date, vehicle_speed, complaint_source, description) "
     f"VALUES (999000002, {_VID}, '2025-03-01', 999, 'IVOQ', 'test')", None, False),
    ("complaint: unknown state code 'UN'",
     f"INSERT INTO complaints (odino, variant_id, received_date, consumer_state, complaint_source, description) "
     f"VALUES (999000003, {_VID}, '2025-03-01', 'UN', 'IVOQ', 'test')", None, False),
    ("complaint: duplicate NHTSA number (ODINO)",
     f"INSERT INTO complaints (odino, variant_id, received_date, complaint_source, description) "
     f"VALUES ({_ODINO}, {_VID}, '2025-03-01', 'IVOQ', 'test')", None, False),
    ("vehicle: model year 1890",
     "INSERT INTO vehicle_variants (model_id, model_year) SELECT min(model_id), 1890 FROM models", None, False),
    ("vehicle: delete a variant that complaints still reference",
     f"DELETE FROM vehicle_variants WHERE variant_id = {_VID}", None, False),
    ("recall: malformed campaign number 'RECALL-1'",
     "INSERT INTO recalls (campaign_no, manufacturer_id, report_received_date) "
     "SELECT 'RECALL-1', min(manufacturer_id), DATE '2025-01-01' FROM manufacturers", None, False),
    ("investigation: closed before it was opened",
     "INSERT INTO investigations (action_no, type_code, open_date, close_date, subject) "
     "VALUES ('PE99001', 'PE', '2025-05-01', '2025-01-01', 'test')", None, False),
    ("user: same e-mail in different letter case",
     "INSERT INTO users (email, display_name) VALUES (upper(%(e)s), 'Copy')", {"e": _FIXTURE_USER}, False),
    ("user: malformed e-mail 'not-an-email'",
     "INSERT INTO users (email, display_name) VALUES ('not-an-email', 'Bad')", None, False),
    ("user: unknown role 'superuser'",
     "INSERT INTO users (email, display_name, role) VALUES ('x1@example.com', 'X', 'superuser')", None, False),
    ("garage: add a vehicle that does not exist (1890 Ford Escape)",
     f"SELECT add_garage_vehicle({_FIXTURE_ID}, 'FORD', 'ESCAPE', 1890::smallint, 'Bad year')", None, False),
    ("garage: 11 vehicles for one user (trigger: max 10)",
     f"SELECT count(add_garage_vehicle({_FIXTURE_ID}, 'FORD', 'ESCAPE', 2017::smallint, 'Car ' || g)) "
     f"FROM generate_series(1, 11) g", None, False),
    ("alert: window of 0 days",
     f"INSERT INTO alert_rules (garage_id, window_days) "
     f"SELECT add_garage_vehicle({_FIXTURE_ID}, 'FORD', 'ESCAPE', 2017::smallint, 'W0'), 0", None, False),
    ("annotation: written by a vehicle owner (trigger: analysts/admins only)",
     f"INSERT INTO annotations (odino, user_id, label) VALUES ({_ODINO}, {_FIXTURE_ID}, 'needs_review')",
     None, False),
    ("annotation: unknown label 'looks_bad'",
     f"INSERT INTO annotations (odino, user_id, label) "
     f"SELECT {_ODINO}, user_id, 'looks_bad' FROM users WHERE role = 'analyst' LIMIT 1", None, False),
    ("positive control: a valid complaint is accepted",
     f"INSERT INTO complaints (odino, variant_id, received_date, fail_date, vehicle_speed, consumer_state, "
     f"complaint_source, description) VALUES (999000099, {_VID}, '2025-03-01', '2025-02-20', 45, 'IN', "
     f"'IVOQ', 'Valid test complaint: engine stalled at 45 mph.')", None, True),
]
