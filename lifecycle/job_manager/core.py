import base64
import binascii
import json
import os
from datetime import datetime, timezone


DEVICE_PROFILES = {
    "freenove-arm-01": {
        "kind": "robot",
        "freshness_seconds": 15,
        "actions": {"motor_enable", "sensor_home", "move_xyz"},
    },
    "ender3-printer-01": {
        "kind": "printer",
        "freshness_seconds": 30,
        "actions": {"status_refresh", "print_file", "pause", "cancel"},
    },
}


def _apply_freshness_overrides(profiles, raw):
    """FRESHNESS_OVERRIDES='{"freenove-arm-01": 25}' changes a device's freshness limit
    without a rebuild. Unset = the original limits (15 s robot, 30 s printer)."""
    if not raw:
        return
    for device, seconds in json.loads(raw).items():
        if device not in profiles:
            raise ValueError(f"FRESHNESS_OVERRIDES: unknown device {device!r}")
        if not isinstance(seconds, (int, float)) or seconds <= 0:
            raise ValueError(f"FRESHNESS_OVERRIDES: bad limit for {device!r}: {seconds!r}")
        profiles[device]["freshness_seconds"] = seconds


_apply_freshness_overrides(DEVICE_PROFILES, os.getenv("FRESHNESS_OVERRIDES", ""))


def utcnow():
    return datetime.now(timezone.utc)


def iso_now():
    return utcnow().isoformat().replace("+00:00", "Z")


# Per-action time-to-live (seconds) for the lifecycle variants (M2).
COMMAND_TTL_SECONDS = {
    "status_refresh": 30,
    "pause": 30,
    "cancel": 30,
    "motor_enable": 30,
    "sensor_home": 60,
    "move_xyz": 60,
    "print_file": 120,
}
DEFAULT_TTL_SECONDS = 60
# Experiment override, e.g. TTL_OVERRIDES='{"sensor_home": 30}' for E4.
COMMAND_TTL_SECONDS.update(json.loads(os.getenv("TTL_OVERRIDES", "{}") or "{}"))


def command_ttl(action):
    return COMMAND_TTL_SECONDS.get(action, DEFAULT_TTL_SECONDS)


def encode_command(command_id, job_id, action, parameters, basis_version=None, expires_at=None):
    payload = {
        "command_id": command_id,
        "job_id": job_id,
        "action": action,
        "parameters": parameters,
    }
    # Lifecycle fields (M1/M2). Omitted in B0 so the envelope is byte-identical.
    if basis_version:
        payload["basis_version"] = basis_version
    if expires_at:
        payload["expires_at"] = expires_at

    raw_json = json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=False,
    )

    return raw_json, payload


def twins_to_map(device_status):
    twins = device_status.get("status", {}).get("twins", [])
    result = {}
    for twin in twins:
        name = twin.get("propertyName")
        if name:
            result[name] = twin.get("reported", {}).get("value")
    return result


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def readiness(device_id, device_status, now=None):
    now = now or utcnow()
    profile = DEVICE_PROFILES[device_id]
    twins = twins_to_map(device_status)
    reasons = []

    if str(device_status.get("status", {}).get("state", "")).lower() != "online":
        reasons.append("device_status_not_online")
    if twins.get("availability") != "ONLINE":
        reasons.append("availability_not_online")
    if twins.get("fault") not in (None, "", "NONE"):
        reasons.append("fault_present")

    updated = parse_time(twins.get("lastUpdate"))
    age = None
    if updated is None:
        reasons.append("last_update_missing_or_invalid")
    else:
        age = max(0.0, (now - updated).total_seconds())
        if age > profile["freshness_seconds"]:
            reasons.append("twin_stale")

    if profile["kind"] == "robot":
        if twins.get("operatingState") != "READY":
            reasons.append("robot_not_ready")
        if twins.get("currentTask") not in (None, "", "NONE"):
            reasons.append("robot_busy")
    else:
        if twins.get("printerState") != "Operational":
            reasons.append("printer_not_operational")
        if twins.get("activeJob") not in (None, "", "NONE"):
            reasons.append("printer_busy")

    return {
        "eligible": not reasons,
        "reasons": reasons,
        "freshness_age_seconds": None if age is None else round(age, 3),
        "freshness_limit_seconds": profile["freshness_seconds"],
        "twins": twins,
    }


def parse_ack(value):
    """Decode a mapper acknowledgment without changing mapper behavior."""
    if value in (None, "", "NONE"):
        return None

    if isinstance(value, dict):
        parsed = value.copy()
    else:
        text = str(value).strip()
        try:
            if text.startswith("b64url:"):
                encoded = text.removeprefix("b64url:")
                encoded += "=" * (-len(encoded) % 4)
                decoded = base64.urlsafe_b64decode(encoded).decode("utf-8")
                parsed = json.loads(decoded)
            else:
                parsed = json.loads(text)
        except (
            TypeError,
            ValueError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            binascii.Error,
        ):
            return None

    if not isinstance(parsed, dict):
        return None

    command_id = str(parsed.get("command_id", "")).strip()
    status = str(parsed.get("status", "")).strip().lower()
    if not command_id:
        return None

    parsed["command_id"] = command_id
    parsed["status"] = status
    return parsed


def ack_matches(command_id, value):
    parsed = parse_ack(value)
    return parsed is not None and parsed["command_id"] == command_id


def command_id_of(value):
    """command_id inside a requestedAction value (raw JSON or b64url:), else None."""
    if not value or value == "NONE":
        return None
    text = str(value)
    try:
        if text.startswith("b64url:"):
            import base64
            body = text[len("b64url:"):]
            text = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
        return json.loads(text).get("command_id")
    except (ValueError, AttributeError):
        return None
