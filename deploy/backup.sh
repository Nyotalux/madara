#!/usr/bin/env bash
# Sauvegarde quotidienne : base et fichiers, 14 jours gardés (root).
# Les fichiers inchangés sont des liens vers la veille : ils ne pèsent qu'une fois.
set -euo pipefail
cd /
umask 077

DEST=/var/backups/madara
KEEP=14
NOW="$(date +%Y%m%d-%H%M%S)"

mkdir -p "$DEST"
LAST="$(find "$DEST" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort | tail -n 1)"
TMP="$DEST/.en-cours"
rm -rf "$TMP"
mkdir "$TMP"

runuser -u postgres -- pg_dump --format=custom madara > "$TMP/madara.dump"
for FOLDER in private_media app/media; do
    NAME="$(basename "$FOLDER")"
    if [ -n "$LAST" ] && [ -d "$LAST/$NAME" ]; then
        rsync -a --link-dest="$LAST/$NAME" "/srv/madara/$FOLDER/" "$TMP/$NAME/"
    else
        rsync -a "/srv/madara/$FOLDER/" "$TMP/$NAME/"
    fi
done
# Nommée seulement une fois complète.
mv "$TMP" "$DEST/$NOW"

find "$DEST" -mindepth 1 -maxdepth 1 -type d -name '20*' | sort | head -n "-$KEEP" |
    while read -r OLD; do rm -rf "$OLD"; done
echo "Sauvegarde : $DEST/$NOW"
