"""One simple line graph: real daily change vs every model's guess, for one stock.

Usage: python line_chart.py <preds.csv> <out_dir> <SYMBOL> <days>
"""
import csv
import math
import sys
from collections import defaultdict
from html import escape
from pathlib import Path

SRC, OUT, SYM, DAYS = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
NAMES = {"RELIANCE.NS": "Reliance", "TCS.NS": "TCS", "INFY.NS": "Infosys", "^NSEI": "Nifty 50",
         "AAPL": "Apple", "MSFT": "Microsoft", "NVDA": "Nvidia", "^GSPC": "S&P 500"}
MODELS = [("historical_mean", "Simple average", "#257de0"), ("persistence", "No change", "#f47230"),
          ("xgboost", "XGBoost", "#00b894"), ("xgboost_pooled", "XGBoost (all stocks)", "#f2a600"),
          ("lstm", "LSTM", "#ee7fac"), ("chronos2", "Chronos-2", "#008a17"), ("qwen3_pooled", "Qwen3 0.6B", "#6a4ce2")]
INK, INK2, GRID = "#191919", "#666666", "#e6e6e6"
FONT = "font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif"

data = defaultdict(dict)
with SRC.open() as f:
    for r in csv.reader(f):
        if r[0] == SYM:
            data[r[1]][r[3]] = (float(r[4]) * 100, float(r[5]) * 100)
dates = sorted(set.intersection(*(set(data[m]) for m, *_ in MODELS)))[-DAYS:]
actual = [data["historical_mean"][d][0] for d in dates]
lim = math.ceil(max(abs(a) for a in actual))


def t(x, y, s, size=13, fill=INK, anchor="start", weight="normal"):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" '
            f'font-weight="{weight}" style="{FONT}">{escape(s)}</text>')


W, H, L, R, T, B = 1040, 600, 70, 30, 120, 150
pw, ph = W - L - R, H - T - B
x = lambda i: L + i / (len(dates) - 1) * pw
y = lambda v: T + ph / 2 - v / lim * (ph / 2)
b = [f'<rect width="{W}" height="{H}" fill="#ffffff" rx="8"/>',
     t(30, 40, f"{NAMES[SYM]}: real daily price change vs each model's guess", 22, weight="bold"),
     t(30, 66, f"Last {len(dates)} trading days the models never trained on ({dates[0]} to {dates[-1]}).", 14, INK2),
     t(30, 86, "Black line = what really happened. Colored lines = what each model guessed the evening before.", 14, INK2)]
for v in range(-lim, lim + 1):
    b.append(f'<line x1="{L}" x2="{L + pw}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="{"#bdbdbd" if v == 0 else GRID}"/>')
    b.append(t(L - 10, y(v) + 4, f"{v:+d}%" if v else "0%", 12, INK2, "end"))
for i in range(0, len(dates), 5):
    b.append(t(x(i), T + ph + 22, dates[i][5:], 12, INK2, "middle"))
b.append(t(L + pw / 2, T + ph + 44, "date (month-day)", 12, INK2, "middle"))
for m, _, c in MODELS:
    pts = " ".join(f"{x(i):.1f},{y(data[m][d][1]):.1f}" for i, d in enumerate(dates))
    b.append(f'<polyline points="{pts}" fill="none" stroke="{c}" stroke-width="2" stroke-linejoin="round"/>')
pts = " ".join(f"{x(i):.1f},{y(a):.1f}" for i, a in enumerate(actual))
b.append(f'<polyline points="{pts}" fill="none" stroke="#ffffff" stroke-width="6" stroke-linejoin="round"/>')
b.append(f'<polyline points="{pts}" fill="none" stroke="{INK}" stroke-width="2.5" stroke-linejoin="round"/>')
for i, a in enumerate(actual):
    b.append(f'<circle cx="{x(i):.1f}" cy="{y(a):.1f}" r="3.5" fill="{INK}" stroke="#ffffff" stroke-width="1.5"/>')
# legend, two rows
items = [("Real change", INK)] + [(lab, c) for _, lab, c in MODELS]
ly = H - 72
for k, (lab, c) in enumerate(items):
    lx = 30 + (k % 4) * 245
    yy = ly + (k // 4) * 26
    b.append(f'<line x1="{lx}" x2="{lx + 22}" y1="{yy}" y2="{yy}" stroke="{c}" stroke-width="{3 if k == 0 else 2}"/>')
    b.append(t(lx + 30, yy + 4, lab, 13, weight="bold" if k == 0 else "normal"))
b.append(t(30, H - 14, "The colored lines bunch up near 0%: every model mostly guesses \"about no change\", "
                       "while the real price swings up and down.", 13, INK2))
name = f"line-{SYM.lower().replace('^', '').replace('.ns', '')}.svg"
(OUT / name).write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">'
                        + "".join(b) + "</svg>\n", encoding="utf-8")
print(name, dates[0], dates[-1])
