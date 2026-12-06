#!/usr/bin/env bash
# Queue and start crawlers for the breeds in GalaxyFarm's semen tanks, one
# gentle step at a time. Safe to re-run: seeds are INSERT OR IGNORE, systemd
# enable is idempotent, and nothing here restarts a crawler that is running.
#
#   sudo bash deploy/add_breeds.sh              # tank breeds still to start (BRAH)
#   sudo bash deploy/add_breeds.sh CODE:SEED    # extra breeds, one at a time
#
# Tank breeds (2026-12-06) and how each is covered:
#   Maine-Anjou, Chianina, Shorthorn  crawl@MAINE/CHIA/SHORT (done, refreshed daily)
#   Simmental                         crawl@SIMM via herdbook (enumeration)
#   Angus, Red Angus                  Angus lane only; angus.org stays off limits
#   Brahman (and so Simbrah's half)   crawl@BRAH, added here
#   Charolais, Jersey, Lowline,
#   Simbrah, Wagyu, Hereford          no adapter yet: not on DigitalBeef (Wagyu's
#                                     site says to contact the association)
set -euo pipefail
cd /opt/cattle-graph
git pull --ff-only
pairs=("$@")
[ ${#pairs[@]} -eq 0 ] && pairs=(BRAH:300000)
codes=()
for pair in "${pairs[@]}"; do
  code=${pair%%:*}; reg=${pair#*:}
  sudo -u ubuntu .venv/bin/python crawl.py --association "$code" --seed "$reg" \
      --db "frontier_$code.db" --add-seeds-only
  codes+=("$code")
done
for c in "${codes[@]}"; do systemctl enable --now "crawl@$c"; done
# the daily refresh keeps new breeds current, one entry each
for c in "${codes[@]}"; do
  grep -q "^REFRESH_BREEDS=.*\b$c\b" /etc/cattle-graph.env || \
    sed -i "s/^REFRESH_BREEDS=\"\(.*\)\"/REFRESH_BREEDS=\"\1 $c\"/" /etc/cattle-graph.env
done
systemctl restart cattle-dashboard   # picks up ASSOCIATIONS for the auto-loader
systemctl --no-pager --plain list-units 'crawl@*'
