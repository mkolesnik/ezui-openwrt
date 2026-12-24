#!/bin/sh
# E2E/staging mock helper: one DHCP client and one IoT client on the LAN bridge.
# A client that already has a namespace, a DHCP process, and a lease is left up.
set -eu
network_timeout=${E2E_NETWORK_TIMEOUT:-60}
lab_clients=""

lan=$(uci -q get network.lan.device || true)
lan=${lan%% *}
if [ -z "$lan" ]; then
  echo "lab clients: no LAN device" >&2
  exit 0
fi

ping_script=/tmp/ezui-mock-ping
cat > "$ping_script" << 'EOF'
#!/bin/sh
while :; do
  gw=$(ip route 2>/dev/null | sed -n 's/^default via \([0-9.]*\).*/\1/p' | head -n 1)
  if [ -n "$gw" ]; then
    ping -c 1 -W 1 "$gw" >/dev/null 2>&1 || true
  fi
  sleep 30
done
EOF
chmod 755 "$ping_script"

cmds() {
  name=$1
  ip netns pids "$name" 2>/dev/null | while read -r pid; do
    tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true
    echo
  done
}

has_cmd() {
  name=$1
  needle=$2
  cmds "$name" | grep -q "$needle"
}

lease_has() {
  grep -qi "$1" /tmp/dhcp.leases 2>/dev/null
}

start_dhcp() {
  name=$1
  host=$2
  rm -f "/var/run/$name-udhcpc.pid"
  ip netns exec "$name" udhcpc -b -i veth0 -x "hostname:$host" -p "/var/run/$name-udhcpc.pid"
}

start_ping() {
  name=$1
  if has_cmd "$name" ezui-mock-ping; then
    return 0
  fi
  ip netns exec "$name" start-stop-daemon -S -b -x "$ping_script"
}

wait_lease() {
  mac=$1
  i=0
  while [ "$i" -lt "$network_timeout" ]; do
    if lease_has "$mac"; then
      return 0
    fi
    i=$((i + 1))
    sleep 1
  done
  echo "lab clients: no lease yet for $mac" >&2
  return 1
}

link_up() {
  ip link show "$1" 2>/dev/null | grep -q "master $lan"
}

known() {
  ip netns list 2>/dev/null | awk '{print $1}' | grep -qx "$1"
}

fresh() {
  name=$1
  mac=$2
  host=$3
  peer=$name-br
  ip netns del "$name" 2>/dev/null || true
  ip link del "$peer" 2>/dev/null || true
  ip netns add "$name"
  ip link add "$name" type veth peer name "$peer"
  ip link set "$peer" master "$lan" up
  ip link set "$name" netns "$name"
  ip netns exec "$name" ip link set lo up
  ip netns exec "$name" ip link set "$name" down
  ip netns exec "$name" ip link set "$name" name veth0
  ip netns exec "$name" ip link set veth0 address "$mac" up
  start_dhcp "$name" "$host"
  wait_lease "$mac"
  start_ping "$name"
}

stop_dhcp() {
  name=$1
  for pid in $(ip netns pids "$name" 2>/dev/null); do
    cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
    case $cmd in
      *udhcpc*) kill "$pid" 2>/dev/null || true ;;
    esac
  done
}

ensure() {
  name=$1
  mac=$2
  host=$3
  lab_clients="$lab_clients $mac $host"
  if known "$name" && link_up "$name-br"; then
    current=$(ip netns exec "$name" cat /sys/class/net/veth0/address 2>/dev/null || true)
    if [ "$current" != "$mac" ]; then
      echo "lab clients: replacing $name"
      fresh "$name" "$mac" "$host"
      return 0
    fi
    if has_cmd "$name" udhcpc && lease_has "$mac"; then
      start_ping "$name"
      echo "lab clients: $name already up"
      return 0
    fi
    echo "lab clients: restarting dhcp for $name"
    stop_dhcp "$name"
    start_dhcp "$name" "$host"
    wait_lease "$mac"
    start_ping "$name"
    return 0
  fi
  echo "lab clients: starting $name"
  fresh "$name" "$mac" "$host"
}

ensure ezui-kid 52:54:00:5b:b7:34 kids-laptop
ensure ezui-iot 84:00:ec:aa:bb:01 shelly-plug
# Resolve each leased dummy client from the router so the seen baseline
# includes both neighbors before tests start.
for client_mac in 52:54:00:5b:b7:34 84:00:ec:aa:bb:01; do
  client_ip=""
  i=0
  while [ "$i" -lt "$network_timeout" ]; do
    client_ip=$(awk -v mac="$client_mac" 'tolower($2) == mac {print $3}' /tmp/dhcp.leases 2>/dev/null | head -n 1)
    [ -n "$client_ip" ] && break
    i=$((i + 1))
    sleep 1
  done
  if [ -z "$client_ip" ]; then
    echo "lab clients: no lease entry for $client_mac" >&2
    exit 1
  fi
  i=0
  while [ "$i" -lt "$network_timeout" ]; do
    if ping -c 1 -W 1 "$client_ip" >/dev/null 2>&1; then
      break
    fi
    i=$((i + 1))
    sleep 1
  done
  if [ "$i" -ge "$network_timeout" ]; then
    echo "lab clients: no ARP response from $client_mac" >&2
    exit 1
  fi
done
# Definitions above contain only fixed MAC/hostname tokens.
# shellcheck disable=SC2086
PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 - $lab_clients <<'PY'
import json, os, sys, time
from pathlib import Path

from ezui.core.leases import normalize_mac
from ezui.core.seen import sample

values = sys.argv[1:]
if len(values) % 2:
    raise SystemExit("lab clients: invalid definitions")
path = Path("/etc/ezui-lab.json")
clients = [
    {"mac": normalize_mac(values[index]), "hostname": values[index + 1]}
    for index in range(0, len(values), 2)
]
data = {"version": 1, "clients": clients}
tmp = path.with_suffix(".tmp")
tmp.write_text(json.dumps(data), encoding="utf-8")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
deadline = time.monotonic() + float(os.environ.get("E2E_NETWORK_TIMEOUT", "60"))
while True:
    seen = sample()
    missing = [
        client["mac"]
        for client in clients
        if not (seen.get(client["mac"]) or {}).get("ip")
    ]
    if not missing:
        break
    if time.monotonic() >= deadline:
        raise SystemExit(f"lab clients: seen baseline missing entries for {missing}")
    time.sleep(0.5)
PY
