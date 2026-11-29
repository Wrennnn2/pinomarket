"""Render the public performance figures from the two adjacent CSV tables.

Requires Python 3 and ReportLab. Run `python3 FIGURES/generate.py` from the
material package, or specify --stats and --runs for alternative inputs.
"""
import argparse
import csv
from pathlib import Path

from reportlab.graphics import renderSVG
from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib.colors import HexColor, white

FIGURES = Path(__file__).resolve().parent
PACKAGE = FIGURES.parent
INK = HexColor("#172b38")
MUTED = HexColor("#40545f")
GRID = HexColor("#dbe3e6")
PROTOCOLS = {"direct": ("Direct Batching", "#006169"),
             "registered": ("Common Registration", "#407db0"),
             "shutter": ("Shutter + Primev", "#89929c")}
LOADS = {0.30: ("0.30", "#94bdb5"), 0.40: ("0.40", "#c28536"),
         0.80: ("0.80", "#43789b"), 1.60: ("1.60", "#006169")}
CAPS = {4: ("B = 4", "#9cbdcf"), 8: ("B = 8", "#407db0"), 16: ("B = 16", "#234969")}
WINDOWS = {16: ("16 blocks (n = 3)", "#407db0"), 8: ("8 blocks (n = 1)", "#006169")}
# Ticks cover all observed values, including the upper end of each whisker.
THROUGHPUT = ("EVM throughput (swaps/s)", [0, .4, .8, 1.2, 1.6, 2])
COMPLETION = ("Completed orders (%)", [0, 25, 50, 75, 100])
MEAN_WAIT = ("Mean latency (s)", [0, 10, 20, 30, 40, 50])
P95 = ("P95 latency (s)", [0, 25, 50, 75, 100, 125])
FULL = (4, 8, 16)
MAIN_NOTE = "Bars show the mean of three runs. Whiskers span their observed minimum and maximum."


def read_csv(filename):
    with filename.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def summarize(stat, metric, scale=1):
    assert int(stat["n_valid"]) == 3
    return tuple(scale * float(stat[f"{metric}_{suffix}"]) for suffix in ("mean", "min", "max"))


def label(drawing, x, y, content, size, *, bold=False, anchor="start", color=INK):
    drawing.add(String(x, y, content, fontName="Helvetica-Bold" if bold else "Helvetica",
                       fontSize=size, fillColor=color, textAnchor=anchor))


def line(drawing, x1, y1, x2, y2, color=GRID, thickness=0.8):
    drawing.add(Line(x1, y1, x2, y2, strokeColor=color, strokeWidth=thickness))


def draw_panel(drawing, left, width, title, axis, groups, series, data, show_values=False):
    bottom, top = 68, 249
    gx = left + 33
    gw = width - 46
    unit, ticks = axis

    def height(value):
        return value / ticks[-1] * (top - bottom)

    label(drawing, left, top + 30, title, 14, bold=True)
    if unit:
        label(drawing, left, top + 13, unit, 10, color=MUTED)
    for tick in ticks:
        y = bottom + height(tick)
        label(drawing, gx - 6, y - 3.5, f"{tick:g}", 9, anchor="end", color=MUTED)
        line(drawing, gx, y, gx + gw, y)
    group_width = gw / len(groups)
    for index, (group, caption) in enumerate(groups.items()):
        middle = gx + (index + 0.5) * group_width
        label(drawing, middle, bottom - 16, caption, 11, anchor="middle")
        points = [(item, data[group, item]) for item in series if (group, item) in data]
        bar_width = min(32, group_width * 0.76 / len(points))
        for j, (item, (mean, low, high)) in enumerate(points):
            assert 0 <= low <= mean + 1e-10 and mean <= high + 1e-10 <= ticks[-1] + 1e-8
            center = middle + (j - (len(points) - 1) / 2) * bar_width
            drawing.add(Rect(center - bar_width * .43, bottom, bar_width * .86, height(mean),
                             fillColor=HexColor(series[item][1]), strokeColor=None))
            if high > low:
                y0, y1 = bottom + height(low), bottom + height(high)
                line(drawing, center, y0, center, y1, INK, 1.2)
                for end in (y0, y1):
                    line(drawing, center - 3, end, center + 3, end, INK, 1.2)
            if show_values:
                text = f"{mean:.1f}" if "%" in title else f"{mean:.3f}"
                label(drawing, center, bottom + height(high) + 5, text, 9, anchor="middle")


def figure(filename, title, note, series, panels, xlabel, footer, *, show_values=False,
           legend_prefix=""):
    width, height = (990 if len(panels) == 3 else 815), 380
    draw = Drawing(width, height)
    draw.add(Rect(0, 0, width, height, fillColor=white, strokeColor=None))
    label(draw, 17, height - 27, title, 20, bold=True)
    label(draw, 17, height - 48, note, 11, color=MUTED)
    x, y = 17, height - 71
    if legend_prefix:
        label(draw, x, y, legend_prefix, 11, bold=True, color=MUTED)
        x += len(legend_prefix) * 6 + 14
    for title_text, color in series.values():
        draw.add(Rect(x, y, 10, 8, fillColor=HexColor(color), strokeColor=None))
        label(draw, x + 15, y, title_text, 11)
        x += 15 + len(title_text) * 6.1 + 20
    width_per_panel = (width - 26) / len(panels)
    for i, panel in enumerate(panels):
        panel_title, axis, groups, data = panel
        draw_panel(draw, 14 + i * width_per_panel, width_per_panel, panel_title,
                   axis, groups, series, data, show_values)
    label(draw, width/2, 31, xlabel, 11, bold=True, anchor="middle")
    label(draw, 17, 11, footer, 10, color=MUTED)
    canvas = renderSVG.SVGCanvas((width, height))
    canvas.doc.getElementsByTagName("title")[0].firstChild.data = title
    canvas.doc.getElementsByTagName("desc")[0].firstChild.data = note + " " + footer
    renderSVG.draw(draw, canvas, 0, 0)
    canvas.save(str(FIGURES / filename))


def render(stats_file, runs_file):
    stats = {(r["mode"], int(r["batch"]), float(r["offered_load_orders_s"])): r
             for r in read_csv(stats_file)}
    for filename, title, axis, metric, scale, footer in [
        ("throughput-vs-load.svg", "EVM throughput by offered load", THROUGHPUT,
         "throughput_orders_s", 1, "Throughput counts successful EVM swaps in the 180-second measurement window."),
        ("completion-vs-load.svg", "Order completion by offered load", COMPLETION,
         "completion_rate", 100, "Completion follows measurement-period arrivals to the drain cutoff."),
        ("latency-vs-load.svg", "Mean arrival-to-EVM latency by offered load", MEAN_WAIT,
         "average_latency_s", 1, "Each run measures latency for completed measurement-period arrivals.")
    ]:
        panels = []
        for b in FULL:
            groups = {load: name for load, (name, _) in LOADS.items() if load != .4 or b == 4}
            values = {(load, mode): summarize(stats[mode, b, load], metric, scale)
                      for load in groups for mode in PROTOCOLS}
            panels.append((f"B = {b}", axis, groups, values))
        figure(filename, title, MAIN_NOTE, PROTOCOLS, panels, "Offered load (orders/s)", footer)

    panels = []
    for metric, axis in [("throughput_orders_s", THROUGHPUT), ("p95_latency_s", P95)]:
        values = {(b, load): summarize(stats["direct", b, load], metric)
                  for b in FULL for load in LOADS if load != .4 or b == 4}
        panels.append((axis[0], ("", axis[1]), {b: str(b) for b in FULL}, values))
    figure("direct-batch-size.svg", "Direct Batching across batch limits", MAIN_NOTE,
           LOADS, panels, "Batch size limit (orders)",
           "P95 uses completed measurement-period arrivals in each run. The 0.40 load was tested at B = 4.",
           legend_prefix="Offered load (orders/s)")

    panels = []
    for metric, axis, scale in [("throughput_orders_s", ("EVM throughput (swaps/s)", [0, .1, .2, .3, .4, .5]), 1),
                                 ("p95_latency_s", ("P95 latency (s)", [0, 5, 10, 15, 20]), 1),
                                 ("rejection_rate", ("Rejected orders (%)", COMPLETION[1]), 100)]:
        values = {(load, b): summarize(stats["registered", b, load], metric, scale)
                  for b in FULL for load in LOADS if load != .4 or b == 4}
        panels.append((axis[0], ("", axis[1]), {l: v[0] for l, v in LOADS.items()}, values))
    figure("registration-performance.svg", "Common Registration under sustained arrivals", MAIN_NOTE,
           CAPS, panels, "Offered load (orders/s)", "WindowBlocks = 16. The 0.40 load was tested at B = 4.")

    sensitivity = [r for r in read_csv(runs_file) if r["mode"] == "registered"
                   and r["registration_window_blocks"] == "8" and int(r["batch"]) == 8]
    w8 = {float(r["rate"]): r for r in sensitivity}
    assert len(sensitivity) == 2 and set(w8) == {.3, 1.6}
    groups = {load: f"{load:.2f}" for load in sorted(w8)}
    panels = []
    for metric, w8_col, axis, scale in [
        ("throughput_orders_s", "throughput", ("EVM throughput (swaps/s)", [0, .2, .4, .6, .8]), 1),
        ("completion_rate", "completion_fraction", COMPLETION, 100)
    ]:
        values = {(load, 16): summarize(stats["registered", 8, load], metric, scale) for load in w8}
        for load, raw in w8.items():
            values[load, 8] = (scale * float(raw[w8_col]),) * 3
        panels.append((axis[0], ("", axis[1]), groups, values))
    figure("registration-window.svg", "Common Registration window comparison",
           "B = 8 at both window settings. Each load uses the same planned arrivals.",
           WINDOWS, panels, "Offered load (orders/s)",
           "Whiskers show the observed range for the 16-block window. The 8-block window has one observation per load.",
           legend_prefix="WindowBlocks", show_values=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stats", type=Path, default=PACKAGE / "PER_CONFIG_STATS.csv")
    parser.add_argument("--runs", type=Path, default=PACKAGE / "PERFORMANCE_DATA.csv")
    args = parser.parse_args()
    render(args.stats, args.runs)
