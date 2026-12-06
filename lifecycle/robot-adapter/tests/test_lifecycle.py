"""Unit tests for the M1-M4 lifecycle in the robot adapter (no MQTT, no robot)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import adapter as A  # noqa: E402

HOME_W = "S10 F1\r\nG4 T1"  # sensor_home plus the completion barrier


class FakeMQTT:
    def __init__(self):
        self.sent = []

    def publish(self, topic, payload, qos=1, retain=False):
        self.sent.append((topic, json.loads(payload)))

    def acks(self):
        return [p for t, p in self.sent if t.endswith("/acks")]


class FakeRobot:
    def __init__(self, connected=True, fail=None):
        self.connected = connected
        self.fail = fail
        self.wires = []

    def send(self, wire):
        if self.fail:
            raise self.fail
        self.wires.append(wire)


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def cmd(cid="c1", action="sensor_home", **extra):
    body = {"command_id": cid, "job_id": "j1", "action": action, **extra}
    return json.dumps(body).encode()


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


class LifecycleTests(unittest.TestCase):
    def make(self, variant="full", robot=None, db=None):
        os.environ["DREAM_VARIANT"] = variant
        os.environ["EXEC_TIMEOUT_SECONDS"] = "60"
        os.environ["SETTLE_SECONDS"] = "0"  # settle behaviour has its own test
        self.db = db or os.path.join(tempfile.mkdtemp(), "c.db")
        self.mq, self.robot, self.clock = FakeMQTT(), robot or FakeRobot(), Clock()
        return A.Adapter(robot=self.robot, mqtt_client=self.mq, db_path=self.db, clock=self.clock)

    def statuses(self):
        return [a["status"] for a in self.mq.acks()]

    def test_success_by_queue_drain(self):
        ad = self.make()
        ad.handle(cmd())
        self.assertEqual(self.robot.wires, [HOME_W])
        ad.on_robot_line("S12 K1")
        self.clock.t += 4
        ad.on_robot_line("S12 K0")
        self.assertEqual(self.statuses(), ["sent", "succeeded"])
        self.assertEqual(self.mq.acks()[-1]["evidence"], "barrier_queue_drained")

    def test_zero_before_busy_is_not_success(self):
        ad = self.make()
        ad.handle(cmd())
        ad.on_robot_line("S12 K0")  # stale zero: not evidence
        self.assertEqual(self.statuses(), ["sent"])

    def test_timeout_without_drain_is_unknown(self):
        ad = self.make()
        ad.handle(cmd())
        self.clock.t += 61
        ad.check_completion()
        self.assertEqual(self.statuses(), ["sent", "unknown"])

    def test_expired_command_never_moves_arm(self):
        ad = self.make()
        ad.handle(cmd(expires_at=iso(self.clock.t - 1)))
        self.assertEqual(self.robot.wires, [])
        self.assertEqual(self.statuses(), ["expired"])

    def test_no_expiry_variant_executes_expired(self):
        ad = self.make("no_expiry")
        ad.handle(cmd(expires_at=iso(self.clock.t - 1)))
        self.assertEqual(self.robot.wires, [HOME_W])

    def test_precondition_busy_rejects(self):
        ad = self.make()
        ad.queue_count = 2
        ad.handle(cmd())
        self.assertEqual(self.robot.wires, [])
        self.assertEqual(self.statuses(), ["rejected"])

    def test_second_command_while_executing_rejected(self):
        ad = self.make()
        ad.handle(cmd("c1"))
        ad.handle(cmd("c2"))
        self.assertEqual(self.robot.wires, [HOME_W])
        self.assertIn("another_command_executing", self.mq.acks()[-1]["reason"])

    def test_duplicate_after_success_replays_outcome(self):
        ad = self.make()
        ad.handle(cmd())
        ad.on_robot_line("S12 K1")
        ad.on_robot_line("S12 K0")
        ad.handle(cmd())
        self.assertEqual(self.robot.wires, [HOME_W])
        last = self.mq.acks()[-1]
        self.assertEqual((last["status"], last["duplicate"]), ("succeeded", True))

    def test_duplicate_during_execution_does_not_resend(self):
        ad = self.make()
        ad.handle(cmd())
        ad.handle(cmd())
        self.assertEqual(self.robot.wires, [HOME_W])
        self.assertEqual(self.mq.acks()[-1]["status"], "executing")

    def test_no_idem_variant_resends_duplicate(self):
        ad = self.make("no_idem")
        ad.handle(cmd())
        ad.on_robot_line("S12 K1")
        ad.on_robot_line("S12 K0")
        ad.handle(cmd())
        self.assertEqual(self.robot.wires, [HOME_W, HOME_W])

    def test_restart_during_execution_reports_unknown(self):
        ad = self.make()
        ad.handle(cmd())
        db = self.db
        ad2 = self.make(db=db)  # simulated restart on the same journal
        self.assertEqual(self.mq.acks()[-1]["status"], "unknown")
        ad2.handle(cmd())  # duplicate after restart must not move the arm
        self.assertEqual(self.robot.wires, [])
        self.assertEqual(self.mq.acks()[-1]["status"], "unknown")

    def test_disconnect_during_execution_is_unknown(self):
        ad = self.make()
        ad.handle(cmd())
        ad.on_robot_state(False, "reset")
        self.assertEqual(self.statuses()[-1], "unknown")

    def test_send_failure_before_bytes_is_failed(self):
        ad = self.make(robot=FakeRobot(fail=ConnectionError("down")))
        ad.handle(cmd())
        self.assertEqual(self.statuses(), ["failed"])

    def test_invalid_parameters_rejected(self):
        ad = self.make()
        ad.handle(cmd(action="move_xyz", parameters={"x": 500, "y": 200, "z": 45}))
        self.assertEqual(self.robot.wires, [])
        self.assertEqual(self.statuses(), ["rejected"])

    def test_action_log_counts_every_send(self):
        ad = self.make("no_idem")
        ad.handle(cmd())
        ad.on_robot_line("S12 K1")
        ad.on_robot_line("S12 K0")
        ad.handle(cmd())
        rows = ad.db.execute("SELECT command_id, wire FROM actions").fetchall()
        self.assertEqual(rows, [("c1", HOME_W), ("c1", HOME_W)])

    def test_b0_unchanged(self):
        ad = self.make("b0")
        ad.handle_b0(cmd())
        ad.handle_b0(cmd())
        self.assertEqual(self.statuses(), ["received", "validated", "sent", "duplicate_ignored"])
        self.assertEqual(self.robot.wires, ["S10 F1"])


if __name__ == "__main__":
    unittest.main()


class BarrierTests(LifecycleTests):
    """Completion evidence from the G4 barrier, and the cases where there is none."""

    def test_barrier_sent_with_every_queued_motion(self):
        ad = self.make()
        ad.handle(cmd("m", "move_xyz", parameters={"x": 0, "y": 200, "z": 45}))
        self.assertTrue(self.robot.wires[0].endswith("\r\nG4 T1"))
        self.assertTrue(self.robot.wires[0].startswith("G0 "))

    def test_motor_enable_is_unknown_not_succeeded(self):
        ad = self.make()
        ad.handle(cmd("e", "motor_enable"))
        self.assertEqual(self.robot.wires, ["S8 E0"])
        self.assertEqual(self.statuses(), ["unknown"])
        self.assertEqual(self.mq.acks()[-1]["reason"], "no_controller_feedback_for_immediate_command")
        self.assertIsNone(ad.executing)

    def test_safety_refusal_is_rejected(self):
        ad = self.make()
        ad.handle(cmd())
        ad.on_robot_line("S8 E0")  # server: "please enable the motor"
        self.assertEqual(self.statuses(), ["sent", "rejected"])
        self.assertIn("controller_safety_check", self.mq.acks()[-1]["reason"])
        self.assertIsNone(ad.executing)

    def test_safety_line_after_busy_does_not_override(self):
        ad = self.make()
        ad.handle(cmd())
        ad.on_robot_line("S12 K1")
        ad.on_robot_line("S10 F1")
        ad.on_robot_line("S12 K0")
        self.assertEqual(self.statuses(), ["sent", "succeeded"])

    def test_b0_sends_no_barrier(self):
        ad = self.make(variant="b0")
        ad.on_mqtt_message(None, None, type("M", (), {"payload": cmd()})())
        self.assertEqual(self.robot.wires, ["S10 F1"])


class FreenoveSimulation(unittest.TestCase):
    """Replays the Freenove server's queue behaviour (main.py threadingRobotAction /
    threadingRobotActionFeedback): the action thread pops a command as soon as it starts,
    and the feedback thread reports len(queue) every 100 ms."""

    def run_sim(self, wire_fn, motion_s=0.6, dwell_s=0.001):
        import threading, time
        os.environ["DREAM_VARIANT"] = "full"
        queue, stop, lines = [], threading.Event(), []

        class SimRobot:
            connected = True
            def send(self_, wire):
                for part in wire.split("\r\n"):
                    queue.append(part)

        mq = FakeMQTT()
        ad = A.Adapter(robot=SimRobot(), mqtt_client=mq,
                       db_path=os.path.join(tempfile.mkdtemp(), "s.db"))

        def action():
            while not stop.is_set():
                if queue:
                    item = queue.pop(0)
                    time.sleep(dwell_s if item.startswith("G4") else motion_s)
                else:
                    time.sleep(0.001)

        def feedback():
            while not stop.is_set():
                ad.on_robot_line(f"S12 K{len(queue)}")
                time.sleep(0.1)

        threads = [threading.Thread(target=action), threading.Thread(target=feedback)]
        for t in threads: t.start()
        try:
            time.sleep(0.15)
            wire_fn(ad)
            deadline = time.time() + motion_s + 1.5
            while time.time() < deadline and ad.executing is not None:
                time.sleep(0.02)
        finally:
            stop.set()
            for t in threads: t.join()
        return [a["status"] for a in mq.acks()], ad

    def test_single_command_without_barrier_is_never_observed(self):
        # What Step 0 saw on the real arm: queue_count stays 0 for the whole motion.
        seen = []
        def send_plain(ad):
            ad.robot.send("S10 F1")
            seen.append(True)
        statuses, ad = self.run_sim(send_plain)
        self.assertNotEqual(ad.queue_count, None)
        self.assertEqual(statuses, [])  # nothing to conclude from the queue

    def test_barrier_gives_drain_evidence(self):
        statuses, _ = self.run_sim(lambda ad: ad.handle(cmd()))
        self.assertEqual(statuses, ["sent", "succeeded"])


class SettleTests(unittest.TestCase):
    def test_next_motion_waits_for_settle(self):
        os.environ["DREAM_VARIANT"] = "full"
        os.environ["SETTLE_SECONDS"] = "3"
        mq, robot, clock = FakeMQTT(), FakeRobot(), Clock()
        ad = A.Adapter(robot=robot, mqtt_client=mq, db_path=os.path.join(tempfile.mkdtemp(), "x.db"), clock=clock)
        ad.handle(cmd("home"))
        ad.on_robot_line("S12 K1"); clock.t += 8; ad.on_robot_line("S12 K0")
        clock.t += 1
        ad.handle(cmd("move", "move_xyz", parameters={"x": 0, "y": 200, "z": 45}))
        last = mq.acks()[-1]
        self.assertEqual(last["status"], "rejected")
        self.assertIn("controller_settling", last["reason"])
        self.assertEqual(len(robot.wires), 1)
        clock.t += 2.5
        ad.handle(cmd("move2", "move_xyz", parameters={"x": 0, "y": 200, "z": 45}))
        self.assertEqual(mq.acks()[-1]["status"], "sent")
        self.assertEqual(len(robot.wires), 2)
