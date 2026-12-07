"""Results figures for the IoT-J manuscript, computed only from trials.csv, blocks/*.jsonl and
the raw telemetry evidence file. Usage: python3 fig_results.py <data_dir> <telemetry_txt> <out_dir>"""
import csv, json, glob, os, re, sys
from datetime import datetime, timezone
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

HERE = os.path.dirname(os.path.abspath(__file__))
if len(sys.argv) == 4:
    DATA, TELE, OUT = sys.argv[1], sys.argv[2], sys.argv[3]
else:
    DATA = os.path.join(HERE, "..", "experiments", "data")
    TELE = os.path.join(HERE, "..", "experiments", "evidence", "e2-loss20-telemetry-20261119.txt")
    OUT = os.path.expanduser("~/fig_out")
os.makedirs(OUT, exist_ok=True)

matplotlib.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 7, "axes.titlesize": 7, "axes.labelsize": 7,
    "xtick.labelsize": 6.5, "ytick.labelsize": 6.5, "legend.fontsize": 6.5,
    "ps.fonttype": 42, "pdf.fonttype": 42, "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#555", "axes.linewidth": 0.6, "xtick.color": "#333", "ytick.color": "#333",
    "grid.color": "#e3e3e3", "grid.linewidth": 0.5, "lines.linewidth": 1.4})
FULL, B0, INK, MUTED = "#2a78d6", "#eb6834", "#222222", "#777777"   # validated pair (CVD dE 24.7)

rows = list(csv.DictReader(open(os.path.join(DATA, "trials.csv"))))
NOT_DISPATCHED = {"DISPATCH_REFUSED", "SKIPPED_NOT_ELIGIBLE"}

def block_rows(prefixes):
    return [r for r in rows if any(r["block_id"].startswith(p) for p in prefixes)
            and r["outcome"] not in NOT_DISPATCHED]

def save(fig, name):
    for ext in ("eps", "pdf"):
        extra = [t for a in fig.axes for t in (a.xaxis.label, a.yaxis.label, a.title) if t.get_text()]
        extra += list(fig.legends) + [t for a in fig.axes for t in a.texts]
        fig.savefig(os.path.join(OUT, f"{name}.{ext}"), bbox_inches="tight", pad_inches=0.04,
                    bbox_extra_artists=extra,
                    metadata={"Creator": None, "Producer": None, "CreationDate": None} if ext == "pdf" else None)
    plt.close(fig)

# ---------------------------------------------------------------- Fig. E1 ECDF
E1 = {("printer", "b0"): ["20261119T015239Z"], ("printer", "full"): ["20261118T012342Z"],
      ("robot", "b0"): ["20261119T001557Z"], ("robot", "full"): ["20261118T191308Z"]}
fig, axes = plt.subplots(1, 2, figsize=(3.5, 1.55), sharey=True)
for ax, dev in zip(axes, ("printer", "robot")):
    for var, col, ls in (("full", FULL, "-"), ("b0", B0, "--")):
        R = block_rows(E1[(dev, var)])
        v = sorted(float(r["end_to_end_s"]) for r in R if r["end_to_end_s"])
        y = [(i + 1) / len(v) for i in range(len(v))]
        ax.step([0] + v, [0] + y, where="post", color=col, ls=ls, label="Full" if var == "full" else "B0")
        if dev == "robot" and var == "b0":
            ax.annotate("B0: all FAILED\n(ack timeout),\narm moved", xy=(v[len(v)//2], 0.5), xytext=(27, 0.28),
                        fontsize=6, color=INK, arrowprops=dict(arrowstyle="-", color=MUTED, lw=0.5))
    ax.set_title("3D printer" if dev == "printer" else "Robot arm", color=INK)
    ax.set_xlabel("End-to-end time (s)")
    ax.set_xlim(0, 70); ax.grid(True, axis="both")
axes[0].set_ylabel("ECDF")
fig.legend(*axes[0].get_legend_handles_labels(), loc="upper center", ncol=2, frameon=False,
           bbox_to_anchor=(0.55, 1.06), handlelength=2.2)
fig.tight_layout(w_pad=0.6, rect=(0, 0, 1, 0.92))
save(fig, "fig_e1_ecdf")

# ---------------------------------------------------------------- Fig. truthful outcomes
def truthful(R):
    ok = sum(1 for r in R if r["outcome"] in ("COMPLETED", "EXPIRED") and r.get("S7_failure_with_action") != "True"
             and r.get("S5_success_without_action") != "True")
    return ok, len(R)
COND = [
    ("E1 normal", {"printer": {"b0": ["20261119T015239Z"], "full": ["20261118T012342Z"]},
                   "robot": {"b0": ["20261119T001557Z"], "full": ["20261118T191308Z"]}}),
    ("E3 dup. concurrent", {"printer": {"b0": ["20261119T020754Z"], "full": ["20261118T180015Z"]},
                            "robot": {"b0": ["20261119T005247Z"], "full": ["20261118T193004Z"]}}),
    ("E3 dup. during", {"printer": {"b0": ["20261119T021912Z"], "full": ["20261118T181041Z"]},
                        "robot": {"b0": ["20261119T005757Z"], "full": ["20261118T193218Z"]}}),
    ("E3 dup. after success", {"printer": {"b0": ["20261119T022958Z"], "full": ["20261118T074002Z"]},
                               "robot": {"b0": ["20261119T010257Z", "20261119T033810Z", "20261119T034654Z", "20261119T035126Z"],
                                         "full": ["20261118T193456Z"]}}),
    ("E3 dup. after restart", {"printer": {"b0": ["20261119T024637Z"], "full": ["20261118T182148Z"]},
                               "robot": {"b0": ["20261119T010924Z", "20261119T035613Z", "20261119T040229Z", "20261119T040805Z",
                                                "20261119T042724Z"], "full": ["20261118T193910Z"]}}),
]
COND += [
    ("E5 partition 12 s", {"printer": {"b0": ["20261121T034645Z"], "full": ["20261120T233316Z"]},
                           "robot": {"b0": ["20261121T020136Z"], "full": ["20261120T215605Z"]}}),
    ("E5 partition 35 s", {"printer": {"b0": ["20261121T040318Z"], "full": ["20261120T234825Z"]},
                           "robot": {"b0": ["20261121T023833Z"], "full": ["20261120T221204Z"]}}),
    ("E5 partition 100 s", {"printer": {"b0": ["20261121T042459Z"], "full": ["20261121T001557Z"]},
                            "robot": {"b0": ["20261121T030408Z"], "full": ["20261120T223734Z"]}}),
]
fig, ax = plt.subplots(figsize=(3.5, 3.35))
ylabels, y = [], 0
pos = []
for dev in ("robot", "printer"):
    for name, spec in reversed(COND):
        pos.append((y, dev, name, spec)); ylabels.append(name); y += 1
    y += 0.6
for yy, dev, name, spec in pos:
    vals = {}
    for var in ("b0", "full"):
        ok, n = truthful(block_rows(spec[dev][var]))
        vals[var] = (100.0 * ok / n if n else None, ok, n)
    if vals["b0"][0] is not None:
        ax.plot([vals["b0"][0], vals["full"][0]], [yy, yy], color="#cfcfcf", lw=1.2, zorder=1)
        ax.scatter(vals["b0"][0], yy - 0.13, s=24, color=B0, marker="s", zorder=3, edgecolors="white", linewidths=0.7)
    else:
        ax.text(2, yy - 0.13, "none dispatched (robot busy)", fontsize=5.2, color=INK, va="center")
    ax.scatter(vals["full"][0], yy + 0.13, s=24, color=FULL, marker="o", zorder=3, edgecolors="white", linewidths=0.7)
    ax.text(115, yy, f"{vals['b0'][1]}/{vals['b0'][2]}", va="center", ha="center", fontsize=5.8, color=INK)
    ax.text(135, yy, f"{vals['full'][1]}/{vals['full'][2]}", va="center", ha="center", fontsize=5.8, color=INK)
top = pos[-1][0] + 0.9
ax.text(115, top, "B0", ha="center", fontsize=6, color=INK, weight="bold")
ax.text(135, top, "Full", ha="center", fontsize=6, color=INK, weight="bold")
ax.set_yticks([p[0] for p in pos]); ax.set_yticklabels([p[2] for p in pos])
for dev, lab in (("robot", "Robot arm"), ("printer", "3D printer")):
    ys = [p[0] for p in pos if p[1] == dev]
    ax.text(-4, max(ys) + 0.62, lab, fontsize=6.5, weight="bold", color=INK, ha="left")
ax.set_xlim(-5, 146); ax.set_xticks([0, 25, 50, 75, 100]); ax.grid(True, axis="x")
ax.set_ylim(-0.6, top + 0.5)
ax.spines["bottom"].set_bounds(0, 100)
ax.set_xlabel("Dispatched trials with a truthful reported outcome (%)")
ax.scatter([], [], s=24, color=FULL, marker="o", label="Full")
ax.scatter([], [], s=24, color=B0, marker="s", label="B0")
gap = (max(p[0] for p in pos if p[1] == "robot") + min(p[0] for p in pos if p[1] == "printer")) / 2
ax.legend(loc="lower center", bbox_to_anchor=(0.4, 1.0), frameon=False, ncol=2,
          handletextpad=0.2, columnspacing=1.2, fontsize=6.5)
fig.tight_layout()
save(fig, "fig_truthful")

# ---------------------------------------------------------------- Fig. E2
LEVELS = ["none", "delay:50", "delay:100", "delay:200", "delay:2000", "loss:1", "loss:5", "loss:10", "loss:20"]
TICK = ["none", "+50", "+100", "+200", "+2000", "1%", "5%", "10%", "20%"]
def q(v, p):
    v = sorted(v); k = (len(v) - 1) * p; f = int(k); c = min(f + 1, len(v) - 1); return v[f] + (v[c] - v[f]) * (k - f)
fig, axes = plt.subplots(1, 2, figsize=(3.5, 1.6), sharey=True)
for ax, dev in zip(axes, ("printer", "robot")):
    for var, col, mk, off in (("full", FULL, "o", 0.0), ("b0", B0, "s", 0.18)):
        xs, med, lo, hi = [], [], [], []
        for i, lv in enumerate(LEVELS):
            R = [r for r in rows if re.search(rf"-E2-{var}-{dev}-{re.escape(lv)}$", r["block_id"])
                 and r["outcome"] not in NOT_DISPATCHED and r["end_to_end_s"]]
            if not R: continue
            v = [float(r["end_to_end_s"]) for r in R]
            xs.append(i + (off if var == "b0" else -0.0)); med.append(q(v, .5)); lo.append(q(v, .25)); hi.append(q(v, .75))
        if xs:
            ax.errorbar(xs, med, yerr=[[m - l for m, l in zip(med, lo)], [h - m for m, h in zip(med, hi)]],
                        fmt=mk, ms=3.6, color=col, ecolor=col, elinewidth=0.9, capsize=0,
                        label="Full" if var == "full" else "B0", mec="white", mew=0.5)
    if dev == "robot":
        ax.text(4.0, 68, "B0: every job FAILED, arm moved", ha="center", fontsize=5.6, color=INK)
    ax.axvline(4.5, color="#bbb", lw=0.6, ls=":")
    ax.text(2.0, 0.02, "uplink delay (ms)", transform=ax.get_xaxis_transform(), ha="center", fontsize=5.6, color=MUTED)
    ax.text(6.5, 0.02, "uplink loss", transform=ax.get_xaxis_transform(), ha="center", fontsize=5.6, color=MUTED)
    ax.set_xticks(range(len(LEVELS))); ax.set_xticklabels(TICK, rotation=50, ha="right")
    ax.set_title("3D printer" if dev == "printer" else "Robot arm", color=INK)
    ax.grid(True, axis="y"); ax.set_ylim(0, 75)
axes[0].set_ylabel("End-to-end (s)\nmedian, IQR")
h, l = axes[0].get_legend_handles_labels()
if len(h) > 1:
    fig.legend(h, l, loc="upper center", ncol=2, frameon=False, bbox_to_anchor=(0.55, 1.04))
fig.tight_layout(w_pad=0.5, rect=(0, 0, 1, 0.94 if len(h) > 1 else 1))
save(fig, "fig_e2")

# ---------------------------------------------------------------- Fig. probe isolation (loss:20 printer)
samp = []
pat = re.compile(r"^(\S+)\s.*?metrics=(\{.*\})")
for line in open(TELE):
    m = pat.match(line)
    if not m: continue
    t = datetime.fromisoformat(m.group(1)[:26] + m.group(1)[-6:]).astimezone(timezone.utc)
    samp.append((t, json.loads(m.group(2))))
blk = glob.glob(os.path.join(DATA, "*-E2-full-printer-loss:20.jsonl"))[0]
trials = [json.loads(l) for l in open(blk)]
trials = [d for d in trials if "trial" in d]
fig, ax = plt.subplots(figsize=(3.5, 1.5))
T = [s[0] for s in samp]; J = [s[1]["jitter_ms"] for s in samp]
bad = [(s[0], s[1]["jitter_ms"]) for s in samp if s[1]["loss_percent"] > 0]
ax.plot(T, J, color=MUTED, lw=0.9, marker="o", ms=2.2, label="probe jitter (10 s samples)")
ax.scatter([b[0] for b in bad], [b[1] for b in bad], s=22, facecolors="none", edgecolors=INK, lw=0.8,
           label="sample with probe loss", zorder=4)
ax.axhline(100, color="#999", lw=0.7, ls="--"); ax.text(T[-1], 115, "admission limit 100 ms", ha="right", fontsize=5.6, color=MUTED)
for d in trials:
    t = datetime.fromisoformat(d["job"]["created_at"].replace("Z", "+00:00"))
    ok = d["outcome"] not in NOT_DISPATCHED
    ax.plot([t, t], [-60, -20], color=FULL if ok else B0, lw=1.6 if not ok else 1.1, solid_capstyle="butt")
ax.plot([], [], color=FULL, lw=1.1, label="trial admitted"); ax.plot([], [], color=B0, lw=1.6, label="trial refused")
ax.set_ylim(-110, 560); ax.set_yticks([0, 100, 200, 300, 400, 500])
ax.set_ylabel("Probe jitter (ms)")
ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=timezone.utc)); ax.set_xlabel("Time (UTC), 20 % uplink loss injected throughout")
ax.grid(True, axis="y")
ax.legend(loc="upper right", frameon=False, fontsize=5.6, ncol=2, columnspacing=0.8, handlelength=1.4)
fig.tight_layout()
save(fig, "fig_probe")
print("figures written to", OUT)
