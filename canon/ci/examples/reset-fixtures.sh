#!/bin/bash
# EXAMPLE for maestro-suite.yml: put it in the runner IMAGE (for example /opt/e2e/reset-fixtures.sh, owned by root, mode
# 755) and never run a copy from the checkout: the workflow calls the image's file, so a pull request cannot change
# what runs with the helper's privileges.
#
#   reset-fixtures.sh ENV_FILE
#
# Brings the app's disposable fixtures (a throwaway backend on localhost, with mock third-party services) to a known
# state for ONE job and writes the synthetic personas the flows use to ENV_FILE (mode 600). Replace the marked
# commands with your app's. A fast shape: keep the seeded database as a template and create the job's database from it
# (a copy), flush the cache, restart the API units. It prints no values; its last line is "fixtures ready".
set -euo pipefail
env_file=${1:?usage: reset-fixtures.sh ENV_FILE}
case $env_file in /*) ;; *) echo 'ENV_FILE must be an absolute path' >&2; exit 2;; esac
umask 077

# 1. database from the seeded template (replace with your store)
psql_admin() { docker compose -f /opt/e2e/compose.yaml exec -T db psql -v ON_ERROR_STOP=1 -U postgres -d postgres -q "$@"; }
psql_admin -c 'DROP DATABASE IF EXISTS app_e2e WITH (FORCE)' -c 'CREATE DATABASE app_e2e TEMPLATE app_template'

# 2. empty cache, fresh API processes (replace with your units)
docker compose -f /opt/e2e/compose.yaml exec -T cache redis-cli FLUSHALL > /dev/null
systemctl restart app-e2e-api

# 3. wait until the API answers on localhost
for _ in $(seq 1 120); do
  curl -fs -o /dev/null http://127.0.0.1:18000/health && break
  sleep 0.5
done
curl -fs -o /dev/null http://127.0.0.1:18000/health

# 4. this job's synthetic personas, from the image's template (no real accounts, no real credentials)
install -m 600 /opt/e2e/flow.env.template "$env_file"
echo 'fixtures ready'
