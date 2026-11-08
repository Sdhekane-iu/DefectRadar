-- =====================================================================
-- DefectRadar - Milestone 2
-- 05_queries.sql : application-oriented queries
--   psql -d defectradar -f sql/05_queries.sql
-- Parameters can be changed with  -v make=HONDA -v model=ACCORD -v year=2018
-- =====================================================================
\pset footer off
SET search_path TO dr, public;
\if :{?make}
\else
  \set make 'FORD'
\endif
\if :{?model}
\else
  \set model 'ESCAPE'
\endif
\if :{?year}
\else
  \set year 2017
\endif

\echo
\echo '============================================================================'
\echo 'Q1. VEHICLE RISK PROFILE  (vehicle detail page / buyer comparison)'
\echo '    For one make-model-year: complaints, severity and official actions per'
\echo '    component category. Combines complaints, recalls and investigations.'
\echo '============================================================================'
WITH veh AS (
    SELECT variant_id FROM v_vehicle
    WHERE make = upper(:'make') AND model = upper(:'model') AND model_year = :year
), cmp AS (
    SELECT cg.category,
           count(DISTINCT c.odino)                                        AS complaints,
           count(DISTINCT c.odino) FILTER (WHERE c.crash OR c.fire)       AS crash_or_fire,
           count(DISTINCT c.odino) FILTER (WHERE c.injured > 0)           AS injury_complaints
    FROM complaints c
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    JOIN component_groups cg     ON cg.group_id = comp.group_id
    WHERE c.variant_id IN (SELECT variant_id FROM veh)
    GROUP BY cg.category
), rcl AS (
    SELECT cg.category, count(DISTINCT rv.campaign_no) AS recalls,
           max(r.report_received_date) AS latest_recall
    FROM recall_vehicles rv
    JOIN recalls r           ON r.campaign_no = rv.campaign_no
    JOIN components comp     ON comp.component_id = rv.component_id
    JOIN component_groups cg ON cg.group_id = comp.group_id
    WHERE rv.variant_id IN (SELECT variant_id FROM veh)
    GROUP BY cg.category
), inv AS (
    SELECT cg.category, count(DISTINCT iv.action_no) AS investigations
    FROM investigation_vehicles iv
    JOIN components comp     ON comp.component_id = iv.component_id
    JOIN component_groups cg ON cg.group_id = comp.group_id
    WHERE iv.variant_id IN (SELECT variant_id FROM veh)
    GROUP BY cg.category
)
SELECT g.category                       AS component_category,
       coalesce(cmp.complaints, 0)      AS complaints,
       round(100.0 * coalesce(cmp.complaints, 0) / sum(coalesce(cmp.complaints, 0)) OVER (), 1) AS pct,
       coalesce(cmp.crash_or_fire, 0)   AS crash_or_fire,
       coalesce(cmp.injury_complaints, 0) AS injury_cmpl,
       coalesce(rcl.recalls, 0)         AS recalls,
       rcl.latest_recall,
       coalesce(inv.investigations, 0)  AS investigations
FROM (SELECT DISTINCT category FROM component_groups) g
LEFT JOIN cmp ON cmp.category = g.category
LEFT JOIN rcl ON rcl.category = g.category
LEFT JOIN inv ON inv.category = g.category
WHERE cmp.category IS NOT NULL OR rcl.category IS NOT NULL OR inv.category IS NOT NULL
ORDER BY complaints DESC, recalls DESC;

\echo
\echo '============================================================================'
\echo 'Q2. EARLY-WARNING SPIKES  (analyst dashboard)'
\echo '    Vehicle x component-category combinations whose complaints in the latest 3 full'
\echo '    months are far above their average of the 6 months before. Uses the'
\echo '    mv_monthly_complaints analytics fact table and window functions.'
\echo '============================================================================'
WITH bounds AS (
    -- last complete month in the data (the current month is still partial)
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
           sum(complaints) FILTER (WHERE period = 'recent')         AS recent_3m,
           coalesce(sum(complaints) FILTER (WHERE period = 'baseline'), 0) / 6.0 AS baseline_avg_month
    FROM series GROUP BY variant_id, category
)
SELECT v.make, v.model, v.model_year, a.category AS component_category,
       a.recent_3m,
       round(a.recent_3m / 3.0, 1)                                    AS recent_avg_month,
       round(a.baseline_avg_month, 1)                                 AS baseline_avg_month,
       round((a.recent_3m / 3.0) / greatest(a.baseline_avg_month, 1), 1) AS spike_ratio,
       rank() OVER (ORDER BY (a.recent_3m / 3.0) / greatest(a.baseline_avg_month, 1) DESC) AS rank
FROM agg a
JOIN v_vehicle v ON v.variant_id = a.variant_id
WHERE a.recent_3m >= 15                         -- ignore tiny counts
  AND a.category <> 'UNKNOWN OR OTHER'
ORDER BY spike_ratio DESC, a.recent_3m DESC
LIMIT 15;

\echo
\echo '============================================================================'
\echo 'Q3. UNRECALLED HOTSPOTS  (early-warning candidates)'
\echo '    Vehicle x component categories with many complaints since 2025 (incl. severe'
\echo '    ones) but NO recall and NO investigation covering that category yet.'
\echo '============================================================================'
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
    HAVING count(DISTINCT c.odino) >= 60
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
LIMIT 15;

\echo
\echo '============================================================================'
\echo 'Q4. NARRATIVE SEARCH  (search page; full-text index on complaint text)'
\echo '    2018 Ford F-150 complaints describing a loss of power or stall at highway'
\echo '    speed, ranked by relevance, with a highlighted snippet.'
\echo '============================================================================'
SELECT c.odino, c.received_date,
       round(ts_rank(c.search_vector, q)::numeric, 3) AS rank,
       ts_headline('english', c.description, q,
                   'MaxWords=18, MinWords=8, StartSel=[, StopSel=]') AS snippet
FROM complaints c
JOIN v_vehicle v ON v.variant_id = c.variant_id,
     to_tsquery('english', '(loss <-> power | stall) & (highway | interstate | freeway)') q
WHERE v.make = 'FORD' AND v.model = 'F-150' AND v.model_year = 2018
  AND c.search_vector @@ q
ORDER BY rank DESC, c.received_date DESC
LIMIT 8;

\echo
\echo '============================================================================'
\echo 'Q5. INVESTIGATION OUTCOMES  (context for the early-warning model)'
\echo '    How often each type of NHTSA investigation (opened since 2015) ended in'
\echo '    at least one recall, and how long investigations stay open.'
\echo '============================================================================'
SELECT t.type_code, t.description,
       count(*)                                                     AS opened,
       count(*) FILTER (WHERE ir.has_recall)                        AS led_to_recall,
       round(100.0 * count(*) FILTER (WHERE ir.has_recall) / count(*), 1) AS pct_recall,
       count(*) FILTER (WHERE i.close_date IS NULL)                 AS still_open,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY i.close_date - i.open_date)
           FILTER (WHERE i.close_date IS NOT NULL)                  AS median_days_open
FROM investigations i
JOIN investigation_types t ON t.type_code = i.type_code
CROSS JOIN LATERAL (SELECT EXISTS (SELECT 1 FROM investigation_recalls r
                                   WHERE r.action_no = i.action_no) AS has_recall) ir
WHERE i.open_date >= DATE '2015-01-01'
GROUP BY t.type_code, t.description
ORDER BY opened DESC;

\echo
\echo '============================================================================'
\echo 'Q6. RECALL LAG  (does the complaint signal come before the recall?)'
\echo '    For vehicle recalls filed since 2025-03: how many complaints about the same'
\echo '    vehicle + component category arrived in the 60 days BEFORE the recall.'
\echo '============================================================================'
WITH recent_recalls AS (
    SELECT r.campaign_no, r.report_received_date, rv.variant_id, cg.category
    FROM recalls r
    JOIN recall_vehicles rv  ON rv.campaign_no = r.campaign_no
    JOIN components comp     ON comp.component_id = rv.component_id
    JOIN component_groups cg ON cg.group_id = comp.group_id
    WHERE r.report_received_date >= DATE '2025-03-01'
    GROUP BY 1, 2, 3, 4
), signal AS (
    SELECT rr.campaign_no, rr.report_received_date, rr.category,
           count(DISTINCT c.odino) AS complaints_60d_before
    FROM recent_recalls rr
    JOIN complaints c            ON c.variant_id = rr.variant_id
                                AND c.received_date >= rr.report_received_date - 60
                                AND c.received_date <  rr.report_received_date
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    JOIN component_groups cg     ON cg.group_id = comp.group_id AND cg.category = rr.category
    GROUP BY 1, 2, 3
)
SELECT s.campaign_no, s.report_received_date, m.name AS filed_by, s.category AS component_category,
       s.complaints_60d_before, r.potentially_affected,
       left(r.consequence_summary, 70) || '...' AS consequence
FROM signal s
JOIN recalls r          ON r.campaign_no = s.campaign_no
JOIN manufacturers m    ON m.manufacturer_id = r.manufacturer_id
ORDER BY s.complaints_60d_before DESC
LIMIT 10;

\echo
\echo '============================================================================'
\echo 'Q7. ALERT EVALUATION  (nightly job: which saved-vehicle alerts fire today?)'
\echo '    Evaluates every active alert rule against complaints received in its'
\echo '    window, ending at the newest complaint in the database.'
\echo '============================================================================'
WITH asof AS (SELECT max(received_date) AS d FROM complaints)
SELECT u.display_name, gv.nickname, v.make, v.model, v.model_year,
       coalesce(g.name, '(any)') AS component_group,
       CASE WHEN a.severe_only THEN 'severe only' ELSE 'all' END AS scope,
       a.min_complaints, a.window_days,
       m.matched,
       m.matched >= a.min_complaints AS triggered
FROM alert_rules a
JOIN garage_vehicles gv ON gv.garage_id = a.garage_id
JOIN users u            ON u.user_id = gv.user_id
JOIN v_vehicle v        ON v.variant_id = gv.variant_id
LEFT JOIN component_groups g ON g.group_id = a.group_id
CROSS JOIN asof
CROSS JOIN LATERAL (
    SELECT count(DISTINCT c.odino) AS matched
    FROM complaints c
    JOIN complaint_components cc ON cc.odino = c.odino
    JOIN components comp         ON comp.component_id = cc.component_id
    WHERE c.variant_id = gv.variant_id
      AND c.received_date > asof.d - a.window_days
      AND (a.group_id IS NULL OR comp.group_id = a.group_id)
      AND (NOT a.severe_only OR c.crash OR c.fire OR c.injured > 0 OR c.deaths > 0)
) m
WHERE a.is_active
ORDER BY triggered DESC, m.matched DESC
LIMIT 15;

\echo
\echo '============================================================================'
\echo 'Q8. MONTHLY TREND  (trend chart on the vehicle page)'
\echo '    Monthly complaints for the selected vehicle, top-3 component categories.'
\echo '============================================================================'
WITH veh AS (
    SELECT variant_id FROM v_vehicle
    WHERE make = upper(:'make') AND model = upper(:'model') AND model_year = :year
), top3 AS (
    SELECT g.category FROM mv_monthly_complaints m
    JOIN component_groups g ON g.group_id = m.group_id
    WHERE m.variant_id IN (SELECT variant_id FROM veh) AND g.category <> 'UNKNOWN OR OTHER'
    GROUP BY g.category ORDER BY sum(m.complaints) DESC LIMIT 3
)
SELECT to_char(m.month, 'YYYY-MM') AS month,
       g.category AS component_category,
       sum(m.complaints) AS complaints,
       sum(sum(m.complaints)) OVER (PARTITION BY g.category ORDER BY m.month) AS running_total
FROM mv_monthly_complaints m
JOIN component_groups g ON g.group_id = m.group_id
WHERE m.variant_id IN (SELECT variant_id FROM veh)
  AND g.category IN (SELECT category FROM top3)
GROUP BY m.month, g.category
ORDER BY g.category, m.month;
