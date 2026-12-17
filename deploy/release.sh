#!/usr/bin/env bash
# Dépendances, migrations, fichiers statiques puis redémarrage (root).
set -euo pipefail

ROOT=/srv/madara
APP="$ROOT/app"

as_madara() {
    runuser -u madara -- env HOME="$ROOT" UV_PYTHON_INSTALL_DIR="$ROOT/python" \
        UV_CACHE_DIR="$ROOT/.cache/uv" VIRTUAL_ENV="$ROOT/venv" "$@"
}

cd "$APP"
# Python 3.12 propre à Madara, indépendant de celui du système.
[ -x "$ROOT/uv/bin/uv" ] || {
    as_madara python3 -m venv "$ROOT/uv"
    as_madara "$ROOT/uv/bin/pip" install -q uv
}
[ -x "$ROOT/venv/bin/python" ] || as_madara "$ROOT/uv/bin/uv" venv -q --python 3.12 "$ROOT/venv"
as_madara "$ROOT/uv/bin/uv" pip install -q -r requirements.txt

madara-manage migrate --noinput
madara-manage collectstatic --noinput --verbosity 0
systemctl restart madara-web madara-worker
systemctl --no-pager --lines=0 status madara-web madara-worker | grep -E "●|Active"
