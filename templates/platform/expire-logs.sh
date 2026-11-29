#!/usr/bin/env bash
# expire-logs.sh — keep no proxy log line longer than 90 days.
#
#     /srv/expire-logs.sh        # setup-server.sh runs it daily from the deploy user's crontab
#
# Caddy deletes a closed log file only while it writes to that log. After a restart, a site
# that gets no request (or an error log with no error) keeps its old files. This removes
# every log file under /data/logs whose first line is older than 89 days; a daily run
# therefore keeps every line under 90 days. A file with no readable time goes by its
# modification date.
set -euo pipefail

CONTAINER="${CADDY_CONTAINER:-caddy}"
LOG_DIR="${LOG_DIR:-/data/logs}"

# A short-lived container with the proxy's volumes: the log files belong to root there, and
# this also works while the proxy is stopped.
image=$(docker inspect -f '{{.Config.Image}}' "$CONTAINER")
docker run --rm -i --pull never --network none --volumes-from "$CONTAINER" \
	--entrypoint sh "$image" -s -- "$LOG_DIR" <<'SH'
dir=$1
[ -d "$dir" ] || exit 0
cutoff=$(($(date +%s) - 89 * 86400))
find "$dir" -type f \( -name '*.log' -o -name '*.log.gz' \) | {
	failed=0
	while IFS= read -r f; do
		case $f in
		*.gz) first=$(gzip -dc "$f" 2>/dev/null | head -n 1) ;;
		*) first=$(head -n 1 "$f") ;;
		esac
		ts=$(printf '%s\n' "$first" | sed -n 's/.*"ts":\([0-9][0-9]*\).*/\1/p')
		if [ -n "$ts" ]; then
			[ "$ts" -lt "$cutoff" ] || continue
		else
			[ -n "$(find "$f" -mtime +88)" ] || continue
		fi
		if rm -f "$f"; then echo "removed $f"; else failed=1; fi
	done
	exit "$failed"
}
SH
