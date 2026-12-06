#!/usr/bin/env bash
# Print one JSON line with this host's time and its NTP offset, for block logs.
# Works with chrony (preferred) or systemd-timesyncd.
set -uo pipefail
offset="null"; source="none"
if command -v chronyc >/dev/null 2>&1; then
  # "System time     : 0.000012345 seconds fast of NTP time"
  line=$(chronyc tracking 2>/dev/null | grep '^System time' || true)
  if [ -n "$line" ]; then
    value=$(echo "$line" | awk '{print $4}')
    if echo "$line" | grep -q slow; then value="-$value"; fi
    offset="$value"; source="chrony"
  fi
elif command -v timedatectl >/dev/null 2>&1; then
  line=$(timedatectl timesync-status 2>/dev/null | grep -i 'Offset' || true)
  if [ -n "$line" ]; then
    # e.g. "Offset: -1.234ms" or "+523us"
    raw=$(echo "$line" | awk '{print $2}')
    offset=$(python3 -c "
import re,sys
m=re.fullmatch(r'([+-]?[0-9.]+)(us|ms|s)','$raw')
print('null' if not m else float(m[1])*{'us':1e-6,'ms':1e-3,'s':1}[m[2]])")
    source="timesyncd"
  fi
fi
synced=$(timedatectl show -p NTPSynchronized --value 2>/dev/null || echo unknown)
printf '{"t":%s,"host":"%s","ntp_offset_s":%s,"source":"%s","synchronized":"%s"}\n' \
  "$(date +%s.%N)" "$(hostname)" "$offset" "$source" "$synced"
