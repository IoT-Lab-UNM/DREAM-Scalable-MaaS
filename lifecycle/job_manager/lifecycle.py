"""Cloud side of the command lifecycle (lifecycle variants only; B0 keeps app.reconcile).

Terminal edge outcomes map to job states:
  succeeded -> ACKNOWLEDGED (printer: completion still checked from twins)
               COMPLETED    (robot: the adapter only reports succeeded on
                             controller-queue-drain evidence)
  rejected  -> FAILED (COMMAND_REJECTED)
  failed    -> FAILED (COMMAND_FAILED)
  expired   -> EXPIRED
  unknown   -> UNKNOWN

No outcome by expires_at + grace: the job moves to AWAITING_RECONCILE and the
desired requestedAction is left in place. KubeEdge does not resend a desired twin
value after an edge reconnects (measured 2026-11-17, E4), so while a job is
AWAITING_RECONCILE the cloud re-asserts its command every REDELIVER_SECONDS with an
incremented "delivery" counter (a new desired value, so CloudCore forwards it). At
the edge a journaled command replays its first outcome (M3) and an unjournaled one
arrives expired (M2), so the job converges (M5). Only after RECONCILE_TIMEOUT with
no outcome does the job become UNKNOWN.

requestedAction is cleared or rewritten only while it still holds this job's
command, so a late timeout can never wipe a newer job's command.
"""
import json
from datetime import timedelta

from core import iso_now, parse_ack, parse_time, twins_to_map

TERMINAL_OUTCOMES = {"succeeded", "rejected", "failed", "expired", "unknown"}
ACTIVE_STATES = ("DISPATCHED", "AWAITING_RECONCILE", "ACKNOWLEDGED")


def _clear(kube, namespace, item):
    kube.replace_requested_action_if(namespace, item["device_id"], item["command_id"], "NONE")


def _last_delivery(store, item):
    """(time, count) of the last NO_OUTCOME_BY_DEADLINE / COMMAND_REDELIVERED event."""
    last, count = None, 0
    for event in store.events(item["id"]):
        if event["event_type"] == "COMMAND_REDELIVERED":
            count += 1
        if event["event_type"] in ("NO_OUTCOME_BY_DEADLINE", "COMMAND_REDELIVERED"):
            last = parse_time((event.get("details") or {}).get("at") or event["event_time"])
    return last, count


def _redeliver(store, kube, namespace, item, count, now):
    envelope = json.loads(item["envelope_b64"])
    envelope["delivery"] = count + 1
    value = json.dumps(envelope, separators=(",", ":"))
    written = kube.replace_requested_action_if(
        namespace, item["device_id"], item["command_id"], value,
        {"command_id": item["command_id"], "job_id": item["id"], "delivery": count + 1, "issued_at": iso_now()})
    store.add_event(item["id"], "COMMAND_REDELIVERED",
                    {"delivery": count + 1, "written": written, "at": now.isoformat()})


def apply_outcome(store, kube, namespace, item, ack, raw_ack):
    """Record one terminal edge outcome for a job. Returns the new state."""
    status = ack["status"]
    details = {"commandAck": raw_ack, "decoded_ack": ack, "from_state": item["state"]}
    reason = str(ack.get("reason") or "")
    _clear(kube, namespace, item)
    if status == "succeeded":
        if item["device_kind"] == "robot":
            store.update_state(item["id"], "COMPLETED", "JOB_COMPLETED", details, completed_at=iso_now())
            return "COMPLETED"
        store.update_state(item["id"], "ACKNOWLEDGED", "COMMAND_ACKNOWLEDGED", details)
        return "ACKNOWLEDGED"
    if status == "rejected":
        store.update_state(item["id"], "FAILED", "COMMAND_REJECTED", details,
                           completed_at=iso_now(), last_error=reason or "device rejected command")
        return "FAILED"
    if status == "failed":
        store.update_state(item["id"], "FAILED", "COMMAND_FAILED", details,
                           completed_at=iso_now(), last_error=reason or "device reported failure")
        return "FAILED"
    if status == "expired":
        store.update_state(item["id"], "EXPIRED", "COMMAND_EXPIRED", details,
                           completed_at=iso_now(), last_error=reason or "ttl passed before execution")
        return "EXPIRED"
    store.update_state(item["id"], "UNKNOWN", "COMMAND_OUTCOME_UNKNOWN", details,
                       completed_at=iso_now(), last_error=reason or "edge cannot confirm execution")
    return "UNKNOWN"


def reconcile_once(store, kube, namespace, now, grace_seconds=10, reconcile_timeout_seconds=600,
                   redeliver_seconds=30):
    """One reconciler pass over active jobs. `now` is a timezone-aware datetime."""
    for item in store.active():
        try:
            twins = twins_to_map(kube.device_status(namespace, item["device_id"]))
            if item["state"] in ("DISPATCHED", "AWAITING_RECONCILE"):
                raw_ack = twins.get("commandAck")
                ack = parse_ack(raw_ack)
                if ack and ack["command_id"] == item["command_id"] and ack["status"] in TERMINAL_OUTCOMES:
                    apply_outcome(store, kube, namespace, item, ack, raw_ack)
                    continue
                expires = parse_time(item.get("expires_at"))
                if item["state"] == "DISPATCHED" and expires and now > expires + timedelta(seconds=grace_seconds):
                    store.update_state(item["id"], "AWAITING_RECONCILE", "NO_OUTCOME_BY_DEADLINE",
                                       {"expires_at": item["expires_at"], "grace_seconds": grace_seconds,
                                        "at": now.isoformat()})
                    continue
                if item["state"] == "AWAITING_RECONCILE" and expires and \
                        now > expires + timedelta(seconds=grace_seconds + reconcile_timeout_seconds):
                    _clear(kube, namespace, item)
                    store.update_state(item["id"], "UNKNOWN", "RECONCILE_TIMEOUT",
                                       {"reconcile_timeout_seconds": reconcile_timeout_seconds},
                                       completed_at=iso_now(), last_error="no edge outcome after reconnect window")
                    continue
                if item["state"] == "AWAITING_RECONCILE" and redeliver_seconds:
                    last, count = _last_delivery(store, item)
                    if last is None or now >= last + timedelta(seconds=redeliver_seconds):
                        _redeliver(store, kube, namespace, item, count, now)
                continue
            if item["state"] == "ACKNOWLEDGED":  # printer completion, unchanged from B0
                complete = False
                if item["action"] in {"status_refresh", "pause", "cancel"}:
                    complete = True
                elif item["action"] == "print_file":
                    complete = twins.get("activeJob") in (None, "", "NONE") and \
                        twins.get("progress") in ("100", "100.0", "100.00")
                if complete:
                    store.update_state(item["id"], "COMPLETED", "JOB_COMPLETED", completed_at=iso_now())
        except Exception as exc:  # keep the reconciler alive, record why
            store.add_event(item["id"], "RECONCILE_ERROR", {"error": str(exc)})
