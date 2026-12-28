#!/bin/sh
# Runs the container's command as the unprivileged "app" user.
#
#  * Existing installs have a ./data folder created by an older root-run image; it is handed to
#    the app user once, here, so upgrading needs no manual chown.
#  * The capture container sets CAPTURE_KEEP_NET_RAW=true: it still runs as "app", but keeps the one
#    capability that sniffing needs (CAP_NET_RAW) and nothing else.
#  * Set MAGICALSIP_RUN_AS_ROOT=true to skip all of this and run as root (the old behaviour),
#    for example if a host policy blocks the privilege drop.
set -e

if [ "$(id -u)" != "0" ] || [ "${MAGICALSIP_RUN_AS_ROOT:-false}" = "true" ]; then
    exec "$@"
fi

DATA_DIR="${DATA_DIR:-/app/data}"
mkdir -p "$DATA_DIR"
if [ "$(stat -c %u "$DATA_DIR")" != "10001" ] || [ -n "$(find "$DATA_DIR" -maxdepth 2 ! -user 10001 -print -quit)" ]; then
    echo "Setting ownership of $DATA_DIR for the app user (one time)..."
    chown -R 10001:10001 "$DATA_DIR"
fi

if [ "${CAPTURE_KEEP_NET_RAW:-false}" = "true" ]; then
    exec setpriv --reuid=10001 --regid=10001 --init-groups \
        --inh-caps=+net_raw --ambient-caps=+net_raw -- "$@"
fi
exec setpriv --reuid=10001 --regid=10001 --init-groups -- "$@"
