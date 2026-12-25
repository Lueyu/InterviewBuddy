#!/usr/bin/env bash
# The hosted job owns this cluster, package cache and socket directory.
set -euo pipefail
umask 077
root="${RUNNER_TEMP:?}/ib-pg16"
bin="$root/usr/lib/postgresql/16/bin"
data="$root/data"
if [[ ${1:-} == stop ]]; then
  if [[ -f "$data/postmaster.pid" ]]; then
    "$bin/pg_ctl" -D "$data" -m fast -w stop
  fi
  exit 0
fi

[[ ${1:-} == start ]]
: "${POSTGRES_PASSWORD:?}" "${GITHUB_ENV:?}" "${GITHUB_PATH:?}"
mkdir "$root"
cd "$root"
mkdir -p lists/partial cache/archives/partial gnupg
export GNUPGHOME="$root/gnupg"
# Noble ships an older vector extension. Trust only the PGDG signing key here.
curl --retry 3 -fsSLo pgdg.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc
fingerprint=$(gpg --batch --with-colons --show-keys pgdg.asc | awk -F: '$1 == "fpr" {print $10}')
[[ "$fingerprint" == B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8 ]]
echo "deb [signed-by=$root/pgdg.asc] https://apt.postgresql.org/pub/repos/apt noble-pgdg main" > pgdg.list
apt=(apt-get -o "Dir::Etc::sourcelist=$root/pgdg.list" -o Dir::Etc::sourceparts=-
     -o "Dir::State::lists=$root/lists" -o "Dir::Cache=$root/cache" -o Acquire::Retries=3 -o Acquire::https::Timeout=30)
"${apt[@]}" update
"${apt[@]}" download postgresql-16 postgresql-client-16 postgresql-16-pgvector libpq5
for package in ./*.deb; do dpkg-deb --extract "$package" .; done

lib="$root/usr/lib/x86_64-linux-gnu"
export LD_LIBRARY_PATH="$lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PGHOST=127.0.0.1 PGUSER=careerpilot PGDATABASE=postgres PGPORT="${PGPORT:-5432}"
[[ "$PGPORT" =~ ^[0-9]{1,5}$ ]]
"$bin/initdb" -D "$data" -U "$PGUSER" --auth=scram-sha-256 --encoding=UTF8 \
  --locale=C.UTF-8 --pwfile=<(printf '%s\n' "$POSTGRES_PASSWORD")
"$bin/pg_ctl" -D "$data" \
  -o "-h 127.0.0.1 -p $PGPORT -k $root -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c shared_buffers=512MB -c max_connections=300 -c checkpoint_timeout=30min -c max_wal_size=2GB" \
  -l "$root/postgres.log" -w start
export PGPASSWORD="$POSTGRES_PASSWORD"
# Probe halfvec on the live server, leaving extension creation to the migrations.
"$bin/psql" -XAtw -c 'SHOW server_version' | grep -E '^16\.'
"$bin/psql" -Xw -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
CREATE EXTENSION vector;
SELECT '[1,2]'::halfvec(2);
ROLLBACK;
SQL
for tool in pg_dump pg_restore; do
  "$bin/$tool" --version | grep -E '\(PostgreSQL\) 16\.'
done
echo "$bin" >> "$GITHUB_PATH"
echo "F6_PG_BIN=$bin" >> "$GITHUB_ENV"
echo "LD_LIBRARY_PATH=$LD_LIBRARY_PATH" >> "$GITHUB_ENV"
