#!/usr/bin/env bash
# Mise à jour : sauvegarde, dernière version de « main », puis release.sh (root).
set -euo pipefail
cd /

main() {
    madara-backup
    runuser -u madara -- env HOME=/srv/madara git -C /srv/madara/app pull --ff-only
    exec bash /srv/madara/app/deploy/release.sh
}
main "$@"
