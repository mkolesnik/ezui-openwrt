#!/bin/sh
# Lab only. make install LAB=1
# Lab forwards from WAN to this router's SSH, EZUI, and LuCI ports.
# Also clear the root password so the VM returns to first-run setup.
set -e
passwd -d root >/dev/null 2>&1 || true
LAN_IP=$(uci -q get network.lan.ipaddr) || {
  echo "lab wan: no LAN address" >&2
  exit 1
}
LAN_IP=${LAN_IP%%/*}

forward() {
  id=$1
  port=$2
  label=$3
  uci -q delete firewall."$id" || true
  uci set firewall."$id"=redirect
  uci set firewall."$id".name="$label"
  uci set firewall."$id".src='wan'
  uci set firewall."$id".dest='lan'
  uci set firewall."$id".dest_ip="$LAN_IP"
  uci set firewall."$id".proto='tcp'
  uci set firewall."$id".src_dport="$port"
  uci set firewall."$id".dest_port="$port"
  uci set firewall."$id".target='DNAT'
  uci set firewall."$id".reflection='0'
  uci set firewall."$id".ezui_type='forward'
}

forward ezui_lab_22 22 'EZUI lab 22'
forward ezui_lab_80 80 'EZUI lab 80'
forward ezui_lab_8080 8080 'EZUI lab 8080'

uci commit firewall
fw4 check
/etc/init.d/firewall reload
