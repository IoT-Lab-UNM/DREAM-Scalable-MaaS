# Paper figures

Scripts that render the figures of the IoT-J manuscript "From Twin State to Physical Action".
They were drafted with the help of Claude (Anthropic), as disclosed in the paper's Acknowledgment.
Figures 5-8 are computed only from the trial records in `lifecycle/experiments/data/`.

| Script | Figure | Usage |
| --- | --- | --- |
| `fig_lifecycle.py` | Fig. 1, cloud-side job lifecycle | `python3 fig_lifecycle.py <out_dir>` |
| `fig_arch.py` | Fig. 2, testbed architecture | `python3 fig_arch.py <out_dir>` |
| `fig_testbed_photo.py` | Fig. 3, testbed photos | `python3 fig_testbed_photo.py <overview.jpg> <cloud.jpg> <arm.jpg> <bed.jpg> <out_dir>` |
| `fig_sequence.py` | Fig. 4, one robot command under B0 and Full | `python3 fig_sequence.py <out_dir>` |
| `fig_results.py` | Figs. 5-8, results | `python3 fig_results.py <data_dir> <telemetry_txt> <out_dir>` |
| `clean_eps.py` | removes software metadata lines from EPS files | `python3 clean_eps.py <file.eps> ...` |

`fig_results.py` needs `trials.csv`, so run `./analysis.py data/` in `lifecycle/experiments/` first.
The telemetry file for Fig. 7 is `lifecycle/experiments/evidence/e2-loss20-telemetry-20261119.txt`.

Requirements: Python 3, matplotlib, Pillow (photos only). Figs. 1-2 use the Caladea font if it is
installed and fall back to DejaVu Serif otherwise.
