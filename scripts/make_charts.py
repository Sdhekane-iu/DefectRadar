"""Make the report charts from database queries and save them to outputs/.

Usage (from the repository root, after load_data.py):
    python scripts/make_charts.py
    python scripts/make_charts.py --make HONDA --model ACCORD --year 2018

Charts (each one is the result of a query in app/queries.py):
  chart_1_national_trend.png    complaints per month, six largest component categories
  chart_2_vehicle_profile.png   one vehicle: complaints per category, coloured by recall status (Q1)
  chart_3_spikes.png            early-warning spikes, last 3 months vs 6-month baseline (Q2)
  chart_4_recall_lag.png        complaints in the 60 days before recent recalls (Q6)
A plain-text summary of the numbers behind them goes to outputs/charts_summary.txt.
"""
import argparse
import sys
from datetime import date
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd

from db import OUT_DIR, ROOT, connect

sys.path.insert(0, str(ROOT / "app"))
import queries as q  # noqa: E402  (shared SQL with the web app)

GREY, RED = "#8c99a6", "#d1495b"
PALETTE = ["#2a6f97", "#d1495b", "#edae49", "#66a182", "#8d5a97", "#00798c"]


def run(conn, sql, params=None) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute("SET search_path TO dr, public")
        cur.execute(sql, params)
        df = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    conn.rollback()
    for col in df.columns:
        if df[col].dtype == object:
            try:
                df[col] = pd.to_numeric(df[col])
            except (ValueError, TypeError):
                pass
    return df


def nice(name: str) -> str:
    """Title-case a vehicle/manufacturer name but keep short acronyms (GMC, LLC, FCA, US)."""
    def word(w):
        core = w.strip("(),.")
        return w if core.isalpha() and len(core) <= 3 else w.title()
    return " ".join(word(w) for w in str(name).split())


def style(ax, title, xlabel=None):
    # figure-level title, left-aligned, so long y-axis labels cannot push it off the page
    ax.figure.suptitle(title, x=0.01, ha="left", fontsize=12, fontweight="bold")
    if xlabel:
        ax.set_xlabel(xlabel)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="x" if ax.get_xlabel() else "y", alpha=0.3)


def save(fig, name, source):
    fig.text(0.01, 0.01, f"Source: DefectRadar database (NHTSA ODI data). Query: {source}",
             fontsize=8, color="#666")
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    path = OUT_DIR / name
    fig.savefig(path, dpi=160)
    plt.close(fig)
    print(f"saved {path.relative_to(ROOT)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--make", default="FORD")
    ap.add_argument("--model", default="ESCAPE")
    ap.add_argument("--year", type=int, default=2017)
    args = ap.parse_args()
    OUT_DIR.mkdir(exist_ok=True)
    conn = connect()
    summary = []

    # 1. national monthly trend ------------------------------------------------
    m = run(conn, q.NATIONAL_MONTHLY_BY_CATEGORY)
    m["month"] = pd.to_datetime(m["month"])
    top = m.groupby("category")["complaints"].sum().nlargest(6).index
    fig, ax = plt.subplots(figsize=(10, 5))
    for color, cat in zip(PALETTE, top):
        s = m[m["category"] == cat]
        ax.plot(s["month"], s["complaints"], marker="o", ms=3, lw=2, color=color, label=cat.title())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax.set_ylabel("complaints per month")
    style(ax, "Complaints per month, six largest component categories")
    ax.legend(frameon=False, ncols=3, fontsize=9, loc="upper left")
    save(fig, "chart_1_national_trend.png", "NATIONAL_MONTHLY_BY_CATEGORY (mv_monthly_complaints)")
    summary.append("Chart 1, complaints per category over the whole period:\n"
                   + m.groupby("category")["complaints"].sum().nlargest(6).to_string())

    # 2. one vehicle's risk profile (Q1) ----------------------------------------
    vid = run(conn, "SELECT variant_id FROM v_vehicle WHERE make = %s AND model = %s AND model_year = %s",
              (args.make.upper(), args.model.upper(), args.year))
    if vid.empty:
        print(f"vehicle {args.year} {args.make} {args.model} not found; skipping chart 2")
    else:
        rp = run(conn, q.RISK_PROFILE, {"variant_id": int(vid.iat[0, 0])})
        rp = rp[rp["complaints"] > 0].sort_values("complaints").tail(12)
        fig, ax = plt.subplots(figsize=(10, 5.5))
        colors = [GREY if r > 0 else RED for r in rp["recalls"]]
        ax.barh(rp["component_category"].str.title(), rp["complaints"], color=colors)
        for y, (c, r) in enumerate(zip(rp["complaints"], rp["recalls"])):
            ax.text(c, y, f"  {c}  ({r} recall{'s' if r != 1 else ''})", va="center", fontsize=9)
        ax.margins(x=0.25)
        style(ax, f"{args.year} {nice(args.make)} {nice(args.model)}: complaints by component "
                  f"(red = no recall for that component yet)", "complaints")
        save(fig, "chart_2_vehicle_profile.png", "RISK_PROFILE (Q1)")
        summary.append(f"Chart 2, {args.year} {args.make} {args.model}:\n"
                       + rp.sort_values("complaints", ascending=False).to_string(index=False))

    # 3. early-warning spikes (Q2) ---------------------------------------------
    sp = run(conn, q.SPIKES, {"min_recent": 15, "limit": 12})
    if not sp.empty:
        sp["label"] = (sp["make"].map(nice) + " " + sp["model"].map(nice) + " "
                       + sp["model_year"].astype(str) + " · " + sp["component_category"].str.title())
        sp = sp.iloc[::-1]
        fig, ax = plt.subplots(figsize=(10, 5.5))
        ax.barh(sp["label"], sp["spike_ratio"], color=PALETTE[0])
        for y, (r, n) in enumerate(zip(sp["spike_ratio"], sp["recent_3m"])):
            ax.text(r, y, f"  {r:g}x  ({n} in 3 months)", va="center", fontsize=9)
        ax.margins(x=0.35)
        style(ax, "Early-warning spikes: last 3 months vs the 6 months before", "spike ratio")
        save(fig, "chart_3_spikes.png", "SPIKES (Q2)")
        summary.append("Chart 3, top spikes:\n" + sp.iloc[::-1].drop(columns="label").to_string(index=False))

    # 4. recall lag (Q6) ----------------------------------------------------------
    lag = run(conn, q.RECALL_LAG, {"since": date(2025, 3, 1), "limit": 12})
    if not lag.empty:
        lag["label"] = (lag["campaign_no"] + " · " + lag["filed_by"].str.slice(0, 24).map(nice)
                        + " · " + lag["component_category"].str.title())
        lag = lag.iloc[::-1]
        fig, ax = plt.subplots(figsize=(10, 5.5))
        ax.barh(lag["label"], lag["complaints_60d_before"], color=PALETTE[3])
        ax.bar_label(ax.containers[0], padding=3, fontsize=9)
        ax.margins(x=0.12)
        style(ax, "Owner complaints in the 60 days before each recall was filed (recalls since Mar 2025)",
              "complaints about the same vehicle and component")
        save(fig, "chart_4_recall_lag.png", "RECALL_LAG (Q6)")
        summary.append("Chart 4, recall lag:\n"
                       + lag.iloc[::-1].drop(columns=["label", "consequence_summary"]).to_string(index=False))

    conn.close()
    (OUT_DIR / "charts_summary.txt").write_text("\n\n".join(summary) + "\n", encoding="utf-8")
    print("saved outputs/charts_summary.txt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
