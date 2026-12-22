#!/bin/sh
# EZUI DHCP option-60 metadata hook. Sourced by OpenWrt dhcp-script.sh.
# Uses shell builtins only because the dnsmasq procd jail mounts a minimal root.
# OpenWrt maps /var/run/dnsmasq to /tmp/run/dnsmasq on the host.
# This file is sourced, so it must never exit the parent script.

_ezui_dhcp_hook() {
	local action raw_mac mac count rest ch path vendor out space
	case "${1-}" in
		add|old) action=${1-} ;;
		del) action=del ;;
		*) return 0 ;;
	esac

	raw_mac=${2-}
	mac=
	count=0
	while [ -n "$raw_mac" ] && [ "$count" -lt 20 ]; do
		rest=${raw_mac#?}
		ch=${raw_mac%"$rest"}
		raw_mac=$rest
		count=$((count + 1))
		case "$ch" in
			0|1|2|3|4|5|6|7|8|9|a|b|c|d|e|f) mac=$mac$ch ;;
			A) mac=${mac}a ;;
			B) mac=${mac}b ;;
			C) mac=${mac}c ;;
			D) mac=${mac}d ;;
			E) mac=${mac}e ;;
			F) mac=${mac}f ;;
			:) ;;
			*) return 0 ;;
		esac
	done
	[ "${#mac}" -eq 12 ] || return 0
	[ -d /var/run/dnsmasq ] || return 0

	path="/var/run/dnsmasq/ezui-dhcp-vendor.$mac"
	if [ "$action" = "del" ]; then
		: > "$path" 2>/dev/null || :
		return 0
	fi

	vendor=${DNSMASQ_VENDOR_CLASS-}
	out=
	count=0
	space=1
	while [ -n "$vendor" ] && [ "$count" -lt 120 ]; do
		rest=${vendor#?}
		ch=${vendor%"$rest"}
		vendor=$rest
		count=$((count + 1))
		case "$ch" in
			[a-zA-Z0-9._:/+,-]) out=$out$ch; space=0 ;;
			*)
				if [ "$space" -eq 0 ]; then
					out="$out "
					space=1
				fi
				;;
		esac
	done
	printf '%s\n' "$out" > "$path" 2>/dev/null || :
	return 0
}

_ezui_dhcp_hook "$@"
