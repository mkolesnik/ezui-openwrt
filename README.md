# EZUI

**A simple, friendly web interface for your OpenWrt home router.**

EZUI replaces LuCI as the main admin UI on port 80 with a focused, plain-language interface for everyday home networking. It is built directly on UCI, so router configuration remains the source of truth, and LuCI stays available on port 8080 for advanced or hand-edited settings.

| | |
|---|---|
| **Router** | OpenWrt 25.12+ (x86_64) |
| **Backend** | FastAPI, Jinja2, Uvicorn, PyYAML — runs on the router's Python 3.13 |
| **Frontend** | Server-rendered Jinja2 templates with vanilla JavaScript and CSS (no build step) |
| **Languages** | English, Русский |
| **Configuration** | UCI plus `/etc/ezui/config.yaml` for EZUI-specific settings |

## Features

- **Dashboard** — live CPU, memory, disk, and connection gauges; WAN, LAN, custom-network, and Tailscale cards with traffic, ports, and uptime; known devices with traffic and pin controls; router OS and EZUI versions with combined software update status and a configurable automatic update schedule.
- **Networks** — LAN, WAN, and custom networks; physical port selection; DHCP pools and leases; pinned IPs with on-demand service discovery; per-network device lists; VLANs; IPv6 addressing; Tailscale VPN setup; cast and discovery reflection across local networks.
- **Firewall** — zone access rules, internet access toggles, device and global rules, and port forwards with presets for common home services. Stock and expert-mode rules are preserved.
- **Ad blocking** — bundled `adblock` integration with block-list bundles and individual feeds, allow/block domain lists, pause and restart controls, and optional AI-assisted feed descriptions.
- **Parental controls** — per-child schedules and Allow/Schedule/Block modes, a live device pool, firewall enforcement, and quick controls for pausing access.
- **Settings** — hostname, root password, SSH access and password-login switches, SSH key management with enable switches and temporary access timers, time and timezone, backup and restore, service restart, machine reboot, and automatic EZUI and router software updates.
- **English and Russian UI** — selectable from the header.

Wi-Fi configuration is not currently part of EZUI; use LuCI Expert mode for wireless and advanced UCI settings.

## Requirements

- OpenWrt 25.12 or newer, x86_64
- Root SSH access to the router
- Internet access from the router during installation (`apk` installs helper packages such as `adblock` and `tailscale`)
- About 150 MB of free space on `/` — stock x86 images are smaller than this; see [docs/install.md](docs/install.md) for resizing and disk image options
- A Linux build machine with Python 3.12+, `make`, and network access

## Quick start

On your build machine, from the repository root:

```sh
git clone https://github.com/mkolesnik/ezui-openwrt.git
cd ezui-openwrt
make install ROUTER=root@192.168.1.1
```

Next:

1. Open `http://192.168.1.1/`. If the router has no root password yet, EZUI shows a first-run page to set one (the same password works for LuCI).
2. LuCI remains available as a backup at `http://192.168.1.1:8080/cgi-bin/luci/`.
3. Use **Check for updates** / **Update now** on the Dashboard, or run `make install ROUTER=root@192.168.1.1` again to upgrade; `/etc/ezui` configuration and profiles are kept.

Always pass `ROUTER=root@<router-ip>` for your own router.

### Other installation methods

```sh
# Build a pre-baked OpenWrt disk image with EZUI (UEFI=1 for EFI; DEVICE can be /dev/sdX or an image file)
make install-on-disk DEVICE=/dev/sdX

# Build a bootable hybrid BIOS+UEFI offline installer ISO under build/live-cd/
make live-cd

# Remove EZUI from the router (PURGE=1 also deletes /etc/ezui)
make uninstall ROUTER=root@192.168.1.1
```

See [docs/install.md](docs/install.md) for prerequisites, disk image details, live CD usage, upgrades, and recovery.

## How it works

```
Browser (Jinja2 templates + vanilla JS)
        │  HTML forms, JSON status/actions
        ▼
FastAPI routes (ezui/web/)
        │  request parsing and rendering
        ▼
Domain logic (ezui/core/)
        │  validation, UCI transactions, files, service actions
        ▼
OpenWrt (uci, uhttpd, dnsmasq, fw4, adblock, Tailscale, owut)
```

- UCI is the source of truth; EZUI does not keep a parallel database for router settings.
- Core logic lives in `ezui/core/` and is independent of FastAPI and Jinja; routes in `ezui/web/` handle HTTP and rendering.
- Validation happens at the core write boundary, with atomic file writes and rollback protection where supported.
- EZUI binds only to selected LAN IPv4 addresses, never `0.0.0.0`, `::`, or WAN interfaces, and uses authenticated sessions plus CSRF protection.
- LAN address and prefix changes use a timed rollback flow so a browser that cannot reconnect at the new address can recover the previous configuration.
- EZUI installs itself into `/etc/sysupgrade.conf` so sysupgrade preserves the program and its configuration.

## Good to know

- **Single administrator:** EZUI is designed for a single LAN administrator using the router's root password.
- **Secrets in backups:** backup archives can include the AI API key and Tailscale node state; treat backup files as secrets. See [docs/backup.md](docs/backup.md).
- **Updates:** the combined updater checks signed GitHub Releases for EZUI and uses Attended Sysupgrade (`owut`) for OpenWrt and package updates. EZUI updates first and restarts only EZUI; router OS updates then restart the router. Manual `make install` remains available.
- **Rollback scope:** LAN address and prefix changes have automatic rollback; see [docs/lan-recovery.md](docs/lan-recovery.md).
- **Status:** active development. There are no production deployments yet, and configuration formats may change without migration.
- **Releases:** release tags are built and published by GitHub Actions; see [docs/releasing.md](docs/releasing.md).

## Project layout

```
ezui/core/          domain logic, UCI/system operations, firewall, adblock, parental, updater
ezui/web/           FastAPI routes and request handling
ezui/templates/     Jinja2 page templates
ezui/static/        CSS, vanilla JavaScript, icons, language catalogs
packaging/          procd init script and install/board hooks
scripts/            install-on-disk image builder, live installer, release helper
tests/              unit, JavaScript, integration, and Playwright browser tests
tests/lab/          staging and E2E mock network/dummy-client helpers
tests/e2e/          disposable QEMU VM templates and test runners
docs/               installation, backup, recovery, browser tests, releasing, test VM guide
```

## Development

```sh
make help
make verify
make test
```

`make verify` runs linting, formatting checks, forbidden-pattern checks, and JavaScript/shell syntax checks. `make test` runs the offline unit suite and JavaScript checks without a router. GitHub CI also runs QEMU-backed integration and browser tests.

Browser and integration tests run against disposable QEMU OpenWrt VMs:

```sh
make test-browser
make test-integration
```

`make vm` builds or refreshes the cached OpenWrt templates under `/tmp/ezui-e2e/templates/`; each test run uses a fresh QCOW2 overlay and removes it on exit. Browser coverage uses pytest, pytest-bdd, and Playwright; system integration tests cover router HTTP/UCI behavior and live feeds; disk and live-installer tests are enabled with `EZUI_DISK_TESTS=1`.

To deploy EZUI to a real or staging router, or add mock clients and management forwards for manual review on a non-hardware staging VM:

```sh
make install ROUTER=root@192.168.1.1
make stage ROUTER=root@192.168.1.1
```

`make install` installs the product only; `make stage` adds staging-only mock clients and forwards and must not be used on real hardware. See [docs/browser-tests.md](docs/browser-tests.md) and [docs/test-vm.md](docs/test-vm.md).

## Documentation

- [Installation and upgrades](docs/install.md)
- [Backup and restore](docs/backup.md)
- [LAN address recovery](docs/lan-recovery.md)
- [Browser tests](docs/browser-tests.md)
- [Releasing and versioning](docs/releasing.md)
- [Product design principles](DESIGN.md)
- [Coding principles](CODING.md)
- [Repository workflow and staging/E2E guide](AGENTS.md)

## License

EZUI is licensed under the GNU General Public License v2.0 only (`GPL-2.0-only`). See [LICENSE](LICENSE).

Copyright (C) 2026 Mike Kolesnik.
