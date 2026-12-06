"""Dry-run the harness against a fake lab (no network, no ssh)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harness as H  # noqa: E402


class FakeEnv(H.Env):
    def __init__(self, cfg, final_state="COMPLETED"):
        super().__init__(cfg)
        self.final_state = final_state
        self.jobs = {}
        self.calls = []

    def http(self, method, path, body=None, timeout=15):
        self.calls.append((method, path))
        if path == "/healthz":
            return 200, {"status": "ok", "variant": "full"}
        if path.startswith("/api/v1/devices/"):
            return 200, {"readiness": {"eligible": True}}
        if method == "POST" and path == "/api/v1/jobs":
            jid = f"j{len(self.jobs) + 1}"
            self.jobs[jid] = {"id": jid, "command_id": f"job-{jid}", "state": "QUEUED", "envelope_b64": '{"command_id":"job-%s"}' % jid}
            return 201, self.jobs[jid]
        if method == "POST" and path.endswith("/dispatch"):
            jid = path.split("/")[4]
            self.jobs[jid]["state"] = self.final_state
            return 200, self.jobs[jid]
        if method == "GET" and path.startswith("/api/v1/jobs/"):
            return 200, self.jobs[path.split("/")[4]]
        return 404, None

    def ssh(self, role, remote, timeout=60, check=True):
        self.calls.append(("ssh", role, remote))
        if "clock.sh" in remote:
            return '{"t":1,"host":"h","ntp_offset_s":0.001,"synchronized":"yes"}'
        if "edge-fault.sh" in remote:
            return '{"t":1,"action":"%s"}' % remote.split()[-1]
        if "cat" in remote and "actions.jsonl" in remote:
            return ('{"command_id":"job-j1","action":"status_refresh","t_start":1,"t_end":2}\n'
                    '{"command_id":"job-other","action":"pause","t_start":3,"t_end":4}\n')
        return ""

    def ssh_bytes(self, role, remote, timeout=60):
        import sqlite3
        self.calls.append(("ssh_bytes", role, remote))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.db")
            con = sqlite3.connect(path)
            con.execute("create table actions(command_id,wire,variant,t_send_start,t_send_end,error)")
            con.execute("insert into actions values('job-j1','S10 F1\r\nG4 T1','full',1,2,null)")
            con.execute("insert into actions values('job-x','S8 E0','full',1,2,null)")
            con.commit(); con.close()
            return open(path, "rb").read()

    def kubectl(self, args, stdin=None, timeout=30):
        self.calls.append(("kubectl", args))
        return json.dumps({"spec": {"properties": [{"name": "requestedAction"}]}})


def cfg(tmp):
    base = json.load(open(Path(__file__).resolve().parents[1] / "config.example.json"))
    base["output_dir"] = tmp
    base["pause_between_trials_s"] = 0
    return base


def args(**kw):
    defaults = dict(exp="E1", variant="full", event_ack=False, device="printer", action=None, parameters=None,
                    sla_class="validation", trials=2, fault=None, hold=0, when="before", after_delay=0,
                    dup_point="during", dup_method="rewrite", restart_settle=0, force=False)
    defaults.update(kw)
    return SimpleNamespace(**defaults)


class HarnessTests(unittest.TestCase):
    def setUp(self):
        H.time.sleep = lambda s: None  # run instantly

    def read(self, tmp):
        files = [f for f in os.listdir(tmp) if f != "blocks.jsonl"]
        trials = [json.loads(l) for l in open(os.path.join(tmp, files[0]))]
        blocks = [json.loads(l) for l in open(os.path.join(tmp, "blocks.jsonl"))]
        return trials, blocks

    def test_e1_writes_trials_and_block_clocks(self):
        tmp = tempfile.mkdtemp()
        env = FakeEnv(cfg(tmp))
        H.run_block(env, args())
        trials, blocks = self.read(tmp)
        self.assertEqual([t["outcome"] for t in trials], ["COMPLETED", "COMPLETED"])
        self.assertEqual(len(trials[0]["edge_actions"]), 1)
        self.assertEqual([b["event"] for b in blocks], ["start", "end"])
        self.assertEqual(len(blocks[0]["clocks"]), 4)

    def test_e2_applies_and_clears_fault(self):
        tmp = tempfile.mkdtemp()
        env = FakeEnv(cfg(tmp))
        H.run_block(env, args(exp="E2", fault="delay:1000,100"))
        faults = [c[2] for c in env.calls if c[0] == "ssh" and "edge-fault" in c[2]]
        self.assertTrue(faults[0].endswith("delay 1000 100"))
        self.assertTrue(faults[-1].endswith("clear"))

    def test_e4_partitions_before_dispatch(self):
        tmp = tempfile.mkdtemp()
        env = FakeEnv(cfg(tmp))
        H.run_block(env, args(exp="E4", trials=1, hold=45))
        order = [c[2].split()[-1] if c[0] == "ssh" else c[1] for c in env.calls
                 if (c[0] == "ssh" and "edge-fault" in c[2]) or c[1].endswith("/dispatch")]
        self.assertEqual(order[:3], ["partition-on", "/api/v1/jobs/j1/dispatch", "partition-off"])

    def test_e3_mqtt_replay_robot(self):
        tmp = tempfile.mkdtemp()
        env = FakeEnv(cfg(tmp))
        H.run_block(env, args(exp="E3", device="robot", dup_method="mqtt", trials=1, action="sensor_home"))
        self.assertTrue(any(c[0] == "ssh" and "mosquitto_pub" in c[2] for c in env.calls))
        trials, _ = self.read(tmp)
        self.assertEqual(trials[0]["injections"][0]["method"], "mqtt")

    def test_e3_after_restart_restarts_then_duplicates(self):
        tmp = tempfile.mkdtemp()
        env = FakeEnv(cfg(tmp))
        H.run_block(env, args(exp="E3", device="robot", dup_point="after_restart", trials=1, action="sensor_home"))
        trials, _ = self.read(tmp)
        self.assertEqual(trials[0]["injections"][0]["target"], "robot-adapter")
        self.assertEqual(trials[0]["injections"][1]["method"], "rewrite")

    def test_variant_mismatch_stops_block(self):
        tmp = tempfile.mkdtemp()
        env = FakeEnv(cfg(tmp))
        with self.assertRaises(SystemExit):
            H.run_block(env, args(variant="b0"))


if __name__ == "__main__":
    unittest.main()


class ClockGateAndNotes(unittest.TestCase):
    def test_clock_problems(self):
        ok = {"role": "printer", "synchronized": "yes", "ntp_offset_s": 0.002}
        self.assertEqual(H.clock_problems([ok]), [])
        bad = [dict(ok, synchronized="no"), dict(ok, role="robot", ntp_offset_s=-0.2),
               {"role": "cloudnode", "error": "ssh timeout"}, dict(ok, role="m", ntp_offset_s=None)]
        probs = H.clock_problems(bad)
        self.assertEqual(len(probs), 4)
        self.assertTrue(any("offset -0.200s" in p for p in probs))

    def test_note_written_and_skipped_by_analysis(self):
        import analysis as A
        with tempfile.TemporaryDirectory() as d:
            H.write_note(d, "restarted dream-printer-mapper", t=123.0)
            line = json.loads(open(os.path.join(d, "notes.jsonl")).read())
            self.assertEqual(line, {"event": "note", "t": 123.0, "text": "restarted dream-printer-mapper"})
            with self.assertRaises(SystemExit):   # notes alone are not trials
                A.main(d)


class DispatchRetryTests(unittest.TestCase):
    def setUp(self):
        H.time.sleep = lambda s: None

    def test_409_is_retried_then_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(cfg(tmp))
            refusals = {"left": 2}
            real = env.http
            def http(method, path, body=None, timeout=15):
                if method == "POST" and path.endswith("/dispatch") and refusals["left"]:
                    refusals["left"] -= 1
                    env.calls.append((method, path))
                    return 409, {"error": "device is not eligible", "readiness": {"reasons": ["twin_stale"]}}
                return real(method, path, body, timeout)
            env.http = http
            rec, job = H.submit(env, "robot", "sensor_home", {}, "validation")
            self.assertEqual(rec["dispatch_http"], 200)
            self.assertEqual([a["http"] for a in rec["dispatch_attempts"]], [409, 409, 200])



class EdgeActionTests(unittest.TestCase):
    def test_printer_filters_one_command_and_uses_fixed_sudo_cat(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(cfg(tmp))
            rows = H.edge_actions(env, "printer", "job-j1")
            self.assertEqual([r["command_id"] for r in rows], ["job-j1"])
            remote = [c for c in env.calls if c[0] == "ssh"][-1][2]
            self.assertTrue(remote.startswith("sudo /usr/bin/cat /"))

    def test_robot_reads_db_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(cfg(tmp))
            rows = H.edge_actions(env, "robot", "job-j1")
            self.assertEqual(rows[0]["wire"], "S10 F1\r\nG4 T1")
            self.assertEqual(len(rows), 1)


class RobotCycleTests(unittest.TestCase):
    def setUp(self):
        H.time.sleep = lambda s: None

    def test_trials_alternate_home_and_demo_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(cfg(tmp))
            args = type("A", (), dict(device="robot", action=None, parameters=None, exp="E1",
                                      variant="b0", event_ack=False, sla_class="validation",
                                      when=None, dup_point=None, dup_method=None))()
            seen = []
            real = H.submit
            H.submit = lambda env_, dev, action, params, sla: (seen.append((action, params)), ({}, None))[1]
            try:
                for i, dispatched in ((1, True), (2, True), (3, True)):
                    H.run_trial(env, args, "blk", i)
                    if dispatched:
                        args._robot_step = getattr(args, "_robot_step", 0) + 1
            finally:
                H.submit = real
            self.assertEqual([a for a, _ in seen], ["sensor_home", "move_xyz", "sensor_home"])
            self.assertEqual(seen[1][1], {"x": 0, "y": 200, "z": 45, "confirmPhysicalMotion": True})
            self.assertEqual(seen[0][1], {"confirmPhysicalMotion": True})



class NoRetryOnSlaRejectTests(unittest.TestCase):
    def setUp(self):
        H.time.sleep = lambda s: None

    def test_sla_rejection_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = FakeEnv(cfg(tmp))
            real = env.http
            def http(method, path, body=None, timeout=15):
                if method == "POST" and path.endswith("/dispatch"):
                    env.calls.append((method, path))
                    return 409, {"error": "SLA rejected dispatch"}
                return real(method, path, body, timeout)
            env.http = http
            rec, job = H.submit(env, "printer", "status_refresh", {}, "validation")
            self.assertEqual([a["http"] for a in rec["dispatch_attempts"]], [409])



class RobotCycleRefusalTests(unittest.TestCase):
    def test_refused_trial_repeats_the_same_motion(self):
        args = type("A", (), dict(device="robot", action=None))()
        picks = []
        for dispatched in (True, False, True, True):
            step = getattr(args, "_robot_step", 0)
            picks.append(H.ROBOT_CYCLE[step % len(H.ROBOT_CYCLE)][0])
            if dispatched:
                args._robot_step = step + 1
        self.assertEqual(picks, ["sensor_home", "move_xyz", "move_xyz", "sensor_home"])
