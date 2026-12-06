import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
matplotlib.rcParams.update({"font.family": ["Caladea", "DejaVu Serif"], "font.size": 7.0, "ps.fonttype": 42, "pdf.fonttype": 42})
fig = plt.figure(figsize=(3.5, 3.15)); ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 50); ax.set_ylim(0, 45); ax.axis("off")
import sys
OUT = sys.argv[1] if len(sys.argv) > 1 else "figs/"
S = {}
def st(name, x, y, w=13, term=False, fc="white"):
    ax.add_patch(FancyBboxPatch((x - w/2, y - 1.9), w, 3.8, boxstyle="round,pad=0.1,rounding_size=1.2",
                 fc=fc, ec="#2c3e50", lw=1.3 if term else 0.7))
    ax.text(x, y, name, ha="center", va="center", weight="bold", fontsize=6.6, color="white" if fc == R else "#111")
    S[name] = (x, y, w)
def ar(a, b, txt=None, rad=0.0, dx=0, dy=0, color="#222", ls="-"):
    (x1, y1, w1), (x2, y2, w2) = S[a], S[b]
    p = (x1, y1 - 1.9) if y2 < y1 - 2 else ((x1 + w1/2, y1) if x2 > x1 else (x1 - w1/2, y1))
    q = (x2, y2 + 1.9) if y2 < y1 - 2 else ((x2 - w2/2, y2) if x2 > x1 else (x2 + w2/2, y2))
    if abs(y2 - y1) < 2 and abs(x2 - x1) < 1: return
    ax.add_patch(FancyArrowPatch(p, q, arrowstyle="-|>", mutation_scale=6, lw=0.7, color=color, ls=ls,
                                 connectionstyle=f"arc3,rad={rad}"))
    if txt:
        ax.text((p[0]+q[0])/2 + dx, (p[1]+q[1])/2 + dy, txt, ha="center", va="center", fontsize=5.8,
                color=color, bbox=dict(fc="white", ec="none", pad=0.25))
G, R, Y = "#e3e8ee", "#3b4a5a", "#fbe8c2"
ACC = "#b7791f"
st("QUEUED", 25, 42)
st("DISPATCHED", 25, 33.5)
st("AWAITING_\nRECONCILE", 40, 24.5, w=15, fc=Y)
st("ACKNOWLEDGED", 10, 24.5, w=15)
st("COMPLETED", 6.5, 5, w=11.5, term=True, fc=G)
st("FAILED", 18.5, 5, w=10, term=True, fc=R)
st("EXPIRED", 30.5, 5, w=10.5, term=True, fc=R)
st("UNKNOWN", 43, 5, w=11.5, term=True, fc=Y)
ar("QUEUED", "DISPATCHED", "Policy ALLOW, SLA ADMIT;\nwrite cmd + basis_version + expires_at", dx=0)
ar("DISPATCHED", "ACKNOWLEDGED", "succeeded\n(printer)", dx=-4.5, dy=2.2)
ar("DISPATCHED", "AWAITING_\nRECONCILE", "no outcome by\nexpires_at + grace", dx=4.5, dy=2.2)
ar("ACKNOWLEDGED", "COMPLETED", "completion\nevidence", dx=-1)
ar("DISPATCHED", "COMPLETED", None, rad=0.0)
ar("DISPATCHED", "FAILED", "rejected /\nfailed", dx=-1.5, dy=-2)
ar("DISPATCHED", "EXPIRED", "expired", dx=0, dy=3.5)
ar("AWAITING_\nRECONCILE", "EXPIRED", "expired\n(on redelivery)", dx=-2.5, dy=-1)
ar("AWAITING_\nRECONCILE", "UNKNOWN", "reconcile\ntimeout", dx=4.8, dy=0)
ax.text(14.2, 14.5, "robot:\nsucceeded", fontsize=5.7, ha="center", color="#333", bbox=dict(fc="white", ec="none", pad=0.2))
ax.annotate("", xy=(47.6, 25.5), xytext=(47.6, 23.5), arrowprops=dict(arrowstyle="-|>", lw=0.7,
            connectionstyle="arc3,rad=2.2", color=ACC))
ax.text(49.6, 18.6, "re-assert\ncommand\nevery 30 s", fontsize=5.7, ha="right", color="#8a5a12")
fig.savefig(OUT + "fig_lifecycle.eps")
fig.savefig(OUT + "fig_lifecycle.pdf", metadata={"Creator": None, "Producer": None, "CreationDate": None})
fig.savefig(OUT + "fig_lifecycle.png", dpi=300)
