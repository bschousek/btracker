"""Draw the pico.db schema as an entity-relationship diagram.

  python schema_diagram.py            # writes docs/schema.svg and docs/schema.png

Reads the tables, columns, keys and foreign keys from db.SCHEMA itself (in an
in-memory database), so the picture always matches the code.
"""
import os
import sqlite3

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from matplotlib.path import Path

import db

# Layout: columns of tables, left to right, top to bottom.
COLUMNS = [["balloon"],
           ["spot", "transmission", "report"],
           ["forecast", "gap"],
           ["forecast_point", "gap_track", "gap_point"]]
COL_X = [0.0, 3.9, 7.8, 11.7]
WIDTH = 3.0
ROW, HEAD, VGAP = 0.26, 0.36, 0.55

INK, HEAD_BG, BODY_BG, KEY_BG = "#1f2937", "#1e3a5f", "#ffffff", "#eef3f9"
LINK = "#5b7fa6"
FONT = "DejaVu Sans"


def read_schema():
    con = sqlite3.connect(":memory:")
    con.executescript(db.SCHEMA)
    tables = {}
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        cols = [(c[1], c[2], c[5] > 0, bool(c[3])) for c in
                con.execute(f"PRAGMA table_info({name})")]       # name, type, pk, notnull
        fks = [(f[3], f[2], f[4]) for f in con.execute(f"PRAGMA foreign_key_list({name})")]
        uniq = set()
        for idx in con.execute(f"PRAGMA index_list({name})"):
            if idx[2] and idx[3] == "u":                           # UNIQUE constraint
                cs = [r[2] for r in con.execute(f"PRAGMA index_info({idx[1]})")]
                if len(cs) == 1:
                    uniq.add(cs[0])
        tables[name] = dict(cols=cols, fks=fks, uniq=uniq)
    return tables


def main():
    tables = read_schema()
    placed = sum(COLUMNS, [])
    missing = set(tables) - set(placed)
    if missing:  # new table: give it its own column so it still shows
        COLUMNS.append(sorted(missing))
        COL_X.append(COL_X[-1] + 3.9)

    # positions: (x, top_y), rows go downward
    pos = {}
    for col, x in zip(COLUMNS, COL_X):
        y = 0.0
        for t in col:
            pos[t] = (x, y)
            y -= HEAD + ROW * len(tables[t]["cols"]) + VGAP
    bottom = min(pos[t][1] - HEAD - ROW * len(tables[t]["cols"]) for t in tables)

    fig_w = (COL_X[-1] + WIDTH + 0.6) * 0.95
    fig_h = (-bottom + 1.9) * 0.95
    fig = plt.figure(figsize=(fig_w, fig_h), facecolor="white")
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(-0.3, COL_X[-1] + WIDTH + 0.3)
    ax.set_ylim(bottom - 0.6, 1.3)
    ax.axis("off")

    def row_y(t, col):
        x, top = pos[t]
        i = [c[0] for c in tables[t]["cols"]].index(col)
        return top - HEAD - ROW * (i + 0.5)

    # links first, so boxes sit on top
    lane = 0
    for t, info in tables.items():
        for col, ref, refcol in info["fks"]:
            x1, _ = pos[t]
            x2, _ = pos[ref]
            y1, y2 = row_y(t, col), row_y(ref, refcol)
            c1 = next(i for i, c in enumerate(COLUMNS) if t in c)
            c2 = next(i for i, c in enumerate(COLUMNS) if ref in c)
            if abs(c1 - c2) > 1:
                # skip-column link: out to the gutter, over the top, down the far gutter
                lane += 1
                left = c1 > c2
                a = (x1 if left else x1 + WIDTH, y1)
                b = (x2 + WIDTH if left else x2, y2)
                ga = a[0] + (-1 if left else 1) * (0.25 + 0.12 * lane)
                gb = b[0] + (1 if left else -1) * (0.25 + 0.12 * lane)
                top = 0.08 + 0.1 * lane
                verts = [a, (ga, a[1]), (ga, top), (gb, top), (gb, b[1]), b]
                path = Path(verts, [Path.MOVETO] + [Path.LINETO] * 5)
                ax.add_patch(FancyArrowPatch(path=path, arrowstyle="-|>", mutation_scale=11,
                                             color=LINK, lw=1.1, zorder=1,
                                             joinstyle="round"))
                ax.plot(*a, "o", ms=3.5, color=LINK, zorder=1)
                continue
            if x1 > x2:                      # child right of parent
                a, b, da, db_ = (x1, y1), (x2 + WIDTH, y2), -1, 1
            elif x1 < x2:
                a, b, da, db_ = (x1 + WIDTH, y1), (x2, y2), 1, -1
            else:                            # same column: loop out to the left
                a, b, da, db_ = (x1, y1), (x2, y2), -1, -1
            d = max(0.5, min(1.2, abs(a[0] - b[0]) / 2)) if x1 != x2 else 0.6
            path = Path([a, (a[0] + da * d, a[1]), (b[0] + db_ * d, b[1]), b],
                        [Path.MOVETO, Path.CURVE4, Path.CURVE4, Path.CURVE4])
            ax.add_patch(FancyArrowPatch(path=path, arrowstyle="-|>", mutation_scale=11,
                                         color=LINK, lw=1.1, zorder=1))
            ax.plot(*a, "o", ms=3.5, color=LINK, zorder=1)  # the 'many' end

    for t, info in tables.items():
        x, top = pos[t]
        n = len(info["cols"])
        h = HEAD + ROW * n
        ax.add_patch(FancyBboxPatch((x, top - h), WIDTH, h, boxstyle="round,pad=0,rounding_size=0.08",
                                    fc=BODY_BG, ec=INK, lw=1.0, zorder=2))
        ax.add_patch(FancyBboxPatch((x, top - HEAD), WIDTH, HEAD,
                                    boxstyle="round,pad=0,rounding_size=0.08",
                                    fc=HEAD_BG, ec=INK, lw=1.0, zorder=3))
        ax.text(x + 0.12, top - HEAD / 2, t, color="white", fontsize=10.5,
                fontweight="bold", va="center", family=FONT, zorder=4)
        fkcols = {f[0] for f in info["fks"]}
        for i, (name, typ, pk, notnull) in enumerate(info["cols"]):
            y = top - HEAD - ROW * (i + 0.5)
            if pk or name in fkcols:
                ax.add_patch(plt.Rectangle((x + 0.01, y - ROW / 2), WIDTH - 0.02, ROW,
                                           fc=KEY_BG, ec="none", zorder=2.5))
            tag = " ".join(k for k, on in (("PK", pk), ("FK", name in fkcols),
                                            ("UQ", name in info["uniq"])) if on)
            ax.text(x + 0.12, y, name, fontsize=8.3, va="center", family=FONT, color=INK,
                    fontweight="bold" if pk else "normal", zorder=4)
            ax.text(x + WIDTH - 0.12, y, (tag + "  " if tag else "") + (typ or "").lower()
                    + ("" if notnull or pk else "?"),
                    fontsize=7.3, va="center", ha="right", family=FONT, color="#6b7280", zorder=4)

    ax.text(-0.2, 1.05, "pico.db schema", fontsize=15, fontweight="bold", family=FONT, color=INK)
    ax.text(-0.2, 0.75, "Arrows run from a foreign key (dot) to the key it refers to.  "
            "PK primary key · FK foreign key · UQ unique · ? nullable",
            fontsize=8.5, family=FONT, color="#6b7280")

    here = os.path.dirname(os.path.abspath(__file__))
    for ext in ("svg", "png"):
        out = os.path.join(here, "docs", f"schema.{ext}")
        fig.savefig(out, dpi=130 if ext == "png" else None, facecolor="white")
        print("wrote", out)


if __name__ == "__main__":
    main()
