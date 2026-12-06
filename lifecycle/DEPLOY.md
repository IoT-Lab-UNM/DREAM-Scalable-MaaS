# DREAM IoT-J lifecycle changes: build and deploy (Nov 16)

Everything is behind one switch, `DREAM_VARIANT`, so B0 (the current system) still
runs from the same images. Default is `b0`: deploying these images without setting
the variable changes nothing.

| `DREAM_VARIANT` | Meaning |
| --- | --- |
| `b0` | Current behaviour, byte-identical command envelope |
| `full` | M1-M5: precondition, expiry, crash-safe journal, UNKNOWN, reconciliation |
| `no_expiry` | `full` without M1/M2 (ablation) |
| `no_idem` | `full` without M3 duplicate suppression (ablation) |

`DREAM_EVENT_ACK=1` on a mapper adds M6 (push `commandAck` the moment a terminal
outcome is journaled). Set the SAME `DREAM_VARIANT` on all four components.

## Files changed

| Component | Files | Tests run here |
| --- | --- | --- |
| Job Manager (Python) | `core.py`, `store.py`, `app.py`, new `lifecycle.py` | 30 pass |
| Robot adapter (Python) | `app/adapter.py` | 15 new + protocol pass |
| Printer mapper (Go) | `driver/driver.go`, `driver/devicetype.go`, new `driver/variant.go`, `device/device.go`, `device/devicetwin.go` | 16 pass (driver package) |
| Robot mapper (Go) | `driver/driver.go`, `driver/devicetype.go`, `device/device.go`, `device/devicetwin.go` | 10 pass (driver package) |

Go `driver` packages were compiled and tested against stubs of mapper-framework,
paho and klog (no network here). The `device/` change (5 lines each) was only
syntax-checked: build both mappers on the Pis before anything else.

## Step 0 - verify the one hardware assumption (10 min, do this first)

Robot completion uses the Freenove server's `S12 K<n>` queue lines: success =
the queue rises above 0 after `sent`, then returns to 0. Check the server
really emits them on enqueue AND dequeue:

```bash
# on robotarm, adapter running as today (b0)
kubectl -n kubeedge logs deploy/robot-adapter -f | grep -E 'S12|queue'   # or watch the state topic:
mosquitto_sub -h 127.0.0.1 -t 'dream/v1/sites/unm-lab/devices/freenove-arm-01/state' -v
# trigger one sensor_home from the console, watch queue_count go 0 -> 1 -> 0
```

If queue_count never rises (or never returns to 0), stop and tell me: every
robot command would end UNKNOWN after 60 s, and we switch to option (a).

## Step 1 - build

```bash
# printer Pi: copy driver/ and device/ over ~/dreamprinter, then
cd ~/dreamprinter && go test ./driver/ && make build   # same as your v0.1.0 build
# robot Pi: same for ~/dreamdevice
cd ~/dreamdevice && go test ./driver/ && make build
# robot adapter image (any amd64/arm64 builder as before)
docker build -t henok28/dream-robot-adapter:0.2.0 robot-adapter/ && docker push henok28/dream-robot-adapter:0.2.0
# job manager
docker build -t henok28/dream-job-manager:0.2.0 job_manager/ && docker push henok28/dream-job-manager:0.2.0
```

Rollback binaries (backed up 2026-11-16, sha256-identical to what was running): printer `~/dreamprinter/bin/dreamprinter.b0-20261116` (492f0942…42d9; NOT `dreamprinter.v0.1.0`, which is an older August build), robot `~/dreamdevice/bin/dreamdevice.b0-20261116` (a59e0163…c5d2, same as `dreamdevice.v0.1.2`).

### Images (built and pushed 2026-11-16 from the laptop)

| Image | Platform | Digest |
|---|---|---|
| henok28/dream-job-manager:0.2.0 | amd64 | sha256:ab6bd011c6eeaaceb07a8ab1c5daec1aaad40b499f446aa4461b959fd25e7388 |
| henok28/dream-job-manager:0.2.1 | amd64 | sha256:3af8e2b1e7c550f25a6b52c5d21a360cde35950e470e2391d33d365f18253c2e (adds FRESHNESS_OVERRIDES) |
| henok28/dream-job-manager:0.2.2 | amd64 | sha256:9930b503cfa032c57771998b7b9874ccda5ee0739c3aa43cedbb3c7d802324a2 (redelivery + guarded clear) |
| henok28/dream-robot-adapter:0.2.0 | linux/arm64 | sha256:7bb8cc2a9fcc3ac1696fcc4546e2912a0300ae761e8e43783ac95aa27c5a771d (superseded: no completion barrier) |
| henok28/dream-robot-adapter:0.2.1 | linux/arm64 | sha256:da7ec34a5a9fc8a4a94c4e8f8651a6592d480b3574b1fe0756913e054a967075 (index); arm64 image sha256:0aaa11d2a979e79e6cb11d48f0fb472edd16a4de4dc9481f61fae85a7a0ac063 |

Switch the running deployments with `set image` (changes only the image; does not
overwrite any other live setting the way `kubectl apply` of the repo YAML could).
Run from MasterNode after Step 0, one at a time, each approved:

```bash
kubectl -n dream-maas set image deploy/dream-job-manager \
  initialize-data-directory=henok28/dream-job-manager:0.2.0 job-manager=henok28/dream-job-manager:0.2.0
kubectl -n dream-maas rollout status deploy/dream-job-manager --timeout=120s
curl -s http://10.12.10.124:30080/healthz          # must show "variant":"b0"

kubectl -n kubeedge set image deploy/robot-adapter adapter=docker.io/henok28/dream-robot-adapter:0.2.1
kubectl -n kubeedge rollout status deploy/robot-adapter --timeout=180s
```

Rollback: the same commands with 0.1.5 / 0.1.1, or `kubectl rollout undo`.

## Step 2 - switch a variant (repeat per experiment block)

```bash
V=full   # b0 | full | no_expiry | no_idem
kubectl -n dream-maas set env deploy/dream-job-manager DREAM_VARIANT=$V
kubectl -n kubeedge  set env deploy/robot-adapter      DREAM_VARIANT=$V
# mappers are systemd services: add to their unit, then restart
sudo systemctl edit dream-printer-mapper   # [Service] Environment=DREAM_VARIANT=full DREAM_EVENT_ACK=1
sudo systemctl restart dream-printer-mapper
# same on robotarm for its mapper service
curl -s http://10.12.10.124:30080/healthz   # must show "variant":"full"
```

Clear the journals between variants so blocks never share history:
`/var/lib/dream/printer-mapper/commands.json` (printer) and the `journal` table in
`/var/lib/dream/robot-adapter/commands.db` (robot). Archive them first: they are data.

## Step 3 - smoke test (3 trials each, before any real block)

1. `status_refresh` on the printer -> job COMPLETED; ack has `"terminal":true`.
2. `sensor_home` on the robot -> job COMPLETED with `evidence=controller_queue_drained`.
3. Same `sensor_home` command ID written twice -> arm moves once.
4. A command with `expires_at` in the past -> EXPIRED, nothing moves.

## Job states added

`AWAITING_RECONCILE` (no edge outcome by expires_at + 10 s; desired value kept
so the edge can replay or expire it on reconnect), `EXPIRED`, `UNKNOWN`.
Env: `OUTCOME_GRACE_SECONDS` (10), `RECONCILE_TIMEOUT_SECONDS` (600).
Adapter: `EXEC_TIMEOUT_SECONDS` (60), `COMMAND_DB` (/data/commands.db).

## Known limits (go in the paper's threats to validity)

- Robot SUCCEEDED is controller-level evidence (queue drained), not a measured arm pose.
- Printer `print_file` SUCCEEDED means OctoPrint accepted the start; print
  completion is still read from twins, as in B0.
- `expires_at` is set by the cloud clock and checked by the edge clock: an NTP
  offset of a few ms is negligible against 30-120 s TTLs; log offsets anyway.
- Reconciliation relies on the edge re-reporting `commandAck` after reconnect
  (periodic report) and EdgeCore delivering a desired value set while offline.
  E5 tests exactly this; if it fails, that is a finding, not a bug to hide.

## Printer mapper: start after OctoPrint (one-time, printer Pi)

`deploy/systemd/wait-for-octoprint.conf` makes the mapper wait for the OctoPrint
container after a reboot. Install steps are at the top of that file. Check that the
unit has no conflicting `After=`/`Restart=` first: `systemctl cat dream-printer-mapper`.

## Operator notes during blocks

Any manual restart, re-homing, or someone touching a device during a block:
`./harness.py note "restarted dream-printer-mapper"` (writes data/notes.jsonl with a timestamp).
Blocks refuse to start unless every host reports NTP synchronized and |offset| <= 50 ms
(`./harness.py check` shows the same verdict).


## Robot completion evidence (Step 0 result, 2026-11-17)

Step 0 showed `queue_count` stays 0 during a single motion: the Freenove server pops a
command from its action queue the moment it starts executing it (main.py
`threadingRobotAction`), and reports only `len(queue)` every 100 ms. So adapter 0.2.1 sends
every queued motion (sensor_home, move_xyz, set_servo) followed by a 1 ms dwell `G4 T1`. The
dwell waits in the queue while the motion runs (count 1) and is popped when it finishes
(count 0): that 1 -> 0 transition is the SUCCEEDED evidence. If the server refuses the motion
(safety reply such as `S8 E0` / `S10 F1` before any busy reading), the outcome is REJECTED.
motor_enable/motor_relax (S8) are executed immediately with no feedback, so they end UNKNOWN.
After a SUCCEEDED motion the adapter refuses new commands for SETTLE_SECONDS (default 3 s;
the arm needs a few seconds after sensor_home) with reason `controller_settling`. The harness
waits `robot_settle_s` (4 s) before E3 after_success duplicates, and pauses 5 s between trials.

Step 0b (after deploying adapter 0.2.1): one sensor_home with the robot adapter on
`DREAM_VARIANT=full`; expect acks `sent` then `succeeded` with `evidence: barrier_queue_drained`,
and state `queue_count` 1 during the motion.


## Robot currentTask (found 2026-11-17)

The robot mapper derives `currentTask` from the job_id of the last ack in the slot. The Job
Manager treats any value other than NONE as `robot_busy` (not eligible, HTTP 409). With
terminal-only slots (non-b0) that would leave the robot busy after every job, so mapper v0.2.x
tracks the executing job separately: set on `sent`, cleared by that job's terminal ack.
b0 keeps the original behaviour. A stuck currentTask (e.g. after a direct MQTT test that
bypasses the twin) is cleared by restarting the robot mapper (lastAck resets to NONE):
`sudo systemctl restart dream-device-mapper` on robotarm, then `./harness.py note ...`.


## Twin freshness: lost lastUpdate writes (found 2026-11-17)

The robot mapper pushes all 7 properties every 10 s and CloudCore receives every push, but
CloudCore writes each property to the DeviceStatus as a separate update, and sometimes the
`lastUpdate` write is lost while the others land (watched resourceVersions: record written,
lastUpdate unchanged; next cycle lands, 20 s gap). Same on the printer and with the old
mapper. With 10 s reports against a 15 s limit, one lost write makes the robot ineligible
(9/30 samples). Collecting more often would not remove it.

Job Manager 0.2.1 reads `FRESHNESS_OVERRIDES` (JSON, device -> seconds). Unset = original
15 s / 30 s. For the experiments both variants run with one lost write tolerated:

```bash
kubectl -n dream-maas set image deploy/dream-job-manager \
  initialize-data-directory=henok28/dream-job-manager:0.2.1 job-manager=henok28/dream-job-manager:0.2.1
kubectl -n dream-maas set env deploy/dream-job-manager \
  FRESHNESS_OVERRIDES='{"freenove-arm-01":25,"ender3-printer-01":75}'
kubectl -n dream-maas rollout status deploy/dream-job-manager --timeout=120s
curl -s http://10.12.10.124:30080/api/v1/devices/freenove-arm-01 | python3 -c 'import sys,json;print(json.load(sys.stdin)["readiness"]["freshness_limit_seconds"])'   # 25
```

Measured 2026-11-17 (10 min, ~/dream/twin-loss-20261117.jsonl): robot lost 8% of lastUpdate writes (runs of 1, max age 21 s); printer lost 30% (runs up to 2, and 3 in an earlier 2-min sample, max 59.8 s). Rule: limit = report cycle x (longest run + 1) + margin -> robot 25 s, printer 75 s.

Paper: report the limits used (25 s / 75 s), why (CloudCore lost per-property writes), and that
cloud-side freshness alone is an unreliable readiness signal, which is what M1's edge-side
precondition addresses.


## SLA freshness limit (2026-11-17)

The SLA service has its own freshness check: class `validation` (ConfigMap
`dream-sla-classes`, read at startup) had `max_freshness_age_seconds: 30`, and its score
(50 eligible + 30*(1-age/limit) + 10 network + 10 queue >= 70) fails above ~20 s. With the
measured printer write loss this rejected printer dispatches at random (31-41 s old data),
independent of the variant. For the experiments `validation.max_freshness_age_seconds` = 75
(same as the Job Manager's printer limit; robot is bounded by the Job Manager's 25 s), version
"experiments-2026-11-17.1"; backup of the original ConfigMap: ~/dream/sla-classes-backup-20261117.yaml.
`validation` is kept (not a new class) because the robot-motion policy rule is tied to it.


## Robot ack size (found 2026-11-17, mapper v0.2.6)

First `full` robot block: the adapter reported `succeeded` (barrier evidence) for all four
commands, but no ack reached the cloud. The mapper forwarded the adapter's whole ack; with
UUID command/job IDs it encodes to ~530+ bytes, over KubeEdge's 512-byte twin STRING limit,
and the write is dropped (Step 0b fit only because its IDs were short). Mapper v0.2.6 forwards
a compact ack in non-b0 variants (command_id, job_id, status, terminal, variant, timestamp,
evidence, reason, execution_seconds, basis_version), shrinking optional fields if needed.
b0 is unchanged. The printer mapper already compacted its acks.


## E4 finding: no redelivery after reconnect (2026-11-17)

First E4 smoke block (printer, partition 45 s before dispatch): all 3 jobs ended UNKNOWN.
CloudCore sent the desired requestedAction while the edge was cut off and did not resend it
after EdgeCore reconnected (~30 s back-off after the partition), so the mapper never saw the
command. The design assumed redelivery. Second bug: the RECONCILE_TIMEOUT clear set
requestedAction to NONE unconditionally, wiping a later trial's pending command.

Job Manager 0.2.2 (lifecycle variants only; b0 unchanged):
- AWAITING_RECONCILE jobs re-assert their command every REDELIVER_SECONDS (30) with an
  incremented "delivery" field (a new desired value, so CloudCore forwards it); the edge
  dedups by command_id (journal replay) or answers expired (M2).
- Every clear / re-assert is conditional: only while requestedAction still holds that job's
  command (resourceVersion-checked replace).
Harness: E4/E5 trials wait up to fault_terminal_timeout_s (720 s) so trials never overlap.
The first E4 block is excluded (cause above).


## E4 SLA refusals after partitions (2026-11-17 night run)

E4 full printer (20 trials): 14 EXPIRED with 0 actions, 6 refused by SLA before dispatch
(jitter / loss SLO exceeded), in a run of consecutive trials. The telemetry window still holds
the previous trial's 45 s partition when the next trial starts. Harness v0.2.16 waits
post_partition_settle_s (60 s) after every E4/E5 trial. Refused trials are reported as not
dispatched; top up the block to 20 dispatched trials.


## v0.2.17 (2026-11-18)

- Robot queue depth: the telemetry agent counts the device's jobs in QUEUED/DISPATCHED/
  ACKNOWLEDGED; a robot job left QUEUED since 2026-10-11 (f283e3c1) kept the depth at 1, so any
  overlap gave 2 > validation max 1 (11 robot refusals). Cancelled 2026-11-18 10:37; depth 0.
- Printer mapper v0.2.17: crash recovery (executing -> UNKNOWN) runs once per process.
  KubeEdge calls InitDevice again on every Device update (the E3 rewrite duplicate), which
  re-ran recovery and mislabelled a running command as a restart. Rebuild on the printer Pi.
- Harness: clock gate ignores the other edge device; robot trials repeat the motion after a
  refused trial; robot E3 after_restart restarts the adapter after the outcome, then
  duplicates; MQTT duplicates capture the adapter's reply ("received" flag).
- Printer E3 blocks run with the old mapper (concurrent/during) are excluded and rerun.

## Notes added after the E3 printer rerun (Dec 2026)

**Building the printer mapper on the Pi.** The KubeEdge template Makefile skips the build on the
printer Pi, so `make build` does nothing there. Build directly, with the service stopped before the
binary is replaced:

```
cd ~/dreamprinter
go build -o bin/dreamprinter ./cmd/
go test ./driver/
```

**Per-device command lock.** Since 3 Dec 2026 the printer mapper holds one lock per device, shared
by every mapper client of that device, from the duplicate check to actuation, and the duplicate
check reads the durable journal. `driver/concurrency_test.go` covers it. The printer's E3 blocks
were rerun with this version.

**Printer Pi time source.** The printer Pi has no working DNS, so systemd-timesyncd cannot resolve
`ntp.ubuntu.com` and the harness clock gate fails. The trials used an IP-based server in
`/etc/systemd/timesyncd.conf.d/ntp-ip.conf`:

```
[Time]
NTP=91.189.91.157
```

Fixing the Pi's DNS is the proper long-term solution.
