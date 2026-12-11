"""Draw actual-vs-predicted charts for every model as plain SVG (no plotting library needed).

Usage: python model_charts.py <preds.csv> <out_dir>
"""
import csv
import math
import sys
from collections import defaultdict
from html import escape
from pathlib import Path

SRC, OUT = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)

MODELS = [  # order = simplest first
    ("historical_mean", "Simple average", "Guesses the average past day"),
    ("persistence", "No change", "Always guesses the price stays the same"),
    ("xgboost", "XGBoost", "Decision trees, one per stock"),
    ("xgboost_pooled", "XGBoost (all stocks)", "Decision trees shared by all 8"),
    ("lstm", "LSTM", "Small neural network"),
    ("chronos2", "Chronos-2", "Amazon's pretrained forecaster"),
    ("qwen3_pooled", "Qwen3 0.6B", "Language model reads the numbers"),
]
NAMES = {"RELIANCE.NS": "Reliance", "TCS.NS": "TCS", "INFY.NS": "Infosys", "^NSEI": "Nifty 50",
         "AAPL": "Apple", "MSFT": "Microsoft", "NVDA": "Nvidia", "^GSPC": "S&P 500"}

INK, INK2, GRID, BG = "#191919", "#666666", "#e6e6e6", "#ffffff"
ACTUAL = "#b5b5b5"  # neutral gray: what really happened
PRED = "#257de0"  # blue: the model's guess
BAND = "#257de0"
GOOD, BAD = "#008a17", "#ec4647"
FONT = "font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif"

# ---- load: symbol -> model -> date -> (y, pred, q10, q90)
data = defaultdict(lambda: defaultdict(dict))
with SRC.open() as f:
    for r in csv.reader(f):
        if r[0] == "symbol":
            continue
        sym, model, _, d, y, p, q10, q90 = r
        data[sym][model][d] = (float(y), float(p), float(q10) if q10 else None, float(q90) if q90 else None)

common = {}
for sym, by_model in data.items():
    dates = set.intersection(*(set(by_model[m]) for m, *_ in MODELS))
    common[sym] = sorted(dates)


def t(x, y, s, size=13, fill=INK, anchor="start", weight="normal"):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}" style="{FONT}">{escape(s)}</text>')


def svg(w, h, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="{BG}" rx="8"/>{"".join(body)}</svg>\n')


# ---------------------------------------------------------------- chart 1: last 60 days, one panel per model
def timeline(sym, days=60):
    dates = common[sym][-days:]
    actual = [data[sym]["historical_mean"][d][0] * 100 for d in dates]
    lim = math.ceil(max(abs(a) for a in actual) + 0.5)
    W, cols, pw, ph, gx, gy, top, left = 1040, 2, 470, 150, 40, 76, 180, 60
    rows = math.ceil((len(MODELS) + 1) / cols)
    H = top + rows * (ph + gy) + 10
    b = [t(30, 40, f"{NAMES[sym]}: what really happened vs what each model guessed", 22, weight="bold"),
         t(30, 66, f"Last {days} trading days of the validation period ({dates[0]} to {dates[-1]}). "
                   "Each bar is one day's real price change.", 14, INK2),
         t(30, 86, "The blue line is the model's guess for that day, made the evening before. "
                   "The light-blue band is its 80% likely range.", 14, INK2),
         t(30, 106, "All panels use the same scale, so you can compare them directly.", 14, INK2)]
    bw = pw / days

    def yv(v, y0):
        return y0 + ph / 2 - v / lim * (ph / 2)

    for k, (m, label, desc) in enumerate(MODELS):
        x0 = left + (k % cols) * (pw + gx)
        y0 = top + (k // cols) * (ph + gy)
        rows_ = [data[sym][m][d] for d in dates]
        err = sum(abs(r[0] - r[1]) for r in rows_) / len(rows_) * 100
        b.append(t(x0, y0 - 34, label, 15, weight="bold"))
        b.append(t(x0 + pw, y0 - 34, f"avg miss {err:.2f}% a day", 13, INK2, "end"))
        b.append(t(x0, y0 - 16, desc, 12, INK2))
        for v in (-lim, 0, lim):  # recessive grid
            yy = yv(v, y0)
            b.append(f'<line x1="{x0}" x2="{x0 + pw}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{GRID if v else "#c9c9c9"}" stroke-width="1"/>')
            if k % cols == 0:
                b.append(t(x0 - 8, yy + 4, f"{v:+d}%" if v else "0%", 11, INK2, "end"))
        if rows_[0][2] is not None:  # 80% band
            up = " ".join(f"{x0 + (i + .5) * bw:.1f},{yv(min(r[3] * 100, lim), y0):.1f}" for i, r in enumerate(rows_))
            dn = " ".join(f"{x0 + (i + .5) * bw:.1f},{yv(max(r[2] * 100, -lim), y0):.1f}" for i, r in reversed(list(enumerate(rows_))))
            b.append(f'<polygon points="{up} {dn}" fill="{BAND}" fill-opacity="0.13"/>')
        for i, a in enumerate(actual):  # actual bars, anchored at zero
            ya, yz = yv(a, y0), yv(0, y0)
            b.append(f'<rect x="{x0 + i * bw + 1:.1f}" y="{min(ya, yz):.1f}" width="{bw - 2:.1f}" '
                     f'height="{max(abs(yz - ya), .8):.1f}" fill="{ACTUAL}" rx="1"/>')
        pts = " ".join(f"{x0 + (i + .5) * bw:.1f},{yv(r[1] * 100, y0):.1f}" for i, r in enumerate(rows_))
        b.append(f'<polyline points="{pts}" fill="none" stroke="{PRED}" stroke-width="2" stroke-linejoin="round"/>')
    # legend in the empty slot
    k = len(MODELS)
    x0, y0 = left + (k % cols) * (pw + gx), top + (k // cols) * (ph + gy)
    b += [t(x0, y0 - 6, "How to read this", 15, weight="bold"),
          f'<rect x="{x0}" y="{y0 + 12}" width="14" height="14" fill="{ACTUAL}" rx="2"/>',
          t(x0 + 22, y0 + 24, "Real daily price change", 13),
          f'<line x1="{x0}" x2="{x0 + 14}" y1="{y0 + 48}" y2="{y0 + 48}" stroke="{PRED}" stroke-width="2"/>',
          t(x0 + 22, y0 + 52, "Model's guess for that day", 13),
          f'<rect x="{x0}" y="{y0 + 66}" width="14" height="14" fill="{BAND}" fill-opacity="0.13"/>',
          t(x0 + 22, y0 + 78, "Model's 80% likely range", 13),
          t(x0, y0 + 108, "A good model's blue line would follow the bars.", 13, INK2),
          t(x0, y0 + 126, "Here every line stays close to zero: the models", 13, INK2),
          t(x0, y0 + 144, "can't tell which days will go up or down.", 13, INK2)]
    name = f"actual-vs-predicted-{sym.lower().replace('^', '').replace('.ns', '')}.svg"
    (OUT / name).write_text(svg(W, H, b), encoding="utf-8")
    return name


# ---------------------------------------------------------------- chart 2: error vs simple average, all stocks
def scores():
    out = {}
    for sym, dates in common.items():
        ref = sum(abs(data[sym]["historical_mean"][d][0] - data[sym]["historical_mean"][d][1]) for d in dates)
        for m, *_ in MODELS:
            rows_ = [data[sym][m][d] for d in dates]
            mae = sum(abs(r[0] - r[1]) for r in rows_)
            hit = sum((r[0] > 0) == (r[1] > 0) for r in rows_ if r[0] != 0) / sum(r[0] != 0 for r in rows_)
            band = [r for r in rows_ if r[2] is not None]
            cov = sum(r[2] <= r[0] <= r[3] for r in band) / len(band) if band else None
            out[sym, m] = {"rel": (mae / ref - 1) * 100, "hit": hit * 100, "cov": None if cov is None else cov * 100}
    return out


def dotplot(sc, key, title, sub, unit, ref_x, ref_label, lo, hi, note_left, note_right, fname, step):
    W, left, right, top, rh = 1040, 230, 110, 150, 52
    H = top + rh * len(MODELS) + 105
    pw = W - left - right

    def xv(v):
        return left + (min(max(v, lo), hi) - lo) / (hi - lo) * pw

    b = [t(30, 40, title, 22, weight="bold"), t(30, 66, sub[0], 14, INK2), t(30, 86, sub[1], 14, INK2)]
    v = lo
    while v <= hi + 1e-9:
        x = xv(v)
        b.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{top - 10}" y2="{top + rh * len(MODELS)}" stroke="{GRID}"/>')
        b.append(t(x, top + rh * len(MODELS) + 20, f"{v:+g}{unit}" if ref_x == 0 and v else f"{v:g}{unit}", 12, INK2, "middle"))
        v += step
    xr = xv(ref_x)
    b.append(f'<line x1="{xr:.1f}" x2="{xr:.1f}" y1="{top - 30}" y2="{top + rh * len(MODELS)}" stroke="{INK2}" stroke-width="1.5" stroke-dasharray="4 3"/>')
    b.append(t(xr, top - 36, ref_label, 12, INK2, "middle"))
    b.append(t(left, top + rh * len(MODELS) + 48, note_left, 13, INK2))
    b.append(t(W - right, top + rh * len(MODELS) + 48, note_right, 13, INK2, "end"))
    for i, (m, label, _) in enumerate(MODELS):
        y = top + i * rh + rh / 2
        vals = [sc[s, m][key] for s in NAMES if sc[s, m][key] is not None]
        if not vals:
            b.append(t(30, y + 5, label, 14, weight="bold"))
            b.append(t(left, y + 5, "no likely range from this model", 12, INK2))
            continue
        avg = sum(vals) / len(vals)
        b.append(t(30, y + 5, label, 14, weight="bold"))
        b.append(f'<line x1="{xv(min(vals)):.1f}" x2="{xv(max(vals)):.1f}" y1="{y}" y2="{y}" stroke="#cfcfcf" stroke-width="2"/>')
        for val in vals:
            b.append(f'<circle cx="{xv(val):.1f}" cy="{y}" r="5" fill="{ACTUAL}" stroke="{BG}" stroke-width="2"/>')
        b.append(f'<circle cx="{xv(avg):.1f}" cy="{y}" r="8" fill="{PRED}" stroke="{BG}" stroke-width="2"/>')
        b.append(t(W - 30, y + 5, f"{avg:+.1f}{unit}" if ref_x == 0 else f"{avg:.1f}{unit}", 13, INK, "end", "bold"))
    lx = 30
    b += [f'<circle cx="{lx + 6}" cy="{H - 20}" r="5" fill="{ACTUAL}"/>', t(lx + 18, H - 15, "one stock", 12, INK2),
          f'<circle cx="{lx + 106}" cy="{H - 20}" r="8" fill="{PRED}"/>', t(lx + 120, H - 15, "average of the 8 stocks (number on the right)", 12, INK2)]
    (OUT / fname).write_text(svg(W, H, b), encoding="utf-8")


sc = scores()
made = [timeline(s) for s in NAMES]
n_days = min(len(v) for v in common.values())
dotplot(sc, "rel", "How big were the misses, compared with the simple average?",
        ("Average daily miss of each model, as % more or less than the simple-average guess.",
         f"Each gray dot is one of the 8 stocks (about {n_days} trading days each, Mar 2021 to Jan 2024)."),
        "%", 0, "same as simple average", -1, 2, "← smaller misses (better)", "bigger misses (worse) →",
        "model-error-vs-average.svg", 0.5)
dotplot(sc, "hit", "How often did each model guess the direction (up or down) right?",
        ("Share of days where the model's guess had the same sign as the real change.",
         "50% is what you'd get by flipping a coin."),
        "%", 50, "coin flip (50%)", 44, 60, "← worse than a coin", "better than a coin →",
        "model-direction.svg", 2)
dotplot(sc, "cov", "Did the real move land inside the model's 80% likely range?",
        ("If the range is honest, the real move should land inside it on about 80% of days.",
         "Below 80% = ranges too narrow (overconfident). Above = too wide (overcautious)."),
        "%", 80, "target (80%)", 60, 100, "← overconfident", "overcautious →",
        "model-range.svg", 5)
print("made", made)
for (s, m), v in sorted(sc.items()):
    if s == "AAPL" or m == "qwen3_pooled":
        print(s, m, {k: None if x is None else round(x, 2) for k, x in v.items()})
