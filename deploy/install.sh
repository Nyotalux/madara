#!/usr/bin/env bash
# Première installation de Madara sur Ubuntu/Debian, à lancer en root.
# Relançable : n'écrase ni le .env, ni la base, ni la configuration nginx.
#
#   git clone https://github.com/Nyotalux/madara.git /srv/madara/app
#   bash /srv/madara/app/deploy/install.sh med.lmrlumiere.io
set -euo pipefail
cd /

DOMAIN="${1:?Usage : install.sh <domaine>}"
ROOT=/srv/madara
APP="$ROOT/app"
REDIS_DB=7

[ "$(id -u)" -eq 0 ] || { echo "À lancer en root (sudo)." >&2; exit 1; }
[ -f "$APP/manage.py" ] || { echo "Clonez d'abord le dépôt dans $APP." >&2; exit 1; }

echo "== Paquets"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
# --no-upgrade : les logiciels déjà en service sur ce serveur ne bougent pas.
apt-get install -yq --no-upgrade git rsync openssl python3-venv postgresql \
    redis-server nginx certbot python3-certbot-nginx

[ "$(redis-cli ping 2>/dev/null)" = "PONG" ] || {
    echo "Redis ne répond pas sans mot de passe sur localhost:6379 : à régler d'abord." >&2
    exit 1
}

echo "== Compte système et dossiers"
id madara >/dev/null 2>&1 || useradd --system --home-dir "$ROOT" --gid www-data \
    --shell /usr/sbin/nologin madara
install -d -o madara -g www-data -m 0750 "$ROOT"
install -d -o madara -g www-data -m 0700 "$ROOT/private_media"
chown -R madara:www-data "$APP"
install -d -o madara -g www-data -m 0750 "$APP/media"

echo "== Configuration"
PG_PORT="$(runuser -u postgres -- psql -tAc 'SHOW port')"
if [ ! -f "$APP/.env" ]; then
    (
        umask 077
        sed -e "s|@DOMAIN@|$DOMAIN|g" \
            -e "s|@SECRET_KEY@|$(openssl rand -hex 48)|" \
            -e "s|@DB_PASSWORD@|$(openssl rand -hex 24)|" \
            -e "s|@PG_PORT@|$PG_PORT|" \
            -e "s|@REDIS_DB@|$REDIS_DB|" \
            "$APP/deploy/env.production" > "$APP/.env"
    )
    chown madara:www-data "$APP/.env"
fi

echo "== Base de données"
DB_PASSWORD="$(sed -n 's/^POSTGRES_PASSWORD=//p' "$APP/.env")"
if [ "$(runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='madara'")" != 1 ]; then
    runuser -u postgres -- psql -q <<SQL
CREATE ROLE madara LOGIN PASSWORD '$DB_PASSWORD';
SQL
fi
if [ "$(runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname='madara'")" != 1 ]; then
    runuser -u postgres -- createdb --owner=madara --encoding=UTF8 --template=template0 madara
fi

echo "== Commandes et services"
install -m 0755 "$APP/deploy/madara-manage" /usr/local/bin/madara-manage
install -m 0755 "$APP/deploy/backup.sh" /usr/local/sbin/madara-backup
install -m 0644 "$APP"/deploy/systemd/madara* /etc/systemd/system/
systemctl daemon-reload

bash "$APP/deploy/release.sh"

# Notifications du navigateur : une clé par installation.
if grep -q '^WEBPUSH_VAPID_PRIVATE_KEY=$' "$APP/.env"; then
    KEY="$(madara-manage generate_vapid_keys | sed -n 's/^WEBPUSH_VAPID_PRIVATE_KEY=//p')"
    [ -z "$KEY" ] || sed -i "s|^WEBPUSH_VAPID_PRIVATE_KEY=$|WEBPUSH_VAPID_PRIVATE_KEY=$KEY|" "$APP/.env"
    systemctl restart madara-web madara-worker
fi
systemctl enable -q madara-web madara-worker
systemctl enable -q --now madara-backup.timer

echo "== nginx"
SITE="/etc/nginx/sites-available/$DOMAIN"
if [ ! -f "$SITE" ]; then
    sed "s|@DOMAIN@|$DOMAIN|g" "$APP/deploy/nginx.conf" > "$SITE"
    ln -s "$SITE" "/etc/nginx/sites-enabled/$DOMAIN"
    if ! nginx -t; then
        rm "/etc/nginx/sites-enabled/$DOMAIN" "$SITE"
        echo "Configuration nginx refusée et retirée : les autres sites sont intacts." >&2
        exit 1
    fi
fi
systemctl reload nginx

cat <<FIN

Installé. Il reste :
  1. le certificat HTTPS (quand $DOMAIN pointe vers ce serveur) :
       certbot --nginx -d $DOMAIN --redirect
  2. votre compte superadmin :
       madara-manage createsuperuser
FIN
