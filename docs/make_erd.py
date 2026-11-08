"""Draw the DefectRadar Milestone 2 ER diagram (docs/erd.png) with matplotlib.

Usage:  python docs/make_erd.py
"""
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

OUT = Path(__file__).resolve().parent / "erd.png"

COLORS = {  # header colour per table family (same scheme as Milestone 1)
    "ref": "#1f3a68", "cmpl": "#2e7d4f", "rcl": "#a33a3a", "user": "#b8860b", "sys": "#5f6368",
}
ROW_H, HEAD_H, W = 0.24, 0.34, 2.75

# name: (x, y_top, family, [columns])   key marks: PK, FK, UQ
TABLES = {
    # ---- reference (middle) ----
    "manufacturers": (6.3, 13.6, "ref", ["PK manufacturer_id", "UQ name"]),
    "makes": (6.3, 12.3, "ref", ["PK make_id", "FK manufacturer_id", "UQ name"]),
    "models": (6.3, 10.75, "ref", ["PK model_id", "FK make_id", "   name", "UQ (make_id, name)"]),
    "vehicle_variants": (6.3, 8.95, "ref", ["PK variant_id", "FK model_id", "   model_year (NULL = unknown)",
                                             "UQ NULLS NOT DISTINCT", "     (model_id, model_year)"]),
    "components": (6.3, 5.0, "ref", ["PK component_id", "FK group_id", "UQ name (full path)"]),
    "component_groups": (6.3, 3.4, "ref", ["PK group_id", "UQ name", "   category"]),
    "us_states": (13.3, 13.6, "ref", ["PK state_code", "UQ state_name"]),
    "investigation_types": (0.2, 1.9, "ref", ["PK type_code", "   description"]),
    # ---- recalls & investigations (left) ----
    "recalls": (0.2, 13.6, "rcl", ["PK campaign_no", "FK manufacturer_id", "   report_received_date",
                                   "   potentially_affected", "   influenced_by", "   defect / consequence /",
                                   "     corrective text", "   do_not_drive, park_outside"]),
    "recall_vehicles": (3.25, 10.2, "rcl", ["PK FK campaign_no", "PK FK variant_id", "PK FK component_id",
                                           "   (-> components)"]),
    "investigation_recalls": (0.2, 10.75, "rcl", ["PK FK action_no", "PK FK campaign_no"]),
    "investigations": (0.2, 8.95, "rcl", ["PK action_no", "FK type_code", "FK manufacturer_id",
                                          "   open_date, close_date", "   subject, summary"]),
    "investigation_vehicles": (3.25, 6.6, "rcl", ["PK FK action_no", "PK FK variant_id", "PK FK component_id"]),
    # ---- complaints (right) ----
    "complaints": (10.0, 13.6, "cmpl", ["PK odino", "FK variant_id", "FK consumer_state", "FK incident_state",
                                        "   received_date, fail_date", "   crash, fire, injured, deaths",
                                        "   miles, vehicle_speed", "   complaint_source",
                                        "   description, search_vector"]),
    "complaint_components": (10.0, 10.3, "cmpl", ["PK FK odino", "PK FK component_id"]),
    # ---- user-owned (right/bottom) ----
    "annotations": (13.3, 11.6, "user", ["PK annotation_id", "FK odino", "FK user_id", "   label, note",
                                         "UQ (odino, user_id, label)"]),
    "users": (13.3, 8.6, "user", ["PK user_id", "UQ lower(email)", "   display_name", "   role",
                                  "FK home_state (-> us_states)", "   is_synthetic"]),
    "garage_vehicles": (10.0, 8.1, "user", ["PK garage_id", "FK user_id", "FK variant_id", "   nickname, odometer",
                                            "UQ (user_id, nickname)"]),
    "alert_rules": (10.0, 5.6, "user", ["PK alert_id", "FK garage_id", "FK group_id (NULL = any)",
                                        "   min_complaints, window_days", "   severe_only, is_active"]),
    # ---- system ----
    "audit_log": (13.3, 5.0, "sys", ["PK audit_id", "   table_name, operation", "   old_row, new_row (jsonb)",
                                     "   changed_by, changed_at"]),
    "load_issues": (13.3, 3.2, "sys", ["PK issue_id", "   source_file, source_key", "   field_name, action"]),
    "mv_monthly_complaints": (10.0, 3.0, "sys", ["   month, variant_id, group_id", "   complaints, crashes, fires",
                                                 "   (materialized view)"]),
}

# (parent, child, parent_side, child_side, label)  sides: L R T B ; label at child end
RELS = [
    ("manufacturers", "makes", "B", "T", "1 : N"),
    ("makes", "models", "B", "T", "1 : N"),
    ("models", "vehicle_variants", "B", "T", "1 : N"),
    ("component_groups", "components", "T", "B", "1 : N"),
    ("manufacturers", "recalls", "L", "R", "1 : N"),
    ("recalls", "recall_vehicles", "R", "T", "1 : N"),
    ("vehicle_variants", "recall_vehicles", "L", "R", "1 : N"),
    ("recalls", "investigation_recalls", "B", "T", "1 : N"),
    ("investigations", "investigation_recalls", "T", "B", "1 : N"),
    ("investigation_types", "investigations", "T", "B", "1 : N"),
    ("investigations", "investigation_vehicles", "R", "L", "1 : N"),
    ("vehicle_variants", "investigation_vehicles", "L", "R", "1 : N"),
    ("components", "investigation_vehicles", "L", "B", "1 : N"),
    ("vehicle_variants", "complaints", "R", "L", "1 : N"),
    ("us_states", "complaints", "L", "R", "1 : N"),
    ("complaints", "complaint_components", "B", "T", "1 : N"),
    ("components", "complaint_components", "R", "L", "1 : N"),
    ("complaints", "annotations", "R", "L", "1 : N"),
    ("users", "annotations", "T", "B", "1 : N"),
    ("users", "garage_vehicles", "L", "R", "1 : N"),
    ("vehicle_variants", "garage_vehicles", "R", "L", "1 : N"),
    ("garage_vehicles", "alert_rules", "B", "T", "1 : N"),
    ("component_groups", "alert_rules", "R", "L", "0..1 : N"),
]


def box(name):
    x, y, _, cols = TABLES[name]
    h = HEAD_H + ROW_H * len(cols) + 0.08
    return x, y, W, h


def anchor(name, side):
    x, y, w, h = box(name)
    return {"L": (x, y - h / 2), "R": (x + w, y - h / 2), "T": (x + w / 2, y), "B": (x + w / 2, y - h)}[side]


def main():
    fig, ax = plt.subplots(figsize=(17, 14.5))
    ax.set_xlim(-0.1, 16.3)
    ax.set_ylim(0.0, 14.6)
    ax.axis("off")

    for p, c, ps, cs, label in RELS:
        (x1, y1), (x2, y2) = anchor(p, ps), anchor(c, cs)
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                    arrowprops=dict(arrowstyle="-|>", color="#444", lw=1.1, shrinkA=0, shrinkB=0,
                                    mutation_scale=11, connectionstyle="arc3,rad=0.0"), zorder=1)
        mx, my = x1 + (x2 - x1) * 0.5, y1 + (y2 - y1) * 0.5
        ax.text(mx, my, label, fontsize=7.5, ha="center", va="center", color="#222",
                bbox=dict(boxstyle="round,pad=0.12", fc="white", ec="none", alpha=0.9), zorder=2)

    for name, (x, y, fam, cols) in TABLES.items():
        _, _, w, h = box(name)
        ax.add_patch(FancyBboxPatch((x, y - h), w, h, boxstyle="round,pad=0.0,rounding_size=0.06",
                                    fc="white", ec=COLORS[fam], lw=1.6, zorder=3))
        ax.add_patch(FancyBboxPatch((x, y - HEAD_H), w, HEAD_H, boxstyle="round,pad=0.0,rounding_size=0.06",
                                    fc=COLORS[fam], ec=COLORS[fam], lw=1.6, zorder=4))
        ax.text(x + w / 2, y - HEAD_H / 2, name, color="white", fontsize=9.5, fontweight="bold",
                ha="center", va="center", zorder=5)
        for i, col in enumerate(cols):
            key, rest = col[:5], col[5:] if col[:2] in ("PK", "FK", "UQ") else col
            ty = y - HEAD_H - ROW_H * (i + 0.6)
            weight = "bold" if col.startswith("PK") else "normal"
            ax.text(x + 0.08, ty, col, fontsize=7.8, family="monospace", va="center",
                    fontweight=weight, color="#111", zorder=5)

    legend = [("Reference / lookup", "ref"), ("Complaints", "cmpl"), ("Recalls & investigations", "rcl"),
              ("User-owned (app)", "user"), ("System / analytics", "sys")]
    for i, (lab, fam) in enumerate(legend):
        ax.add_patch(FancyBboxPatch((3.3 + i * 2.55, 0.25), 0.3, 0.22, boxstyle="square,pad=0", fc=COLORS[fam]))
        ax.text(3.7 + i * 2.55, 0.36, lab, fontsize=9, va="center")
    ax.text(0.2, 0.36, "PK primary key   FK foreign key   UQ unique\narrow: parent (1) -> child (N)\n(-> t): FK to table t, line omitted",
            fontsize=8.5, va="center", family="monospace")
    ax.set_title("DefectRadar - implemented PostgreSQL schema (Milestone 2, schema dr)",
                 fontsize=15, fontweight="bold", pad=8)
    fig.tight_layout()
    fig.savefig(OUT, dpi=170)
    print(f"saved {OUT}")


if __name__ == "__main__":
    main()
