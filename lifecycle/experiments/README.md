# DREAM IoT-J experiment harness

Runs on **MasterNode**. Submits jobs through the Job Manager API, injects faults on
the edge Pis over SSH, and writes one JSON line per trial. `analysis.py` turns the
raw files into every number and invariant check for the paper.

## One-time setup (about 20 minutes)

1. **SSH keys** from MasterNode to both Pis (no password prompts):
   `ssh-copy-id secnet@10.12.10.78` and `ssh-copy-id edge@10.12.11.228`.
2. **Copy the fault scripts** to each Pi:
   `ssh <pi> mkdir -p ~/dream-experiments && scp -r faults <pi>:~/dream-experiments/`
3. **Passwordless sudo, only for what the harness needs.** On each Pi run
   `sudo visudo -f /etc/sudoers.d/dream-exp` and paste the one line for that Pi
   (exact paths; reading the logs is limited to `cat` of one named file, so no rule
   grants a general way to read files or run code as root):
   - printer (secnet):
     ```
     secnet ALL=(root) NOPASSWD: /usr/sbin/tc, /usr/sbin/iptables, /usr/bin/tee -a /var/log/dream-faults.jsonl, /usr/bin/cat /var/lib/dream/printer-mapper/actions.jsonl, /usr/bin/systemctl restart dream-printer-mapper
     ```
   - robotarm (edge):
     ```
     edge ALL=(root) NOPASSWD: /usr/sbin/tc, /usr/sbin/iptables, /usr/bin/tee -a /var/log/dream-faults.jsonl, /usr/bin/cat /var/lib/dream/robot-adapter/commands.db
     ```
   Check with `sudo -n -l` (it must list these and nothing asks for a password). If a
   path differs on your Pi (`command -v tc iptables tee cat`), use the real one.
   Remove later with `sudo rm /etc/sudoers.d/dream-exp`.
4. **Robot only:** `sudo apt install mosquitto-clients` (E3 MQTT replay).
5. **NTP:** confirm `chronyc tracking` or `timedatectl timesync-status` works on all four hosts.
6. `cp config.example.json config.json` and check service names and paths.
7. `./harness.py check` must show both devices eligible, both fault scripts answering, and four clock lines.

## Run plan (spec section 9)

Switch variants with DEPLOY.md step 2 before each group; the harness refuses to run
if the Job Manager reports a different variant. Clear and archive edge journals between variants.

| Order | Command (add `--trials N`) | Trials | Approx. time |
| --- | --- | --- | --- |
| 1 | `block E1 --variant b0 --device printer` | 30 | 15 min |
| 2 | `block E1 --variant b0 --device robot` | 30 | 35 min (every job times out at 60 s) |
| 3 | `block E1 --variant full --device printer` / `--device robot` | 30 + 30 | 25 min |
| 4 | same with mappers on `DREAM_EVENT_ACK=1` and `--event-ack` | 30 + 30 | 15 min |
| 5 | `block E2 --variant b0 --device printer --fault delay:200` (then `delay:1000`, `loss:5`, `loss:20`) | 4 x 30 | 1 h |
| 6 | E2 again with `--variant full --event-ack` | 4 x 30 | 40 min |
| 7 | `block E3 --variant full --device robot --dup-point during --dup-method mqtt` (then `concurrent`, `after_success`, `after_restart`) | 4 x 20 | 40 min |
| 8 | E3 again with `--variant no_idem` | 4 x 20 | 40 min |
| 9 | `block E4 --variant b0 --device printer --hold 45` (then `no_expiry`, `full`) | 3 x 20 | 1 h 15 |
| 10 | E4 robot: JM env `TTL_OVERRIDES='{"sensor_home":30}'`, `--hold 45` | 3 x 20 | 1 h 15 |
| 11 | `block E5 --variant b0 --device robot --hold 30 --when after` (then `full --event-ack`; then holds 10 and 60) | 6 x 15 | 1 h 30 |

About 9 hours of mostly unattended running; start with **3 trials of each row** as the smoke test
(robot rows: **4**). Robot trials alternate `sensor_home` (arm upright) and `move_xyz` X0 Y200 Z45
(the Web Order App's Move to Demo Home), so every trial is a real motion and a block ends at demo
home; robot blocks therefore need an even `--trials`. Pass `--action` to use a single action.

## Output

```
data/blocks.jsonl                 block start/end, args, JM health, NTP offsets of every host
data/<block_id>.jsonl             one line per trial: job record + events, faults, injections, edge action log
./analysis.py data/               -> data/trials.csv, data/blocks_summary.csv
```

Never edit these files. Keep every block, including failed ones; the paper reports
excluded blocks and why.

## Tests

`python3 -m unittest discover -s tests` runs the harness against a fake lab and checks the analysis maths.
