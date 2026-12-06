import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analysis as A  # noqa: E402


def job(state, events, expires=None):
    return {"created_at": "2026-11-20T12:00:00Z", "dispatched_at": "2026-11-20T12:00:00.100Z",
            "expires_at": expires, "state": state, "events": events}


def ev(kind, at, **details):
    return {"event_type": kind, "event_time": at, "details": details}


T = 1795176000.0  # 2026-11-20T12:00:00Z


class AnalysisTests(unittest.TestCase):
    def test_printer_success_intervals(self):
        rec = {"block_id": "b1", "exp": "E1", "variant": "full", "device": "printer", "action": "status_refresh",
               "trial": 1, "outcome": "COMPLETED",
               "job": job("COMPLETED", [
                   ev("COMMAND_DISPATCHED", "2026-11-20T12:00:00.100Z", readiness={"freshness_age_seconds": 4.2}),
                   ev("COMMAND_ACKNOWLEDGED", "2026-11-20T12:00:02.000Z",
                      decoded_ack={"status": "succeeded", "timestamp": "2026-11-20T12:00:00.600Z"}),
                   ev("JOB_COMPLETED", "2026-11-20T12:00:04Z")]),
               "edge_actions": [{"command_id": "c", "t_start": T + 0.4, "t_end": T + 0.55}]}
        m = A.trial_metrics(rec)
        self.assertAlmostEqual(m["dispatch_s"], 0.1, places=3)
        self.assertAlmostEqual(m["edge_response_s"], 0.3, places=3)
        self.assertAlmostEqual(m["feedback_s"], 1.4, places=3)
        self.assertAlmostEqual(m["end_to_end_s"], 2.0, places=3)
        self.assertEqual(m["info_age_s"], 4.2)
        self.assertFalse(any(v for k, v in m.items() if k.startswith("S")))

    def test_b0_robot_timeout(self):
        rec = {"block_id": "b2", "exp": "E1", "variant": "b0", "device": "robot", "action": "sensor_home",
               "trial": 1, "outcome": "FAILED",
               "job": job("FAILED", [ev("ACK_TIMEOUT", "2026-11-20T12:01:02Z", timeout_seconds=60)]),
               "edge_actions": [{"t_send_start": T + 0.5, "t_send_end": T + 0.51}]}
        m = A.trial_metrics(rec)
        self.assertEqual(m["outcome_event"], "ACK_TIMEOUT")
        self.assertIsNone(m["feedback_s"])
        self.assertEqual(m["physical_actions"], 1)

    def test_violations_detected(self):
        rec = {"block_id": "b3", "exp": "E4", "variant": "b0", "device": "robot", "action": "sensor_home",
               "trial": 1, "outcome": "COMPLETED",
               "job": job("COMPLETED", [ev("COMMAND_OUTCOME_UNKNOWN", "2026-11-20T12:00:05Z"),
                                        ev("JOB_COMPLETED", "2026-11-20T12:00:09Z")],
                          expires="2026-11-20T12:00:30Z"),
               "edge_actions": [{"t_send_start": T + 40}, {"t_send_start": T + 41}]}
        m = A.trial_metrics(rec)
        self.assertTrue(m["S1_action_after_expiry"])
        self.assertTrue(m["S2_duplicate_action"])
        self.assertTrue(m["S6_unknown_upgraded"])

    def test_end_to_end_files(self):
        tmp = tempfile.mkdtemp()
        rec = {"block_id": "b4", "exp": "E1", "variant": "full", "device": "printer", "action": "status_refresh",
               "trial": 1, "outcome": "COMPLETED", "job": job("COMPLETED", []), "edge_actions": []}
        with open(os.path.join(tmp, "b4.jsonl"), "w") as fh:
            fh.write(json.dumps(rec) + "\n")
        with open(os.path.join(tmp, "blocks.jsonl"), "w") as fh:
            fh.write(json.dumps({"block_id": "b4", "event": "start", "clocks": [
                {"ntp_offset_s": 0.0015}, {"ntp_offset_s": -0.001}]}) + "\n")
        A.main(tmp)
        summary = open(os.path.join(tmp, "blocks_summary.csv")).read()
        self.assertIn("clock_bound_s", summary)
        self.assertIn("0.003", summary)


if __name__ == "__main__":
    unittest.main()


class MissingLogTests(unittest.TestCase):
    def test_missing_action_log_is_unverifiable_not_zero(self):
        import analysis as A
        rec = {"block_id": "b", "outcome": "COMPLETED", "action": "sensor_home",
               "job": {}, "events": [], "edge_actions_error": "No such file"}
        row = A.trial_metrics(rec)
        self.assertIsNone(row["physical_actions"])
        self.assertIsNone(row["S5_success_without_action"])
        self.assertIsNone(row["S2_duplicate_action"])


class TimestampTests(unittest.TestCase):
    def test_fraction_lengths_and_zones(self):
        import analysis as A
        base = A.ts("2026-11-17T22:37:49Z")
        self.assertAlmostEqual(A.ts("2026-11-17T22:37:49.12345Z"), base + 0.12345, places=5)
        self.assertAlmostEqual(A.ts("2026-11-17T22:37:49.1Z"), base + 0.1, places=5)
        self.assertAlmostEqual(A.ts("2026-11-17T22:37:49.123456789+00:00"), base + 0.123456, places=5)
        self.assertAlmostEqual(A.ts("2026-11-17T15:37:49-07:00"), base, places=5)
        self.assertAlmostEqual(A.ts("2026-11-17T22:37:49"), base, places=5)  # naive = UTC
        self.assertEqual(A.ts(12.5), 12.5)
        self.assertIsNone(A.ts(""))


class NotDispatchedTests(unittest.TestCase):
    def test_policy_refusal_is_not_an_s4_violation(self):
        import analysis as A
        rec = {"block_id": "b", "outcome": "DISPATCH_REFUSED", "action": "sensor_home",
               "job": {}, "events": [], "edge_actions": []}
        row = A.trial_metrics(rec)
        self.assertIsNone(row["S4_no_single_terminal"])
        self.assertTrue(row["not_dispatched"])
