#!/usr/bin/env bash
# Block until the broker answers, so the roles that need it do not spend their
# first seconds in paho's reconnect backoff. Bounded: after a minute we start
# anyway and let paho retry, because a broker that comes up late should not
# leave the voice pipeline permanently down.
set -u

host="${MQTT_BROKER:-localhost}"
port="${MQTT_PORT:-1883}"

for _ in $(seq 1 30); do
    if python - "$host" "$port" <<'PY'
import socket, sys
s = socket.socket()
s.settimeout(2)
sys.exit(0 if s.connect_ex((sys.argv[1], int(sys.argv[2]))) == 0 else 1)
PY
    then
        echo "[voicebm] broker is up at ${host}:${port}"
        exit 0
    fi
    sleep 2
done

echo "[voicebm] broker still unreachable at ${host}:${port} — starting anyway, paho will retry" >&2
exit 0
