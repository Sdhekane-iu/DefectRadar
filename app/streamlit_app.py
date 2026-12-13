"""DefectRadar web app (Streamlit + PostgreSQL).

Run from the repository root:
    streamlit run app/streamlit_app.py

Pages
  Overview            nationwide KPIs and charts
  Vehicle lookup      risk profile, monthly trend, recalls, investigations (Read)
  Complaint search    full-text search over complaint narratives (Read/Search)
  My garage           saved vehicles and alert rules (Create/Read/Update/Delete)
  Analyst workbench   early-warning queries + complaint annotations (CRUD)
  Admin & integrity   users (CRUD), audit trail, live constraint checks, load issues

The "Acting as" user in the sidebar is written to the audit log for every change
(SET app.actor). Business rules live in the database (CHECK constraints, foreign
keys, triggers); the app shows the database's message when it rejects a write.
"""
from __future__ import annotations

import re
from datetime import date

import altair as alt
import pandas as pd
import streamlit as st

import database as db
import queries as q

st.set_page_config(page_title="DefectRadar", page_icon=":material/radar:", layout="wide")

LABELS = ["needs_review", "possible_pattern", "verified_pattern", "duplicate", "not_safety_related"]
ROLES = ["owner", "buyer", "analyst", "admin"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
@st.cache_data(ttl=600, show_spinner=False)
def cached(sql: str, params: dict | None = None) -> pd.DataFrame:
    """Cache read-only results that do not change while the app runs."""
    return db.query(sql, params)


def flash(message: str, kind: str = "success") -> None:
    st.session_state["_flash"] = (kind, message)


def show_flash() -> None:
    if "_flash" in st.session_state:
        kind, message = st.session_state.pop("_flash")
        getattr(st, kind)(message)


def write(sql: str, params: dict, success: str) -> pd.DataFrame | int | None:
    """Run one write as the acting user. On success: flash + rerun. On error: show why."""
    try:
        result = db.execute(sql, params, actor=actor_email())
    except Exception as exc:  # the database rejected it: show which rule and why
        st.error(db.explain_error(exc))
        return None
    changed = (not result.empty) if isinstance(result, pd.DataFrame) else result > 0
    if not changed:
        st.warning("Nothing was changed (the row was not found, or it does not belong to this user).")
        return None
    flash(success)
    st.rerun()


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]<>()#+\-.!|~$])")


def val(x, default=""):
    """pandas turns missing values into NaN or None; give a plain default instead."""
    try:
        return default if x is None or pd.isna(x) else x
    except (TypeError, ValueError):
        return x


def md_escape(text) -> str:
    return _MD_SPECIAL.sub(r"\\\1", str(val(text)))


def highlight(snippet: str) -> str:
    """ts_headline marks matches with ⟦ ⟧; escape the text, then bold the matches."""
    return md_escape(snippet).replace("⟦", "**").replace("⟧", "**")


def article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def vehicle_label(row) -> str:
    return f"{row['make']} {row['model']} {row['model_year']}"


def table(df: pd.DataFrame, **kwargs) -> None:
    st.dataframe(df, hide_index=True, width="stretch", **kwargs)


# ---------------------------------------------------------------------------
# acting user (sidebar)
# ---------------------------------------------------------------------------
def load_users() -> pd.DataFrame:
    return db.query(q.USERS_FOR_PICKER)


def actor() -> dict:
    return st.session_state["actor"]


def actor_email() -> str:
    return actor()["email"]


def sidebar() -> str:
    st.sidebar.title(":material/radar: DefectRadar")
    st.sidebar.caption("Early warning for vehicle safety defects · NHTSA data · PostgreSQL")
    page = st.sidebar.radio("Page", ["Overview", "Vehicle lookup", "Complaint search", "My garage",
                                     "Analyst workbench", "Admin & integrity"])
    users = load_users()
    ids = users["user_id"].tolist()
    current = st.session_state.get("actor_id")
    if current not in ids:
        current = int(users.loc[users["role"] == "owner", "user_id"].iloc[0]) if (users["role"] == "owner").any() else ids[0]
    labels = {int(r.user_id): f"{r.display_name} · {r.role} · #{r.user_id}" for r in users.itertuples()}
    st.sidebar.divider()
    chosen = st.sidebar.selectbox("Acting as", ids, index=ids.index(current), format_func=lambda i: labels[i],
                                  help="Demo login. Every change is recorded in audit_log under this user's e-mail.")
    st.session_state["actor_id"] = chosen
    row = users.loc[users["user_id"] == chosen].iloc[0]
    st.session_state["actor"] = {"user_id": int(row.user_id), "email": row.email,
                                 "display_name": row.display_name, "role": row.role}
    st.sidebar.caption(f"Role **{row.role}** · {row.email}")
    st.sidebar.divider()
    st.sidebar.caption("Data: NHTSA ODI complaints (2025-01 to 2026-11), recalls and investigations since 2010. "
                       "Users, garages, alerts and annotations are synthetic (@example.com).")
    return page


# ---------------------------------------------------------------------------
# shared widgets
# ---------------------------------------------------------------------------
def vehicle_picker(key: str, default=("FORD", "ESCAPE", 2017)) -> dict | None:
    """Make -> model -> year pickers that only offer vehicles with complaints."""
    c1, c2, c3 = st.columns([2, 3, 1])
    makes = cached(q.MAKES_WITH_COMPLAINTS)["make"].tolist()
    make = c1.selectbox("Make", makes, index=makes.index(default[0]) if default[0] in makes else 0,
                        key=f"{key}_make")
    models = cached(q.MODELS_FOR_MAKE, {"make": make})["model"].tolist()
    if not models:
        st.info("No complaints for this make.")
        return None
    model_default = models.index(default[1]) if make == default[0] and default[1] in models else 0
    model = c2.selectbox("Model", models, index=model_default, key=f"{key}_model_{make}")
    years = cached(q.YEARS_FOR_MODEL, {"make": make, "model": model})
    if years.empty:
        st.info("No complaints with a known model year for this model.")
        return None
    year_list = years["model_year"].astype(int).tolist()
    year_default = year_list.index(default[2]) if (make, model) == default[:2] and default[2] in year_list else 0
    year = c3.selectbox("Year", year_list, index=year_default, key=f"{key}_year_{make}_{model}")
    variant_id = int(years.loc[years["model_year"] == year, "variant_id"].iloc[0])
    return {"make": make, "model": model, "year": int(year), "variant_id": variant_id}


def add_to_garage_form(vehicle: dict, key: str) -> None:
    with st.form(key, clear_on_submit=False):
        st.markdown(f"**Add the {vehicle['year']} {vehicle['make']} {vehicle['model']} "
                    f"to {actor()['display_name']}'s garage**")
        c1, c2 = st.columns(2)
        nickname = c1.text_input("Nickname", placeholder="e.g. Daily driver", max_chars=40)
        odometer = c2.number_input("Odometer (miles)", min_value=0, value=None, step=1000)
        if st.form_submit_button("Add to garage", type="primary"):
            write(q.ADD_GARAGE_VEHICLE,
                        {"user_id": actor()["user_id"], "make": vehicle["make"], "model": vehicle["model"],
                         "year": vehicle["year"], "nickname": nickname.strip(),
                         "odometer": None if odometer is None else int(odometer)},
                        f"Added '{nickname.strip()}' to the garage with 2 default alert rules "
                        f"(one transaction: add_garage_vehicle()).")


def line_chart(df: pd.DataFrame, x: str, y: str, color: str, title: str, height: int = 340,
               rules: pd.DataFrame | None = None):
    """Line chart over months. `rules` (campaign_no, report_received_date, ...) adds a dashed
    vertical line for each recall filed inside the charted period."""
    data = df.copy()
    data[x] = pd.to_datetime(data[x])
    chart = (alt.Chart(data, title=title)
             .mark_line(point=True)
             .encode(x=alt.X(f"{x}:T", title=None, axis=alt.Axis(format="%b %Y")),
                     y=alt.Y(f"{y}:Q", title="complaints"),
                     color=alt.Color(f"{color}:N", title=None, legend=alt.Legend(orient="bottom", columns=3)),
                     tooltip=[alt.Tooltip(f"{x}:T", format="%B %Y"), color, y])
             .properties(height=height))
    if rules is not None and not rules.empty:
        r = rules.copy()
        r["recall_date"] = pd.to_datetime(r["report_received_date"])
        r = r[(r["recall_date"] >= data[x].min()) & (r["recall_date"] <= data[x].max() + pd.offsets.MonthEnd(1))]
        if not r.empty:
            chart = chart + (alt.Chart(r.drop(columns=["report_received_date"]))
                             .mark_rule(strokeDash=[6, 4], color="#444")
                             .encode(x="recall_date:T",
                                     tooltip=[alt.Tooltip("campaign_no", title="recall"),
                                              alt.Tooltip("recall_date:T", title="filed", format="%b %d, %Y"),
                                              alt.Tooltip("component_categories", title="components")]))
    st.altair_chart(chart, width="stretch")


def model_year_comparison(make: str, model: str) -> None:
    """Buyer view: every model year of one model side by side, plus a risk heatmap."""
    summary = cached(q.MODEL_YEAR_SUMMARY, {"make": make, "model": model})
    summary = summary[(summary["complaints"] > 0) | (summary["recalls"] > 0)]
    if summary.empty:
        st.info("No data for other model years.")
        return
    st.markdown(f"**Every model year of the {make} {model}, side by side.** Use it to compare years before buying.")
    table(summary)
    heat = cached(q.MODEL_YEAR_HEATMAP, {"make": make, "model": model})
    if heat.empty:
        return
    top = list(heat.groupby("component_category")["complaints"].sum().nlargest(10).index)
    heat = heat[heat["component_category"].isin(top)].copy()
    heat["model_year"] = heat["model_year"].astype(int).astype(str)
    half = float(heat["complaints"].max()) / 2
    base = alt.Chart(heat, title="Risk heatmap: complaints by model year and component category (top 10 categories)")
    rect = base.mark_rect().encode(
        x=alt.X("model_year:O", title="model year"),
        y=alt.Y("component_category:N", title=None, sort=top),
        color=alt.Color("complaints:Q", scale=alt.Scale(scheme="reds"), title="complaints"),
        tooltip=["model_year", "component_category", "complaints"])
    text = base.mark_text(fontSize=11).encode(
        x="model_year:O", y=alt.Y("component_category:N", sort=top), text="complaints:Q",
        color=alt.condition(alt.datum.complaints > half, alt.value("white"), alt.value("#222")))
    st.altair_chart((rect + text).properties(height=34 * len(top) + 60), width="stretch")


def _chartable(df: pd.DataFrame) -> pd.DataFrame:
    """Altair needs plain types: turn date objects into ISO strings."""
    out = df.copy()
    for col in out.columns:
        sample = out[col].dropna()
        if out[col].dtype == object and not sample.empty and isinstance(sample.iloc[0], date):
            out[col] = out[col].astype(str)
    return out


def hbar(df: pd.DataFrame, label: str, value: str, title: str, color: str | None = None,
         value_title: str | None = None, height: int | None = None, color_scale: alt.Scale | None = None):
    df = _chartable(df)
    enc = dict(y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(labelLimit=320)),
               x=alt.X(f"{value}:Q", title=value_title or value),
               tooltip=list(df.columns))
    if color:
        enc["color"] = alt.Color(f"{color}:N", title=None, legend=alt.Legend(orient="bottom"),
                                 scale=color_scale or alt.Undefined)
    chart = (alt.Chart(df, title=title).mark_bar()
             .encode(**enc).properties(height=height or max(160, 26 * len(df))))
    st.altair_chart(chart, width="stretch")


# ---------------------------------------------------------------------------
# pages
# ---------------------------------------------------------------------------
def page_overview():
    st.title("DefectRadar")
    st.markdown("Owner complaints to NHTSA often pile up **months before** an official recall. "
                "DefectRadar puts NHTSA's complaint, recall and investigation files into one relational "
                "database so owners, used-car buyers and safety analysts can spot a pattern early.")
    k = cached(q.OVERVIEW_KPIS).iloc[0]
    c = st.columns(5)
    c[0].metric("Complaints", f"{int(k.complaints):,}")
    c[1].metric("Crash / fire / injury", f"{int(k.severe_complaints):,}")
    c[2].metric("Recalls", f"{int(k.recalls):,}")
    c[3].metric("Investigations", f"{int(k.investigations):,}")
    c[4].metric("Vehicle variants", f"{int(k.vehicle_variants):,}")
    st.caption(f"Complaints received {k.first_complaint:%b %d, %Y} to {k.last_complaint:%b %d, %Y}. "
               "Recalls and investigations since 2010.")

    monthly = cached(q.NATIONAL_MONTHLY_BY_CATEGORY)
    top = monthly.groupby("category")["complaints"].sum().nlargest(6).index
    line_chart(monthly[monthly["category"].isin(top)], "month", "complaints", "category",
               "Complaints per month, six largest component categories (complete months, from mv_monthly_complaints)")

    left, right = st.columns(2)
    with left:
        tv = cached(q.TOP_VEHICLES, {"limit": 12})
        hbar(tv, "vehicle", "complaints", "Most-complained-about vehicles", value_title="complaints")
    with right:
        st.markdown("#### How to use it")
        st.markdown(
            "- **Vehicle lookup**: complaints, recalls and investigations for one make/model/year, "
            "and every model year compared side by side.\n"
            "- **Complaint search**: full-text search of owner narratives.\n"
            "- **My garage**: save vehicles and alert rules (create, update, delete).\n"
            "- **Analyst workbench**: complaint spikes, unrecalled hotspots, recall lag, annotations.\n"
            "- **Admin & integrity**: users, the audit trail, and live tests of the database rules.\n\n"
            "Pick who you are acting as in the sidebar. Owners manage garages; analysts and admins annotate.")


def page_vehicle():
    st.title("Vehicle lookup")
    show_flash()
    st.caption("Complaints, recalls and investigations for one vehicle, joined through the "
               "manufacturers → makes → models → vehicle_variants hierarchy.")
    v = vehicle_picker("lookup")
    if not v:
        return
    params = {"variant_id": v["variant_id"]}
    s = db.query(q.VEHICLE_SUMMARY, params).iloc[0]
    c = st.columns(5)
    c[0].metric("Complaints", f"{int(s.complaints):,}")
    c[1].metric("Crash / fire / injury", f"{int(s.severe):,}")
    c[2].metric("Last 90 days", f"{int(s.last_90_days):,}")
    c[3].metric("Recalls", f"{int(s.recalls):,}")
    c[4].metric("Investigations", f"{int(s.investigations):,}")

    t1, t2, t6, t3, t4, t5 = st.tabs(["Risk profile", "Monthly trend", "Compare model years", "Recalls",
                                      "Investigations", "Severe complaints"])
    with t1:
        rp = db.query(q.RISK_PROFILE, params)
        if rp.empty:
            st.info("No data for this vehicle.")
        else:
            chart_df = rp[rp["complaints"] > 0].copy()
            chart_df["recall status"] = chart_df["recalls"].map(
                lambda n: "has a recall" if n > 0 else "no recall yet")
            hbar(chart_df, "component_category", "complaints",
                 "Complaints by component category (red = no recall covers this category yet)",
                 color="recall status",
                 color_scale=alt.Scale(domain=["has a recall", "no recall yet"], range=["#8c99a6", "#d1495b"]))
            table(rp, column_config={"pct_of_complaints": st.column_config.NumberColumn("% of complaints",
                                                                                          format="%.1f%%")})
    with t2:
        tr = db.query(q.VEHICLE_MONTHLY_TREND, {**params, "top_n": 4})
        if tr.empty:
            st.info("No monthly data.")
        else:
            recalls = db.query(q.VEHICLE_RECALLS, params)
            line_chart(tr, "month", "complaints", "component_category",
                       "Complaints per month, top 4 categories; dashed lines = recalls filed "
                       "(the latest month is partial)",
                       rules=recalls[["campaign_no", "report_received_date", "component_categories"]])
    with t6:
        model_year_comparison(v["make"], v["model"])
    with t3:
        rc = db.query(q.VEHICLE_RECALLS, params)
        if rc.empty:
            st.info("No recalls in the database cover this vehicle.")
        else:
            table(rc[["campaign_no", "report_received_date", "filed_by", "component_categories",
                      "potentially_affected", "do_not_drive", "park_outside"]])
            for r in rc.head(8).itertuples():
                with st.expander(f"{r.campaign_no} · {r.report_received_date} · {r.component_categories}"):
                    st.markdown(f"**Defect:** {md_escape(val(r.defect_summary, '-'))}")
                    st.markdown(f"**Consequence:** {md_escape(val(r.consequence_summary, '-'))}")
                    st.markdown(f"**Remedy:** {md_escape(val(r.corrective_action, '-'))}")
    with t4:
        inv = db.query(q.VEHICLE_INVESTIGATIONS, params)
        if inv.empty:
            st.info("No NHTSA investigations in the database cover this vehicle.")
        else:
            table(inv)
    with t5:
        sv = db.query(q.VEHICLE_SEVERE_COMPLAINTS, {**params, "limit": 25})
        if sv.empty:
            st.info("No crash, fire or injury complaints.")
        else:
            table(sv, column_config={"description": st.column_config.TextColumn("narrative", width="large")})

    st.divider()
    add_to_garage_form(v, "lookup_add")


def page_search():
    st.title("Complaint search")
    st.caption("Full-text search on complaint narratives (generated tsvector column + GIN index). "
               'Search syntax: words, "exact phrase", OR, -exclude.')
    rng = cached(q.COMPLAINT_DATE_RANGE).iloc[0]
    text = st.text_input("Search narratives", value='"loss of power" highway',
                         placeholder='e.g. airbag warning light, "brake pedal" -recall')
    c1, c2, c3, c4 = st.columns([2, 3, 1, 2])
    makes = ["(any make)"] + cached(q.MAKES_WITH_COMPLAINTS)["make"].tolist()
    make = c1.selectbox("Make", makes, key="s_make")
    model = year = None
    if make != "(any make)":
        models = ["(any model)"] + cached(q.MODELS_FOR_MAKE, {"make": make})["model"].tolist()
        model = c2.selectbox("Model", models, key=f"s_model_{make}")
        if model != "(any model)":
            yrs = cached(q.YEARS_FOR_MODEL, {"make": make, "model": model})["model_year"].astype(int).tolist()
            year = c3.selectbox("Year", ["(any)"] + yrs, key=f"s_year_{make}_{model}")
            year = None if year == "(any)" else int(year)
        else:
            model = None
    dates = c4.date_input("Received between", (rng["first"], rng["last"]),
                          min_value=rng["first"], max_value=rng["last"])
    c5, c6, c7 = st.columns([3, 2, 3])
    categories = ["(any component)"] + cached(q.COMPONENT_CATEGORIES)["category"].tolist()
    category = c5.selectbox("Component category", categories, key="s_cat")
    states = ["(any state)"] + cached(q.US_STATES)["state_code"].tolist()
    state = c6.selectbox("Owner's state", states, key="s_state")
    severe = c7.checkbox("Only crash / fire / injury / fatal complaints")
    if not text.strip():
        st.info("Type something to search.")
        return
    if not isinstance(dates, tuple) or len(dates) != 2:
        st.info("Pick a start and an end date.")
        return
    params = {"q": text.strip(), "make": None if make == "(any make)" else make, "model": model,
              "year": year, "severe_only": severe, "date_from": dates[0], "date_to": dates[1], "limit": 50,
              "category": None if category == "(any component)" else category,
              "state": None if state == "(any state)" else state}
    try:
        total = int(db.scalar(q.COMPLAINT_SEARCH_COUNT, params))
        res = db.query(q.COMPLAINT_SEARCH, params)
    except Exception as exc:
        st.error(db.explain_error(exc))
        return
    st.markdown(f"**{total:,} matching complaints**, showing the {min(total, 50)} most relevant.")
    if res.empty:
        return
    table(res.drop(columns=["snippet"]))
    for r in res.head(15).itertuples():
        flags = "".join(f" · **{f}**" for f, on in (("crash", r.crash), ("fire", r.fire),
                                                   (f"{r.injured} injured", r.injured > 0),
                                                   (f"{r.deaths} deaths", r.deaths > 0)) if on)
        st.markdown(f"**{r.odino}** · {r.received_date} · {r.make} {r.model} {r.model_year} "
                    f"· rank {r.rank}{flags}  \n{highlight(r.snippet)}")

    st.divider()
    st.subheader("Complaint detail")
    odino = st.selectbox("Open a complaint", res["odino"].tolist(), key="s_detail")
    d = db.query(q.COMPLAINT_DETAIL, {"odino": int(odino)})
    if not d.empty:
        r = d.iloc[0]
        st.markdown(f"**{r.odino}** · {r.make} {r.model} {r.model_year} · received {r.received_date} · "
                    f"failed {val(r.fail_date, 'n/a')} · {val(r.miles, 'n/a')} miles · "
                    f"state {val(r.consumer_state, 'n/a')}")
        st.markdown(f"Components: {md_escape(r.components)}")
        st.markdown(md_escape(r.description))
        st.caption("To annotate this complaint, copy its number into Analyst workbench → Annotations.")


def page_garage():
    me = actor()
    st.title(f"My garage · {me['display_name']}")
    st.caption("CRUD on garage_vehicles and alert_rules. Adding a vehicle calls add_garage_vehicle(), which "
               "creates the garage row and two default alert rules in ONE transaction.")
    if me["role"] not in ("owner", "buyer"):
        st.info(f"You are acting as {article(me['role'])} **{me['role']}**. Garages are meant for owners and buyers, but you can still "
                "try it. Pick an owner in the sidebar for the usual workflow.")
    show_flash()
    garage = db.query(q.GARAGE_FOR_USER, {"user_id": me["user_id"]})
    alerts = db.query(q.ALERTS_FOR_USER, {"user_id": me["user_id"]})

    if garage.empty:
        st.info("This garage is empty. Add a vehicle below.")
    else:
        st.subheader("Saved vehicles")
        table(garage, column_config={"complaints_last_90d": "complaints (90 days)",
                                     "recalls_total": "recalls", "active_alerts": "active alerts"})
        st.subheader("Alerts")
        fired = alerts[alerts["triggered"]]
        if fired.empty:
            st.success("No alert is triggered right now.")
        else:
            for r in fired.itertuples():
                st.warning(f"**{r.nickname}** ({r.vehicle}): {r.matched} "
                           f"{'severe ' if r.severe_only else ''}complaints about {r.component_group} "
                           f"in the last {r.window_days} days (threshold {r.min_complaints}).")
        table(alerts.drop(columns=["garage_id"]))

    tab_add, tab_edit, tab_del, tab_alert = st.tabs([":material/add: Add vehicle", ":material/edit: Edit vehicle",
                                                     ":material/delete: Remove vehicle",
                                                     ":material/notifications: Alert rules"])
    with tab_add:
        v = vehicle_picker("garage")
        if v:
            add_to_garage_form(v, "garage_add")
    if garage.empty:
        return
    choices = garage["garage_id"].tolist()
    names = {r.garage_id: f"{r.nickname} · {vehicle_label(r._asdict())}" for r in garage.itertuples()}
    with tab_edit:
        gid = st.selectbox("Vehicle", choices, format_func=names.get, key="edit_gid")
        row = garage.loc[garage["garage_id"] == gid].iloc[0]
        with st.form("edit_vehicle"):
            nickname = st.text_input("Nickname", value=row.nickname, max_chars=40)
            c1, c2 = st.columns(2)
            odometer = c1.number_input("Odometer (miles)", min_value=0, max_value=5_000_000,
                                       value=None if val(row.odometer, None) is None else int(row.odometer),
                                       step=500,
                                       help="Database rule: 0 to 1,500,000")
            purchase = c2.date_input("Purchase date", value=val(row.purchase_date, None),
                                     min_value=date(1900, 1, 1), max_value=date.today())
            if st.form_submit_button("Save changes", type="primary"):
                write(q.UPDATE_GARAGE_VEHICLE,
                      {"garage_id": int(gid), "user_id": me["user_id"], "nickname": nickname.strip(),
                       "odometer": None if odometer is None else int(odometer), "purchase_date": purchase},
                      f"Updated '{nickname.strip()}'.")
    with tab_del:
        gid = st.selectbox("Vehicle", choices, format_func=names.get, key="del_gid")
        n_alerts = int(db.scalar(q.COUNT_ALERTS_FOR_GARAGE, {"garage_id": int(gid)}))
        st.caption(f"Removing it also deletes its {n_alerts} alert rule(s) (ON DELETE CASCADE).")
        sure = st.checkbox("Yes, remove this vehicle", key="del_sure")
        if st.button("Remove vehicle", type="primary", disabled=not sure):
            write(q.DELETE_GARAGE_VEHICLE, {"garage_id": int(gid), "user_id": me["user_id"]},
                  f"Removed '{names[gid]}' and its {n_alerts} alert rule(s).")
    with tab_alert:
        groups = cached(q.COMPONENT_GROUPS)
        st.markdown("**Edit or delete an alert rule**")
        if alerts.empty:
            st.info("No alert rules.")
        else:
            alabels = {r.alert_id: f"#{r.alert_id} · {r.nickname} · {r.component_group}"
                                   f"{' · severe only' if r.severe_only else ''}" for r in alerts.itertuples()}
            aid = st.selectbox("Alert rule", alerts["alert_id"].tolist(), format_func=alabels.get, key="alert_pick")
            a = alerts.loc[alerts["alert_id"] == aid].iloc[0]
            with st.form("edit_alert"):
                c1, c2, c3, c4 = st.columns(4)
                min_c = c1.number_input("Min complaints", min_value=0, max_value=10_000, value=int(a.min_complaints),
                                        help="Database rule: more than 0")
                window = c2.number_input("Window (days)", min_value=0, max_value=1000, value=int(a.window_days),
                                         help="Database rule: 7 to 365 days")
                severe = c3.checkbox("Severe only", value=bool(a.severe_only))
                active = c4.checkbox("Active", value=bool(a.is_active))
                b1, b2 = st.columns(2)
                save = b1.form_submit_button("Save rule", type="primary")
                delete = b2.form_submit_button("Delete rule")
            if save:
                write(q.UPDATE_ALERT, {"alert_id": int(aid), "user_id": me["user_id"], "min_complaints": int(min_c),
                                       "window_days": int(window), "severe_only": severe, "is_active": active},
                      f"Alert rule #{aid} updated.")
            if delete:
                write(q.DELETE_ALERT, {"alert_id": int(aid), "user_id": me["user_id"]}, f"Alert rule #{aid} deleted.")

        st.markdown("**New alert rule**")
        with st.form("new_alert"):
            c1, c2 = st.columns(2)
            gid = c1.selectbox("Vehicle", choices, format_func=names.get)
            group_options = [None] + groups["group_id"].tolist()
            gnames = dict(zip(groups["group_id"], groups["name"]))
            engine = next((g for g, n in gnames.items() if n == "ENGINE"), None)
            group = c2.selectbox("Component group", group_options,
                                 index=group_options.index(engine) if engine in group_options else 0,
                                 format_func=lambda g: "(any component)" if g is None else gnames[g],
                                 help="Each vehicle already has the default 'any component' rules")
            c3, c4, c5 = st.columns(3)
            min_c = c3.number_input("Min complaints", min_value=0, max_value=10_000, value=3)
            window = c4.number_input("Window (days)", min_value=0, max_value=1000, value=60,
                                     help="Database rule: 7 to 365 days")
            severe = c5.checkbox("Severe only")
            if st.form_submit_button("Create rule", type="primary"):
                write(q.INSERT_ALERT, {"garage_id": int(gid), "user_id": me["user_id"],
                                       "group_id": None if group is None else int(group),
                                       "min_complaints": int(min_c), "window_days": int(window),
                                       "severe_only": severe},
                      "Alert rule created.")


def page_analyst():
    me = actor()
    st.title("Analyst workbench")
    st.caption("Early-warning queries over the analytics fact table (mv_monthly_complaints) and the recall and "
               "investigation tables, plus complaint annotations.")
    show_flash()
    t1, t2, t3, t4, t5 = st.tabs(["Complaint spikes", "Unrecalled hotspots", "Recall lag",
                                  "Investigation outcomes", "Annotations"])
    with t1:
        st.markdown("Vehicle × component categories whose complaints in the **last 3 complete months** are far "
                    "above their monthly average in the **6 months before**.")
        min_recent = st.slider("Minimum complaints in the last 3 months", 5, 100, 15, key="spk_min")
        sp = cached(q.SPIKES, {"min_recent": min_recent, "limit": 15})
        if sp.empty:
            st.info("No spikes at this threshold.")
        else:
            sp["signal"] = sp.apply(lambda r: f"{r.make} {r.model} {r.model_year} · {r.component_category}", axis=1)
            hbar(sp, "signal", "spike_ratio", "Spike ratio (recent monthly average ÷ baseline monthly average)",
                 value_title="spike ratio")
            table(sp.drop(columns=["signal"]))
    with t2:
        st.markdown("Vehicle × component categories with many complaints but **no recall and no investigation** "
                    "covering them yet: candidates for a closer look.")
        min_c = st.slider("Minimum complaints", 20, 300, 60, step=10, key="hot_min")
        hs = cached(q.UNRECALLED_HOTSPOTS, {"min_complaints": min_c, "limit": 15})
        if hs.empty:
            st.info("No hotspots at this threshold.")
        else:
            hs["signal"] = hs.apply(lambda r: f"{r.make} {r.model} {r.model_year} · {r.component_category}", axis=1)
            long = hs.melt(id_vars="signal", value_vars=["complaints", "severe"], var_name="type",
                           value_name="count")
            chart = (alt.Chart(long, title="Complaints and severe complaints, no recall or investigation yet")
                     .mark_bar().encode(y=alt.Y("signal:N", sort=hs["signal"].tolist(), title=None,
                                                axis=alt.Axis(labelLimit=320)),
                                        x=alt.X("count:Q", title="complaints"),
                                        yOffset="type:N", color=alt.Color("type:N", title=None,
                                                                          legend=alt.Legend(orient="bottom")),
                                        tooltip=["signal", "type", "count"])
                     .properties(height=max(200, 40 * len(hs))))
            st.altair_chart(chart, width="stretch")
            table(hs.drop(columns=["signal"]))
    with t3:
        st.markdown("Does the complaint signal come **before** the recall? Complaints about the same vehicle and "
                    "component category in the 60 days before each recall was filed.")
        since = st.date_input("Recalls filed since", date(2025, 3, 1), key="lag_since")
        lag = cached(q.RECALL_LAG, {"since": since, "limit": 12})
        if lag.empty:
            st.info("No recalls with prior complaints since this date.")
        else:
            lag["recall"] = lag["campaign_no"] + " · " + lag["filed_by"].str.slice(0, 28) + " · " + lag["component_category"]
            hbar(lag[["recall", "complaints_60d_before", "report_received_date", "potentially_affected"]],
                 "recall", "complaints_60d_before", "Complaints in the 60 days before the recall",
                 value_title="complaints")
            table(lag.drop(columns=["recall"]),
                  column_config={"consequence_summary": st.column_config.TextColumn("consequence", width="large")})
    with t4:
        since = st.date_input("Investigations opened since", date(2015, 1, 1), key="inv_since")
        io = cached(q.INVESTIGATION_OUTCOMES, {"since": since})
        if not io.empty:
            hbar(io, "description", "pct_led_to_recall", "Share of NHTSA investigations that led to a recall",
                 value_title="% led to recall")
            table(io)
    with t5:
        annotations_tab(me)


def annotations_tab(me: dict):
    st.markdown("Analysts tag complaints for follow-up. A trigger (`trg_annotation_role`) allows only "
                "**analysts and admins** to annotate. Try it as an owner to see the database reject it.")
    if me["role"] not in ("analyst", "admin"):
        st.warning(f"You are acting as {article(me['role'])} **{me['role']}**. "
                   "The database will reject your annotations.")
    mine = st.toggle("Only my annotations", value=me["role"] in ("analyst", "admin"))
    ann = db.query(q.ANNOTATIONS, {"user_id": me["user_id"] if mine else None, "limit": 200})
    table(ann.drop(columns=["email"]),
          column_config={"complaint_excerpt": st.column_config.TextColumn("complaint", width="large")})

    c_new, c_edit = st.columns(2)
    with c_new:
        st.markdown("**New annotation**")
        with st.form("new_annotation"):
            odino = st.number_input("Complaint number (ODINO)", min_value=1, value=None, step=1,
                                    help="Find one under Complaint search")
            label = st.selectbox("Label", LABELS)
            note = st.text_area("Note", max_chars=2000)
            if st.form_submit_button("Save annotation", type="primary"):
                if odino is None:
                    st.error("Enter a complaint number.")
                else:
                    write(q.INSERT_ANNOTATION, {"odino": int(odino), "user_id": me["user_id"], "label": label,
                                                "note": note.strip() or None},
                          f"Annotated complaint {int(odino)} as {label}.")
    with c_edit:
        st.markdown("**Edit or delete an annotation**")
        if ann.empty:
            st.info("No annotations in this list.")
            return
        alabel = {r.annotation_id: f"#{r.annotation_id} · {r.odino} · {r.label} · {r.analyst}"
                  for r in ann.itertuples()}
        aid = st.selectbox("Annotation", ann["annotation_id"].tolist(), format_func=alabel.get)
        a = ann.loc[ann["annotation_id"] == aid].iloc[0]
        with st.form("edit_annotation"):
            label = st.selectbox("Label", LABELS, index=LABELS.index(a.label))
            note = st.text_area("Note", value=val(a.note), max_chars=2000)
            b1, b2 = st.columns(2)
            save = b1.form_submit_button("Save", type="primary")
            delete = b2.form_submit_button("Delete")
        if save:
            write(q.UPDATE_ANNOTATION, {"annotation_id": int(aid), "label": label, "note": note.strip() or None},
                  f"Annotation #{aid} updated (trigger refreshed updated_at).")
        if delete:
            write(q.DELETE_ANNOTATION, {"annotation_id": int(aid)}, f"Annotation #{aid} deleted.")


def page_admin():
    st.title("Admin & integrity")
    show_flash()
    t1, t2, t3, t4 = st.tabs(["Users", "Audit trail", "Integrity checks", "Data quality"])
    with t1:
        users_tab()
    with t2:
        st.markdown("Trigger `fn_audit()` writes every INSERT, UPDATE and DELETE on users, garage_vehicles, "
                    "alert_rules and annotations here, with the old and new row as JSONB and the acting user.")
        c1, c2 = st.columns(2)
        tname = c1.selectbox("Table", ["(all)", "users", "garage_vehicles", "alert_rules", "annotations"])
        limit = c2.number_input("Rows", 10, 1000, 50, step=10)
        log = db.query(q.AUDIT_LOG, {"table_name": None if tname == "(all)" else tname, "limit": int(limit)})
        table(log, column_config={"row_data": st.column_config.TextColumn("row (JSONB)", width="large")})
    with t3:
        st.markdown("Each check tries to write **invalid data**. The database must reject it with a CHECK "
                    "constraint, foreign key, unique key or trigger. Everything runs in one transaction "
                    "that is **always rolled back**, so nothing is changed. (The full suite of 24 checks is "
                    "`sql/06_integrity_tests.sql`.)")
        if st.button("Run integrity checks", type="primary"):
            res = db.run_rejection_checks(q.INTEGRITY_CASES)
            ok = int((res["result"] == "PASS").sum())
            (st.success if ok == len(res) else st.error)(f"{ok} of {len(res)} checks behaved as expected.")
            table(res, column_config={"message": st.column_config.TextColumn(width="large")})
    with t4:
        st.markdown("Values the loader corrected or skipped while cleaning the raw NHTSA files "
                    "(logged to `load_issues`, never dropped silently).")
        table(db.query(q.LOAD_ISSUES_SUMMARY))
        st.markdown("**Row counts**")
        table(db.query(q.TABLE_COUNTS))


def users_tab():
    role_filter = st.selectbox("Role", ["(all)"] + ROLES, key="u_role")
    users = db.query(q.USERS, {"role": None if role_filter == "(all)" else role_filter})
    table(users)
    states = cached(q.US_STATES)
    state_codes = [None] + states["state_code"].tolist()
    c_new, c_edit = st.columns(2)
    with c_new:
        st.markdown("**Create user**")
        with st.form("new_user", clear_on_submit=False):
            email = st.text_input("E-mail", placeholder="name@example.com")
            name = st.text_input("Display name")
            c1, c2 = st.columns(2)
            role = c1.selectbox("Role", ROLES)
            state = c2.selectbox("Home state", state_codes, format_func=lambda s: "(none)" if s is None else s)
            if st.form_submit_button("Create", type="primary"):
                write(q.INSERT_USER, {"email": email.strip(), "display_name": name.strip(), "role": role,
                                      "home_state": state},
                      f"Created user {email.strip()}.")
    with c_edit:
        st.markdown("**Edit or delete user**")
        if users.empty:
            return
        ulabel = {r.user_id: f"#{r.user_id} · {r.display_name} · {r.role}" for r in users.itertuples()}
        uid = st.selectbox("User", users["user_id"].tolist(), format_func=ulabel.get, key="u_pick")
        u = users.loc[users["user_id"] == uid].iloc[0]
        with st.form("edit_user"):
            name = st.text_input("Display name", value=u.display_name)
            c1, c2 = st.columns(2)
            role = c1.selectbox("Role", ROLES, index=ROLES.index(u.role))
            state = c2.selectbox("Home state", state_codes,
                                 index=state_codes.index(val(u.home_state, None)),
                                 format_func=lambda s: "(none)" if s is None else s)
            save = st.form_submit_button("Save", type="primary")
        if save:
            write(q.UPDATE_USER, {"user_id": int(uid), "display_name": name.strip(), "role": role,
                                  "home_state": state}, f"Updated user #{uid}.")
        st.caption(f"Deleting user #{uid} also deletes their {u.garage_vehicles} garage vehicle(s), their alert "
                   f"rules and {u.annotations} annotation(s) (ON DELETE CASCADE).")
        sure = st.checkbox("Yes, delete this user", key="u_sure")
        if st.button("Delete user", disabled=not sure):
            write(q.DELETE_USER, {"user_id": int(uid)}, f"Deleted user #{uid}.")


# ---------------------------------------------------------------------------
def main():
    try:
        page = sidebar()
    except Exception as exc:
        st.error("Cannot connect to the DefectRadar database. " + db.explain_error(exc))
        st.markdown("Set the connection in `.env` (see `.env.example`) or in `.streamlit/secrets.toml`, "
                    "and load the data with `python scripts/load_data.py`. See README.md.")
        db.reset_pool()
        st.stop()
    {"Overview": page_overview, "Vehicle lookup": page_vehicle, "Complaint search": page_search,
     "My garage": page_garage, "Analyst workbench": page_analyst, "Admin & integrity": page_admin}[page]()


main()
