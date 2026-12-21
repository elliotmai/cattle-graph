#!/bin/bash
# Daily, gentle: one request per stalled breed. If the origin answers again,
# restart that breed's crawler; if not, leave it alone.
# Never retries, never changes IP/pace. Breeds whose own crawl is healthy are skipped.
# Lanes: <name>|<status file name>|<probe URL>|<systemd unit>
set -u
LANES=(
  "BBU|BBU|https://beefmaster.digitalbeef.com/|crawl@BBU"
  "BRAH|BRAH|https://brahman.digitalbeef.com/|crawl@BRAH"
  "CHIA|CHIA|https://chianina.digitalbeef.com/|crawl@CHIA"
  "GELB|GELB|https://gelbvieh.digitalbeef.com/|crawl@GELB"
  "MAINE|MAINE|https://maine-anjou.digitalbeef.com/|crawl@MAINE"
  "SGBI|SGBI|https://santagertrudis.digitalbeef.com/|crawl@SGBI"
  "SIMM|SIMM|https://herdbook.org/|crawl@SIMM"
  "ANGUSHB|ANGUSHB|https://herdbook.org/|crawl-angus"
)
for lane in "${LANES[@]}"; do
    IFS='|' read -r b stname url unit <<< "$lane"
    st=/opt/cattle-graph/status_$stname.json
    age=$(( $(date +%s) - $(stat -c %Y "$st") ))
    done_state=$(grep -o '"state": "[a-z]*"' "$st" | cut -d'"' -f4)
    # status is rewritten every minute while crawling; stale for 1h+ = stalled
    if [ "$age" -lt 3600 ] || [ "$done_state" = idle ]; then echo "$b: fine (status ${age}s old, $done_state)"; continue; fi
    code=$(curl -s -o /dev/null -m 15 -A "${CRAWL_UA:-cattle-graph-crawler/1.0}" -w '%{http_code}' "$url")
    if [ "$code" = 000 ] || [ "$code" = 403 ] || [ "$code" = 429 ]; then
        echo "$b: still unreachable ($code); leaving it"
    else
        echo "$b: origin answered ($code); restarting $unit"
        systemctl restart "$unit"
    fi
done
