# Test VM

Browser and integration tests run against a disposable OpenWrt 25.12 x86_64
QEMU VM. No external lab VM or manual snapshot restore is involved.

## Templates and runs

`make vm` ensures immutable QCOW2 templates under `.local/e2e/templates/`:

- the latest OpenWrt release;
- a pinned older OpenWrt release for upgrade tests.

Templates reuse the official image lookup, download, checksum, and cache helpers
from `scripts/openwrt_image.py`. Building templates needs root or
`CAP_SYS_CHROOT` plus the same image tools as `make install-on-disk` (`sfdisk`,
`e2fsprogs`, `chroot`, `qemu-img`). A template contains the stock OpenWrt image with
a grown root filesystem, E2E packages (`python3`, `adblock`, `conntrack`,
`lm-sensors`, `mdns-repeater`, `openssl-util`, `tailscale`, `kmod-tun`, `ip-full`, `kmod-veth`),
a generated SSH key, and WAN management forwards. It does not contain EZUI;
the current checkout is built and installed into every fresh overlay.

Each test invocation uses a QCOW2 overlay backed by the template under
`.local/e2e/runs/`. The runner selects a free loopback address, forwards SSH
and HTTP to dynamic ports plus LuCI on port 8080, provisions EZUI and mock
clients, and removes the overlay. Startup sweeps stale runs whose
owner process is gone, without locks.

Provisioning seeds `tests/e2e/fixtures/feed_catalog.json` so block-list
metadata/tags are deterministic without a live AI provider key; live AI key
validation tests skip when no key is configured. `tests/integration/restore_consumers.json`
pins the reviewed stock OpenWrt 25.12.7 consumer hashes for restore admission;
refresh it when the latest OpenWrt template release changes.

Each worktree has its own `.local/e2e/` state, so parallel worktrees can run
their own VMs concurrently.

## Topology

- BIOS/SeaBIOS VM, VirtIO disk, 512 MiB RAM, KVM when `/dev/kvm` is available
  and TCG otherwise.
- First NIC `eth0`: LAN bridge `br-lan` with stock address `192.168.1.1/24`.
- Second NIC `eth1`: WAN with DHCP from QEMU user-mode networking.
- WAN forwards TCP 22, 80, and 8080 to the LAN address.
- Mock clients (`ezui-kid`, `ezui-iot`) and integration-owned clients are
  network namespaces inside the VM.

No host bridge, host network namespace change, or exposed VM port is used.

## Test client

A network namespace on the router stands in for a child's laptop. It is not an
EZUI dependency.

```sh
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

This manual client is separate from the staging install's `ezui-kid` and
`ezui-iot` clients and from integration-owned clients. Cleanup requires
namespace, interface, hostname, and run ownership evidence; a MAC alone does not
establish ownership.

Randomized MAC check: set the address to `02:11:22:33:44:55` and run `udhcpc`
again.

Remove it with `ip netns del kid` and `ip link del vkid-lan`.

## Networks on the VM

Extra networks are bridge-backed private nets created from the Networks page. A
VLAN net stores its id on the bridge, joins optional untagged eth ports, and
creates an 802.1Q device per tagged port. The VLAN id and port roles are chosen
only when the network is created; after that they are read-only on the card. To
change them, delete the network and add it again.

## Upgrade tests

The pinned older OpenWrt template exists only for upgrade tests. Those tests
still install the current working-tree EZUI before exercising the upgrade, so
the template stays independent of the EZUI commit. Normal tests always use the
latest template.

`make test-integration` runs `tests/integration/test_upgrade.py` on the pinned
older template after the latest-template integration suite. It checks for an
OpenWrt update through EZUI's unified updater, installs it via `owut upgrade`,
waits for the reboot, and verifies the new release, EZUI files/configuration and
runtime packages, and grown root filesystem size are preserved. The Attend
Sysupgrade service is an external prerequisite; HTTP 529 overload, timeout, or
an upgrade still unfinished within the test wait are reported as explicit skips
rather than passing upgrade evidence.

## Restore acceptance and ownership

Test protections follow [CODING.md](../CODING.md#testing-and-delivery) and
[AGENTS.md staging and E2E workflow](../AGENTS.md#staging-vm-and-e2e).
Dummy-client preservation policy belongs in the test harness.

The browser harness snapshots VM state before restore cases and verifies it
after: complete network, DHCP, firewall, dropbear, uhttpd, adblock and system
UCI; EZUI config, test identity, `/etc/TZ`, `/etc/dropbear/authorized_keys` and
child profiles; and dummy-client lease/seen assignment.
The harness also verifies the test-lock identity before reporting success.
Restore admission requires no pending or failed maintenance record, and restore
completion is checked for maintenance residue before clean evidence.
Other browser cases may run an adblock restart in the background, so maintenance
is not part of the global protected baseline.
Production restore does not read installer-local `/etc/ezui-lab.json` or apply
test-only management, timezone or dummy-client policy.
It enforces only the documented product listener and network/Wi-Fi restrictions.
Test identity cannot be imported from backup.

Retained restore-browser admission failures require diagnosis from actual refusal
evidence. An inspection latch is not passing restore acceptance.
The valid-restore POST waits up to 600 seconds for cold application; a timeout
remains a failed, inspection-required outcome that retains ownership and records
no clean evidence.
Current WAN-forwarded topology can validate LAN rollback, while successful
direct-LAN handoff requires a LAN-reachable environment.

## Staging VM

`make install ROUTER=...` performs a plain product install on a real or staging
router. `make stage ROUTER=...` additionally applies staging-only mock clients
and management forwards for manual review on a non-hardware staging VM such as
the Unraid guest. Automated tests never target the staging VM.
