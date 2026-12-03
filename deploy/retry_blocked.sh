#!/bin/bash
# Try, once and gently, to bring a blocked crawler back. cattle-refresh runs
# this daily for each breed whose status says blocked.
#
# A short probe run reads at most two animals at a slow 10-second pace and
# gives up on the first refusal (--max-blocked 1), so a site that still says
# no is asked once a day, not five times. If the probe gets through, the
# breed's crawler starts again. If not, the probe writes a fresh "blocked"
# status; the board's watcher sees the new refusal and tells the phone that
# the retry failed and the breed was left stopped.
#
#   deploy/retry_blocked.sh MAINE        (as root, from cattle-refresh)
#   deploy/retry_blocked.sh ANGUSHB      (the Angus lane, crawl-angus)
set -u
b=$1
app=/opt/cattle-graph
if [ "$b" = ANGUSHB ]; then
    unit=crawl-angus
    lane=(--association SIMM --status-name ANGUSHB --max-depth 0)
else
    unit="crawl@$b"
    lane=(--association "$b" --stay-in-association)
fi
echo "$b is blocked; trying one gentle probe"
timeout 600 runuser -u ubuntu -- "$app/.venv/bin/python" "$app/crawl.py" \
    "${lane[@]}" \
    --out "$app/data_$b.jsonl" \
    --db "$app/frontier_$b.db" \
    --status-file "$app/status_$b.json" \
    --ignore-robots --skip-steers --no-epds \
    --html-store "$app/html" \
    --delay 10 --min-delay 10 \
    --max-blocked 1 --limit 2 \
    --user-agent "${CRAWL_UA:-cattle-graph-crawler/1.0}"
rc=$?
# 75: refused again. Anything else (done, timed out while reading) means the
# site answered, so the crawler goes back to work.
if [ "$rc" -eq 75 ]; then
    echo "$b is still blocked; leaving it stopped"
    exit 0
fi
echo "$b answered (exit $rc); starting $unit"
systemctl reset-failed "$unit"
systemctl start "$unit"
