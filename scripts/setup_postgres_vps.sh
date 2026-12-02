#!/usr/bin/env bash
set -euo pipefail

# Установка и настройка PostgreSQL 18 для PrisonBot на Ubuntu 24.04 VPS

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите скрипт с правами root (sudo bash scripts/setup_postgres_vps.sh)"
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl ca-certificates gnupg lsb-release openssl

if [ ! -f /etc/apt/sources.list.d/pgdg.list ]; then
  install -d /usr/share/postgresql-common/pgdg
  curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc | gpg --dearmor -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg
  echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.gpg] https://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" > /etc/apt/sources.list.d/pgdg.list
  apt-get update -qq
fi

apt-get install -y -qq postgresql-18 postgresql-client-18

PG_USER="prisonbot"
PG_DB="prisonbot"
PG_PASS="$(openssl rand -hex 20)"

su - postgres -c "psql -v ON_ERROR_STOP=1" <<EOSQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = '${PG_USER}') THEN
    CREATE ROLE ${PG_USER} WITH LOGIN PASSWORD '${PG_PASS}';
  ELSE
    ALTER ROLE ${PG_USER} WITH LOGIN PASSWORD '${PG_PASS}';
  END IF;
END
\$\$;
EOSQL

if ! su - postgres -c "psql -tAc \"SELECT 1 FROM pg_database WHERE datname='${PG_DB}'\"" | grep -q 1; then
  su - postgres -c "createdb -O ${PG_USER} ${PG_DB}"
fi

CONF_DIR="/etc/postgresql/18/main/conf.d"
mkdir -p "${CONF_DIR}"
cat > "${CONF_DIR}/99-prisonbot.conf" <<'EOCONF'
# Экономная конфигурация памяти для VPS (1-2 GB RAM)
shared_buffers = 128MB
work_mem = 4MB
max_connections = 60
effective_cache_size = 384MB
EOCONF

systemctl enable postgresql
systemctl restart postgresql

echo ""
echo "PostgreSQL 18 успешно установлен и настроен!"
echo "Добавьте или обновите в /opt/prisonbot/.env:"
echo "DB_URL=\"postgresql+asyncpg://${PG_USER}:${PG_PASS}@127.0.0.1:5432/${PG_DB}\""
echo ""
echo "Затем выполните перенос данных:"
echo "/opt/prisonbot/venv/bin/python scripts/migrate_sqlite_to_postgres.py --sqlite /opt/prisonbot/storage/prison_bot.db --postgres \"postgresql+asyncpg://${PG_USER}:${PG_PASS}@127.0.0.1:5432/${PG_DB}\" --truncate-target"
