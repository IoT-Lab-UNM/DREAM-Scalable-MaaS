"""Message sequence of one robot command under B0 and Full (E1 medians from trials.csv).
Usage: python3 fig_sequence.py <out_dir>"""
import os, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/fig_out")
os.makedirs(OUT, exist_ok=True)
matplotlib.rcParams.update({"font.family": "DejaVu Sans", "font.size": 6, "ps.fonttype": 42, "pdf.fonttype": 42})
INK, MUTED, FULL, B0 = "#222222", "#777777", "#2a78d6", "#eb6834"
LANES = ["Job\nManager", "Cloud twin\n(CloudCore)", "Edge twin\n(EdgeCore)", "Mapper", "Robot\nadapter", "Arm\ncontroller"]
TWIN = "#e8f0fb"

def panel(ax, title, col, msgs, notes, end_label, end_y):
    xs = [i * 1.75 for i in range(len(LANES))]
    ax.set_xlim(-0.95, xs[-1] + 0.95); ax.set_ylim(-16.8, 2.9)
    ax.add_patch(FancyBboxPatch((xs[1] - 0.82, -16.6), xs[2] - xs[1] + 1.64, 18.4, boxstyle="round,pad=0.02,rounding_size=0.2", fc=TWIN, ec="none", zorder=-1))
    ax.text((xs[1] + xs[2]) / 2, 1.5, "device digital twin", ha="center", va="bottom", fontsize=5.2, color="#2a5aa0", style="italic"); ax.axis("off")
    ax.text((xs[0] + xs[-1]) / 2, 2.35, title, ha="center", va="bottom", fontsize=7, weight="bold", color=INK)
    for x, name in zip(xs, LANES):
        ax.add_patch(FancyBboxPatch((x - 0.74, -0.45), 1.48, 1.75, boxstyle="round,pad=0.02,rounding_size=0.15",
                                    fc="white", ec="#444", lw=0.6))
        ax.text(x, 0.42, name, ha="center", va="center", fontsize=5.2, color=INK)
        ax.plot([x, x], [-0.5, -16.6], color="#bbbbbb", lw=0.6, ls=(0, (2, 2)), zorder=0)
    for a, b, y, label, style in msgs:
        xa, xb = xs[a], xs[b]
        c = col if style == "key" else INK
        ax.add_patch(FancyArrowPatch((xa, y), (xb, y), arrowstyle="-|>", mutation_scale=5.5,
                                     lw=1.1 if style == "key" else 0.6, color=c,
                                     ls="--" if style == "dash" else "-", shrinkA=0, shrinkB=0))
        ax.text((xa + xb) / 2, y + 0.18, label, ha="center", va="bottom", fontsize=4.8, color=c if style == "key" else INK)
    for lane, y0, y1, label in notes:
        x = xs[lane]
        ax.add_patch(FancyBboxPatch((x - 0.14, y1), 0.28, y0 - y1, boxstyle="square,pad=0", fc="#e9e9e9", ec="#888", lw=0.5))
        left = label.startswith("journal")
        ax.text(x - 0.22 if left else x + 0.22, (y0 + y1) / 2, label, ha="right" if left else "left",
                va="center", fontsize=5.0, color=INK)
    ax.add_patch(FancyBboxPatch((xs[0] - 0.85, end_y - 0.6), 4.6, 1.2, boxstyle="round,pad=0.02,rounding_size=0.15",
                                fc="white", ec=col, lw=1.1))
    ax.text(xs[0] - 0.75, end_y, end_label, ha="left", va="center", fontsize=5.3, color=INK)

fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.75))
common = [(0, 1, -1.6, "write desired: c  (t = 0)", "solid"),
          (1, 2, -2.4, "sync (websocket)", "solid"),
          (2, 3, -3.2, "deliver c  (0.13–0.14 s)", "solid"),
          (3, 4, -4.0, "MQTT: c", "solid")]
panel(axes[0], "B0 (deployed baseline)", B0,
      common + [(4, 5, -4.8, "motion", "solid"),
                (4, 3, -5.8, "ack: received / validated / sent", "solid"),
                (3, 2, -6.7, "reported: sent (not terminal)", "dash"),
                (2, 1, -7.6, "sync reported", "dash")],
      [(5, -4.9, -11.0, "motion runs;\nqueue never\nshows it")],
      "ACK_TIMEOUT → FAILED\nmedian 61.6 s; arm moved", -14.6)
panel(axes[1], "Full (lifecycle M1–M5)", FULL,
      common + [(4, 5, -6.3, "motion + G4 T1 barrier", "solid"),
                (5, 4, -11.0, "queue 1 → 0 (drained)", "solid"),
                (4, 3, -11.8, "succeeded, evidence", "key"),
                (3, 2, -12.6, "reported: commandAck", "key"),
                (2, 1, -13.4, "sync reported", "key"),
                (1, 0, -14.2, "reconciler reads", "key")],
      [(4, -4.4, -5.6, "journal: executing\n(fsync, M3)"), (5, -6.4, -10.8, "motion runs;\nbarrier waits\nin queue")],
      "outcome observed → COMPLETED\nmedian 22.1 s (feedback 9.4 s)", -15.6)
fig.tight_layout(w_pad=0.6)
for ext in ("eps", "pdf"):
    fig.savefig(os.path.join(OUT, f"fig_sequence.{ext}"), bbox_inches="tight", pad_inches=0.02,
                metadata={"Creator": None, "Producer": None, "CreationDate": None} if ext == "pdf" else None)
print("ok")
