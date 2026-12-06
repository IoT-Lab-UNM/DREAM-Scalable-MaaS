#!/usr/bin/env bash
# Fault injection on an edge Pi, limited to the KubeEdge path (CloudCore :10000).
# SSH, the overlay and OctoPrint/robot traffic are not touched.
#
#   edge-fault.sh delay <ms> [jitter_ms]   F1: netem delay on egress to CloudCore
#   edge-fault.sh loss <percent>           F2: netem loss on egress to CloudCore
#   edge-fault.sh partition-on [max_s]     F3: drop both directions to/from CloudCore:10000;
#                                          the rules stop matching by themselves after max_s
#                                          (default $PARTITION_MAX_S = 135 = hold 45 + 90)
#   edge-fault.sh partition-off
#   edge-fault.sh partition <seconds>      F3: on, sleep, off (blocking)
#   edge-fault.sh clear                    remove every DREAM fault
#   edge-fault.sh status
#
# Every action prints one JSON line (epoch time, host, action) and appends it to
# /var/log/dream-faults.jsonl, so faults can be aligned with trial records.
# Needs sudo for tc and iptables (see experiments/README.md for a sudoers line).
set -euo pipefail

CLOUD_IP="${CLOUD_IP:-10.12.10.124}"
CLOUD_PORT="${CLOUD_PORT:-10000}"
IFACE="${IFACE:-wlan0}"
LOG="${DREAM_FAULT_LOG:-/var/log/dream-faults.jsonl}"
TAG="dream-fault"
# Self-clearing partition: each DROP rule carries an xt_time --datestop (UTC, Pi clock),
# so the kernel stops dropping at that instant even if partition-off never arrives
# (SSH outage, killed harness). partition-off / clear still remove the rules as before.
PARTITION_MAX_S="${PARTITION_MAX_S:-135}"

log() {
  local line
  line=$(printf '{"t":%s,"host":"%s","action":"%s","detail":"%s"}' \
    "$(date +%s.%N)" "$(hostname)" "$1" "${2:-}")
  echo "$line"
  echo "$line" | sudo tee -a "$LOG" >/dev/null
}

netem_clear() {
  sudo tc qdisc del dev "$IFACE" root 2>/dev/null || true
}

netem_apply() {  # $@ = netem arguments
  netem_clear
  # prio qdisc: band 3 gets netem; only CloudCore-bound packets are steered there.
  sudo tc qdisc add dev "$IFACE" root handle 1: prio
  sudo tc qdisc add dev "$IFACE" parent 1:3 handle 30: netem "$@"
  sudo tc filter add dev "$IFACE" parent 1:0 protocol ip prio 1 u32 \
    match ip dst "$CLOUD_IP"/32 match ip dport "$CLOUD_PORT" 0xffff flowid 1:3
}

partition_on() {  # $1 = seconds until the rules stop matching
  local max_s="$1" stop
  case "$max_s" in ''|*[!0-9]*) echo "max_s must be whole seconds" >&2; exit 2 ;; esac
  stop=$(date -u -d "@$(( $(date +%s) + max_s ))" +%Y-%m-%dT%H:%M:%S)
  partition_off   # one pair of rules at a time; replaces an older (possibly expired) pair
  sudo iptables -I OUTPUT -d "$CLOUD_IP" -p tcp --dport "$CLOUD_PORT" -m time --datestop "$stop" \
    -m comment --comment "$TAG" -j DROP
  sudo iptables -I INPUT -s "$CLOUD_IP" -p tcp --sport "$CLOUD_PORT" -m time --datestop "$stop" \
    -m comment --comment "$TAG" -j DROP
  PARTITION_STOP="${stop}Z"
}

partition_off() {  # delete every rule tagged $TAG, with or without a --datestop
  local rules rule
  rules=$(sudo iptables -S | grep -F -- "--comment $TAG" || true)   # no match must not trip set -e
  [ -n "$rules" ] || return 0
  while read -r rule; do
    # shellcheck disable=SC2086  # word splitting is intended: $rule is one iptables -S line
    sudo iptables ${rule/#-A /-D }
  done <<<"$rules"
}

case "${1:-}" in
  delay)
    ms="${2:?delay needs milliseconds}"; jitter="${3:-0}"
    if [ "$jitter" -gt 0 ]; then netem_apply delay "${ms}ms" "${jitter}ms" distribution normal
    else netem_apply delay "${ms}ms"; fi
    log delay "${ms}ms jitter ${jitter}ms" ;;
  loss)
    pct="${2:?loss needs a percentage}"
    netem_apply loss "${pct}%"
    log loss "${pct}%" ;;
  partition-on)
    max_s="${2:-$PARTITION_MAX_S}"
    partition_on "$max_s"; log partition-on "$CLOUD_IP:$CLOUD_PORT auto-clear ${max_s}s at $PARTITION_STOP" ;;
  partition-off) partition_off; log partition-off "$CLOUD_IP:$CLOUD_PORT" ;;
  partition)
    secs="${2:?partition needs seconds}"
    partition_on $(( ${secs%.*} + 90 )); log partition-on "${secs}s auto-clear at $PARTITION_STOP"
    trap 'partition_off; log partition-off interrupted' INT TERM
    sleep "$secs"
    partition_off; log partition-off "${secs}s" ;;
  clear) netem_clear; partition_off; log clear "" ;;
  status)
    sudo tc qdisc show dev "$IFACE"
    sudo iptables -S | grep "$TAG" || echo "no partition rules"
    echo "now $(date -u +%Y-%m-%dT%H:%M:%S)Z (a rule past its --datestop no longer drops)" ;;
  *) sed -n '2,16p' "$0"; exit 2 ;;
esac
