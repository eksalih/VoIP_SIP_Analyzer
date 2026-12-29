#!/bin/sh
# Runs the container's command as the unprivileged "app" user.
#
#  * Existing installs have a ./data folder created by an older root-run image; it is handed to
#    the app user once, here, so upgrading needs no manual chown.
#  * The capture container sets CAPTURE_KEEP_NET_RAW=true: it still runs as "app", but keeps the one
#    capability that sniffing needs (CAP_NET_RAW) and nothing else.
#  * If the data folder cannot be made writable for the app user (some Windows/macOS Docker Desktop
#    folders refuse chown), the container falls back to root with a warning instead of failing.
#  * Set MAGICALSIP_RUN_AS_ROOT=true to skip all of this and run as root (the old behaviour).

if [ "$(id -u)" != "0" ] || [ "${MAGICALSIP_RUN_AS_ROOT:-false}" = "true" ]; then
    exec "$@"
fi

DATA_DIR="${DATA_DIR:-/app/data}"
mkdir -p "$DATA_DIR" 2>/dev/null
if [ "$(stat -c %u "$DATA_DIR" 2>/dev/null)" != "10001" ] || [ -n "$(find "$DATA_DIR" -maxdepth 2 ! -user 10001 -print -quit 2>/dev/null)" ]; then
    echo "Setting ownership of $DATA_DIR for the app user (one time)..."
    chown -R 10001:10001 "$DATA_DIR" 2>/dev/null || echo "Note: could not change ownership of $DATA_DIR."
fi

DROP="setpriv --reuid=10001 --regid=10001 --init-groups"
if [ "${CAPTURE_KEEP_NET_RAW:-false}" = "true" ]; then
    DROP="$DROP --inh-caps=+net_raw --ambient-caps=+net_raw"
fi

# Only drop privileges if the app user can really write there and the capability setup works.
if $DROP -- sh -c "touch '$DATA_DIR/.write_test' && rm -f '$DATA_DIR/.write_test'" 2>/dev/null; then
    exec $DROP -- "$@"
fi
echo "WARNING: the unprivileged user cannot use $DATA_DIR on this host; running as root instead."
echo "         (Set MAGICALSIP_RUN_AS_ROOT=true to silence this, or fix the folder's permissions.)"
exec "$@"
