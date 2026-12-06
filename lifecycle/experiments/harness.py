#!/usr/bin/env python3
"""DREAM IoT-J experiment harness (runs on MasterNode, Python 3 stdlib only).

One block = one experiment x variant x device x fault level, N trials.
Every trial appends one JSON line to data/<block_id>.jsonl; block start/end
(with NTP offsets of every host) go to data/blocks.jsonl. Nothing is
summarised here: analysis.py computes every number from these files.

Examples
  ./harness.py check                                   # reachability + clocks
  ./harness.py note "restarted dream-printer-mapper"   # timestamped operator note
  ./harness.py block E1 --variant b0   --device printer --trials 30
  ./harness.py block E1 --variant full --device robot  --trials 30 --event-ack
  ./harness.py block E2 --variant full --device printer --fault delay:1000 --trials 30
  ./harness.py block E3 --variant full --device robot --dup-point during --dup-method mqtt --trials 20
  ./harness.py block E4 --variant b0   --device printer --hold 45 --trials 20
  ./harness.py block E5 --variant full --device robot --hold 30 --when after --trials 15

The variant flag only LABELS the block; set DREAM_VARIANT on the components
first (DEPLOY.md step 2). `check` prints what the Job Manager reports.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

TERMINAL_STATES = {"COMPLETED", "FAILED", "CANCELLED", "EXPIRED", "UNKNOWN"}
HARNESS_VERSION = "0.2.0"
DEVICE_ROLES = {"printer": "printer", "robot": "robot"}
DEFAULT_ACTION = {"printer": "status_refresh", "robot": "sensor_home"}
# Robot trials alternate between two real motions so every trial moves the arm and the
# block ends where it started: sensor_home (arm goes upright) then the Web Order App's
# "Move to Demo Home" (back to X0 Y200 Z45). Repeating sensor_home from upright would make
# later trials start in the end position of the previous one.
ROBOT_CYCLE = [("sensor_home", {}), ("move_xyz", {"x": 0, "y": 200, "z": 45})]


def now():
    return time.time()


class Env:
    """Everything that touches the lab: HTTP to the Job Manager, ssh, kubectl."""

    def __init__(self, config):
        self.cfg = config
        self.jm = config["job_manager_url"].rstrip("/")

    # -- processes
    def run(self, cmd, timeout=60, check=True):
        proc = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        if check and proc.returncode != 0:
            raise RuntimeError(f"command failed ({proc.returncode}): {cmd}\n{proc.stderr.strip()}")
        return proc.stdout

    def ssh(self, role, remote, timeout=60, check=True):
        target = self.cfg["hosts"][role]["ssh"]
        if target == "local":
            return self.run(remote, timeout, check)
        return self.run(f"ssh -o BatchMode=yes -o ConnectTimeout=5 {target} {shlex.quote(remote)}", timeout, check)

    def ssh_bytes(self, role, remote, timeout=60):
        """Like ssh(), but returns raw stdout bytes (for copying a binary file)."""
        target = self.cfg["hosts"][role]["ssh"]
        cmd = remote if target == "local" else \
            f"ssh -o BatchMode=yes -o ConnectTimeout=5 {target} {shlex.quote(remote)}"
        proc = subprocess.run(cmd, shell=True, capture_output=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"command failed ({proc.returncode}): {cmd}\n{proc.stderr.decode(errors='replace').strip()}")
        return proc.stdout

    # -- Job Manager API
    def http(self, method, path, body=None, timeout=15):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.jm + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"null")
            except ValueError:
                return exc.code, None

    # -- kubectl
    def kubectl(self, args, stdin=None, timeout=30):
        proc = subprocess.run(f"kubectl {args}", shell=True, input=stdin, capture_output=True,
                              text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(f"kubectl {args}: {proc.stderr.strip()}")
        return proc.stdout


# ---------------------------------------------------------------- lab actions
def clock_snapshot(env):
    out = []
    for role, host in env.cfg["hosts"].items():
        try:
            line = env.ssh(role, f"bash {env.cfg['remote_clock_script']}", timeout=15)
            entry = json.loads(line.strip().splitlines()[-1])
        except Exception as exc:  # record the failure; a block without clocks is flagged in analysis
            entry = {"host": host["ssh"], "error": str(exc)[:200]}
        entry["role"] = role
        out.append(entry)
    return out


MAX_CLOCK_OFFSET_S = 0.05


def clock_problems(clocks, max_offset=MAX_CLOCK_OFFSET_S):
    """Reasons a block must not start: unreachable host, NTP not synchronized, or offset too big.
    The Pis have no hardware clock, so right after a boot they can be minutes off."""
    problems = []
    for c in clocks:
        name = c.get("role") or c.get("host")
        if "error" in c:
            problems.append(f"{name}: clock unreadable ({c['error'][:80]})")
            continue
        if c.get("synchronized") != "yes":
            problems.append(f"{name}: NTP synchronized={c.get('synchronized')!r}")
        off = c.get("ntp_offset_s")
        if off is None:
            problems.append(f"{name}: no NTP offset reported")
        elif abs(off) > max_offset:
            problems.append(f"{name}: offset {off:+.3f}s exceeds {max_offset}s")
    return problems


def write_note(output_dir, text, t=None):
    """Timestamped operator note (manual restart, someone touched the arm, ...)."""
    os.makedirs(output_dir, exist_ok=True)
    entry = {"event": "note", "t": t if t is not None else now(), "text": text}
    with open(os.path.join(output_dir, "notes.jsonl"), "a") as fh:
        fh.write(json.dumps(entry) + "\n")
    return entry


def device_id(env, device):
    return env.cfg["hosts"][device]["device_id"]


def wait_eligible(env, device, timeout):
    start = now()
    last = None
    while now() - start < timeout:
        status, body = env.http("GET", f"/api/v1/devices/{device_id(env, device)}")
        last = body
        if status == 200 and body and (body.get("readiness") or {}).get("eligible"):
            return True, round(now() - start, 3), body["readiness"]
        time.sleep(1)
    return False, round(now() - start, 3), (last or {}).get("readiness") if isinstance(last, dict) else None


def submit(env, device, action, parameters, sla_class):
    record = {"t_submit": now()}
    status, job = env.http("POST", "/api/v1/jobs", {
        "device_id": device_id(env, device), "action": action, "parameters": parameters,
        "sla_class": sla_class, "idempotency_key": f"exp-{uuid.uuid4()}",
    })
    record["create_http"] = status
    if status not in (200, 201):
        record["error"] = job
        return record, None
    record["t_create_return"] = now()
    # The robot reports every 10 s against a 15 s freshness limit, so a dispatch can land
    # in a brief twin_stale window and be refused (409) without anything being sent.
    # Retry those refusals after the device is eligible again; every attempt is recorded.
    record["dispatch_attempts"] = []
    for attempt in range(1, env.cfg.get("dispatch_retries", 3) + 2):
        status, body = env.http("POST", f"/api/v1/jobs/{job['id']}/dispatch")
        record["dispatch_attempts"].append({"t": now(), "http": status,
                                            "body": body if status != 200 else None})
        # Only "device is not eligible" leaves the job QUEUED and is worth retrying;
        # an SLA or policy rejection has already failed the job.
        retryable = status == 409 and isinstance(body, dict) and body.get("error") == "device is not eligible"
        if not retryable or attempt > env.cfg.get("dispatch_retries", 3):
            break
        wait_eligible(env, device, env.cfg.get("eligibility_timeout_s", 30))
    record["t_dispatch_return"] = now()
    record["dispatch_http"] = status
    if status != 200:
        record["error"] = body
    return record, job


def wait_terminal(env, job_id, timeout):
    start = now()
    job = None
    while now() - start < timeout:
        status, job = env.http("GET", f"/api/v1/jobs/{job_id}")
        if status == 200 and job and job.get("state") in TERMINAL_STATES:
            return job, round(now() - start, 3), False
        time.sleep(0.5)
    return job, round(now() - start, 3), True


def fault(env, device, *args):
    line = env.ssh(device, f"bash {env.cfg['remote_fault_script']} {' '.join(map(str, args))}", timeout=30)
    try:
        return json.loads(line.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"raw": line[-300:]}


def edge_actions(env, device, command_id):
    """Physical-action log entries for one command (ground truth for S2).

    The logs are root-owned (mode 0600), so they are read with `sudo cat <fixed path>`
    and filtered here: the sudoers rule can then name the exact file instead of
    granting grep or python3, which would allow reading anything as root."""
    if device == "printer":
        # check=True: a missing or unreadable log must surface as edge_actions_error,
        # never as "zero physical actions" (that would fake an S2 pass).
        out = env.ssh(device, f"sudo /usr/bin/cat {env.cfg['printer_actions_log']}")
        rows = []
        for line in out.splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("command_id") == command_id:
                rows.append(row)
        return rows
    import sqlite3
    blob = env.ssh_bytes(device, f"sudo /usr/bin/cat {env.cfg['robot_adapter_db']}")
    with tempfile.NamedTemporaryFile(suffix=".db") as tmp:
        tmp.write(blob)
        tmp.flush()
        con = sqlite3.connect(f"file:{tmp.name}?mode=ro", uri=True)
        try:
            cols = ["command_id", "wire", "variant", "t_send_start", "t_send_end", "error"]
            rows = con.execute("select " + ",".join(cols) + " from actions where command_id=?",
                               (command_id,)).fetchall()
        finally:
            con.close()
    return [dict(zip(cols, r)) for r in rows]


def rewrite_desired(env, device, envelope):
    """F5 via the twin: desired -> NONE -> the same command again."""
    name, ns = device_id(env, device), env.cfg["device_namespace"]
    for value in ("NONE", envelope):
        obj = json.loads(env.kubectl(f"-n {ns} get devices.devices.kubeedge.io {name} -o json"))
        for prop in obj["spec"]["properties"]:
            if prop.get("name") == "requestedAction":
                prop["desired"] = {"value": value}
        env.kubectl(f"-n {ns} replace -f -", stdin=json.dumps(obj))
        time.sleep(1.0)
    return {"method": "rewrite", "t": now()}


def mqtt_replay(env, envelope):
    """F5 directly on the robot's local broker (QoS 1 redelivery analogue)."""
    topic = env.cfg["robot_command_topic"]
    acks = env.cfg.get("robot_ack_topic", topic.rsplit("/", 1)[0] + "/acks")
    try:
        command_id = json.loads(envelope).get("command_id", "")
    except ValueError:
        command_id = ""
    # Subscribe to the ack topic first, then replay, so the adapter's answer to the
    # duplicate (replayed outcome with "duplicate": true) is captured as evidence of receipt.
    remote = (f"timeout 8 mosquitto_sub -h 127.0.0.1 -t {shlex.quote(acks)} > /tmp/dream-dup-acks.txt 2>&1 & "
              f"sleep 0.5; mosquitto_pub -h 127.0.0.1 -q 1 -t {shlex.quote(topic)} -m {shlex.quote(envelope)}; "
              f"wait; cat /tmp/dream-dup-acks.txt")
    out = env.ssh("robot", remote, timeout=20, check=False)
    replies = [line for line in out.splitlines() if command_id and command_id in line]
    return {"method": "mqtt", "t": now(), "replies": replies[:5],
            "received": any('"duplicate": true' in r or '"duplicate":true' in r for r in replies)}


def restart_component(env, device):
    """F4: restart the edge component that executes commands."""
    t = now()
    if device == "printer":
        env.ssh("printer", f"sudo systemctl restart {env.cfg['printer_mapper_service']}")
        return {"target": "printer-mapper", "t": t}
    env.kubectl(f"-n {env.cfg['robot_adapter_namespace']} delete pod -l {env.cfg['robot_adapter_selector']} --wait=false")
    return {"target": "robot-adapter", "t": t}


# ---------------------------------------------------------------- one trial
def run_trial(env, args, block_id, index):
    device = args.device
    action = args.action or DEFAULT_ACTION[device]
    params = json.loads(args.parameters) if args.parameters else {}
    if device == "robot" and not args.action:
        # Advance only past trials that were dispatched: a refused trial did not move the
        # arm, so the next trial repeats the same motion and every trial is a real movement.
        step = getattr(args, "_robot_step", 0)
        action, cycle_params = ROBOT_CYCLE[step % len(ROBOT_CYCLE)]
        params = {**cycle_params, **params}
    # The policy service (default DENY) only allows physical actions that carry the same
    # explicit confirmation the Web Order App sends; without it every dispatch is 403.
    if device == "robot":
        params.setdefault("confirmPhysicalMotion", True)
    if action == "print_file":
        params.setdefault("confirmPhysicalStart", True)
    rec = {"block_id": block_id, "exp": args.exp, "variant": args.variant, "event_ack": args.event_ack,
           "device": device, "device_id": device_id(env, device), "action": action, "trial": index,
           "harness_version": HARNESS_VERSION, "faults": [], "injections": []}

    ok, wait_s, readiness = wait_eligible(env, device, env.cfg["eligibility_timeout_s"])
    rec.update(eligible_before=ok, eligibility_wait_s=wait_s, readiness_before=readiness)
    if not ok:
        rec["outcome"] = "SKIPPED_NOT_ELIGIBLE"
        return rec

    held = args.exp == "E4" or (args.exp == "E5" and args.when == "before")
    try:
        if held:
            rec["faults"].append(fault(env, device, "partition-on"))
        sub, job = submit(env, device, action, params, args.sla_class)
        rec["submit"] = sub
        if job is None or sub.get("dispatch_http") != 200:
            rec["outcome"] = "DISPATCH_REFUSED"
            if job:
                rec["job"] = env.http("GET", f"/api/v1/jobs/{job['id']}")[1]
            return rec
        if args.exp == "E5" and args.when == "after":
            time.sleep(args.after_delay)
            rec["faults"].append(fault(env, device, "partition-on"))
        if args.exp in ("E4", "E5"):
            time.sleep(args.hold)
            rec["faults"].append(fault(env, device, "partition-off"))
    finally:
        if held or args.exp == "E5":
            fault(env, device, "partition-off")  # idempotent safety net

    if args.exp == "E3":
        envelope = env.http("GET", f"/api/v1/jobs/{job['id']}")[1].get("envelope_b64")
        dup = (lambda: mqtt_replay(env, envelope)) if args.dup_method == "mqtt" else \
              (lambda: rewrite_desired(env, device, envelope))
        if args.dup_point == "concurrent":
            rec["injections"].append(dup())
        elif args.dup_point == "during":
            time.sleep(1.0)
            rec["injections"].append(dup())
        elif args.dup_point == "after_restart" and device != "robot":
            time.sleep(1.0)
            rec["injections"].append(restart_component(env, device))
            time.sleep(args.restart_settle)
            rec["injections"].append(dup())

    # E4/E5 jobs can sit in AWAITING_RECONCILE for up to the Job Manager's reconcile window;
    # wait past it so the next trial never starts while this job's command is still pending.
    timeout = env.cfg.get("fault_terminal_timeout_s", 720) if args.exp in ("E4", "E5") \
        else env.cfg["terminal_timeout_s"]
    final, waited, timed_out = wait_terminal(env, job["id"], timeout)
    if args.exp == "E3" and args.dup_point == "after_restart" and device == "robot":
        # The robot adapter must not be killed mid-motion (that tests F4 during execution,
        # which ends UNKNOWN by design). Here: complete, restart the adapter, then duplicate,
        # so the journal replay after a restart is what is measured.
        time.sleep(env.cfg.get("robot_settle_s", 4))
        rec["injections"].append(restart_component(env, device))
        time.sleep(args.restart_settle)
        rec["injections"].append(dup())
        time.sleep(15)
        final = env.http("GET", f"/api/v1/jobs/{job['id']}")[1]
    if args.exp == "E3" and args.dup_point == "after_success":
        # Let the robot's post-motion settle window pass, so a duplicate is judged by the
        # idempotency mechanism (or its absence in no_idem), not refused for settling.
        if device == "robot":
            time.sleep(env.cfg.get("robot_settle_s", 4))
        rec["injections"].append(dup())
        time.sleep(15)
        final = env.http("GET", f"/api/v1/jobs/{job['id']}")[1]

    rec.update(job=final, wait_terminal_s=waited, harness_timed_out=timed_out,
               outcome=(final or {}).get("state"), t_observed_terminal=now())
    try:
        rec["edge_actions"] = edge_actions(env, device, job["command_id"])
    except Exception as exc:
        rec["edge_actions_error"] = str(exc)[:300]
    return rec


# ---------------------------------------------------------------- block
def run_block(env, args):
    os.makedirs(env.cfg["output_dir"], exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    level = args.fault or (f"hold{args.hold}{args.when or ''}" if args.exp in ("E4", "E5") else
                           f"{args.dup_point}-{args.dup_method}" if args.exp == "E3" else "none")
    block_id = f"{stamp}-{args.exp}-{args.variant}{'+E' if args.event_ack else ''}-{args.device}-{level}"
    status, health = env.http("GET", "/healthz")
    reported = (health or {}).get("variant", "b0")
    if reported != args.variant and not args.force:
        sys.exit(f"Job Manager reports variant {reported!r}, block says {args.variant!r}. "
                 "Set DREAM_VARIANT on all components first, or pass --force.")
    clocks = clock_snapshot(env)
    # Only hosts whose timestamps enter this block's measurements gate it: the
    # other edge device's clock does not affect a single-device block.
    other = {"printer": "robot", "robot": "printer"}[args.device]
    problems = clock_problems([c for c in clocks if c.get("role") != other])
    if problems and not args.force:
        sys.exit("Clocks not ready, block not started:\n  " + "\n  ".join(problems))
    block = {"block_id": block_id, "event": "start", "t": now(), "args": vars(args),
             "jm_health": health, "clocks": clocks, "clock_problems": problems,
             "harness_version": HARNESS_VERSION}
    args._robot_step = 0
    if args.device == "robot" and not args.action and args.trials % len(ROBOT_CYCLE):
        sys.exit(f"Robot blocks alternate {len(ROBOT_CYCLE)} motions; use an even --trials "
                 "so the arm ends at demo home.")
    blocks_path = os.path.join(env.cfg["output_dir"], "blocks.jsonl")
    trials_path = os.path.join(env.cfg["output_dir"], f"{block_id}.jsonl")
    with open(blocks_path, "a") as fh:
        fh.write(json.dumps(block) + "\n")
    print(f"block {block_id} -> {trials_path}")
    try:
        if args.exp == "E2" and args.fault:
            kind, value = args.fault.split(":", 1)
            block["fault_on"] = fault(env, args.device, kind, *value.split(","))
        for i in range(1, args.trials + 1):
            rec = run_trial(env, args, block_id, i)
            if rec.get("outcome") not in ("DISPATCH_REFUSED", "SKIPPED_NOT_ELIGIBLE"):
                args._robot_step = getattr(args, "_robot_step", 0) + 1
            with open(trials_path, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
            print(f"  trial {i:3d}: {rec.get('outcome')}  actions={len(rec.get('edge_actions', []))}"
                  f"  wait={rec.get('wait_terminal_s')}s", flush=True)
            time.sleep(env.cfg["pause_between_trials_s"])
            if args.exp in ("E4", "E5"):
                # After a partition the telemetry agent's RTT/jitter/loss window still contains
                # the outage, and SLA admission rejects the next request on it. Let the window
                # refill with clean samples so the next trial is not refused for our own fault.
                time.sleep(env.cfg.get("post_partition_settle_s", 60))
    finally:
        if args.exp in ("E2", "E4", "E5"):
            block["fault_clear"] = fault(env, args.device, "clear")
        end = {"block_id": block_id, "event": "end", "t": now(), "clocks": clock_snapshot(env),
               "fault_on": block.get("fault_on"), "fault_clear": block.get("fault_clear")}
        with open(blocks_path, "a") as fh:
            fh.write(json.dumps(end) + "\n")


def check(env):
    print("Job Manager:", env.http("GET", "/healthz"))
    for device in ("printer", "robot"):
        status, body = env.http("GET", f"/api/v1/devices/{device_id(env, device)}")
        print(f"{device}: HTTP {status} eligible={((body or {}).get('readiness') or {}).get('eligible')}")
        print(f"  fault script: {env.ssh(device, 'bash ' + env.cfg['remote_fault_script'] + ' status', check=False).strip()[:200]}")
    clocks = clock_snapshot(env)
    for entry in clocks:
        print("clock:", entry)
    problems = clock_problems(clocks)
    print("clocks:", "OK" if not problems else "NOT READY\n  " + "\n  ".join(problems))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="config.json")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    n = sub.add_parser("note", help="log a timestamped operator note to notes.jsonl")
    n.add_argument("text", nargs="+")
    b = sub.add_parser("block")
    b.add_argument("exp", choices=["E1", "E2", "E3", "E4", "E5"])
    b.add_argument("--variant", required=True, choices=["b0", "full", "no_expiry", "no_idem"])
    b.add_argument("--event-ack", action="store_true", help="label: mappers run with DREAM_EVENT_ACK=1")
    b.add_argument("--device", required=True, choices=["printer", "robot"])
    b.add_argument("--action")
    b.add_argument("--parameters", help="JSON object")
    b.add_argument("--sla-class", default="validation")
    b.add_argument("--trials", type=int, default=30)
    b.add_argument("--fault", help="E2: delay:<ms>[,<jitter>] or loss:<pct>")
    b.add_argument("--hold", type=float, default=30, help="E4/E5: partition length, seconds")
    b.add_argument("--when", choices=["before", "after"], default="before", help="E5: partition before or after dispatch")
    b.add_argument("--after-delay", type=float, default=1.0, help="E5 after: seconds between dispatch and partition")
    b.add_argument("--dup-point", choices=["concurrent", "during", "after_success", "after_restart"], default="during")
    b.add_argument("--dup-method", choices=["mqtt", "rewrite"], default="rewrite")
    b.add_argument("--restart-settle", type=float, default=10.0)
    b.add_argument("--force", action="store_true", help="run even if the JM variant differs")
    args = p.parse_args()
    with open(args.config) as fh:
        cfg = json.load(fh)
    if args.cmd == "note":
        print(write_note(cfg["output_dir"], " ".join(args.text)))
        return
    env = Env(cfg)
    if args.cmd == "check":
        return check(env)
    if args.exp == "E3" and args.dup_method == "mqtt" and args.device != "robot":
        sys.exit("--dup-method mqtt is robot-only")
    run_block(env, args)


if __name__ == "__main__":
    main()
