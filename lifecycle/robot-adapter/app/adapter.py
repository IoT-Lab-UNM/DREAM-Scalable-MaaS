"""DREAM robot adapter: MQTT command topic -> Freenove TCP server.

Variants (env DREAM_VARIANT):
  b0         original v0.1.1 behaviour (received/validated/sent, duplicate_ignored)
  full       M1-M4: precondition + expiry checks, crash-safe journal,
             terminal outcomes with UNKNOWN, completion by controller-queue drain
  no_expiry  full without M1/M2 (ablation)
  no_idem    full without M3 duplicate suppression (ablation)
"""
import json
import os
import re
import signal
import sqlite3
import threading
import time
from datetime import datetime, timezone

try:  # paho is only needed at runtime; tests inject a fake client.
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover
    mqtt = None

from freenove_protocol import FreenoveClient, format_move, format_servo

TERMINAL = ("succeeded", "failed", "rejected", "expired", "unknown")
VARIANTS = ("b0", "full", "no_expiry", "no_idem")


def now():
    return datetime.now(timezone.utc).isoformat()


def parse_time(value):
    """Parse an RFC 3339 timestamp (with Z or offset) to epoch seconds."""
    if value in (None, ""):
        return None
    text = str(value).strip().replace("Z", "+00:00")
    return datetime.fromisoformat(text).timestamp()


# The Freenove server pops a motion command off its action queue the moment it starts
# executing it, so a single command never shows up in the S12 K<n> queue count. A trailing
# no-op dwell ("G4 T1") waits in the queue while the motion runs and is popped only when the
# motion finishes: the count reads 1 during the motion and returns to 0 at completion.
BARRIER = "G4 T1"
QUEUED_ACTIONS = {"sensor_home", "move_xyz", "set_servo"}
# Lines the server sends only from safetyOperationInspection(), i.e. when it refuses a
# command because the arm is not enabled / homed / configured (main.py lines 195-246).
SAFETY_REPLY = re.compile(r"S8 E0|S10 F[01]|S3 O\?|S4 L\?|S5 X\?.*|S11 [CJ]\S*")


class Adapter:
    def __init__(self, robot=None, mqtt_client=None, db_path=None, clock=time.time):
        self.site = os.getenv("SITE_ID", "unm-lab")
        self.device = os.getenv("DEVICE_ID", "freenove-arm-01")
        self.robot_host = os.getenv("ROBOT_HOST", "")
        self.robot_port = int(os.getenv("ROBOT_PORT", "5000"))
        self.mqtt_host = os.getenv("MQTT_HOST", "127.0.0.1")
        self.mqtt_port = int(os.getenv("MQTT_PORT", "1883"))
        self.variant = os.getenv("DREAM_VARIANT", "b0").strip().lower()
        if self.variant not in VARIANTS:
            raise ValueError(f"DREAM_VARIANT must be one of {VARIANTS}")
        # Longest time a sent command may take to drain from the controller queue.
        self.exec_timeout = float(os.getenv("EXEC_TIMEOUT_SECONDS", "60"))
        # The arm needs a few seconds after a motion (notably sensor_home) before the next one.
        self.settle_seconds = float(os.getenv("SETTLE_SECONDS", "3"))
        self.settle_until = 0.0
        self.prefix = f"dream/v1/sites/{self.site}/devices/{self.device}"
        self.topic_command = f"{self.prefix}/commands"
        self.topic_ack = f"{self.prefix}/acks"
        self.topic_state = f"{self.prefix}/state"
        self.allow_s13 = os.getenv("ALLOW_S13", "false").lower() == "true"
        self.bounds = {
            "x": (float(os.getenv("X_MIN", "-100")), float(os.getenv("X_MAX", "100"))),
            "y": (float(os.getenv("Y_MIN", "150")), float(os.getenv("Y_MAX", "250"))),
            "z": (float(os.getenv("Z_MIN", "0")), float(os.getenv("Z_MAX", "120"))),
        }
        self.clock = clock
        self.queue_count = None
        self.last_line = None
        self.last_error = None
        self.stop_event = threading.Event()
        self.lock = threading.RLock()
        # The one command allowed to execute at a time (makes queue evidence attributable).
        self.executing = None

        db_path = db_path or os.getenv("COMMAND_DB", "/data/commands.db")
        if db_path != ":memory:":
            os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.execute("PRAGMA synchronous=FULL")  # every commit is fsync'd
        self.db.execute("CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, status TEXT, updated TEXT)")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS journal (command_id TEXT PRIMARY KEY, job_id TEXT, action TEXT,"
            " state TEXT, ack TEXT, basis_version TEXT, expires_at TEXT, updated TEXT)"
        )
        # Append-only record of every byte sequence sent to the controller, in
        # every variant: the ground truth for duplicate physical actions (S2).
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS actions (id INTEGER PRIMARY KEY AUTOINCREMENT, command_id TEXT,"
            " wire TEXT, variant TEXT, t_send_start REAL, t_send_end REAL, error TEXT)"
        )
        self.db.commit()

        if robot is None and not self.robot_host:
            raise KeyError("ROBOT_HOST is required")
        self.robot = robot or FreenoveClient(self.robot_host, self.robot_port, self.on_robot_line, self.on_robot_state)
        if mqtt_client is not None:
            self.mqtt = mqtt_client
        else:
            self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"robot-adapter-{self.device}")
            user = os.getenv("MQTT_USERNAME")
            if user:
                self.mqtt.username_pw_set(user, os.getenv("MQTT_PASSWORD"))
            self.mqtt.on_connect = self.on_mqtt_connect
            self.mqtt.on_message = self.on_mqtt_message
        if self.variant != "b0":
            self.recover_after_restart()

    # ------------------------------------------------------------------ output
    def publish(self, topic, payload, retain=False):
        payload.setdefault("schema_version", "1.0")
        payload.setdefault("site_id", self.site)
        payload.setdefault("gateway", "robotarm")
        payload.setdefault("device_id", self.device)
        payload.setdefault("device_type", "freenove-arm")
        payload.setdefault("timestamp", now())
        self.mqtt.publish(topic, json.dumps(payload, separators=(",", ":")), qos=1, retain=retain)
        return payload

    def ack(self, command_id, job_id, status, **extra):
        """B0 acknowledgment (unchanged)."""
        body = {"command_id": command_id, "job_id": job_id, "status": status, **extra}
        self.publish(self.topic_ack, body)
        self.db.execute("INSERT OR REPLACE INTO commands VALUES (?,?,?)", (command_id, status, now()))
        self.db.commit()

    # ----------------------------------------------------------------- journal
    def journal_get(self, command_id):
        row = self.db.execute(
            "SELECT command_id, job_id, action, state, ack FROM journal WHERE command_id=?", (command_id,)
        ).fetchone()
        if not row:
            return None
        return {"command_id": row[0], "job_id": row[1], "action": row[2], "state": row[3],
                "ack": json.loads(row[4]) if row[4] else None}

    def journal_put(self, cmd, state, ack=None):
        self.db.execute(
            "INSERT INTO journal VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(command_id) DO UPDATE SET"
            " state=excluded.state, ack=excluded.ack, updated=excluded.updated",
            (cmd["command_id"], cmd.get("job_id", ""), cmd.get("action", ""), state,
             json.dumps(ack, separators=(",", ":")) if ack else None,
             str(cmd.get("basis_version", "")), str(cmd.get("expires_at", "")), now()),
        )
        self.db.commit()  # fsync'd (synchronous=FULL) before any device action

    def emit(self, cmd, status, terminal, **extra):
        """Publish an acknowledgment for the full variants and journal it."""
        body = {"command_id": cmd["command_id"], "job_id": cmd.get("job_id", ""), "status": status,
                "terminal": terminal, "variant": self.variant, **extra}
        body = self.publish(self.topic_ack, body)
        if terminal:
            self.journal_put(cmd, status, body)
        return body

    def recover_after_restart(self):
        """M4: a command journaled as executing may or may not have moved the arm."""
        rows = self.db.execute("SELECT command_id, job_id, action, state FROM journal WHERE state IN ('accepted','executing')").fetchall()
        for command_id, job_id, action, state in rows:
            cmd = {"command_id": command_id, "job_id": job_id, "action": action}
            if state == "executing":
                self.emit(cmd, "unknown", True, reason="adapter_restart_during_execution")
            else:  # accepted but never sent: the arm was not commanded
                self.emit(cmd, "failed", True, reason="adapter_restart_before_execution")

    def send_logged(self, command_id, wire):
        """Send to the controller and record the attempt, whatever the variant."""
        start = time.time()
        error = None
        try:
            self.robot.send(wire)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            self.db.execute("INSERT INTO actions(command_id,wire,variant,t_send_start,t_send_end,error) VALUES (?,?,?,?,?,?)",
                            (command_id, wire, self.variant, start, time.time(), error))
            self.db.commit()

    # ----------------------------------------------------------------- input
    def on_mqtt_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            client.subscribe(self.topic_command, qos=1)
            self.publish_state()

    def on_mqtt_message(self, client, userdata, message):
        if self.variant == "b0":
            return self.handle_b0(message.payload)
        return self.handle(message.payload)

    def handle_b0(self, raw):
        try:
            obj = json.loads(raw.decode("utf-8"))
            command_id = str(obj["command_id"])
            job_id = str(obj.get("job_id", ""))
            action = str(obj["action"])
            params = obj.get("parameters") or {}
            prior = self.db.execute("SELECT status FROM commands WHERE command_id=?", (command_id,)).fetchone()
            if prior:
                self.publish(self.topic_ack, {"command_id": command_id, "job_id": job_id, "status": "duplicate_ignored", "previous_status": prior[0]})
                return
            self.ack(command_id, job_id, "received")
            wire = self.translate(action, params)
            self.ack(command_id, job_id, "validated", freenove_command=wire,)
            self.send_logged(command_id, wire)
            self.ack(command_id, job_id, "sent", completion_semantics="server_queue_only",)
        except Exception as exc:
            cid = locals().get("command_id", "unknown")
            jid = locals().get("job_id", "")
            self.ack(cid, jid, "rejected", reason=str(exc))

    def handle(self, raw):
        try:
            obj = json.loads(raw.decode("utf-8"))
            cmd = {"command_id": str(obj["command_id"]), "job_id": str(obj.get("job_id", "")),
                   "action": str(obj["action"]), "parameters": obj.get("parameters") or {},
                   "basis_version": obj.get("basis_version", ""), "expires_at": obj.get("expires_at", "")}
        except Exception as exc:
            return self.publish(self.topic_ack, {"command_id": "unknown", "status": "rejected",
                                                 "terminal": True, "reason": f"malformed command: {exc}"})
        with self.lock:
            prior = self.journal_get(cmd["command_id"])
            if prior and self.variant != "no_idem":
                # M3: never act twice; re-report the first outcome.
                if prior["ack"]:
                    replay = dict(prior["ack"])
                    replay["duplicate"] = True
                    return self.publish(self.topic_ack, replay)
                return self.emit(cmd, prior["state"], False, duplicate=True)

            if self.variant != "no_expiry":
                expires = parse_time(cmd["expires_at"])
                if expires is not None and self.clock() > expires:  # M2
                    return self.emit(cmd, "expired", True, reason="ttl_passed_before_execution")
                busy = self.precondition_failure()  # M1
                if busy:
                    return self.emit(cmd, "rejected", True, reason=f"precondition: {busy}")

            self.journal_put(cmd, "accepted")
            try:
                wire = self.translate(cmd["action"], cmd["parameters"])
            except Exception as exc:
                return self.emit(cmd, "rejected", True, reason=str(exc))
            barrier = cmd["action"] in QUEUED_ACTIONS
            sent_wire = f"{wire}\r\n{BARRIER}" if barrier else wire
            self.journal_put(cmd, "executing")  # fsync'd before the arm is commanded
            try:
                self.send_logged(cmd["command_id"], sent_wire)
            except ConnectionError as exc:  # raised before any byte left: arm not commanded
                return self.emit(cmd, "failed", True, reason=f"send_failed: {exc}")
            except Exception as exc:  # bytes may have left: outcome cannot be known
                return self.emit(cmd, "unknown", True, reason=f"send_error: {exc}")
            if not barrier:
                # S8 (motor enable/relax) runs inside the server's receive thread and is never
                # queued or answered: there is no completion evidence to wait for (S5).
                self.journal_put(cmd, "sent_unverifiable")
                return self.emit(cmd, "unknown", True, freenove_command=wire,
                                 reason="no_controller_feedback_for_immediate_command")
            self.executing = {"cmd": cmd, "sent_at": self.clock(), "seen_busy": False, "wire": wire}
            self.emit(cmd, "sent", False, freenove_command=wire, barrier=BARRIER,
                      completion_semantics="barrier_queue_drain")

    def precondition_failure(self):
        if not self.robot.connected:
            return "controller_disconnected"
        if self.executing is not None:
            return "another_command_executing"
        if self.clock() < self.settle_until:
            return f"controller_settling({self.settle_until - self.clock():.1f}s)"
        if self.queue_count not in (None, 0):
            return f"controller_queue_nonempty({self.queue_count})"
        return None

    # --------------------------------------------------------- completion (d)
    def check_completion(self):
        """Decision (d): SUCCEEDED when the controller queue rises and drains back to 0."""
        with self.lock:
            ex = self.executing
            if ex is None:
                return
            if self.queue_count is not None and self.queue_count > 0:
                ex["seen_busy"] = True
            elif ex["seen_busy"] and self.queue_count == 0:
                self.executing = None
                self.settle_until = self.clock() + self.settle_seconds
                self.emit(ex["cmd"], "succeeded", True, evidence="barrier_queue_drained",
                          execution_seconds=round(self.clock() - ex["sent_at"], 3))
            elif self.clock() - ex["sent_at"] > self.exec_timeout:
                self.executing = None
                self.emit(ex["cmd"], "unknown", True, reason="no_queue_drain_evidence_within_timeout")

    def translate(self, action, p):
        if action == "motor_enable": return "S8 E0"
        if action == "motor_relax": return "S8 E1"
        if action == "sensor_home": return "S10 F1"
        if action == "move_xyz":
            vals = {k: float(p[k]) for k in ("x", "y", "z")}
            for axis, value in vals.items():
                low, high = self.bounds[axis]
                if not low <= value <= high:
                    raise ValueError(f"{axis}={value} outside configured range [{low},{high}]")
            return format_move(vals["x"], vals["y"], vals["z"])
        if action == "set_servo":
            index, angle = int(p["index"]), int(p["angle"])
            if index not in range(5): raise ValueError("servo index must be 0..4")
            if not 0 <= angle <= 180: raise ValueError("servo angle must be 0..180")
            return format_servo(index, angle)
        if action == "emergency_stop":
            if not self.allow_s13: raise ValueError("S13 is disabled; it terminates the Freenove server")
            return "S13 N1"
        raise ValueError(f"unsupported action: {action}")

    def on_robot_line(self, line):
        self.last_line = line
        match = re.fullmatch(r"S12\s+K(-?\d+)", line)
        if match:
            changed = self.queue_count != int(match.group(1))
            self.queue_count = int(match.group(1))
            if self.variant != "b0":
                self.check_completion()
            if changed:  # feedback arrives every 100 ms; publish state on change only
                self.publish_state()
            return
        if self.variant != "b0" and SAFETY_REPLY.fullmatch(line.strip()):
            with self.lock:
                ex = self.executing
                if ex is not None and not ex["seen_busy"]:
                    # The server refused the command before it reached the motion queue.
                    self.executing = None
                    self.emit(ex["cmd"], "rejected", True, reason=f"controller_safety_check: {line.strip()}")
        self.publish_state()

    def on_robot_state(self, connected, error=None):
        self.last_error = error
        if not connected and self.variant != "b0":
            with self.lock:
                ex, self.executing = self.executing, None
                if ex is not None:
                    self.emit(ex["cmd"], "unknown", True, reason=f"controller_disconnected_during_execution: {error}")
            self.queue_count = None
        self.publish_state()

    def publish_state(self):
        self.publish(self.topic_state, {
            "connected": self.robot.connected,
            "server": f"{self.robot_host}:{self.robot_port}",
            "queue_count": self.queue_count,
            "executing_command_id": self.executing["cmd"]["command_id"] if self.executing else None,
            "last_server_message": self.last_line,
            "last_error": self.last_error,
            "home_position": {"x": 0.0, "y": 200.0, "z": 45.0},
        }, retain=True)

    def run(self):
        self.mqtt.connect(self.mqtt_host, self.mqtt_port, keepalive=30)
        self.mqtt.loop_start()
        self.robot.start()
        ticks = 0
        while not self.stop_event.wait(1):
            ticks += 1
            if self.variant != "b0":
                self.check_completion()  # enforces the execution timeout
            if ticks % 5 == 0:
                self.publish_state()
        self.robot.stop()
        self.mqtt.loop_stop()
        self.mqtt.disconnect()


if __name__ == "__main__":
    adapter = Adapter()
    signal.signal(signal.SIGTERM, lambda *_: adapter.stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: adapter.stop_event.set())
    adapter.run()
