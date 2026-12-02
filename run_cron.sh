#!/bin/bash
# Runs sys-inspector via cron for CRON_PROJECT on every environment listed in CRON_ENVS (read from .env).
set -uo pipefail          # no -e: if one environment fails, the others still run

cd "$(dirname "$(readlink -f "$0")")"

# Reads only the needed keys, without sourcing the entire .env (passwords may contain $, spaces, etc.)
env_get() {
  grep -E "^$1=" .env 2>/dev/null | tail -n1 | cut -d= -f2- | sed -E "s/^[\"']//; s/[\"']$//"
}

PROJECT="${CRON_PROJECT:-$(env_get CRON_PROJECT)}"
ENVS="${CRON_ENVS:-$(env_get CRON_ENVS)}"
RETENTION="${CRON_LOG_RETENTION_DAYS:-$(env_get CRON_LOG_RETENTION_DAYS)}"
RETENTION="${RETENTION:-30}"

LOGFILE="log/$(date +%F).log"
mkdir -p log

if [ -z "$PROJECT" ] || [ -z "$ENVS" ]; then
  echo "$(date '+%F %T') CRON_PROJECT or CRON_ENVS missing in .env" >> "$LOGFILE"
  exit 2
fi

exec 9>/tmp/sys-inspector.lock
flock -n 9 || { echo "$(date '+%F %T') already running, skipping" >> "$LOGFILE"; exit 0; }

# Deletes daily logs (YYYY-MM-DD.log) older than RETENTION days; 0 = keep everything
if [[ "$RETENTION" =~ ^[0-9]+$ ]]; then
  if [ "$RETENTION" -gt 0 ]; then
    find log -maxdepth 1 -type f -name '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].log' \
      -mtime +"$RETENTION" -delete
  fi
else
  echo "$(date '+%F %T') invalid CRON_LOG_RETENTION_DAYS '$RETENTION', logs not cleaned" >> "$LOGFILE"
fi

rc=0
first=1
for env in $ENVS; do
  # Pause between environments (same SSH host) to avoid server connection rate limits
  [ "$first" -eq 1 ] || sleep 10
  first=0
  echo "=== $(date '+%F %T') $PROJECT $env ===" >> "$LOGFILE"
  .venv/bin/python main.py --project "$PROJECT" --env "$env" >> "$LOGFILE" 2>&1 || rc=$?
done
exit $rc