#!/bin/sh
# Install the desk on Apex from the deployed release: the console, the raw-BRTI relay and one paper
# runtime per named genome. Run by the lead as root AFTER ops/deploy.sh, from the release itself:
#   ssh atlas-do /opt/doppel/ops/install-desk.sh h1-maker-h1 h4-edge2-h2 ...
# Every genome must be a sealed file under /opt/doppel/genomes and registered in registry/genomes.jsonl;
# an unregistered genome is refused. An existing paper directory keeps its journal (the unit resumes it);
# its genome.json must be byte-identical to the sealed file.
set -eu
REL=/opt/doppel
VOL=/mnt/volume_nyc1_1793485122853/doppel
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
[ -s "$REL/DEPLOYED_COMMIT" ] || { echo "no deployed release at $REL (run ops/deploy.sh first)" >&2; exit 1; }
for f in doppel-console.service doppel-paper@.service doppel-brti-relay.service; do
    install -m 0644 "$REL/ops/systemd/$f" "/etc/systemd/system/$f"
done
install -d -o doppel -g doppel "$VOL/paper" "$VOL/paper-control" "$VOL/perelman-relay"
for name in "$@"; do
    src=$(ls "$REL"/genomes/*/"$name.json" 2>/dev/null | head -1)
    [ -n "$src" ] || { echo "no sealed genome file named $name.json under $REL/genomes" >&2; exit 2; }
    "$REL/.venv/bin/python" - "$src" "$REL" <<'PY' || { echo "refused: $name is not a registered genome" >&2; exit 2; }
import sys
from pathlib import Path
import orjson
from doppel.desk.paper_view import load_registry
from doppel.strategy.genome import from_dict
gid = from_dict(orjson.loads(Path(sys.argv[1]).read_bytes())).id
reg = load_registry(Path(sys.argv[2]))
sys.exit(0 if gid in reg else 1)
PY
    dir="$VOL/paper/$name"
    install -d -o doppel -g doppel "$dir"
    if [ -e "$dir/genome.json" ]; then
        cmp -s "$src" "$dir/genome.json" || { echo "$dir/genome.json differs from the sealed $src" >&2; exit 2; }
    else
        install -m 0444 -o doppel -g doppel "$src" "$dir/genome.json"
    fi
done
systemctl daemon-reload
systemctl enable -q --now doppel-brti-relay.service
for name in "$@"; do systemctl enable -q --now "doppel-paper@$name.service"; done
systemctl enable -q --now doppel-console.service
systemctl restart doppel-console.service
sleep 3
systemctl --no-pager --no-legend list-units 'doppel-console.service' 'doppel-brti-relay.service' 'doppel-paper@*' | awk '{print $1, $3, $4}'
