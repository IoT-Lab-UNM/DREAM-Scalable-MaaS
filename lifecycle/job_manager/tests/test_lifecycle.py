import base64
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from core import command_ttl, encode_command
from lifecycle import reconcile_once
from store import JobStore

T0 = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)


def ack(command_id, status, **extra):
    body = {"command_id": command_id, "status": status, "terminal": True, **extra}
    return "b64url:" + base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")


class FakeKube:
    def __init__(self):
        self.twins = {}
        self.cleared = []
        self.desired = {}
        self.writes = []

    def device_status(self, namespace, name):
        return {"status": {"twins": [{"propertyName": k, "reported": {"value": v}}
                                     for k, v in self.twins.get(name, {}).items()]}}

    def set_requested_action(self, namespace, name, value, metadata=None):
        self.desired[name] = value
        self.writes.append((name, value))
        if value == "NONE":
            self.cleared.append(name)

    def replace_requested_action_if(self, namespace, name, command_id, value, metadata=None):
        from core import command_id_of
        if command_id_of(self.desired.get(name)) != command_id:
            return False
        self.set_requested_action(namespace, name, value, metadata)
        return True


class LifecycleReconcileTests(unittest.TestCase):
    def setUp(self):
        self.store = JobStore(os.path.join(tempfile.mkdtemp(), "jobs.db"))
        self.kube = FakeKube()

    def dispatched(self, device="freenove-arm-01", kind="robot", action="sensor_home", ttl=60):
        item, _ = self.store.create(device, kind, action, {}, None, "standard")
        expires = (T0 + timedelta(seconds=ttl)).isoformat().replace("+00:00", "Z")
        envelope, _ = encode_command(item["command_id"], item["id"], action, {},
                                     basis_version="2026-11-20T11:59:58Z", expires_at=expires)
        self.kube.set_requested_action("default", device, envelope)
        self.kube.writes.clear()
        return self.store.update_state(item["id"], "DISPATCHED", "COMMAND_DISPATCHED", {},
                                       dispatched_at=T0.isoformat(), expires_at=expires,
                                       basis_version="2026-11-20T11:59:58Z", envelope_b64=envelope)

    def run_at(self, seconds):
        reconcile_once(self.store, self.kube, "default", T0 + timedelta(seconds=seconds),
                       grace_seconds=10, reconcile_timeout_seconds=600)

    def state(self, item):
        return self.store.get(item["id"])["state"]

    def test_robot_success_completes_directly(self):
        job = self.dispatched()
        self.kube.twins["freenove-arm-01"] = {"commandAck": ack(job["command_id"], "succeeded")}
        self.run_at(5)
        self.assertEqual(self.state(job), "COMPLETED")
        self.assertIn("freenove-arm-01", self.kube.cleared)

    def test_printer_success_then_completion(self):
        job = self.dispatched("ender3-printer-01", "printer", "status_refresh", 30)
        self.kube.twins["ender3-printer-01"] = {"commandAck": ack(job["command_id"], "succeeded")}
        self.run_at(5)
        self.assertEqual(self.state(job), "ACKNOWLEDGED")
        self.run_at(7)
        self.assertEqual(self.state(job), "COMPLETED")

    def test_each_terminal_outcome_maps_to_one_state(self):
        expected = {"rejected": "FAILED", "failed": "FAILED", "expired": "EXPIRED", "unknown": "UNKNOWN"}
        for status, state in expected.items():
            job = self.dispatched()
            self.kube.twins["freenove-arm-01"] = {"commandAck": ack(job["command_id"], status)}
            self.run_at(5)
            self.assertEqual(self.state(job), state, status)

    def test_other_commands_ack_is_ignored(self):
        job = self.dispatched()
        self.kube.twins["freenove-arm-01"] = {"commandAck": ack("job-someone-else", "succeeded")}
        self.run_at(5)
        self.assertEqual(self.state(job), "DISPATCHED")

    def test_no_outcome_waits_for_reconnect_then_resolves(self):
        job = self.dispatched()
        self.run_at(75)  # past expires_at + grace: edge silent (disconnected)
        self.assertEqual(self.state(job), "AWAITING_RECONCILE")
        self.assertNotIn("freenove-arm-01", self.kube.cleared)  # desired kept for redelivery
        # Reconnect: edge replays the journaled outcome of the command.
        self.kube.twins["freenove-arm-01"] = {"commandAck": ack(job["command_id"], "succeeded", duplicate=True)}
        self.run_at(120)
        self.assertEqual(self.state(job), "COMPLETED")

    def test_late_delivery_resolves_as_expired(self):
        job = self.dispatched()
        self.run_at(75)
        self.kube.twins["freenove-arm-01"] = {"commandAck": ack(job["command_id"], "expired")}
        self.run_at(90)
        self.assertEqual(self.state(job), "EXPIRED")

    def test_reconcile_timeout_is_unknown_never_success(self):
        job = self.dispatched()
        self.run_at(75)
        self.run_at(60 + 10 + 601)
        self.assertEqual(self.state(job), "UNKNOWN")

    def test_events_record_every_transition(self):
        job = self.dispatched()
        self.run_at(75)
        self.kube.twins["freenove-arm-01"] = {"commandAck": ack(job["command_id"], "unknown")}
        self.run_at(80)
        events = [e["event_type"] for e in self.store.events(job["id"])]
        self.assertEqual(events[-2:], ["NO_OUTCOME_BY_DEADLINE", "COMMAND_OUTCOME_UNKNOWN"])


class RedeliveryTests(LifecycleReconcileTests):
    """KubeEdge does not resend a desired value after reconnect: the cloud re-asserts it."""

    def redeliveries(self, device="freenove-arm-01"):
        return [json.loads(v) for n, v in self.kube.writes if n == device and v != "NONE"]

    def test_redelivers_every_interval_with_new_counter(self):
        job = self.dispatched()
        self.run_at(75)           # AWAITING_RECONCILE at 75 s
        self.run_at(90)           # < 30 s later: nothing
        self.assertEqual(self.redeliveries(), [])
        self.run_at(106)
        self.run_at(140)
        sent = self.redeliveries()
        self.assertEqual([d["delivery"] for d in sent], [1, 2])
        self.assertTrue(all(d["command_id"] == job["command_id"] for d in sent))
        self.assertIn("expires_at", sent[0])

    def test_redelivered_command_resolves_expired(self):
        job = self.dispatched()
        self.run_at(75)
        self.run_at(106)
        self.kube.twins["freenove-arm-01"] = {"commandAck": ack(job["command_id"], "expired")}
        self.run_at(120)
        self.assertEqual(self.state(job), "EXPIRED")

    def test_timeout_never_clears_a_newer_jobs_command(self):
        old = self.dispatched()
        self.run_at(75)
        newer = self.dispatched()          # a later job's command now in requestedAction
        self.run_at(60 + 10 + 601)         # old job times out
        self.assertEqual(self.state(old), "UNKNOWN")
        from core import command_id_of
        self.assertEqual(command_id_of(self.kube.desired["freenove-arm-01"]), newer["command_id"])
        self.assertNotIn("freenove-arm-01", self.kube.cleared)
        self.assertEqual(self.redeliveries(), [])   # and never re-asserted over the newer one


class EnvelopeTests(unittest.TestCase):
    def test_b0_envelope_unchanged(self):
        raw, payload = encode_command("c", "j", "status_refresh", {})
        self.assertEqual(set(payload), {"command_id", "job_id", "action", "parameters"})

    def test_lifecycle_envelope_fits_twin_limit(self):
        raw, payload = encode_command(
            "job-" + "a" * 36, "a" * 36, "print_file",
            {"artifact_id": "calibration-cube", "path": "dream/calibration_cube_20mm.gcode",
             "confirmPhysicalStart": True},
            basis_version="2026-11-20T11:59:58.123456789Z", expires_at="2026-11-20T12:02:00.000000Z")
        self.assertIn("expires_at", payload)
        self.assertLessEqual(len(raw), 512)

    def test_ttls(self):
        self.assertEqual(command_ttl("status_refresh"), 30)
        self.assertEqual(command_ttl("sensor_home"), 60)
        self.assertEqual(command_ttl("print_file"), 120)


if __name__ == "__main__":
    unittest.main()


class FreshnessOverrideTests(unittest.TestCase):
    def test_override_and_validation(self):
        import copy
        import core
        profiles = copy.deepcopy(core.DEVICE_PROFILES)
        core._apply_freshness_overrides(profiles, '{"freenove-arm-01": 25, "ender3-printer-01": 45}')
        self.assertEqual(profiles["freenove-arm-01"]["freshness_seconds"], 25)
        self.assertEqual(profiles["ender3-printer-01"]["freshness_seconds"], 45)
        core._apply_freshness_overrides(profiles, "")
        self.assertEqual(profiles["freenove-arm-01"]["freshness_seconds"], 25)
        with self.assertRaises(ValueError):
            core._apply_freshness_overrides(profiles, '{"nope": 5}')
        with self.assertRaises(ValueError):
            core._apply_freshness_overrides(profiles, '{"freenove-arm-01": 0}')

    def test_default_limits_unchanged(self):
        import core
        self.assertEqual(core.DEVICE_PROFILES["freenove-arm-01"]["freshness_seconds"], 15)
        self.assertEqual(core.DEVICE_PROFILES["ender3-printer-01"]["freshness_seconds"], 30)
