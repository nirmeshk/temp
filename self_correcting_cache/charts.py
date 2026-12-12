"""Generate publication-grade SVG charts directly from sim.py (stdlib only).

Uses a muted Flexoki-inspired palette matching the article's architecture figures.

Usage:
    python3 charts.py                # writes charts/*.svg
    python3 charts.py --out ./charts
"""

from __future__ import annotations

import argparse
import os
import statistics
from xml.sax.saxutils import escape

from sim import FailureEvent, SimConfig, Strategy, run

# Flexoki-inspired palette matching the article's diagrams
INK = "#100F0F"
MUTED = "#6F6E69"
GRID = "#E6E4D9"
BG = "#FFFFFF"
PANEL_BG = "#FCFBF8"

COLORS = {
    Strategy.FAILURE_AS_MISS: "#AF3029",       # Red: naive stampede
    Strategy.MISS_PLUS_COLLAPSING: "#D0A215",  # Amber: collapsing alone
    Strategy.BLOCKS_1_TO_3: "#66800B",         # Olive: Blocks 1-3
    Strategy.ALL_FOUR_BLOCKS: "#205EA6",       # Blue: All 4 blocks (+ peers)
}

SHORT_LABELS = {
    Strategy.FAILURE_AS_MISS: "1. Failure as a miss",
    Strategy.MISS_PLUS_COLLAPSING: "2. Miss + collapsing",
    Strategy.BLOCKS_1_TO_3: "3. Record, hints, collapsing",
    Strategy.ALL_FOUR_BLOCKS: "4. Blocks 1-3 + peers",
}

FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"


def _svg_open(width: int, height: int, title: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{escape(title)}">',
        f'  <rect width="{width}" height="{height}" fill="{BG}" rx="6"/>',
    ]


def _text(
    x: float,
    y: float,
    s: str,
    *,
    size: int = 12,
    weight: str = "400",
    fill: str = INK,
    anchor: str = "start",
) -> str:
    return (
        f'  <text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
        f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(s)}</text>'
    )


def _line(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    stroke: str = GRID,
    width: float = 1.0,
    dash: str | None = None,
) -> str:
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'  <line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
        f'stroke="{stroke}" stroke-width="{width}"{d}/>'
    )


def _polyline(points: list[tuple[float, float]], stroke: str, width: float = 2.4, dash: str | None = None) -> str:
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    d = f' stroke-dasharray="{dash}"' if dash else ""
    return (
        f'  <polyline fill="none" stroke="{stroke}" stroke-width="{width}" '
        f'stroke-linejoin="round" stroke-linecap="round"{d} points="{pts}"/>'
    )


def _legend(x0: float, y: float, items: list[tuple[str, str, str | None]], col_width: int = 215) -> list[str]:
    out = []
    for idx, (label, color, dash) in enumerate(items):
        x = x0 + idx * col_width
        out.append(_line(x, y - 4, x + 20, y - 4, stroke=color, width=2.8, dash=dash))
        out.append(_text(x + 26, y, label, size=11, fill=INK))
    return out


def generate_reads_over_time(out_path: str, seeds: int = 5) -> None:
    """Two-panel chart: (L) metadata reads/s over time after split; (R) split vs TTL read breakdown."""
    cfg = SimConfig()
    strats = [
        Strategy.FAILURE_AS_MISS,
        Strategy.MISS_PLUS_COLLAPSING,
        Strategy.BLOCKS_1_TO_3,
        Strategy.ALL_FOUR_BLOCKS,
    ]
    data: dict[Strategy, list[dict]] = {
        s: [run(s, FailureEvent.SPLIT, seed, cfg, record_traces=True) for seed in range(seeds)]
        for s in strats
    }

    W, H = 920, 410
    svg = _svg_open(W, H, "Metadata-store load after a partition split")
    svg.append(_text(28, 34, "Metadata-Store Load After a Single Partition Split", size=17, weight="700"))
    svg.append(
        _text(
            28,
            54,
            "1,000 routers, 10 shared cache hosts, 2,000 req/s for moved keys, 60s TTL (mean of 5 seeds)",
            size=12,
            fill=MUTED,
        )
    )

    # Legend
    legend_items = [
        (SHORT_LABELS[s], COLORS[s], "5,3" if s is Strategy.ALL_FOUR_BLOCKS else None)
        for s in strats
    ]
    svg.extend(_legend(28, 78, legend_items, col_width=215))

    # --- Left Panel: Per-second reads (t = 0..5s) ---
    lx0, ly0, lw, lh = 68, 118, 410, 232
    svg.append(f'  <rect x="{lx0}" y="{ly0}" width="{lw}" height="{lh}" fill="{PANEL_BG}" stroke="{GRID}"/>')
    svg.append(_text(lx0, ly0 - 10, "A. Metadata-store reads/sec (first 5 seconds)", size=13, weight="600"))

    max_y = 1000
    for yv in (0, 200, 400, 600, 800, 1000):
        py = ly0 + lh - (yv / max_y) * lh
        svg.append(_line(lx0, py, lx0 + lw, py, stroke=GRID))
        svg.append(_text(lx0 - 8, py + 4, f"{yv}", size=11, fill=MUTED, anchor="end"))

    max_sec = 5
    for sec in range(max_sec + 1):
        px = lx0 + (sec / max_sec) * lw
        svg.append(_line(px, ly0, px, ly0 + lh, stroke=GRID))
        svg.append(_text(px, ly0 + lh + 18, f"{sec}s", size=11, fill=MUTED, anchor="middle"))

    svg.append(_text(lx0 + lw / 2, ly0 + lh + 38, "Seconds after partition split", size=11, fill=MUTED, anchor="middle"))

    for s in strats:
        pts = []
        for sec in range(max_sec + 1):
            mean_val = statistics.mean(r["reads_per_second"].get(sec, 0) for r in data[s])
            px = lx0 + (sec / max_sec) * lw
            py = ly0 + lh - (mean_val / max_y) * lh
            pts.append((px, py))
        dash = "5,3" if s is Strategy.ALL_FOUR_BLOCKS else None
        svg.append(_polyline(pts, COLORS[s], width=2.5, dash=dash))
        for px, py in pts:
            svg.append(f'  <circle cx="{px:.1f}" cy="{py:.1f}" r="3.2" fill="{COLORS[s]}"/>')

    # Peak annotations on left panel (t=0s bucket)
    p2 = statistics.mean(r["reads_per_second"].get(0, 0) for r in data[Strategy.FAILURE_AS_MISS])
    p3 = statistics.mean(r["reads_per_second"].get(0, 0) for r in data[Strategy.MISS_PLUS_COLLAPSING])
    p4 = statistics.mean(r["reads_per_second"].get(0, 0) for r in data[Strategy.BLOCKS_1_TO_3])
    svg.append(_text(lx0 + 10, ly0 + lh - (p2 / max_y) * lh - 6, f"{p2:.0f} reads/s", size=11, weight="600", fill=COLORS[Strategy.FAILURE_AS_MISS]))
    svg.append(_text(lx0 + 10, ly0 + lh - (p3 / max_y) * lh - 6, f"{p3:.0f} reads/s", size=11, weight="600", fill=COLORS[Strategy.MISS_PLUS_COLLAPSING]))
    svg.append(_text(lx0 + 14, ly0 + lh - (p4 / max_y) * lh - 10, f"{p4:.0f} reads/s (Blocks 1-3 & 4)", size=11, weight="600", fill=COLORS[Strategy.BLOCKS_1_TO_3]))

    # --- Right Panel: Total reads breakdown (event-triggered vs steady-state TTL over 150s) ---
    rx0, ry0, rw, rh = 538, 118, 354, 232
    svg.append(f'  <rect x="{rx0}" y="{ry0}" width="{rw}" height="{rh}" fill="{PANEL_BG}" stroke="{GRID}"/>')
    svg.append(_text(rx0, ry0 - 10, "B. Total store reads over 150s (split vs. TTL)", size=13, weight="600"))

    max_x = 1200
    for xv in (0, 300, 600, 900, 1200):
        px = rx0 + (xv / max_x) * rw
        svg.append(_line(px, ry0, px, ry0 + rh, stroke=GRID))
        svg.append(_text(px, ry0 + rh + 18, f"{xv}", size=11, fill=MUTED, anchor="middle"))
    svg.append(_text(rx0 + rw / 2, ry0 + rh + 38, "Total metadata-store reads (150s run)", size=11, fill=MUTED, anchor="middle"))

    bar_h = 24
    row_gap = 52
    for idx, s in enumerate(strats):
        by = ry0 + 26 + idx * row_gap
        ev_reads = statistics.mean(r["event_reads"] for r in data[s])
        ttl_reads = statistics.mean(r["ttl_reads"] for r in data[s])
        tot = ev_reads + ttl_reads
        ev_w = max(2.0, (ev_reads / max_x) * rw)
        ttl_w = max(2.0, (ttl_reads / max_x) * rw)

        svg.append(_text(rx0 + 4, by - 6, SHORT_LABELS[s], size=11, weight="600", fill=INK))
        svg.append(
            _text(
                rx0 + rw - 4,
                by - 6,
                f"{tot:,.0f} ({ev_reads:.0f} split + {ttl_reads:.0f} TTL)",
                size=11,
                fill=MUTED,
                anchor="end",
            )
        )
        svg.append(f'  <rect x="{rx0}" y="{by}" width="{ev_w:.1f}" height="{bar_h}" fill="{COLORS[s]}" rx="2"/>')
        svg.append(
            f'  <rect x="{rx0 + ev_w:.1f}" y="{by}" width="{ttl_w:.1f}" height="{bar_h}" '
            f'fill="#B7B5AC" rx="2"/>'
        )

    # Mini key for gray TTL bar
    svg.append(f'  <rect x="{rx0 + 185}" y="{ry0 + rh - 18}" width="12" height="10" fill="#B7B5AC" rx="2"/>')
    svg.append(_text(rx0 + 202, ry0 + rh - 9, "Routine 60s TTL refreshes", size=10, fill=MUTED))

    svg.append("</svg>\n")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(svg))


def _sample_convergence(runs: list[dict], times: list[float]) -> list[float]:
    """Average step-function convergence curves across seeds at fixed sample times."""
    vals = []
    for t_q in times:
        samples = []
        for r in runs:
            trace = r["convergence_trace"]
            # Binary-like linear scan (trace is sorted by t)
            cur = 0.0
            for t_ev, frac in trace:
                if t_ev <= t_q:
                    cur = frac
                else:
                    break
            samples.append(cur)
        vals.append(statistics.mean(samples))
    return vals


def generate_convergence_curve(out_path: str, seeds: int = 5) -> None:
    """Two-panel convergence chart: (L) Partition split; (R) Storage node crash."""
    cfg = SimConfig()
    strats = [
        Strategy.MISS_PLUS_COLLAPSING,
        Strategy.BLOCKS_1_TO_3,
        Strategy.ALL_FOUR_BLOCKS,
    ]
    times = [i * 0.05 for i in range(91)]  # 0.0s .. 4.5s

    W, H = 920, 400
    svg = _svg_open(W, H, "Router fleet convergence: split vs node crash")
    svg.append(_text(28, 34, "How Fast the Router Fleet Heals: Partition Split vs. Node Crash", size=17, weight="700"))
    svg.append(
        _text(
            28,
            54,
            "Share of 1,000 routers holding the new metadata version over time (mean of 5 seeds)",
            size=12,
            fill=MUTED,
        )
    )

    legend_items = [
        (SHORT_LABELS[Strategy.MISS_PLUS_COLLAPSING], COLORS[Strategy.MISS_PLUS_COLLAPSING], "4,3"),
        (SHORT_LABELS[Strategy.BLOCKS_1_TO_3], COLORS[Strategy.BLOCKS_1_TO_3], None),
        (SHORT_LABELS[Strategy.ALL_FOUR_BLOCKS], COLORS[Strategy.ALL_FOUR_BLOCKS], None),
    ]
    svg.extend(_legend(28, 78, legend_items, col_width=235))

    panels = [
        (FailureEvent.SPLIT, "A. Partition split (forwarding record returned)", 64),
        (FailureEvent.CRASH, "B. Node crash (200 ms timeout; no record)", 502),
    ]
    pw, ph, py0 = 388, 224, 118

    for ev, heading, px0 in panels:
        svg.append(f'  <rect x="{px0}" y="{py0}" width="{pw}" height="{ph}" fill="{PANEL_BG}" stroke="{GRID}"/>')
        svg.append(_text(px0, py0 - 10, heading, size=13, weight="600"))

        for pct in (0, 25, 50, 75, 100):
            y = py0 + ph - (pct / 100.0) * ph
            svg.append(_line(px0, y, px0 + pw, y, stroke=GRID))
            svg.append(_text(px0 - 8, y + 4, f"{pct}%", size=11, fill=MUTED, anchor="end"))

        max_t = 4.5
        for tv in (0.0, 1.0, 2.0, 3.0, 4.0):
            x = px0 + (tv / max_t) * pw
            svg.append(_line(x, py0, x, py0 + ph, stroke=GRID))
            svg.append(_text(x, py0 + ph + 18, f"{tv:.0f}s", size=11, fill=MUTED, anchor="middle"))
        svg.append(_text(px0 + pw / 2, py0 + ph + 38, "Seconds after failure event", size=11, fill=MUTED, anchor="middle"))

        curves: dict[Strategy, tuple[list[float], float]] = {}
        for s in strats:
            runs = [run(s, ev, seed, cfg, record_traces=True) for seed in range(seeds)]
            fracs = _sample_convergence(runs, times)
            conv_s = statistics.mean(r["converged"] for r in runs)
            curves[s] = (fracs, conv_s)
            pts = [
                (px0 + (tv / max_t) * pw, py0 + ph - frac * ph)
                for tv, frac in zip(times, fracs)
            ]
            dash = "4,3" if s is Strategy.MISS_PLUS_COLLAPSING else None
            svg.append(_polyline(pts, COLORS[s], width=2.6, dash=dash))

        # Callout labels
        c4 = curves[Strategy.BLOCKS_1_TO_3][1]
        c5 = curves[Strategy.ALL_FOUR_BLOCKS][1]
        if ev is FailureEvent.SPLIT:
            svg.append(_text(px0 + 62, py0 + 28, f"All 4 blocks: 100% in {c5:.1f}s", size=11, weight="600", fill=COLORS[Strategy.ALL_FOUR_BLOCKS]))
            svg.append(_text(px0 + 185, py0 + 82, f"Blocks 1-3 & Collapsing: {c4:.1f}s", size=11, weight="600", fill=COLORS[Strategy.BLOCKS_1_TO_3]))
        else:
            svg.append(_text(px0 + 108, py0 + 34, f"Peer gossip: 100% in {c5:.1f}s", size=11, weight="600", fill=COLORS[Strategy.ALL_FOUR_BLOCKS]))
            svg.append(_text(px0 + 185, py0 + 96, f"Blocks 1-3 = Collapsing ({c4:.1f}s)", size=11, weight="600", fill=COLORS[Strategy.BLOCKS_1_TO_3]))

    svg.append("</svg>\n")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(svg))


def generate_fleet_scaling(out_path: str, seeds: int = 3) -> None:
    """Scaling sweep: metadata-store load as router fleet grows from 100 to 5,000 (fixed 10 cache hosts)."""
    fleet_sizes = [100, 500, 1000, 2500, 5000]
    strats = [
        Strategy.FAILURE_AS_MISS,
        Strategy.MISS_PLUS_COLLAPSING,
        Strategy.BLOCKS_1_TO_3,
        Strategy.ALL_FOUR_BLOCKS,
    ]

    peaks: dict[Strategy, list[float]] = {s: [] for s in strats}
    ev_reads: dict[Strategy, list[float]] = {s: [] for s in strats}

    for n_routers in fleet_sizes:
        # Horizon 15s is plenty to capture full split convergence while keeping 5,000-router sweep fast
        cfg = SimConfig(routers=n_routers, horizon=15.0)
        for s in strats:
            runs = [run(s, FailureEvent.SPLIT, seed, cfg) for seed in range(seeds)]
            peaks[s].append(statistics.mean(r["peak_reads_per_s"] for r in runs))
            ev_reads[s].append(statistics.mean(r["event_reads"] for r in runs))

    W, H = 920, 405
    svg = _svg_open(W, H, "Scaling metadata-store load with router fleet size")
    svg.append(_text(28, 34, "Scaling Fleet Size: O(Routers) Stampede vs. O(Cache Hosts) Repair", size=17, weight="700"))
    svg.append(
        _text(
            28,
            54,
            "Partition split across 100 to 5,000 routers with 10 fixed shared cache hosts (2 req/s per router, mean of 3 seeds)",
            size=12,
            fill=MUTED,
        )
    )

    legend_items = [
        (SHORT_LABELS[s], COLORS[s], "5,3" if s is Strategy.ALL_FOUR_BLOCKS else None)
        for s in strats
    ]
    svg.extend(_legend(28, 78, legend_items, col_width=215))

    panels = [
        ("A. Peak metadata-store reads/sec", peaks, 68),
        ("B. Split-triggered metadata-store reads", ev_reads, 504),
    ]
    pw, ph, py0 = 384, 224, 118
    max_x = 5000

    for heading, series, px0 in panels:
        svg.append(f'  <rect x="{px0}" y="{py0}" width="{pw}" height="{ph}" fill="{PANEL_BG}" stroke="{GRID}"/>')
        svg.append(_text(px0, py0 - 10, heading, size=13, weight="600"))

        top_val = max(max(v) for v in series.values())
        # Round up nicely to nearest 1000
        max_y = int(((top_val // 1000) + 1) * 1000)
        steps = 5
        for i in range(steps + 1):
            yv = (max_y / steps) * i
            y = py0 + ph - (yv / max_y) * ph
            svg.append(_line(px0, y, px0 + pw, y, stroke=GRID))
            svg.append(_text(px0 - 8, y + 4, f"{yv:,.0f}", size=11, fill=MUTED, anchor="end"))

        for n in (0, 1000, 2000, 3000, 4000, 5000):
            x = px0 + (n / max_x) * pw
            svg.append(_line(x, py0, x, py0 + ph, stroke=GRID))
            svg.append(_text(x, py0 + ph + 18, f"{n:,}", size=11, fill=MUTED, anchor="middle"))
        svg.append(_text(px0 + pw / 2, py0 + ph + 38, "Router fleet size", size=11, fill=MUTED, anchor="middle"))

        for s in strats:
            pts = [
                (px0 + (n / max_x) * pw, py0 + ph - (val / max_y) * ph)
                for n, val in zip(fleet_sizes, series[s])
            ]
            dash = "5,3" if s is Strategy.ALL_FOUR_BLOCKS else None
            svg.append(_polyline(pts, COLORS[s], width=2.5, dash=dash))
            for px, py in pts:
                svg.append(f'  <circle cx="{px:.1f}" cy="{py:.1f}" r="3.2" fill="{COLORS[s]}"/>')

        # End-of-line annotations at 5,000 routers
        for s, dy in (
            (Strategy.FAILURE_AS_MISS, -8),
            (Strategy.MISS_PLUS_COLLAPSING, -8),
            (Strategy.BLOCKS_1_TO_3, -10),
        ):
            val = series[s][-1]
            y = py0 + ph - (val / max_y) * ph + dy
            label = f"{val:,.0f}" if s is not Strategy.BLOCKS_1_TO_3 else f"~{val:.0f} (flat = 10 hosts)"
            svg.append(_text(px0 + pw - 6, y, label, size=11, weight="600", fill=COLORS[s], anchor="end"))

    svg.append("</svg>\n")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(svg))


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate SVG charts from sim.py runs.")
    parser.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "charts"), help="Output directory")
    args = parser.parse_args()
    os.makedirs(args.out, exist_ok=True)

    p1 = os.path.join(args.out, "reads_over_time.svg")
    p2 = os.path.join(args.out, "convergence_curve.svg")
    p3 = os.path.join(args.out, "fleet_scaling.svg")

    generate_reads_over_time(p1)
    print(f"Wrote {p1}")
    generate_convergence_curve(p2)
    print(f"Wrote {p2}")
    generate_fleet_scaling(p3)
    print(f"Wrote {p3}")


if __name__ == "__main__":
    main()
