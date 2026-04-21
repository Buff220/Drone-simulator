#!/usr/bin/env python3
"""
diag_view.py — view a single diag file as interactive charts.

Usage:
    python diag_view.py diags/diag3.json
    python diag_view.py                   # opens a file picker dialog
"""
import sys, json, os, glob
import tkinter as tk
from tkinter import filedialog

try:
    import matplotlib
    matplotlib.use("TkAgg")
    import matplotlib.pyplot as plt
    import matplotlib.gridspec as gridspec
    from matplotlib.widgets import CheckButtons, Slider
    import numpy as np
except ImportError:
    import subprocess
    subprocess.check_call([sys.executable,"-m","pip","install","matplotlib","numpy","--break-system-packages","-q"])
    import matplotlib
    matplotlib.use("TkAgg")
    import matplotlib.pyplot as plt
    import matplotlib.gridspec as gridspec
    from matplotlib.widgets import CheckButtons, Slider
    import numpy as np


# ── Style ────────────────────────────────────────────────────────────────────
plt.rcParams.update({
    "figure.facecolor":  "#0a0f0a",
    "axes.facecolor":    "#0d130d",
    "axes.edgecolor":    "#1a3320",
    "axes.labelcolor":   "#00ff88",
    "axes.titlecolor":   "#00ff88",
    "axes.grid":         True,
    "grid.color":        "#1a3320",
    "grid.linewidth":    0.5,
    "text.color":        "#00ff88",
    "xtick.color":       "#00ff88",
    "ytick.color":       "#00ff88",
    "lines.linewidth":   1.4,
    "legend.facecolor":  "#0d1a0d",
    "legend.edgecolor":  "#1a3320",
    "legend.labelcolor": "#00ff88",
    "font.family":       "monospace",
})

BOT_COLORS = ["#ff3344","#ff9922","#cc22ff","#22aaff","#ffee22",
              "#22ffcc","#ff5599","#88ff22","#ff6600","#aa00ff"]


def load_diag(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def extract_bot_series(data: dict):
    """
    Returns:
        times:  np.array of timestamps (s)
        bots:   dict { bot_id -> { dist_3d, dist_2d, dx, dy, dz } }
    """
    samples = data["samples"]
    times   = np.array([s["t"] for s in samples])

    bot_ids = set()
    for s in samples:
        for b in s.get("bots", []):
            bot_ids.add(b["id"])
    bot_ids = sorted(bot_ids)

    bots = {}
    for bid in bot_ids:
        bots[bid] = {k: [] for k in ("dist_3d","dist_2d","dx","dy","dz")}

    for s in samples:
        present = {b["id"]: b for b in s.get("bots",[])}
        for bid in bot_ids:
            if bid in present:
                for k in ("dist_3d","dist_2d","dx","dy","dz"):
                    bots[bid][k].append(present[bid][k])
            else:
                for k in ("dist_3d","dist_2d","dx","dy","dz"):
                    bots[bid][k].append(np.nan)

    for bid in bot_ids:
        for k in bots[bid]:
            bots[bid][k] = np.array(bots[bid][k])

    return times, bots


def view(path: str):
    data = load_diag(path)
    meta = data.get("meta", {})
    times, bots = extract_bot_series(data)

    if not bots:
        print("No bot data found.")
        return

    fig = plt.figure(figsize=(15, 9))
    fig.canvas.manager.set_window_title(f"DIAG VIEWER — {os.path.basename(path)}")
    gs = gridspec.GridSpec(3, 2, figure=fig, hspace=0.45, wspace=0.32,
                           left=0.06, right=0.88, top=0.92, bottom=0.08)

    ax_3d   = fig.add_subplot(gs[0, :])   # full-width: 3D distance
    ax_2d   = fig.add_subplot(gs[1, 0])   # ground-plane dist
    ax_alt  = fig.add_subplot(gs[1, 1])   # altitude diff (dy)
    ax_dx   = fig.add_subplot(gs[2, 0])   # east-west diff
    ax_dz   = fig.add_subplot(gs[2, 1])   # north-south diff

    axes = [ax_3d, ax_2d, ax_alt, ax_dx, ax_dz]
    titles = ["3D Distance (m)", "2D Ground Distance (m)",
              "Altitude Δ (m)", "East/West Δ (m)", "North/South Δ (m)"]
    keys   = ["dist_3d", "dist_2d", "dy", "dx", "dz"]

    lines_by_bot = {bid: [] for bid in bots}

    for i, (ax, title, key) in enumerate(zip(axes, titles, keys)):
        ax.set_title(title, fontsize=8, pad=4)
        ax.set_xlabel("Time (s)", fontsize=7)
        ax.set_ylabel("Units", fontsize=7)
        ax.tick_params(labelsize=6)
        for j, (bid, series) in enumerate(bots.items()):
            color = BOT_COLORS[j % len(BOT_COLORS)]
            ln, = ax.plot(times, series[key], color=color,
                          label=bid, alpha=0.85, linewidth=1.3)
            lines_by_bot[bid].append(ln)
        ax.legend(fontsize=6, loc="upper right")

        # Running min/mean annotations on 3D distance
        if key == "dist_3d" and bots:
            first_bid = next(iter(bots))
            d = bots[first_bid]["dist_3d"]
            mn = np.nanmin(d)
            mu = np.nanmean(d)
            ax.axhline(mn, color="#ff3344", linestyle="--", linewidth=0.8, alpha=0.6)
            ax.axhline(mu, color="#ffcc00", linestyle=":",  linewidth=0.8, alpha=0.6)
            ax.text(times[-1], mn, f" min={mn:.1f}", va="bottom",
                    fontsize=6, color="#ff3344")
            ax.text(times[-1], mu, f" avg={mu:.1f}", va="bottom",
                    fontsize=6, color="#ffcc00")

    # ── Header ────────────────────────────────────────────────────────────
    method = meta.get("method","?")
    notes  = meta.get("notes","")
    started= meta.get("started_at","?")
    n_samp = len(data["samples"])
    hz     = meta.get("sample_hz", "?")
    fig.suptitle(
        f"SESSION diag{meta.get('session_idx','?')}  |  method={method}  |  {notes}\n"
        f"started={started}   samples={n_samp}  @{hz}Hz   file={os.path.basename(path)}",
        fontsize=8, y=0.98
    )

    # ── Toggle checkboxes ────────────────────────────────────────────────
    if len(bots) > 1:
        rax = fig.add_axes([0.89, 0.3, 0.10, 0.4], facecolor="#0d130d")
        labels  = list(bots.keys())
        visible = [True] * len(labels)
        check   = CheckButtons(rax, labels, visible)
        check.ax.set_title("Bots", fontsize=7, color="#00ff88")
        for txt in check.labels: txt.set_fontsize(7)

        def toggle(label):
            for ln in lines_by_bot[label]:
                ln.set_visible(not ln.get_visible())
            fig.canvas.draw_idle()
        check.on_clicked(toggle)

    plt.show()


# ── Entry point ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if len(sys.argv) >= 2:
        target = sys.argv[1]
    else:
        root = tk.Tk(); root.withdraw()
        target = filedialog.askopenfilename(
            title="Select diag file",
            initialdir="diags",
            filetypes=[("JSON diags","*.json"),("All","*.*")]
        )
        if not target:
            print("No file selected.")
            sys.exit(0)

    if not os.path.exists(target):
        print(f"File not found: {target}")
        sys.exit(1)

    view(target)