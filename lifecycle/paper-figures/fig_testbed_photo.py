"""Testbed photographs (operator's own photos, re-encoded from pixels only, no EXIF).
Usage: python3 fig_testbed_photo.py <overview.jpg> <cloud.jpg> <arm.jpg> <bed.jpg> <out_dir>"""
import os, sys
import numpy as np
from PIL import Image
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

ov, cl, arm, bed, OUT = sys.argv[1:6]
matplotlib.rcParams.update({"font.family": "DejaVu Sans", "font.size": 6.5, "ps.fonttype": 42, "pdf.fonttype": 42})

def load(path, crop=None, width=1100):
    im = Image.open(path).convert("RGB")          # pixels only; EXIF/GPS dropped
    if crop:
        w, h = im.size
        im = im.crop((int(crop[0] * w), int(crop[1] * h), int(crop[2] * w), int(crop[3] * h)))
    im = im.resize((width, int(im.size[1] * width / im.size[0])), Image.LANCZOS)
    return np.asarray(im)

panels = [
    (load(ov), "(a)", [("Ender-3 printer", 0.11, 0.78), ("printer edge Pi", 0.33, 0.12), ("robot arm", 0.935, 0.42), ("robot edge Pi", 0.62, 0.47, 0.755, 0.37)]),
    (load(cl), "(b)", [("CloudNode (microservices)", 0.20, 0.88), ("MasterNode (control plane)", 0.79, 0.88), ("Wi-Fi access point", 0.19, 0.50), ("switch", 0.55, 0.72, 0.465, 0.47)]),
    (load(arm, crop=(0.0, 0.07, 0.80, 0.94)), "(c)", [("Freenove arm", 0.66, 0.93), ("work grid", 0.70, 0.20)]),
    (load(bed, crop=(0.0, 0.0, 1.0, 1.0)), "(d)", [("printed part", 0.70, 0.88, 0.50, 0.80)]),
]
fig, axes = plt.subplots(2, 2, figsize=(7.16, 3.45))
for ax, (img, tag, labels) in zip(axes.flat, panels):
    ax.imshow(img, interpolation="lanczos"); ax.set_axis_off()
    h, w = img.shape[:2]
    ax.text(0.012, 0.975, tag, transform=ax.transAxes, va="top", ha="left", fontsize=7, weight="bold",
            bbox=dict(fc="white", ec="none", pad=1.2))
    for lab in labels:
        text, x, y = lab[:3]
        if len(lab) == 5:
            ax.annotate(text, xy=lab[3:5], xycoords="axes fraction", xytext=(x, y), textcoords="axes fraction",
                        ha="center", va="center", fontsize=6, arrowprops=dict(arrowstyle="-|>", color="white", lw=1.0),
                        bbox=dict(fc="white", ec="#333", lw=0.4, pad=1.1))
        else:
            ax.text(x, y, text, transform=ax.transAxes, ha="center", va="center", fontsize=6,
                    bbox=dict(fc="white", ec="#333", lw=0.4, pad=1.1))
fig.subplots_adjust(left=0.003, right=0.997, top=0.997, bottom=0.003, wspace=0.012, hspace=0.025)
for ext in ("pdf",):   # photographs: PDF (raster EPS would be >10 MB)
    fig.savefig(os.path.join(OUT, f"fig_testbed_photo.{ext}"), dpi=300,
                metadata={"Creator": None, "Producer": None, "CreationDate": None} if ext == "pdf" else None)
print("ok")
