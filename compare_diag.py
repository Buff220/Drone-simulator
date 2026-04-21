#!/usr/bin/env python3
"""
diag_compare.py — compare ALL diag files and rank which method performed best.

Usage:
    python diag_compare.py              # scans ./diags/ automatically
    python diag_compare.py path/to/diags/

Metrics computed per session:
  • min_dist    — closest the player ever got to any bot  (lower = better)
  • avg_dist    — mean 3D distance over entire session     (lower = better)
  • time_close  — % of time spent within 50 units of a bot (higher = better)
  • approach    — rate of distance decrease (m/s)          (higher = better)
  • stability   — std-dev of distance (lower = steadier tracking)
  • score       — composite ranking score (100 = perfect)
"""
import sys, json, os, glob
import numpy as np

try:
    import matplotlib
    matplotlib.use("TkAgg")
    import matplotlib.pyplot as plt
    import matplotlib.gridspec as gridspec
    from matplotlib.patches import FancyBboxPatch
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable,"-m","pip","install","matplotlib","numpy","--break-system-packages","-q"])
    import matplotlib
    matplotlib.use("TkAgg")
    import matplotlib.pyplot as plt
    import matplotlib.gridspec as gridspec
    from matplotlib.patches import FancyBboxPatch

# ── Style ────────────────────────────────────────────────────────────────────
plt.rcParams.update({
    "figure.facecolor":  "#050c05",
    "axes.facecolor":    "#0a110a",
    "axes.edgecolor":    "#1a3320",
    "axes.labelcolor":   "#00ff88",
    "axes.titlecolor":   "#00ff88",
    "axes.grid":         True,
    "grid.color":        "#162616",
    "grid.linewidth":    0.5,
    "text.color":        "#00ff88",
    "xtick.color":       "#00ff88",
    "ytick.color":       "#00ff88",
    "lines.linewidth":   1.5,
    "legend.facecolor":  "#0a110a",
    "legend.edgecolor":  "#1a3320",
    "legend.labelcolor": "#00ff88",
    "font.family":       "monospace",
    "font.size":         8,
})

CLOSE_THRESHOLD = 50.0    # units — "close" to bot
SESSION_COLORS  = [
    "#00ff88","#ff3344","#ffcc00","#22aaff",
    "#cc22ff","#ff9922","#22ffcc","#ff5599",
    "#88ff22","#ff6600","#aa00ff","#00ccff",
]


# ── Data loading ─────────────────────────────────────────────────────────────
def load_session(path: str) -> dict | None:
    try:
        with open(path) as f:
            return json.load(f)
    except Exception as e:
        print(f"[WARN] Cannot load {path}: {e}")
        return None


def flatten_distances(samples: list) -> np.ndarray:
    """All 3D distances from all bots in all samples → flat array."""
    vals = []
    for s in samples:
        for b in s.get("bots",[]):
            d = b.get("dist_3d", np.nan)
            if d == d:   # not nan
                vals.append(d)
    return np.array(vals) if vals else np.array([np.nan])


def time_series_min_dist(samples: list):
    """Per-sample minimum distance across all bots → (times, min_dists)."""
    times = []; dists = []
    for s in samples:
        bots = s.get("bots",[])
        if not bots: continue
        md = min((b.get("dist_3d", np.nan) for b in bots), default=np.nan)
        times.append(s["t"])
        dists.append(md)
    return np.array(times), np.array(dists)


def compute_metrics(data: dict) -> dict:
    samples = data.get("samples",[])
    meta    = data.get("meta",{})
    if not samples:
        return None

    all_d = flatten_distances(samples)
    times, min_d = time_series_min_dist(samples)

    # Duration of session
    duration = samples[-1]["t"] - samples[0]["t"] if len(samples) > 1 else 0

    # Approach rate: linear regression slope of min_dist over time
    approach_rate = 0.0
    if len(times) > 5 and duration > 2:
        slope = np.polyfit(times, min_d, 1)[0]
        approach_rate = -slope   # negative slope = getting closer = positive approach

    # % time close
    close_mask  = min_d < CLOSE_THRESHOLD
    pct_close   = 100.0 * close_mask.sum() / max(1, len(min_d))

    return {
        "idx":          meta.get("session_idx","?"),
        "method":       meta.get("method","default"),
        "notes":        meta.get("notes",""),
        "started_at":   meta.get("started_at","?"),
        "duration_s":   round(duration, 1),
        "n_samples":    len(samples),
        "min_dist":     round(float(np.nanmin(all_d)), 2),
        "avg_dist":     round(float(np.nanmean(all_d)), 2),
        "std_dist":     round(float(np.nanstd(all_d)), 2),
        "pct_close":    round(pct_close, 1),
        "approach_rate":round(approach_rate, 4),
        "times":        times,
        "min_dists":    min_d,
        "path":         "",
    }


def compute_score(m: dict, all_metrics: list) -> float:
    """
    Composite score 0–100.
    Weighted combination of normalised metrics:
      40%  avg_dist     (lower is better)
      25%  min_dist     (lower is better)
      20%  pct_close    (higher is better)
      15%  approach_rate(higher is better, clamped at 0)
    """
    def norm_inv(key, metrics):   # lower raw → higher score
        vals = np.array([x[key] for x in metrics])
        lo, hi = np.nanmin(vals), np.nanmax(vals)
        if hi == lo: return 50.0
        return 100.0 * (1 - (m[key] - lo) / (hi - lo))

    def norm_fwd(key, metrics):   # higher raw → higher score
        vals = np.array([x[key] for x in metrics])
        lo, hi = np.nanmin(vals), np.nanmax(vals)
        if hi == lo: return 50.0
        return 100.0 * (m[key] - lo) / (hi - lo)

    s_avg  = norm_inv("avg_dist",      all_metrics) * 0.40
    s_min  = norm_inv("min_dist",      all_metrics) * 0.25
    s_cls  = norm_fwd("pct_close",     all_metrics) * 0.20
    s_app  = norm_fwd("approach_rate", all_metrics) * 0.15
    return round(s_avg + s_min + s_cls + s_app, 1)


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    diag_dir = sys.argv[1] if len(sys.argv) >= 2 else "diags"
    paths = sorted(glob.glob(os.path.join(diag_dir, "diag*.json")))

    if not paths:
        print(f"No diag files found in '{diag_dir}'. Run the server first.")
        sys.exit(0)

    print(f"Loading {len(paths)} sessions from '{diag_dir}' …")
    sessions = []
    for p in paths:
        raw = load_session(p)
        if raw is None: continue
        m = compute_metrics(raw)
        if m is None: continue
        m["path"] = p
        sessions.append(m)

    if not sessions:
        print("No valid sessions found.")
        sys.exit(0)

    # Compute scores
    for m in sessions:
        m["score"] = compute_score(m, sessions)

    # Sort by score desc
    sessions.sort(key=lambda x: x["score"], reverse=True)

    # ── Print ranking table ──────────────────────────────────────────────────
    print("\n" + "─"*90)
    print(f"{'RANK':<5} {'DIAG':<8} {'METHOD':<20} {'SCORE':>6} {'AVG':>7} "
          f"{'MIN':>7} {'%CLOSE':>7} {'APPR':>8} {'DUR':>6}")
    print("─"*90)
    for rank, m in enumerate(sessions, 1):
        medal = ["🥇","🥈","🥉"][rank-1] if rank <= 3 else f"#{rank} "
        print(f"{medal:<5} diag{str(m['idx']):<5} {str(m['method']):<20} "
              f"{m['score']:>6.1f} {m['avg_dist']:>7.1f} {m['min_dist']:>7.1f} "
              f"{m['pct_close']:>6.1f}% {m['approach_rate']:>8.4f} {m['duration_s']:>5.0f}s")
    print("─"*90)

    # ── Plots ────────────────────────────────────────────────────────────────
    fig = plt.figure(figsize=(16, 10))
    fig.canvas.manager.set_window_title("DIAG COMPARATOR — All Sessions")
    gs = gridspec.GridSpec(2, 3, figure=fig, hspace=0.5, wspace=0.38,
                           left=0.06, right=0.96, top=0.88, bottom=0.08)

    ax_ts    = fig.add_subplot(gs[0, :])      # full-width: distance over time
    ax_score = fig.add_subplot(gs[1, 0])      # score bar chart
    ax_avg   = fig.add_subplot(gs[1, 1])      # avg dist bar
    ax_radar = fig.add_subplot(gs[1, 2],      # spider / radar
                               projection="polar")

    # ── Time-series overlay ───────────────────────────────────────────────
    ax_ts.set_title("Minimum 3D Distance to Bot over Time — All Sessions", fontsize=9)
    ax_ts.set_xlabel("Time (s)")
    ax_ts.set_ylabel("Min Distance (units)")
    ax_ts.axhline(CLOSE_THRESHOLD, color="#ffcc00", linestyle="--",
                  linewidth=0.8, alpha=0.5, label=f"Close threshold ({CLOSE_THRESHOLD}u)")

    for i, m in enumerate(sessions):
        color = SESSION_COLORS[i % len(SESSION_COLORS)]
        label = f"diag{m['idx']} {m['method']}"
        ax_ts.plot(m["times"], m["min_dists"], color=color,
                   alpha=0.75, linewidth=1.2, label=label)
    ax_ts.legend(fontsize=6, loc="upper right", ncol=2)

    # ── Score bars ────────────────────────────────────────────────────────
    labels = [f"d{m['idx']}\n{m['method'][:10]}" for m in sessions]
    scores = [m["score"] for m in sessions]
    colors = [SESSION_COLORS[i % len(SESSION_COLORS)] for i in range(len(sessions))]
    bars   = ax_score.bar(range(len(sessions)), scores, color=colors, alpha=0.85, width=0.65)
    ax_score.set_title("Composite Score (higher = better)", fontsize=8)
    ax_score.set_xticks(range(len(sessions)))
    ax_score.set_xticklabels(labels, fontsize=6)
    ax_score.set_ylim(0, 110)
    for bar, sc in zip(bars, scores):
        ax_score.text(bar.get_x()+bar.get_width()/2, bar.get_height()+1,
                      f"{sc:.0f}", ha="center", fontsize=6, color="#ffffff")
    # Crown on winner
    if scores:
        bst = scores.index(max(scores))
        ax_score.text(bst, scores[bst]+8, "★ BEST", ha="center",
                      fontsize=7, color="#ffcc00", fontweight="bold")

    # ── Avg dist bars ─────────────────────────────────────────────────────
    avgs = [m["avg_dist"] for m in sessions]
    bars2 = ax_avg.bar(range(len(sessions)), avgs, color=colors, alpha=0.85, width=0.65)
    ax_avg.set_title("Avg 3D Distance (lower = better)", fontsize=8)
    ax_avg.set_xticks(range(len(sessions)))
    ax_avg.set_xticklabels(labels, fontsize=6)
    for bar, v in zip(bars2, avgs):
        ax_avg.text(bar.get_x()+bar.get_width()/2, bar.get_height()+0.5,
                    f"{v:.0f}", ha="center", fontsize=6, color="#ffffff")

    # ── Radar / spider chart (up to 8 sessions) ───────────────────────────
    metric_keys  = ["score","pct_close","approach_rate","avg_dist","min_dist","std_dist"]
    metric_labels= ["Score","%Close","ApproachRate","AvgDist(inv)","MinDist(inv)","Stability(inv)"]
    N = len(metric_keys)
    angles = np.linspace(0, 2*np.pi, N, endpoint=False).tolist()
    angles += angles[:1]

    ax_radar.set_theta_offset(np.pi/2)
    ax_radar.set_theta_direction(-1)
    ax_radar.set_thetagrids(np.degrees(angles[:-1]), metric_labels, fontsize=6)
    ax_radar.set_ylim(0, 100)
    ax_radar.set_title("Metric Radar", fontsize=8, pad=14)

    for i, m in enumerate(sessions[:8]):     # max 8 on radar
        # Normalise each metric to 0-100 (invert distances)
        def nrm(key, inv=False):
            vals = np.array([x[key] for x in sessions])
            lo, hi = np.nanmin(vals), np.nanmax(vals)
            if hi == lo: return 50.0
            v = (m[key]-lo)/(hi-lo)*100
            return 100-v if inv else v

        vals = [
            m["score"],
            nrm("pct_close"),
            nrm("approach_rate"),
            nrm("avg_dist",  inv=True),
            nrm("min_dist",  inv=True),
            nrm("std_dist",  inv=True),
        ]
        vals += vals[:1]
        color = SESSION_COLORS[i % len(SESSION_COLORS)]
        ax_radar.plot(angles, vals, color=color, linewidth=1.2,
                      label=f"d{m['idx']}")
        ax_radar.fill(angles, vals, color=color, alpha=0.06)

    ax_radar.legend(fontsize=6, loc="upper right",
                    bbox_to_anchor=(1.35, 1.1))

    # ── Super-title ───────────────────────────────────────────────────────
    best = sessions[0]
    fig.suptitle(
        f"DIAG COMPARATOR  ·  {len(sessions)} sessions  ·  "
        f"Best: diag{best['idx']} [{best['method']}]  score={best['score']}",
        fontsize=9, y=0.95
    )

    plt.show()


if __name__ == "__main__":
    main()