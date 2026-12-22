# Test VM

Browser and integration tests run against a disposable OpenWrt 25.12 x86_64
router VM. Host-specific setup (hypervisor, bridge names, management forwards,
and SSH keys) belongs in untracked local notes, not in this repository.

Reference lab setup:

- Image: OpenWrt 25.12.5 x86_64 `generic-ext4-combined.img.gz` (SeaBIOS, not the EFI image)
- Disk: raw VirtIO, grown to 1 GB, root partition expanded (see `docs/install.md`)
- First NIC `eth0`: LAN on an isolated bridge, address `10.99.0.1/24`, DHCP enabled
- Second NIC `eth1`: WAN with DHCP from an upstream network
- No root password, so the set-password page can be tested

Keep the LAN bridge isolated from production networks; do not expose the lab's
passwordless router to an untrusted network.

## Test client

A network namespace on the router stands in for a child's laptop. It is not an EZUI dependency. `ip-full` and `kmod-veth` are installed on this VM only.

```sh
apk add ip-full kmod-veth
ip netns add kid
ip link add vkid type veth peer name vkid-lan
ip link set vkid-lan master br-lan
ip link set vkid-lan up
ip link set vkid netns kid
ip netns exec kid ip link set lo up
ip netns exec kid ip link set vkid address 52:54:00:77:88:99
ip netns exec kid ip link set vkid up
ip netns exec kid udhcpc -i vkid -x hostname:manual-kid
```

This manual client is separate from the LAB installer’s `ezui-kid` and `ezui-iot`
clients and from integration-owned clients. Cleanup requires namespace, interface,
hostname, and run ownership evidence; a MAC alone does not establish ownership.

Randomized MAC check: set the address to `02:11:22:33:44:55` and run `udhcpc` again.

Remove it with `ip netns del kid` and `ip link del vkid-lan`.

## Networks on the VM

Extra networks are bridge-backed private nets created from the Networks page. A VLAN net stores its id on the bridge, joins optional untagged eth ports, and creates an 802.1Q device per tagged port. The VLAN id and port roles are chosen only when the network is created; after that they are read-only on the card. To change them, delete the network and add it again.

## Restore acceptance and lab ownership

Lab protections follow [CODING.md](../CODING.md#testing-and-delivery) and [AGENTS.md lab workflow](../AGENTS.md#lab).
Dummy-client preservation policy belongs in test harness.

The browser harness snapshots lab state before restore cases and verifies it after:
complete network, DHCP, firewall, dropbear, uhttpd, adblock and system UCI;
EZUI config, local lab identity, `/etc/TZ`, `/etc/dropbear/authorized_keys` and child profiles;
and dummy-client lease/seen assignment.
The harness also verifies the test-lock identity before reporting success.
Restore admission requires no pending or failed maintenance record, and restore completion is checked for maintenance residue before clean evidence.
Other browser cases may run an adblock restart in the background, so maintenance is not part of the global protected baseline.
Production restore does not read installer-local `/etc/ezui-lab.json` or apply lab-only management, timezone or dummy-client policy.
It enforces only the documented product listener and network/Wi-Fi restrictions.
Local lab identity cannot be imported from backup.

Retained restore-browser admission failures require diagnosis from actual refusal evidence.
An inspection latch is not passing restore acceptance.
The valid-restore POST waits up to 600 seconds for cold application; a timeout remains a failed,
inspection-required outcome that retains ownership and records no clean evidence.
Current WAN-forwarded topology can validate LAN rollback, while successful direct-LAN handoff requires a LAN-reachable environment.
