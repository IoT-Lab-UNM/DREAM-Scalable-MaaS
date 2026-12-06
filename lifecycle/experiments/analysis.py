#!/usr/bin/env python3
"""Compute every KPI and invariant check from harness output. Nothing is typed in by hand.

  ./analysis.py data/            -> data/trials.csv, data/blocks_summary.csv, printed table

Per trial (all times in seconds; cross-host intervals carry the block's clock bound):
  dispatch_s        job created -> desired twin written            (cloud clock only)
  edge_response_s   desired written -> first edge device call       (cloud -> edge)
  edge_exec_s       first device call duration                       (edge clock only)
  feedback_s        edge outcome timestamp -> outcome stored in cloud (edge -> cloud)
  end_to_end_s      job created -> outcome stored in cloud           (cloud clock only)
  info_age_s        twin age used for the admission decision         (cloud)
  physical_actions  device calls logged for this command_id          (edge action log)
Invariants (spec section 7): S1 no action after expires_at; S2 at most one physical
action; S4 exactly one terminal outcome within the harness window; S5 COMPLETED or
ACKNOWLEDGED implies a logged device action; S6 UNKNOWN never later becomes COMPLETED.
"""
import csv
import glob
import json
import os
import statistics
import re
import sys
from datetime import datetime, timezone

OUTCOME_EVENTS = ("COMMAND_ACKNOWLEDGED", "JOB_COMPLETED", "COMMAND_REJECTED", "COMMAND_FAILED",
                  "COMMAND_EXPIRED", "COMMAND_OUTCOME_UNKNOWN", "ACK_TIMEOUT", "RECONCILE_TIMEOUT")
TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "EXPIRED", "UNKNOWN"}
# Refused before anything was sent (policy 403, SLA reject, not eligible after retries):
# one clear outcome, not an S4 violation, but the trial never exercised the lifecycle,
# so it is counted separately and excluded from the comparison.
NOT_DISPATCHED = {"DISPATCH_REFUSED"}


def ts(value):
    """ISO 8601 (any offset, Z) or epoch number -> epoch seconds."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("Z", "+00:00")
    # Python 3.10's fromisoformat accepts only 3 or 6 fractional digits; Go and the
    # Job Manager emit 1-9. Normalise the fraction to exactly 6 digits.
    match = re.fullmatch(r"(.*T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(.*)", text)
    if match:
        whole, frac, rest = match.groups()
        text = whole + ("." + (frac + "000000")[:6] if frac else "") + rest
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def first_outcome_event(events):
    for event in events or []:
        if event.get("event_type") in OUTCOME_EVENTS:
            return event
    return None


def trial_metrics(rec):
    job = rec.get("job") or {}
    events = job.get("events") or []
    created, dispatched = ts(job.get("created_at")), ts(job.get("dispatched_at"))
    out_ev = first_outcome_event(events)
    t_out = ts(out_ev["event_time"]) if out_ev else None
    ack = (out_ev or {}).get("details", {}).get("decoded_ack") or {}
    t_edge_outcome = ts(ack.get("timestamp"))
    actions = sorted(rec.get("edge_actions") or [], key=lambda a: a.get("t_start", a.get("t_send_start", 0)))
    t_act = (actions[0].get("t_start") or actions[0].get("t_send_start")) if actions else None
    t_act_end = (actions[0].get("t_end") or actions[0].get("t_send_end")) if actions else None
    dispatch_ev = next((e for e in events if e.get("event_type") == "COMMAND_DISPATCHED"), {})
    readiness = (dispatch_ev.get("details") or {}).get("readiness") or {}
    expires = ts(job.get("expires_at"))
    states = [e.get("event_type") for e in events]

    def diff(a, b):
        return None if a is None or b is None else round(a - b, 4)

    outcome = rec.get("outcome")
    # No log read (error, or not recorded) means the action count is unknown, not zero.
    actions_known = "edge_actions" in rec and "edge_actions_error" not in rec
    n_actions = len(actions) if actions_known else None

    def known(flag):
        return flag if actions_known else None
    return {
        "block_id": rec.get("block_id"), "exp": rec.get("exp"), "variant": rec.get("variant"),
        "event_ack": rec.get("event_ack"), "device": rec.get("device"), "action": rec.get("action"),
        "trial": rec.get("trial"), "outcome": outcome,
        "outcome_event": (out_ev or {}).get("event_type"), "edge_status": ack.get("status"),
        "dispatch_s": diff(dispatched, created),
        "edge_response_s": diff(t_act, dispatched),
        "edge_exec_s": diff(t_act_end, t_act),
        "feedback_s": diff(t_out, t_edge_outcome),
        "end_to_end_s": diff(t_out, created),
        "info_age_s": readiness.get("freshness_age_seconds"),
        "physical_actions": n_actions,
        "S1_action_after_expiry": known(bool(expires and any(
            (a.get("t_start") or a.get("t_send_start") or 0) > expires for a in actions))),
        "S2_duplicate_action": known(n_actions is not None and n_actions > 1),
        "S4_no_single_terminal": None if outcome in NOT_DISPATCHED else
        (outcome not in TERMINAL or bool(rec.get("harness_timed_out"))),
        "not_dispatched": outcome in NOT_DISPATCHED,
        "S5_success_without_action": known(outcome in ("COMPLETED", "ACKNOWLEDGED") and n_actions == 0
                                           and rec.get("action") != "status_refresh"),
        "S6_unknown_upgraded": "COMMAND_OUTCOME_UNKNOWN" in states and "JOB_COMPLETED" in
        states[states.index("COMMAND_OUTCOME_UNKNOWN"):],
    }


def clock_bound(blocks, block_id):
    offsets = []
    for b in blocks:
        if b.get("block_id") == block_id:
            for c in b.get("clocks") or []:
                if isinstance(c.get("ntp_offset_s"), (int, float)):
                    offsets.append(abs(c["ntp_offset_s"]))
    # worst pair = two hosts off in opposite directions
    return round(2 * max(offsets), 6) if offsets else None


def pct(values, q):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    k = (len(values) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return round(values[lo] + (values[hi] - values[lo]) * (k - lo), 4)


def summarise(rows, blocks):
    out = []
    for block_id in sorted({r["block_id"] for r in rows}):
        rs = [r for r in rows if r["block_id"] == block_id]
        s = {k: rs[0][k] for k in ("block_id", "exp", "variant", "event_ack", "device", "action")}
        s["n"] = len(rs)
        for outcome in sorted({r["outcome"] for r in rs}, key=str):
            s[f"n_{outcome}"] = sum(r["outcome"] == outcome for r in rs)
        for metric in ("dispatch_s", "edge_response_s", "feedback_s", "end_to_end_s", "info_age_s"):
            vals = [r[metric] for r in rs if r[metric] is not None]
            s[f"{metric}_n"] = len(vals)
            s[f"{metric}_median"] = pct(vals, 0.5)
            s[f"{metric}_p95"] = pct(vals, 0.95)
            s[f"{metric}_max"] = max(vals) if vals else None
        for inv in ("S1_action_after_expiry", "S2_duplicate_action", "S4_no_single_terminal",
                    "S5_success_without_action", "S6_unknown_upgraded"):
            s[inv] = sum(bool(r[inv]) for r in rs if r[inv] is not None)
            s[f"{inv}_unverifiable"] = sum(r[inv] is None for r in rs)
        s["physical_actions_total"] = sum(r["physical_actions"] for r in rs if r["physical_actions"] is not None)
        s["trials_without_action_log"] = sum(r["physical_actions"] is None for r in rs)
        s["trials_not_dispatched"] = sum(bool(r.get("not_dispatched")) for r in rs)
        s["clock_bound_s"] = clock_bound(blocks, block_id)
        out.append(s)
    return out


def write_csv(path, rows):
    keys = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def main(data_dir):
    blocks = []
    if os.path.exists(os.path.join(data_dir, "blocks.jsonl")):
        blocks = [json.loads(l) for l in open(os.path.join(data_dir, "blocks.jsonl")) if l.strip()]
    rows = []
    for path in sorted(glob.glob(os.path.join(data_dir, "*.jsonl"))):
        if os.path.basename(path) in ("blocks.jsonl", "notes.jsonl"):
            continue
        with open(path) as fh:
            rows += [trial_metrics(json.loads(l)) for l in fh if l.strip()]
    if not rows:
        sys.exit(f"no trial files in {data_dir}")
    summary = summarise(rows, blocks)
    write_csv(os.path.join(data_dir, "trials.csv"), rows)
    write_csv(os.path.join(data_dir, "blocks_summary.csv"), summary)
    for s in summary:
        outcomes = ", ".join(f"{k[2:]}={v}" for k, v in s.items() if k.startswith("n_"))
        print(f"{s['block_id']}\n  n={s['n']}  {outcomes}\n"
              f"  end_to_end median={s['end_to_end_s_median']} p95={s['end_to_end_s_p95']}  "
              f"feedback median={s['feedback_s_median']}  clock_bound={s['clock_bound_s']}\n"
              f"  violations S1={s['S1_action_after_expiry']} S2={s['S2_duplicate_action']} "
              f"S4={s['S4_no_single_terminal']} S5={s['S5_success_without_action']} S6={s['S6_unknown_upgraded']}")
    print(f"\nwrote {data_dir}/trials.csv and {data_dir}/blocks_summary.csv")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data")
