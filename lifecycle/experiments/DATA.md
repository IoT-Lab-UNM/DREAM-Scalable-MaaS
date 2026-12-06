# Trial records for the IoT-J manuscript

The folder `data/` holds the raw records of every pre-registered hardware-in-the-loop trial reported in
"From Twin State to Physical Action: Dependable Command Execution for Cloud-Edge
Manufacturing-as-a-Service (MaaS)". The files are kept exactly as the harness wrote them.

## Files

| File in `data/` | Content |
| --- | --- |
| `blocks.jsonl` | one line per block: start and end, arguments, Job Manager health, NTP offsets of every host |
| `<block_id>.jsonl` | one line per trial: job record and events, injected faults, edge action log |
| `notes.jsonl` | the append-only run log: plans, exclusions and deviations, written before each block ran |

## Reproducing the paper's numbers

```
cd lifecycle/experiments
./analysis.py data/        # writes data/trials.csv and data/blocks_summary.csv
```

Every count, median and invariant check (S1-S6) in Section VIII comes from that command.
Excluded development blocks stay in `data/`; `notes.jsonl` records each exclusion and its
cause, as described in Section VII-C of the paper.

## E3 printer rerun with the command lock (3 Dec 2026)

Blocks `20261204T032418Z` (concurrent), `20261204T033558Z` (during), `20261204T034856Z`
(after success) and `20261204T040731Z` (after restart): 80 Full trials, all COMPLETED with one
physical action and no invariant violation. Pilot block `20261204T032048Z` (3 trials) is a harness
check and is not counted. Run-log notes 64-68 describe the rerun.

## Supporting evidence (`evidence/`)

Wi-Fi baseline measurements, the SLA telemetry samples used for Fig. 7, and per-trial extracts
used while analysing individual cases.
