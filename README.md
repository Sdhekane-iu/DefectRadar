# DefectRadar: an early-warning system for vehicle safety defects

DefectRadar turns public NHTSA (National Highway Traffic Safety Administration) complaint, recall and investigation files into a PostgreSQL database and a Streamlit web app.
Owners, used-car buyers and safety analysts can use it to see a defect pattern forming before an official recall.

Team: Rohith Gowda Devaraju, Shreyas Dhekane. Applied Database Technologies (DSCI-D532), Indiana University Bloomington, Fall 2026.

| | |
|---|---|
| Repository | https://github.iu.edu/sdhekane/DefectRadar |
| Video demo | https://iu.mediaspace.kaltura.com/media/t/1_k6inyuua |
| Live app | https://defectradar.streamlit.app (hosted on Streamlit Community Cloud with a Neon Postgres database). If it shows a sleep screen, click "Yes, get this app back up!" and wait about a minute. |

## What it does

| Page | Who uses it | Database work |
|---|---|---|
| Overview | everyone | KPIs; monthly complaints per component category (from the materialized view `mv_monthly_complaints`) |
| Vehicle lookup | buyers, owners | **Read**: risk profile per component category (Q1), monthly trend with recall dates marked (Q8), every model year compared side by side with a model-year × component risk heatmap, recalls, investigations, severe complaints |
| Complaint search | everyone | **Search**: full-text search on narratives (`tsvector` + GIN index, `websearch_to_tsquery`) with make, model, year, component category, state, date range and severity filters |
| My garage | owners, buyers | **Create** `add_garage_vehicle()` (garage row + 2 default alerts in one transaction), **Read** garage dashboard and alert evaluation (Q7), **Update** vehicle and alert rules, **Delete** vehicle (alerts cascade) and alert rules |
| Analyst workbench | analysts | complaint spikes (Q2), unrecalled hotspots (Q3), recall lag (Q6), investigation outcomes (Q5); **CRUD** on complaint annotations (trigger allows analysts/admins only) |
| Admin & integrity | admins | **CRUD** on users; audit trail (`audit_log`, written by trigger `fn_audit()`); live integrity checks (invalid writes, always rolled back); load-issue summary |

The sidebar's **Acting as** picker stands in for a login. Multi-user support is a proof of concept: the 40 users are synthetic, and there are no passwords or sessions. The app sets `app.actor` in every write transaction, so the audit log records who made each change.
Business rules live in the database (CHECK constraints, foreign keys, unique keys, triggers). When the database rejects a write, the app shows which constraint rejected it and the SQLSTATE.

## Architecture

```
NHTSA flat files ──► scripts/download_data.py ──► data/raw/*.zip
                                                     │
                     scripts/load_data.py  (pandas clean ─► COPY into staging ─► sql/02_transform.sql ─► 3NF tables)
                                                     │
                                PostgreSQL 18, schema dr (tables, triggers, views, materialized view)
                                   ▲                         ▲                         ▲
              app/streamlit_app.py (web UI)     sql/04–06 (psql demo + tests)     scripts/make_charts.py (report PNGs)
              app/database.py  (pooled psycopg2 connections, one transaction per write, error messages)
              app/queries.py   (all SQL, parameterised; shared with make_charts.py)
```

## Requirements

| Tool | Version tested |
|---|---|
| PostgreSQL (server + `psql`) | 18.x (any version 15 or newer works; the schema uses `UNIQUE NULLS NOT DISTINCT`) |
| Python | 3.11+ (tested on 3.13) |
| Python packages | `pip install -r requirements.txt` (pandas, psycopg2-binary, matplotlib, streamlit) |
| Disk | about 70 MB for the raw zips and about 330 MB for the loaded database (staging tables are dropped after the load) |

## Repository layout

```
defectradar/
├── README.md
├── requirements.txt
├── .env.example                 connection settings template (copy to .env)
├── .streamlit/
│   ├── config.toml              app theme and server settings
│   └── secrets.toml.example     connection template for a deployed app (copy to secrets.toml)
├── app/
│   ├── streamlit_app.py         the web app (6 pages)
│   ├── database.py              connection pool, read/write helpers, readable error messages
│   └── queries.py               every SQL statement the app and chart script run
├── data/
│   ├── dictionaries/            NHTSA data dictionaries (CMPL.txt, RCL.txt, INV.txt)
│   └── raw/                     raw zips, created by download_data.py (git-ignored)
├── scripts/
│   ├── db.py                    connection helper (reads PG* env vars / .env)
│   ├── download_data.py         downloads the raw NHTSA flat files
│   ├── load_data.py             clean -> staging -> normalized tables -> synthetic data -> counts
│   └── make_charts.py           report charts from database queries -> outputs/*.png
├── sql/
│   ├── 01_schema.sql            tables, keys, constraints, indexes, staging tables
│   ├── 02_transform.sql         staging -> 3NF tables (run by load_data.py)
│   ├── 03_triggers_views.sql    audit + business-rule triggers, add_garage_vehicle(), views, materialized view
│   ├── 04_crud_demo.sql         Create/Read/Update/Delete demo with before/after evidence
│   ├── 05_queries.sql           8 application queries
│   └── 06_integrity_tests.sql   24 invalid-data tests (all rolled back)
├── outputs/                     captured output and charts from each step (evidence for the report)
└── docs/
    ├── make_erd.py              draws docs/erd.png
    ├── schema.dbml              schema in DBML (dbdiagram.io)
    └── erd.png                  schema diagram
```

## Reproduce everything (about 5 minutes)

**1. Install the Python packages.**
```bash
pip install -r requirements.txt
```

**2. Set the connection.** Copy `.env.example` to `.env` and enter your PostgreSQL password. `.env` is git-ignored. You can also set the standard `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD` and `PGDATABASE` environment variables, which `psql` also reads.
```powershell
# PowerShell example (needed for psql in steps 7-9)
$env:PGHOST="localhost"; $env:PGPORT="5432"; $env:PGUSER="postgres"; $env:PGPASSWORD="..."; $env:PGDATABASE="defectradar"
```

**3. Download the raw data.** This fetches about 65 MB of zips from static.nhtsa.gov.
```bash
python scripts/download_data.py
```

**4. Build and load the database.** This creates database `defectradar` if needed and recreates schema `dr`. It is safe to re-run.
```bash
python scripts/load_data.py
```
It prints record counts and saves them to `outputs/load_report.txt`.

**5. Start the web app.** It opens at http://localhost:8501.
```bash
streamlit run app/streamlit_app.py
```

**6. Make the report charts.** They are saved to `outputs/chart_*.png`, with the numbers behind them in `outputs/charts_summary.txt`.
```bash
python scripts/make_charts.py
python scripts/make_charts.py --make HONDA --model ACCORD --year 2018   # a different vehicle for chart 2
```

**7. Run the CRUD demo script.**
```bash
psql -X -f sql/04_crud_demo.sql
```

**8. Run the application queries.** You can pass a different vehicle with variables.
```bash
psql -X -f sql/05_queries.sql
psql -X -v make=HONDA -v model=ACCORD -v year=2018 -f sql/05_queries.sql
```

**9. Run the integrity tests.** Expect `24 | 24` passed. The app's *Admin & integrity → Integrity checks* tab runs 18 of the same checks live.
```bash
psql -X -f sql/06_integrity_tests.sql
```

The outputs we captured are in `outputs/`: `load_log.txt`, `load_report.txt`, `crud_demo_output.txt`, `queries_output.txt`, `integrity_tests_output.txt` and the `chart_*.png` files.
NHTSA updates its files daily, so your counts will be slightly higher if you download on a later date.
Our run used files downloaded on 2026-11-08, with complaints received 2025-01-01 to 2026-11-05.

## Deploying the app (optional)

The app reads its connection from Streamlit secrets when they exist, otherwise from `.env`/PG* variables.

1. **Database.** Create a hosted PostgreSQL 15+ database, for example on the free plan of Neon (0.5 GB) or Supabase (500 MB). The loaded database is about 330 MB.
2. **Load it from your computer.** Add the provider's connection string to `.env` as `DATABASE_URL=postgresql://...` and run `python scripts/load_data.py`. Then comment out the `DATABASE_URL` line so local work uses localhost again.
3. **App.** On https://share.streamlit.io create an app from this repository: branch `main`, main file `app/streamlit_app.py`.
4. **Secrets.** In the app's *Advanced settings → Secrets*, paste a `[postgres]` block (see `.streamlit/secrets.toml.example`), e.g. `[postgres]` followed by `url = "postgresql://..."`. Never commit real values.
5. Put the app's URL in the table at the top of this README.

## Data sources and scope

| Source (NHTSA ODI flat files, public domain) | Rows in raw file | Loaded scope |
|---|---|---|
| `COMPLAINTS_RECEIVED_2025-2026.zip` | 212,014 | vehicle complaints (`PROD_TYPE = V`): 141,359 complaints |
| `FLAT_RCL_POST_2010.zip` | 247,176 | vehicle recalls (`RCLTYPECD = V`): 13,743 campaigns |
| `FLAT_INV.zip` | 154,456 | investigations opened since 2010: 785 investigations |

Download page: https://www.nhtsa.gov/nhtsa-datasets-and-apis. File layouts are in `data/dictionaries/`.

**Synthetic data:** the `users`, `garage_vehicles`, `alert_rules` and `annotations` rows are generated by `load_data.py` with a fixed random seed (532). They use `@example.com` addresses and are marked `users.is_synthetic = TRUE` and `[synthetic]` in annotation notes. No real people are involved.

## Privacy and secrets

The loader never loads these raw fields: VIN, consumer city, dealer name, dealer phone and address, and vehicle operator name.
Phone numbers, e-mail addresses and 17-character VINs that owners type into the complaint narrative are replaced with `[PHONE]`, `[EMAIL]` and `[VIN]`.
Database passwords live only in `.env` or `.streamlit/secrets.toml`. Both are git-ignored.

## Limitations

- Complaints cover 2025-01-01 to 2026-11-05 only (NHTSA's 2025–2026 chunk file), so trends are short and the newest month is partial.
- Complaints and recalls are matched on vehicle variant + component *category*, not on a specific defect, so a "no recall yet" result is a signal for review, not proof.
- Multiple users are a proof of concept: the "Acting as" picker is a demo login, not authentication. Real use would need sign-in (e.g. OAuth), and a separate database role per user so PostgreSQL row-level security could enforce "owners see only their own garage".
- Planned in Milestones 1–2 but not built: pgvector similarity search, the machine-learning early-warning score, the AI assistant, vPIC make/model name standardization, and an admin screen for correcting reference data (makes, models).
- Alerts are evaluated when a page loads (query Q7); there is no scheduled job or e-mail sending.

## AI-use acknowledgement

We used Claude (Anthropic) to help draft the loading script, the SQL files, the Streamlit app, the chart script and documentation. We reviewed and edited the output, checked record counts against the raw files, ran every SQL file against a fresh database, tested every constraint with `06_integrity_tests.sql`, and clicked through each app page's create, update and delete actions to confirm the database state and audit log.
