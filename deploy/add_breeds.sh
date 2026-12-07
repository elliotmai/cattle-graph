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
#   Hereford                          crawl@HERF via MyHerd guest search (hereford.py)
#   Charolais                         crawl@CHAR via search.charolaisusa.com (charolais.py)
#   Tarentaise                        crawl@TAUS via ncbe.cgenregistry.ca/tausa (tarentaise.py)
#                                     sudo bash deploy/add_breeds.sh TAUS:230820
#   Jersey, Lowline,
#   Simbrah, Wagyu                    no adapter yet: not on DigitalBeef (Wagyu's
#                                     site says to contact the association)
set -euo pipefail
cd /opt/cattle-graph
# Pull as the repo's owner: under sudo, root has no GitHub SSH key. A failed pull
# is not fatal; the checkout you already pulled is what runs.
sudo -u ubuntu git pull --ff-only || echo "note: git pull skipped; using the current checkout"
pairs=("$@")
STUB_SEED_BREEDS="${STUB_SEED_BREEDS:-RED}"
# Default waves: Brahman now, Santa Gertrudis 45 minutes later, so a bad first
# load shows up on the board before the next breed adds to it.
# Gelbvieh relies on digitalbeef.py's AMGV prefix handling. Beefmaster answers
# without a login (seed C1147100 is a trait-leader sire from its public PDF).
[ ${#pairs[@]} -eq 0 ] && pairs=(BRAH:300000 SGBI:400000 GELB:1500000 RED:1002732 BBU:C1147100 CHAR:M982387 HERF:43916595)
codes=()
i=0
for pair in "${pairs[@]}"; do
  code=${pair%%:*}; reg=${pair#*:}
  sudo -u ubuntu .venv/bin/python crawl.py --association "$code" --seed "$reg" \
      --db "frontier_$code.db" --add-seeds-only
  codes+=("$code")
  # Breeds with no progeny view also get every number other breeds cite for
  # them (Red Angus bulls behind SimAngus and Maine-Anjou pedigrees).
  case " $STUB_SEED_BREEDS " in *" $code "*)
    ( set -a; . /etc/cattle-graph.env; set +a
      .venv/bin/python deploy/stub_seeds.py "$code" > "/tmp/seeds_$code.txt" )
    sudo -u ubuntu .venv/bin/python crawl.py --association "$code" \
        --seeds-file "/tmp/seeds_$code.txt" --db "frontier_$code.db" --add-seeds-only
    rm -f "/tmp/seeds_$code.txt" ;;
  esac
  if [ $i -eq 0 ]; then
    systemctl enable --now "crawl@$code"
  else
    systemctl enable "crawl@$code"
    systemd-run --quiet --on-active=$((i*45))m --unit="start-crawl-$code" \
        systemctl start "crawl@$code"
  fi
  i=$((i+1))
done
# Simbrah has no registry of its own: ASA keeps it in the herdbook, so its
# bulls are Simmental-crawler animals. Seed the tank's Simbrah line (PRR
# Perfection 82S, 5/8 SM 3/8 BR) at the front; the crawl climbs his ancestors.
if [ -f frontier_SIMM.db ]; then
  sudo -u ubuntu .venv/bin/python crawl.py --association SIMM --seed 2343165 \
      --db frontier_SIMM.db --add-seeds-only --front
fi
# the daily refresh keeps new breeds current, one entry each
for c in "${codes[@]}"; do
  grep -q "^REFRESH_BREEDS=.*\b$c\b" /etc/cattle-graph.env || \
    sed -i "s/^REFRESH_BREEDS=\"\(.*\)\"/REFRESH_BREEDS=\"\1 $c\"/" /etc/cattle-graph.env
done
systemctl restart cattle-dashboard   # picks up ASSOCIATIONS for the auto-loader
systemctl --no-pager --plain list-units 'crawl@*'
