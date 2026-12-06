"""Strip tool-identifying and date header lines from EPS files (keeps the drawing unchanged)."""
import sys, re
for path in sys.argv[1:]:
    data = open(path, "rb").read()
    head, sep, rest = data.partition(b"%%EndComments")
    lines = [l for l in head.split(b"\n") if not re.match(rb"%%(Creator|CreationDate|Title|For):", l)]
    open(path, "wb").write(b"\n".join(lines) + sep + rest)
