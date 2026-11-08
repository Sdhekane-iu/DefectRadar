"""Build and load the DefectRadar database from raw NHTSA flat files.

Pipeline
  1. create database (if missing) and run sql/01_schema.sql  (drops + recreates schema dr)
  2. read raw tab-delimited files with pandas, clean them, COPY into staging tables
  3. run sql/02_transform.sql   (staging -> normalized 3NF tables)
  4. run sql/03_triggers_views.sql (triggers, functions, views, materialized view)
  5. generate clearly-labelled SYNTHETIC users / garages / alerts / annotations
  6. print record counts (also saved to outputs/load_report.txt)

Usage:  python scripts/load_data.py            (expects files from download_data.py)
"""
import csv
import io
import random
import re
import sys
import time
from datetime import date, timedelta

import pandas as pd

from db import DATA_DIR, OUT_DIR, connect, ensure_database, run_sql_file

RAW = DATA_DIR / "raw"
COMPLAINTS_FILE = RAW / "COMPLAINTS_RECEIVED_2025-2026.zip"
RECALLS_FILE = RAW / "FLAT_RCL_POST_2010.zip"
INVESTIGATIONS_FILE = RAW / "FLAT_INV.zip"
INVESTIGATIONS_SINCE = "20100101"

VALID_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT",
    "VT", "VA", "WA", "WV", "WI", "WY", "AS", "GU", "MP", "PR", "VI", "FM", "MH", "PW",
    "AA", "AE", "AP",
}
MIN_DATE = pd.Timestamp("1949-01-01")

issues: list[tuple] = []  # (source_file, source_key, field, raw_value, action)


# ---------------------------------------------------------------------------
# generic cleaning helpers
# ---------------------------------------------------------------------------
def read_flat(path, ncols):
    """NHTSA files: zipped, tab-delimited, no header, no quoting, UTF-8."""
    df = pd.read_csv(path, sep="\t", header=None, dtype=str, keep_default_na=False,
                     quoting=csv.QUOTE_NONE, encoding="utf-8", compression="zip")
    assert df.shape[1] == ncols, f"{path.name}: expected {ncols} columns, got {df.shape[1]}"
    return df


def norm_name(s: pd.Series) -> pd.Series:
    """Upper-case, collapse whitespace, drop trailing punctuation. '' -> None."""
    out = (s.str.upper().str.replace(r"\s+", " ", regex=True).str.strip()
           .str.rstrip(".,").str.strip())
    return out.where(out != "", None)


def norm_component(s: pd.Series) -> pd.Series:
    out = (s.str.upper().str.replace(r"\s*:\s*", ":", regex=True)
           .str.replace(r"\s+", " ", regex=True).str.strip().str.strip(":"))
    return out.where(out != "", None)


def clean_text(s: pd.Series) -> pd.Series:
    out = s.str.replace(r"\s+", " ", regex=True).str.strip()
    return out.where(out != "", None)


def to_bool(s: pd.Series) -> pd.Series:
    return s.str.strip().str.upper().map({"Y": True, "N": False, "YES": True, "NO": False})


def to_date(s: pd.Series, src, keys, field) -> pd.Series:
    d = pd.to_datetime(s.where(s.str.strip() != ""), format="%Y%m%d", errors="coerce")
    bad = d.isna() & (s.str.strip() != "")
    log(src, keys[bad], field, s[bad], "set NULL: not a valid YYYYMMDD date")
    return d


def to_int(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.where(s.str.strip() != ""), errors="coerce").astype("Int64")


def model_year(s: pd.Series, src, keys) -> pd.Series:
    y = to_int(s)
    y = y.where(y != 9999)                      # 9999 = unknown per data dictionary
    bad = y.notna() & ((y < 1949) | (y > 2030))
    log(src, keys[bad], "YEARTXT", s[bad], "set NULL: model year outside 1949-2030")
    return y.where(~bad)


def log(src, keys, field, raw, action):
    for k, v in zip(keys, raw):
        issues.append((src, str(k), field, None if v is None else str(v), action))


# PII scrubbing for owner narratives (phone numbers, e-mail addresses, 17-char VINs)
PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
VIN = re.compile(r"\b(?=[A-HJ-NPR-Z0-9]*\d)(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b")


def scrub(text: pd.Series) -> tuple[pd.Series, int]:
    before = text.copy()
    text = text.str.replace(EMAIL, "[EMAIL]", regex=True)
    text = text.str.replace(PHONE, "[PHONE]", regex=True)
    text = text.str.replace(VIN, "[VIN]", regex=True)
    return text, int((before != text).sum())


# ---------------------------------------------------------------------------
# per-file cleaning
# ---------------------------------------------------------------------------
def clean_complaints() -> pd.DataFrame:
    src = "COMPLAINTS_RECEIVED_2025-2026.txt"
    raw = read_flat(COMPLAINTS_FILE, 51)
    n_raw = len(raw)
    raw = raw[raw[45] == "V"].reset_index(drop=True)          # vehicles only (PROD_TYPE)
    keys = raw[1]
    df = pd.DataFrame({
        "odino": to_int(raw[1]),
        "mfr_name": norm_name(raw[2]),
        "make": norm_name(raw[3]),
        "model": norm_name(raw[4]),
        "model_year": model_year(raw[5], src, keys),
        "crash": to_bool(raw[6]),
        "fire": to_bool(raw[8]),
        "fail_date": to_date(raw[7], src, keys, "FAILDATE"),
        "injured": to_int(raw[9]),
        "deaths": to_int(raw[10]),
        "component": norm_component(raw[11]),
        "consumer_state": raw[13].str.strip().str.upper(),
        "received_date": to_date(raw[16], src, keys, "LDATE"),
        "miles": to_int(raw[17]),
        "description": clean_text(raw[19]),
        "complaint_source": raw[20].str.strip(),
        "police_report": to_bool(raw[21]),
        "vehicle_speed": to_int(raw[31]),
        "medical_attention": to_bool(raw[47]),
        "towed": to_bool(raw[48]),
        "incident_state": raw[49].str.strip().str.upper(),
    })

    # --- rule-based fixes, each one logged to load_issues -----------------
    for col, field in (("consumer_state", "STATE"), ("incident_state", "STATE_OF_INCIDENT")):
        s = df[col]
        bad = (s != "") & ~s.isin(VALID_STATES)
        log(src, keys[bad], field, s[bad], "set NULL: not a valid US state/territory code")
        df[col] = s.where(s.isin(VALID_STATES), None)

    bad = df["vehicle_speed"].notna() & (df["vehicle_speed"] > 200)
    log(src, keys[bad], "VEH_SPEED", df.loc[bad, "vehicle_speed"], "set NULL: speed > 200 mph")
    df.loc[bad, "vehicle_speed"] = pd.NA

    # NHTSA turned blank numerics into 0 in 2021, so miles = 0 means "not reported".
    df.loc[df["miles"] == 0, "miles"] = pd.NA
    bad = df["miles"].notna() & (df["miles"] > 1_500_000)
    log(src, keys[bad], "MILES", df.loc[bad, "miles"], "set NULL: mileage > 1,500,000")
    df.loc[bad, "miles"] = pd.NA

    for col in ("injured", "deaths"):
        bad = df[col].isna() | (df[col] < 0) | (df[col] > 99)
        log(src, keys[bad & df[col].notna()], col.upper(), df.loc[bad & df[col].notna(), col],
            "set 0: count outside 0-99")
        df.loc[bad, col] = 0

    fd, rd = df["fail_date"], df["received_date"]
    bad = fd.notna() & (fd < MIN_DATE)
    log(src, keys[bad], "FAILDATE", fd[bad].dt.strftime("%Y%m%d"),
        "set NULL: placeholder/implausible date before 1949 (e.g. 19691231)")
    df.loc[bad, "fail_date"] = pd.NaT
    fd = df["fail_date"]
    bad = fd.notna() & rd.notna() & (fd > rd)
    log(src, keys[bad], "FAILDATE", fd[bad].dt.strftime("%Y%m%d"),
        "set NULL: failure date after date complaint was received")
    df.loc[bad, "fail_date"] = pd.NaT
    # A vehicle cannot fail before it exists: model year Y is sold from roughly
    # Jan 1 of Y-1. Catches the 19691231 "epoch" placeholder used in the raw file.
    fd = df["fail_date"]
    bad = (fd.notna() & df["model_year"].notna()
           & (fd.dt.year < (df["model_year"].fillna(0).astype(int) - 1)))
    log(src, keys[bad], "FAILDATE", fd[bad].dt.strftime("%Y%m%d"),
        "set NULL: failure date earlier than the vehicle's model year - 1 (e.g. 19691231 placeholder)")
    df.loc[bad, "fail_date"] = pd.NaT

    bad = df["make"].isna() | df["model"].isna() | df["received_date"].isna() | df["description"].isna()
    log(src, keys[bad], "MAKETXT/MODELTXT/LDATE/CDESCR", ["missing"] * int(bad.sum()),
        "row skipped: required field missing")
    df = df[~bad]

    df["description"], n_redacted = scrub(df["description"])
    print(f"  complaints: {n_raw:,} raw rows -> {len(df):,} vehicle complaint-component rows "
          f"({df['odino'].nunique():,} complaints); {n_redacted:,} rows had PII redacted")
    return df


def clean_recalls() -> pd.DataFrame:
    src = "FLAT_RCL_POST_2010.txt"
    raw = read_flat(RECALLS_FILE, 29)
    n_raw = len(raw)
    raw = raw[raw[10] == "V"].reset_index(drop=True)          # vehicle recalls only
    keys = raw[1]
    df = pd.DataFrame({
        "campaign_no": raw[1].str.strip(),
        "make": norm_name(raw[2]),
        "model": norm_name(raw[3]),
        "model_year": model_year(raw[4], src, keys),
        "mfr_campaign_no": clean_text(raw[5]),
        "component": norm_component(raw[6]),
        "filer_name": norm_name(raw[7]),
        "mfg_begin_date": to_date(raw[8], src, keys, "BGMAN"),
        "mfg_end_date": to_date(raw[9], src, keys, "ENDMAN"),
        "potentially_affected": to_int(raw[11]),
        "owner_notify_date": to_date(raw[12], src, keys, "ODATE"),
        "influenced_by": raw[13].str.strip().replace("", None),
        "vehicle_mfr_name": norm_name(raw[14]),
        "report_received_date": to_date(raw[15], src, keys, "RCDATE"),
        "fmvss": clean_text(raw[18]),
        "defect_summary": clean_text(raw[19]),
        "consequence_summary": clean_text(raw[20]),
        "corrective_action": clean_text(raw[21]),
        "notes": clean_text(raw[22]),
        "do_not_drive": to_bool(raw[27]),
        "park_outside": to_bool(raw[28]),
    })
    for col in ("mfg_begin_date", "mfg_end_date", "owner_notify_date"):
        bad = df[col].notna() & (df[col] < MIN_DATE)
        df.loc[bad, col] = pd.NaT
    bad = ~df["campaign_no"].str.match(r"^\d{2}V[0-9A-Z]{6}$")   # e.g. 24V123000, 21V00H000
    log(src, keys[bad], "CAMPNO", df.loc[bad, "campaign_no"], "row skipped: malformed campaign number")
    bad |= df["make"].isna() | df["model"].isna() | df["component"].isna() | df["filer_name"].isna()
    df = df[~bad]
    campaigns = (df.drop(columns=["make", "model", "model_year", "component", "vehicle_mfr_name"])
                 .drop_duplicates("campaign_no"))
    rows = df[["campaign_no", "make", "model", "model_year", "component", "vehicle_mfr_name"]].drop_duplicates()
    print(f"  recalls: {n_raw:,} raw rows -> {len(df):,} vehicle recall rows "
          f"({len(campaigns):,} campaigns, {len(rows):,} distinct campaign/vehicle/component rows)")
    return campaigns, rows


def clean_investigations() -> pd.DataFrame:
    src = "FLAT_INV.txt"
    raw = read_flat(INVESTIGATIONS_FILE, 11)
    n_raw = len(raw)
    raw = raw[raw[6] >= INVESTIGATIONS_SINCE].reset_index(drop=True)
    keys = raw[0]
    df = pd.DataFrame({
        "action_no": raw[0].str.strip(),
        "make": norm_name(raw[1]),
        "model": norm_name(raw[2]),
        "model_year": model_year(raw[3], src, keys),
        "component": norm_component(raw[4]),
        "mfr_name": norm_name(raw[5]),
        "open_date": to_date(raw[6], src, keys, "ODATE"),
        "close_date": to_date(raw[7], src, keys, "CDATE"),
        "campaign_no": raw[8].str.strip().replace("", None),
        "subject": clean_text(raw[9]),
        "summary": clean_text(raw[10]),
    })
    bad = df["close_date"].notna() & (df["close_date"] < df["open_date"])
    bad_actions = df.loc[bad].drop_duplicates("action_no")
    log(src, bad_actions["action_no"], "CDATE", bad_actions["close_date"].dt.strftime("%Y%m%d"),
        "set NULL: close date before open date")
    df.loc[bad, "close_date"] = pd.NaT
    df = df[df["make"].notna() & df["model"].notna() & df["component"].notna() & df["subject"].notna()]
    actions = df[["action_no", "mfr_name", "open_date", "close_date", "subject", "summary"]]         .drop_duplicates("action_no")
    rows = df[["action_no", "make", "model", "model_year", "component", "mfr_name", "campaign_no"]]         .drop_duplicates()
    print(f"  investigations: {n_raw:,} raw rows -> {len(df):,} rows opened since 2010 "
          f"({len(actions):,} investigations, {len(rows):,} distinct vehicle/component/recall rows)")
    return actions, rows


# ---------------------------------------------------------------------------
# COPY a DataFrame into a staging table
# ---------------------------------------------------------------------------
def copy_df(conn, df: pd.DataFrame, table: str) -> None:
    buf = io.StringIO()
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[col]):
            out[col] = out[col].dt.strftime("%Y-%m-%d")
    out.to_csv(buf, index=False, header=False, na_rep="\\N", quoting=csv.QUOTE_MINIMAL)
    buf.seek(0)
    cols = ", ".join(out.columns)
    with conn.cursor() as cur:
        cur.copy_expert(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", buf)
    conn.commit()


# ---------------------------------------------------------------------------
# SYNTHETIC application data (users, garages, alerts, annotations)
# ---------------------------------------------------------------------------
FIRST = ["Avery", "Jordan", "Riley", "Casey", "Morgan", "Taylor", "Quinn", "Parker", "Rowan",
         "Sasha", "Devon", "Emerson", "Hayden", "Jamie", "Kai", "Logan", "Micah", "Noel",
         "Reese", "Skyler"]
LAST = ["Patel", "Garcia", "Nguyen", "Smith", "Okafor", "Kim", "Rossi", "Haddad", "Silva",
        "Novak", "Ito", "Mensah", "Larsen", "Cohen", "Dubois", "Rao", "Walker", "Fischer"]
NICKNAMES = ["Daily driver", "Family hauler", "Weekend car", "Work truck", "Commuter",
             "Teen's first car", "Road-trip car", "Second car"]
LABELS = ["needs_review", "possible_pattern", "verified_pattern", "duplicate", "not_safety_related"]
ROLES = ["owner"] * 20 + ["buyer"] * 8 + ["analyst"] * 8 + ["admin"] * 4


def seed_synthetic(conn, seed: int = 532) -> None:
    rng = random.Random(seed)
    cur = conn.cursor()
    cur.execute("SET search_path TO dr, public; SET app.actor = 'synthetic_seed'")

    states = sorted(VALID_STATES - {"AA", "AE", "AP", "FM", "MH", "PW", "AS", "MP"})
    user_ids = {}
    for i, role in enumerate(ROLES, start=1):
        first, last = rng.choice(FIRST), rng.choice(LAST)
        cur.execute(
            """INSERT INTO users (email, display_name, role, home_state, is_synthetic)
               VALUES (%s, %s, %s, %s, TRUE) RETURNING user_id""",
            (f"{first}.{last}{i:02d}@example.com".lower(), f"{first} {last}", role, rng.choice(states)))
        user_ids.setdefault(role, []).append(cur.fetchone()[0])

    # garage vehicles: drawn from the 300 most-complained-about variants with a known year
    cur.execute("""
        SELECT v.make, v.model, v.model_year
        FROM complaints c JOIN v_vehicle v ON v.variant_id = c.variant_id
        WHERE v.model_year IS NOT NULL
        GROUP BY v.make, v.model, v.model_year ORDER BY count(*) DESC LIMIT 300""")
    popular = cur.fetchall()
    cur.execute("SELECT group_id FROM component_groups WHERE name IN "
                "('ENGINE','ELECTRICAL SYSTEM','POWER TRAIN','SERVICE BRAKES','AIR BAGS','STEERING')")
    groups = [r[0] for r in cur.fetchall()]

    for uid in user_ids["owner"] + user_ids["buyer"]:
        n = rng.randint(1, 3) if uid in user_ids["owner"] else rng.randint(1, 2)
        for nick in rng.sample(NICKNAMES, n):
            make, model, year = rng.choice(popular)
            cur.execute("SELECT add_garage_vehicle(%s, %s, %s, %s::smallint, %s, %s)",
                        (uid, make, model, year, nick, rng.randint(1_000, 140_000)))
            gid = cur.fetchone()[0]
            cur.execute("UPDATE garage_vehicles SET purchase_date = %s WHERE garage_id = %s",
                        (date(year - 1, 9, 1) + timedelta(days=rng.randint(0, 1500)), gid))
            if rng.random() < 0.5:   # some users add a component-specific alert
                cur.execute("""INSERT INTO alert_rules (garage_id, group_id, min_complaints, window_days)
                               VALUES (%s, %s, %s, %s)""",
                            (gid, rng.choice(groups), rng.choice([3, 5, 10]), rng.choice([30, 60, 90])))

    # analyst annotations on severe complaints
    cur.execute("""SELECT odino FROM complaints WHERE crash OR fire OR injured > 0
                   ORDER BY odino""")
    severe = [r[0] for r in cur.fetchall()]
    reviewers = user_ids["analyst"] + user_ids["admin"]
    for odino in rng.sample(severe, 150):
        label = rng.choice(LABELS)
        cur.execute("""INSERT INTO annotations (odino, user_id, label, note)
                       VALUES (%s, %s, %s, %s)""",
                    (odino, rng.choice(reviewers), label,
                     f"[synthetic] auto-generated {label.replace('_', ' ')} note"))
    conn.commit()
    cur.close()
    print("  synthetic users, garages, alerts and annotations created (seed=532)")


# ---------------------------------------------------------------------------
COUNT_TABLES = ["manufacturers", "makes", "models", "vehicle_variants", "component_groups",
                "components", "complaints", "complaint_components", "recalls", "recall_vehicles",
                "investigation_types", "investigations", "investigation_vehicles",
                "investigation_recalls", "us_states", "users", "garage_vehicles", "alert_rules",
                "annotations", "audit_log", "load_issues", "mv_monthly_complaints"]


def report_counts(conn) -> str:
    lines = [f"{'table':<26}{'rows':>12}", "-" * 38]
    with conn.cursor() as cur:
        for t in COUNT_TABLES:
            cur.execute(f"SELECT count(*) FROM dr.{t}")
            lines.append(f"{t:<26}{cur.fetchone()[0]:>12,}")
        lines += ["", "load issues by field/action:"]
        cur.execute("""SELECT source_file, field_name, action, count(*) FROM dr.load_issues
                       GROUP BY 1,2,3 ORDER BY 4 DESC""")
        for f, field, action, n in cur.fetchall():
            lines.append(f"  {n:>7,}  {f:<34} {field:<20} {action}")
    return "\n".join(lines)


def main() -> int:
    t0 = time.time()
    for f in (COMPLAINTS_FILE, RECALLS_FILE, INVESTIGATIONS_FILE):
        if not f.exists():
            print(f"missing {f}. Run: python scripts/download_data.py")
            return 1

    ensure_database()
    conn = connect()
    print("1/6 creating schema")
    run_sql_file(conn, "01_schema.sql")

    print("2/6 cleaning raw files and loading staging tables")
    copy_df(conn, clean_complaints(), "staging.complaint_rows")
    campaigns, recall_rows = clean_recalls()
    copy_df(conn, campaigns, "staging.recall_campaigns")
    copy_df(conn, recall_rows, "staging.recall_rows")
    del campaigns, recall_rows
    actions, inv_rows = clean_investigations()
    copy_df(conn, actions, "staging.investigation_actions")
    copy_df(conn, inv_rows, "staging.investigation_rows")
    del actions, inv_rows
    copy_df(conn, pd.DataFrame(issues, columns=["source_file", "source_key", "field_name",
                                                "raw_value", "action"]), "staging.load_issues")

    print("3/6 transforming staging -> normalized tables")
    run_sql_file(conn, "02_transform.sql")
    print("4/6 triggers, functions, views")
    run_sql_file(conn, "03_triggers_views.sql")
    print("5/6 synthetic application data")
    seed_synthetic(conn)
    print("6/6 record counts")
    with conn.cursor() as cur:
        cur.execute("REFRESH MATERIALIZED VIEW dr.mv_monthly_complaints; ANALYZE;")
    conn.commit()
    report = report_counts(conn)
    conn.close()

    print(report)
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "load_report.txt").write_text(report + "\n", encoding="utf-8")
    print(f"\nfinished in {time.time() - t0:.0f}s; counts saved to outputs/load_report.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
