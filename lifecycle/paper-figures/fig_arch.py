import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

matplotlib.rcParams.update({"font.family": ["Caladea", "DejaVu Serif"], "font.size": 7.2,
                            "ps.fonttype": 42, "pdf.fonttype": 42, "mathtext.fontset": "stix"})
import sys
OUT = sys.argv[1] if len(sys.argv) > 1 else "figs/"
fig = plt.figure(figsize=(7.16, 4.7))
ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 100); ax.set_ylim(-2.6, 65.6); ax.axis("off")
C_CLOUD, C_EDGE, C_DEV, C_NET, C_NEW = "#ffffff", "#ffffff", "#eef1f4", "#ffffff", "#fdf1d8"
RED, BLUE = "#b7791f", "#2c3e50"

def zone(x, y, w, h, title, fc, tx=0.9):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.2,rounding_size=1.0",
                                fc=fc, ec="#3b4a5a", lw=0.9, ls="-"))
    ax.text(x + tx, y + h - 0.9, title, ha="left", va="top", fontsize=7.6, weight="bold")

def box(x, y, w, h, title, sub=None, fc="white", new=False):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.12,rounding_size=0.5",
                                fc=C_NEW if new else fc, ec=RED if new else "#2b2b2b", lw=1.0 if new else 0.7))
    if sub:
        ax.text(x + w / 2, y + h - 1.5, title, ha="center", va="center", weight="bold")
        ax.text(x + w / 2, y + (h - 2.6) / 2, sub, ha="center", va="center", fontsize=6.2, color="#2b2b2b",
                linespacing=1.15)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center", weight="bold")

def path(pts, both=False, color="#222", ls="-", lw=0.8):
    for a, b in zip(pts[:-2], pts[1:-1]):
        ax.plot([a[0], b[0]], [a[1], b[1]], color=color, lw=lw, ls=ls, solid_capstyle="butt")
    ax.add_patch(FancyArrowPatch(pts[-2], pts[-1], arrowstyle="-|>", mutation_scale=6.5, lw=lw,
                                 color=color, linestyle=ls, shrinkA=0, shrinkB=0))
    if both:
        ax.add_patch(FancyArrowPatch(pts[1], pts[0], arrowstyle="-|>", mutation_scale=6.5, lw=lw,
                                     color=color, linestyle=ls, shrinkA=0, shrinkB=0))

def label(x, y, s, color="#222", ha="center", fs=6.0):
    ax.text(x, y, s, ha=ha, va="center", fontsize=fs, color=color,
            bbox=dict(fc="white", ec="none", pad=0.5))

# ---------------- cloud tier ----------------
zone(1, 41, 98, 24, "Cloud tier  —  CloudNode (Kubernetes worker, x86-64)  and  MasterNode (control plane)", C_CLOUD)
box(3, 53.5, 14, 6.5, "Web Order App", "manufacturing request UI")
box(3, 43.5, 14, 7.5, "MasterNode", "K8s control plane,\nexperiment harness,\nNTP / fault control")
box(22, 51.0, 20, 9.0, "Job Manager", "job store, dispatch,\ncommand lifecycle\nreconciler (M1–M5)", new=True)
box(22, 43.5, 9.5, 5.5, "Policy", "ALLOW / DENY")
box(32.5, 43.5, 9.5, 5.5, "SLA Intell.", "ADMIT / REJECT")
box(48, 45.5, 22, 14.5, "KubeEdge CloudCore", "Device / DeviceModel CRDs\nDeviceTwin desired / reported\n(printer: 10 properties,\nrobot: 7 properties)\nCloudHub WebSocket")
box(76, 45.5, 20, 6.0, "ONOS", "SDN controller (OpenFlow 1.3)")
box(76, 54.0, 20, 6.0, "Prometheus / Grafana", "telemetry and KPIs")

path([(17.2, 56.7), (21.8, 56.7)]); label(19.5, 58.2, "order")
path([(26.8, 50.8), (26.8, 49.2)]); path([(37.2, 50.8), (37.2, 49.2)])
path([(42.2, 57.5), (47.8, 57.5)]); label(45.0, 59.0, "desired")
path([(47.8, 52.5), (42.2, 52.5)]); label(45.0, 50.9, "reported")

# ---------------- network band ----------------
zone(1, 30.5, 98, 9.0, "Cloud–edge network  (laboratory Wi-Fi LAN)", C_NET)
ax.text(3, 32.6, "KubeEdge CloudHub $\\leftrightarrow$ EdgeHub (WebSocket, :10000)   VXLAN overlay $\\rightarrow$ OVS br-dream (OpenFlow 1.3)",
        fontsize=5.9, va="center")
ax.text(63, 35.55, "telemetry agents $\\rightarrow$ SLA (RTT, jitter, loss)", fontsize=6.2, va="center")
ax.add_patch(FancyBboxPatch((3, 34.4), 42, 2.3, boxstyle="round,pad=0.1,rounding_size=0.4",
                            fc=C_NEW, ec=RED, lw=0.8))
ax.text(24, 35.55, "fault injection per edge: tc netem delay/loss, iptables partition",
        fontsize=6.0, ha="center", va="center", color="#8a5a12")
path([(86, 45.3), (86, 39.75)], color="#555", ls="--")
ax.text(85.0, 43.1, "Southbound interface (SBI)\nOpenFlow 1.3", ha="right", va="center", fontsize=6.0,
        color="#333", linespacing=1.2)

# ---------------- edge tier ----------------
zone(1, -2.0, 48.5, 30.5, "Printer edge node  (Raspberry Pi, arm64)", C_EDGE)
zone(50.5, -2.0, 48.5, 30.5, "Robot edge node  (Raspberry Pi, arm64)", C_EDGE, tx=12.5)

# printer side
box(28.5, 18.5, 19, 6.8, "EdgeCore", "EdgeHub, DeviceTwin,\nMetaManager (SQLite)")
box(3, 18.5, 21, 6.8, "Printer mapper", "precondition, expiry,\nfsync journal, outcomes", new=True)
box(3, 9.5, 21, 6.0, "OctoPrint (Docker)", "REST API :5000")
box(3, 0.0, 21, 6.2, "Creality Ender-3", "FDM printer (USB serial)", fc=C_DEV)
box(28.5, 9.5, 19, 6.0, "Telemetry / security", "agents, OVS br-dream")
path([(28.3, 21.9), (24.2, 21.9)], both=True)
path([(13.5, 18.3), (13.5, 15.7)]); label(17.6, 17.0, "HTTP", ha="left")
path([(13.5, 9.3), (13.5, 6.4)]); label(17.6, 7.9, "serial", ha="left")

# robot side
box(52.5, 18.5, 19, 6.8, "EdgeCore", "EdgeHub, DeviceTwin,\nMetaManager (SQLite)")
box(76, 18.5, 21, 6.8, "Robot mapper", "MQTT bridge, compact\nacks, active-job state", new=True)
box(76, 11.0, 21, 5.4, "Mosquitto", "MQTT, QoS 1")
box(76, 3.5, 21, 5.5, "Robot adapter (pod)", "journal, G4 completion barrier", new=True)
box(52.5, 3.5, 19, 5.5, "Freenove server", "TCP :5000 $\\rightarrow$ 4-DoF arm", fc=C_DEV)
box(52.5, 11.0, 19, 5.4, "Telemetry / security", "agents, OVS br-dream")
path([(71.7, 21.9), (75.8, 21.9)], both=True)
path([(86.5, 18.3), (86.5, 16.6)], both=True)
path([(86.5, 10.8), (86.5, 9.2)], both=True)
path([(75.8, 6.25), (71.7, 6.25)]); label(73.75, 8.0, "G-code", fs=5.6)

# cloud <-> edge channels (orthogonal)
path([(55, 45.3), (55, 28.0), (38, 28.0), (38, 25.5)], both=True, color=BLUE, lw=1.0)
path([(61, 45.3), (61, 25.5)], both=True, color=BLUE, lw=1.0)


fig.savefig(OUT + "fig_architecture.eps")
fig.savefig(OUT + "fig_architecture.pdf", metadata={"Creator": None, "Producer": None, "CreationDate": None})
fig.savefig(OUT + "fig_architecture.png", dpi=300)
