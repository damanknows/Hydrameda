#!/bin/sh
# Block until the Docker bridge gateway address exists on this host, so the
# Hermes bridge can bind to it. Exits non-zero after a deadline; systemd then
# retries the whole unit (Restart=on-failure), so a slow Docker start is fine.
#   $1  address to wait for (default 172.17.0.1)
#   $2  seconds to wait (default 120)
addr="${1:-172.17.0.1}"
deadline="${2:-120}"
case "$addr" in
    0.0.0.0|::|'') echo "wait-for-docker-gateway: refusing wildcard address" >&2; exit 2 ;;
esac
i=0
while [ "$i" -lt "$deadline" ]; do
    if ip -o addr show 2>/dev/null | grep -qF " $addr/"; then
        exit 0
    fi
    i=$((i + 1))
    sleep 1
done
echo "wait-for-docker-gateway: $addr not present after ${deadline}s (is Docker running?)" >&2
exit 1
