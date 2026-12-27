# EZUI product design principles

Canonical product, UI, and user-facing behavior decisions for this repository.
All agents must read this file completely before reviewing or changing code, templates, static UI, packaging behavior, or tests.
Coding rules live in [CODING.md](CODING.md); repository operations live in [AGENTS.md](AGENTS.md).

## Precedence and recording

- This file is authoritative for product behavior, presentation, and user-facing interaction.
- A newer decision overrides an older one.
  When a new decision conflicts with older text here or in historical plans, logs, commit messages, or other documents, replace or remove the old rule in the same change; never leave both.
- Record product decisions here, not only in a local plan or commit message.
- Historical plans and logs record earlier decisions; they are not current product instructions.
- If code or tests disagree with this file, the file wins. Fix the code or tests instead of preserving the conflicting behavior.

## Product scope and model

- EZUI is a simple, friendly UI over UCI for a non-technical home administrator.
  Advanced or hand-edited UCI configurations belong to LuCI Expert mode, not EZUI.
- Wi-Fi configuration is outside current product scope.
  No SSID, wireless password, band, radio, or guest-Wi-Fi management is planned for now, regardless of underlying hardware.
- Implement EZUI's supported model, not OpenWrt's full configurability.
  Unsupported configurations do not justify extra features, compatibility paths, detection frameworks, or recovery machinery.
- This is active development with no production deployments beyond the disposable E2E VM.
  No migration code anywhere in EZUI, including backend, frontend, backup/restore, setup/install, packaging, scripts, tests, and lab tooling.
  Remove existing migrations, legacy-state adoption, obsolete-format readers, and compatibility branches; do not add replacements.
  Support current configuration/data formats and resource identities only.
  Do not preserve old EZUI state merely because it existed during development.
  Do not migrate or automatically clean up obsolete state during normal saves, startup, installation, or lab setup.
  Crash/kill recovery and durable continuation of a current-format operation remain required.
  Current resource lifecycle, scoped test cleanup, and current-format backup/restore remain supported.
- Frontend may impose stricter count, length, and editing limits to keep UI simple.
  Backend validates actual UCI, package, Linux, and filesystem constructs it manages, without mirroring frontend-only limits.
  This applies throughout product, including EZUI-owned parental profiles, schedules, and lists.
  Validate internal data for safe storage and references; frontend quotas do not become backend or backup-acceptance rules.
  Necessary request/parser resource bounds and security/integrity checks remain distinct from UI limits.
  Defaults follow owning construct's contract.
- UCI is the source of truth for router configuration.
  Different pages exposing the same setting operate on the same underlying configuration.
  Do not duplicate a rule into another section so a second page can display it.
- Pinned state is UCI DHCP host state, including hosts created through LuCI or the network page.
  Do not keep a parallel EZUI pin store.
- EZUI-created or EZUI-rewritten DHCP host reservations register `dns='1'` so pinned names resolve in dnsmasq.
  Device rows use the reservation name as the display name, falling back to lease or seen hostnames, then a Google Cast TXT friendly name or web app manifest `short_name`, then a valid `.local` mDNS hostname with `.local` stripped.
- Setup registers `/etc/ezui/`, `/usr/lib/ezui/`, `/etc/init.d/ezui`, and `/etc/rc.d/S99ezui` in `/etc/sysupgrade.conf` so sysupgrade keeps EZUI installed and enabled while preserving existing unrelated entries; uninstall removes the program and service entries while keeping configuration entries.
  Sysupgrade must still include EZUI's runtime packages and enough root filesystem space for EZUI and its preserved files, as Attended Sysupgrade does when given the device's root filesystem size.
  EZUI's automatic updater passes the root filesystem size computed from the router disk, capped at 1024 MB, so grown root partitions keep enough space.
- Each saved network card's Pinned IPs section always offers Pin services and an explicit Pin custom IP button at the right end of the table.
  The scan is on demand with no background auto-pin worker, and considers only devices currently visible in that card's Devices seen list under its seen-time and Show IoT filters.
  While scanning, the button is disabled without changing its label and a scanning toast is shown.
  Eligible devices have detected service evidence (mDNS, SSDP, or an open common service port) or classify as Network devices; cast/streaming devices, randomized MACs, existing reservations, invalid, router, network, broadcast, out-of-subnet, or duplicate addresses are skipped.
  Candidates are pinned immediately using the device display name (reservation, lease, or probe-derived fallback) or, only when none exists, a valid `.local` mDNS hostname with `.local` stripped and service/underscore labels ignored, then shown as ordinary editable pinned-IP rows.
- Pinned IPs and Devices seen on saved network cards are immediate, matching Dashboard Pin/Unpin:
  Devices seen rows offer a direct Pin IP action that creates the reservation immediately and hides the seen row while pinned.
  Pinned IP rows support inline Edit and armed Unpin IP actions (bobby-pin icon button, five-second two-click confirmation with `Click Unpin IP again to unpin <name>.` toast); the Pin custom IP button opens a hidden draft row that saves immediately when submitted.
  Cancelling a pinned-IP edit restores the saved row, and cancelling the add-row draft hides and resets it.
  Custom pinned-IP rows remain the normal way to add or edit a reservation manually.
- Each EZUI internal network has exactly one implementing bridge and exactly one firewall zone.
  The WAN zone containing `wan` and `wan6` for IPv4/IPv6 is the specific exception; the Tailscale zone is the dedicated exception for the virtual `tailscale0` interface without a bridge.
  No other shared zones are supported or handled; do not add shared-zone detection, rejection, migration, or lifecycle features.
- WAN, LAN, and custom-network port selectors offer physical ports only.
  VLAN subinterfaces and other virtual devices, including externally configured VLAN devices, are never port candidates.
  A VLAN-enabled network's tagged-port selector also chooses physical parent ports.
  Saving selected physical ports preserves other bridge members and existing port annotations.
  Removing a selected port that is currently connected requires confirming the field save again within five seconds with a confirmation toast.
  Physical means a wired NIC identified by its device class in sysfs, including DSA ports; do not infer physical ports from `eth*` names. Wireless and virtual interfaces are excluded.
- Read-only network cards show all physical port choices as disabled controls with the port name, owning zone label when applicable, and a green connected or red disconnected plug icon, wrapping in place so available ports stay visible. Dashboard port chips show the same name, zone label, and plug state; the Dashboard Tailscale card's `tailscale0` chip instead reflects Tailscale connection state.
- Custom network names preserve the entered ASCII case and use one letter followed by up to 11 letters, digits, or underscores.
  The network interface's UCI section key is the display name.
  Uniqueness checks and the reserved names `lan`, `wan`, `loopback`, and `tailscale` are case-insensitive.
- Tagged VLAN devices appear only as part of their owning VLAN-enabled network.
  EZUI manages complete lifecycle of its VLAN devices and bridge membership.
  VLAN ID is editable; changing it deletes old owned VLAN devices and creates replacements for selected physical parents under new ID.
  Update same logical network's bridge membership, preserving its identity, address, DHCP, and firewall settings unless separately edited.
  Preserve external VLAN devices; do not adopt them into selectors or delete them as EZUI-owned resources.
- Network address and prefix remain selectable in normal network-card view.
  Suggest next aligned private subnet after LAN, accounting for CIDR block size and existing subnet overlaps.
  Initially follow LAN prefix within supported new-network picker range.
  Examples: `10.99.0.0/24` suggests `10.99.1.0/24`; `192.168.0.0/24` suggests `192.168.1.0/24`; `10.99.0.0/23` suggests `10.99.2.0/23`.
  Keep suggested subnet distinct from router's usable host address within it.
- VLAN settings belong under network card's existing Advanced control, in their own titled "Virtual LAN (VLAN)" section with `?` help.
  The switch is labeled "Use VLAN".
  Help explains VLAN separates networks over a shared cable with compatible network equipment, and why administrator might use it.
  Within Advanced, the "Use VLAN" switch shows a toggle options card containing VLAN ID and tagged-port fields only while it is on; toggling only shows or hides the card and does not disable its controls.
  Unsaved toggles retain draft values for re-enable or Cancel.
  Saving VLAN off discards VLAN ID/tagged-port settings and deletes old owned tagged devices and memberships.
  Retain same ordinary network and its selected untagged physical ports; do not silently convert former tagged parents to untagged members.
- Each LAN and custom network has an IPv6 addressing switch last inside the DHCP fields toggle options card under the Automatic IP addresses section heading; new custom networks default off, while LAN defaults on.
  Turning it on sets `ip6assign` 60 on the network interface and enables `ra`, `dhcpv6`, `ra_slaac`, and `ra_flags` managed/other config on its DHCP section.
  Turning it off removes `ip6assign`, sets `ra` and `dhcpv6` to disabled, and removes `ra_slaac` and `ra_flags`; no global IPv6 prefix is handed out.
  This is addressing control only: access to other networks and firewall rules continue to cover IPv4 and IPv6, and help text must not imply IPv6 traffic is blocked.
  Saving applies network, dnsmasq, odhcpd, and firewall reloads as needed.
- WAN Advanced contains the "Get settings from ISP automatically (DHCP)" switch and, while that switch is off, a toggle options card with address/prefix, gateway, and DNS fields. The fields are hidden while DHCP is on.
  WAN defaults to DHCP, and new LAN and custom networks default to DHCP on.
- LAN and custom network Advanced contains the "Assign IP addresses automatically (DHCP)" switch with its lease-time, address-pool, and IPv6 fields in a toggle options card shown while DHCP is on.
- Port forwarding add row uses one dropdown in the Name cell: a placeholder, curated presets sorted alphabetically by visible label (Emby 8096 TCP, Factorio 34197 UDP, Home Assistant 8123 TCP, Immich 2283 TCP, Jellyfin 8096 TCP, Minecraft 25565 TCP, Minecraft Bedrock 19132 UDP, Navidrome 4533 TCP, Node-RED 1880 TCP, OctoPrint 5000 TCP, OpenVPN 1194 UDP, Palworld 8211 UDP, Plex Media Server 32400 TCP, qBittorrent 6881 TCP and UDP, Secure Web Server 443 TCP, Storj Node 28967 TCP and UDP, Terraria 7777 TCP, Transmission 51413 TCP and UDP, Valheim 2456-2458 UDP, Web Server 80 TCP, WireGuard 51820 UDP), and a final "Custom..." option.
  A custom name input is hidden by default. Selecting a curated preset hides and clears it, pre-fills the router port, device port, and protocol, and uses the preset label as the name; the device choice remains manual, and the prefilled ports and protocol stay editable. Selecting "Custom..." reveals and focuses the cleared name input and leaves ports/protocol as they are. Selecting the placeholder hides and clears the name input. The name is resolved from the selected preset's data-name or the visible custom input when submitting, and a missing name still fails validation. Editing an existing saved port-forward row keeps a plain name input, not the preset dropdown.
- Selecting never saves automatically; adding the row applies immediately when its add action is used. Dismissing the add row resets the draft, preset selector, and hides/clears the custom name input.
- EZUI's private-network picker offers new prefixes from /16 through /24 only, within the RFC 1918 blocks.
  A prefix already set outside that range in expert mode remains selectable for that network and is preserved on save; do not reject or rewrite it.
- Preserve stock/expert rules and redirects, and unrelated configuration.
  EZUI-owned rules and port forwards are fully managed through their `ezui_type` marker; zones and forwardings are fully managed by type.
  Typed writes replace their body; unknown options on EZUI-owned objects are not preserved.
  Mutate only resources owned by the operation; do not delete unrelated configuration.
- EZUI-specific config and profiles use their existing stores.
  Seen devices live only in `/tmp/ezui-seen.json`, never `/etc/ezui/seen.json`.
- Keep independent presentation preferences independent.
  Dashboard and each private network own separate seen-filter state, persisted in cookies.
  WAN has no device list or seen filter.
- Device classification labels Smart home, Streaming, Network, Container, and VM devices on a best-effort basis; vendor-name UI is out of scope.
  Curated OUI prefixes cover unambiguous smart-home, streaming, and network vendors (including Tuya, Daikin, Gree, Midea, Haier, Lumi, BroadLink, Meross, ecobee, Nest, Signify, Dyson, Roku, Sichuan AI-Link, Sonos, and network equipment); phones, laptops, tablets, and ambiguous makers such as Xiaomi, Lenovo, Apple, Samsung, and Google are not classified by OUI alone.
  Container and VM chips use exact standard MAC prefixes (Docker `02:42:`, QEMU/KVM `52:54:00`, VirtualBox, VMware, Xen, Hyper-V, Parallels, and Proxmox VE); generic locally administered/random MACs stay unclassified.
  Classification stops at the first confident check: Container/VM MAC pattern, OUI or name hint (randomized MACs only use a name hint), mDNS service, targeted SSDP, smart port, mDNS hostname fallback, then the weakest DHCP vendor-class hint.
- Local device probing runs in an in-memory rolling cache keyed by `(mac, ip, iface)`, independent of the seen refresh loop.
  The refresh loop registers current keys and drops changed or absent keys, resetting backoff.
  Every current local device is probed, including OUI-classified ones; unresponsive devices back off exponentially. Probe cache state is never persisted.
- mDNS lookup queries service types, the device's reverse address PTR record, and Google Cast TXT `fn=` friendly names, so a device that only advertises `<hostname>.local` is discovered and Cast devices expose their user-facing name.
- HTTP metadata probing reads a page's web app manifest `short_name` from the same host; raw page titles are ignored.
- Probe-derived names are bounded, sanitized display-name fallbacks only: mDNS hostname fallback accepts only valid `.local` names after stripping `.local`, ignores service/type labels containing underscores, and never overrides reservation, lease, or seen display names; Cast and manifest names are never classification hints.
- SSDP classification sends targeted M-SEARCH for DIAL, MediaRenderer, and Roku ECP on the device's LAN bridge with bounded timeout and packet count, matches responses by source IP within that network, and reuses a short-lived per-network cache; those targets classify as Streaming.
- DHCP option-60 vendor-class metadata is a last-resort hint only: dnsmasq `dhcpscript` is configured to the root-owned EZUI hook only when no dnsmasq section already has a `dhcpscript` option, and an existing expert script is preserved.
  Inside the dnsmasq procd jail the hook uses shell builtins and `DNSMASQ_VENDOR_CLASS` to write bounded, sanitized per-MAC metadata under `/var/run/dnsmasq` (OpenWrt `/tmp/run/dnsmasq`) on `add`/`old` and clear it on `del`.
  Explicit vendor tokens may classify smart-home, streaming, or network devices, but generic Android/phone vendor classes do not, and the hint never overrides MAC-kind, OUI, name, mDNS, SSDP, or port evidence.
- Cast & discovery is one global switch in Settings General, directly under Router name, not tied to any network card.
  It is stored as `cast_discovery` in `/etc/ezui/config.yaml` and defaults off.
  The switch is "Enable cast & discovery between networks" with `?` help: it lets devices on one local network discover cast, streaming, and other devices on other local networks; turn it on for Chromecast, smart TVs, speakers, or similar devices across networks; leave it off if all devices are on the same network.
  When enabled, discovery reflection runs across every non-WAN network except Tailscale; turning it off stops reflection. WAN and Tailscale are never included in discovery reflection.
  While reflection is active, EZUI lets mDNS and SSDP multicast discovery reach the local reflector on every non-WAN network except Tailscale, even when that network blocks other access to the router.
  Actual cast playback and control traffic still depend on Allow access to other networks and the other firewall rules.
  mDNS reflection uses the bundled `mdns-repeater` helper package, with EZUI's bundled multicast relay covering larger interface sets than its five-interface limit; SSDP reflection uses that bundled multicast relay.
  Setup and image construction install the helper package; runtime pages never run `apk`.
- Software updates cover both EZUI and OpenWrt/packages as one update experience. Settings General has the "Automatically update router software" switch directly below cast & discovery, off by default, with `?` help.
  Settings only configures the schedule and never initiates a check or update.
  Enabling shows the cadence, a router-local update time (default 04:00), and schedule controls for that cadence: Weekly weekday (default Monday), Monthly day (1-28 or Last day), and Custom every 1-6 days/weeks/months.
  Custom schedules anchor to the router-local date when the custom schedule is set or enabled; changing custom timing, enabling, or re-enabling resets the anchor, missed intervals are skipped, and monthly custom dates clamp to the end of shorter months.
  The chosen cadence time triggers one fresh combined check and installs only when at least one update is available; the chosen time is the user's quiet window and updates are never deferred using traffic detection.
  Combined checks verify the EZUI GitHub Release metadata (`ezui-release.json`) against its pinned Ed25519 signature and use Attended Sysupgrade metadata only (`owut check`); they include EZUI, OpenWrt release, and package updates, never build an image, and never restart the router. A failed component check fails the combined check and never displays as up to date.
  Installs update EZUI first when available, then use `owut upgrade` when router OS or package updates remain available; if only one is available only that component updates.
  EZUI updates install only a signature-verified manifest whose bundle matches the manifest SHA-256, schema, Python version, version, commit, and clean build metadata, with bounded download/extraction and safe regular-file extraction, then reuse `ezui.setup.install` for atomic replacement, health check, and rollback. EZUI-only updates restart EZUI and leave networks working; an EZUI update failure skips the router stage, while an EZUI success remains applied if the later router stage fails.
  Router OS/package installs use `owut upgrade` with the root filesystem size computed from the router disk and capped at 1024 MB; they update OpenWrt and packages only, restart only after a verified image is installed, allow one check or update operation at a time, never fall back to `apk upgrade` or another update server, and bound check and queue/build waits with timeouts.
  Setup and image construction install `openssl-util` for release signature verification; runtime pages never run `apk`.
  Dashboard Overview always shows both current versions (Router OS: v<version> and EZUI: v<version>) and combined update state. Its Settings gear button sits in the Overview card title tools before Hide and Reorder, linking to Settings General (no auto-edit). The update row keeps right-aligned Update now (shown only when an update is available) followed by Check actions matching the Adblock status row.
  Available components show a warning icon whose tooltip names the available version and/or package updates until that component finishes updating, including while an update is in progress; current components show a green check. Update-available router OS/package states show no restart consequence sentence on the Dashboard; EZUI-only updates say `Updating will restart EZUI, your networks will keep working.`
  Check results are cached in memory for a fixed 1 hour; showing the Dashboard, returning to it, or cache expiry triggers a check only when the cache is stale, while manual Check always forces a fresh check. Failed checks never display as up to date.
  Update now uses the armed confirmation mechanism (its label stays Update now while flashing; the toast asks for a second click) and starts the immediate combined install path with shared toast and inline status feedback.
  Dashboard states cover up to date, EZUI/OpenWrt/package updates available, automatic update scheduled, automatic updates off, checking, update in progress, check failed, update failed (including busy server and timeout), and retrying at a specific time. Up-to-date Dashboard states omit an `Up to date` label and say `Auto update on: <time>` when automatic updates are enabled or `Automatic updates off` when disabled; update-available states say `Updating on <time>` when automatic updates are enabled.
  Dashboard Overview lays out its date/time, uptime, WAN IP, and active connections as a headerless invisible table row in four desktop cells without separator dots, giving the WAN IP cell enough width to stay on one line while date and uptime stay compact; on narrow screens the cells stack vertically. The software update row uses the same invisible row for Router OS, EZUI, status text, and actions cells. Update now and Check keep their visible labels on narrow screens because the actions cell has its own row.
  Automatic check/update failures retry up to three times with 5/10/20-minute exponential backoff within one hour, then wait for the next trigger or cadence. Manual failures show toast/inline status without background retries; manual Check cancels pending automatic check retries and resets their backoff, and manual Update cancels pending automatic retries. ASU overload (HTTP 529) fails fast without touching the router.
  The active update operation and continuation plan live in `/tmp/ezui-update-state.json` (never `/etc/ezui`): they survive an EZUI service restart so the new EZUI continues the router stage and status, clear on router reboot so a finished router update is never replayed, and a missing file means idle. An operation capability authorizes status polling after the EZUI restart replaces in-memory sessions, and the result record expires or clears on the next check.
  Settings Operations has no update or check actions.
- Tailscale is an optional remote-access VPN card on Networks directly under the WAN card, titled "Tailscale (VPN)", with no global visibility setting.
  Setup and image construction install `tailscale` and `kmod-tun`; runtime pages never run `apk`.
  The card has no Edit/Save/Cancel control: its Enable Tailscale and Allow internet access switches apply immediately on change with the shared toast and a targeted card refresh, with the card title `?` help; dependent controls are hidden while Tailscale is disabled, and when enabled the card offers a Restart control to the left of Firewall that restarts the Tailscale service rather than bouncing the interface.
  Enabling creates and manages the `tailscale` interface (`proto none`, device `tailscale0`), the `tailscale` firewall zone (input ACCEPT, output ACCEPT, forward REJECT, no masquerade), and EZUI-owned forwardings.
  Disabling stops and disables the service only; it keeps the interface, zone, forwardings, and login state so re-enabling reconnects without signing in again unless the login expired or was revoked.
  EZUI never asks for or stores an auth key; when sign-in is needed it shows the Tailscale auth URL link from status, and the service is started with the router hostname, `--accept-dns=false`, `--accept-routes=false`, and `--ssh=false`.
  SSH over Tailscale follows the existing Settings "Allow SSH access" switch and Tailscale ACLs, with no Tailscale SSH server and no separate SSH control.
  The card's Status section is hidden while Tailscale is disabled. When enabled it shows Connected, Waiting for sign-in, Starting..., or Disconnected (Tailscale backend stopped, reporting the node offline for example when the WAN or coordination server is unreachable, or waiting for admin approval via NeedsMachineAuth) with a connected plug only when the backend is running and online, otherwise a disconnected plug; when connected it shows the router name, MagicDNS name, Tailscale IP, and a read-only list of other tailnet devices (not the router) with name, MagicDNS name, Tailscale IP, and online/offline state. Warning rows with their own warning icon cover unapproved advertised routes while connected (one row for the exit node when unapproved and one row for each unapproved subnet route), an expired node key, a node key expiring within 7 days, and pending machine approval; when any warning needs the admin console, a Tailscale Admin button with a cog icon at the right of the Status heading opens the router's machine page using its Tailscale IPv4 (falling back to the machines list when no IP is known). It does not show a port field or address field.
  `Allow internet access` is the same forwarding setting as the Tailscale zone card's WAN reach switch: it adds/removes the `tailscale` to WAN forwarding and controls `--advertise-exit-node`; it defaults on for first enable. Existing WAN-zone masquerade handles exit-node NAT; the Tailscale zone is never masqueraded.
  Home-network sharing advertises all local non-WAN EZUI IPv4 subnets, with default forwardings both ways between Tailscale and each local network; new local networks get those default forwardings while the Tailscale zone exists. Route and exit-node approval remains in the Tailscale admin console.
  The Tailscale zone is treated as a normal network everywhere else in EZUI: its Firewall zone card appears directly after the WAN zone card, matching the Networks page, and reach toggles, zone rules, and global rule network selectors include it normally.
  It is excluded from network cards/add-network pickers, local device lists, and Cast & discovery reflection.
  The Dashboard shows a Tailscale card like the WAN card in the Networks box only when Tailscale is enabled: port chip `tailscale0` with connected/disconnected plug, up time, Automatic address, Tailscale IP, MAC (or `-` when absent), and received/sent counters; its Restart control restarts the Tailscale service rather than bouncing the interface.
  The Tailscale devices table gives the Status column enough room for the desktop Online/Offline entries by keeping the IP address column about 10% narrower than the device and MagicDNS columns; mobile stacks the rows and uses the status dot after the device name.
  Backups include `/etc/config/tailscale` and `/etc/tailscale/tailscaled.state`; the state file is sensitive (mode 600) and backup/restore keeps node identity/login state and reapplies service enablement; no auth key is ever stored.
- Adblock is a core installed component.
  Setup and image construction install it; runtime has no install/uninstall state or package probe.
  Do not run `apk` from request, status, or update paths.
- The packaged adblock feed catalog is part of the supported image.
  Do not add empty-catalog UI states, fallbacks, or compatibility handling.
  A missing adblock package or packaged feed catalog is an installation failure, not a normal page state.
- No test identifiers, branches, values, or behavior belong in product frontend or backend.
  Staging and test setup belongs only in Make, scripts, and the test harness.
  Test-created resources are ordinary product resources and must render, edit, and delete like any other owned resource.
- Adblock always targets the WAN interface and updates its target when the WAN interface changes.
- Adblock block-list bundles are the primary control.
  Individual built-in and grouped feed lists, provider headings, and their explanatory text stay hidden until the existing Advanced control is on.
  Visibility never changes the selected feed set; changing the feed selection applies every selected feed, including hidden individual selections.
  Selecting an individual feed does not automatically open the catalog.
  Changing selected feeds or categories invalidates the cached lists for every affected feed source before applying, so the restart downloads the new selection instead of restoring stale category caches.
  After adblock restarts, EZUI reconciles the runtime active feeds and required feed caches with the saved selection and reports application failure when they do not match; the reported blocked count comes from the reconciled runtime state.
- Custom allow/block domains accept Unicode input.
  Normalize them to IDNA/punycode before validation and storage; stored lists remain ASCII.
- The Global settings and Block lists Advanced controls remember their open state independently in cookies.
- The WAN card saves the selected WAN port from its field editor.
  Saving a new WAN port validates it as a physical port, detaches it from any bridge that currently contains it (including the default all-LAN bridge), and assigns it to `wan` and `wan6`.
  An unchanged selection is still submitted and is a backend no-op.
- A baked disk image starts with every physical wired NIC in LAN and retains unbound `wan`/`wan6` interface sections and the WAN firewall zone so the WAN card remains available for port selection.
- The offline live installer is a shell script with pre-baked BIOS and UEFI `.img.gz` images and `sha256sums`, shipped inside the live CD.
  It requires no Python, chroot, or network; it verifies checksums and gzip integrity before modifying any target disk.
  It selects UEFI when `/sys/firmware/efi` exists and BIOS otherwise, with explicit override flags, lists physical whole disks with model, size, and transport, excludes live media, loop, RAM, and optical devices, and refuses mounted, swap, held, read-only, or non-512-byte-sector targets.
  It requires explicit confirmation, writes the image, grows the root partition and filesystem to the end of the disk, refreshes partition state, and prompts to reboot.
  Baked images avoid ext4 features introduced by newer e2fsprogs (`orphan_file` and `metadata_csum_seed`) so standard live filesystem tools can grow them.
- `make live-cd` builds a minimal Alpine-based offline live CD ISO in `build/live-cd/`.
  It is a single hybrid BIOS+UEFI ISO containing both prebuilt BIOS and UEFI images and the offline installer, boots into a minimal RAM environment without network access, and automatically runs the existing `install_live.sh` flow on the console (firmware auto-detected from `/sys/firmware/efi`; exiting to the shell allows overriding with `--bios` or `--uefi`).
  The live root includes the required disk and filesystem tools plus the ISO payload under `/ezui-live`; it does not use EZUI/LuCI or install packages at runtime.
  The ISO boots in Ventoy's normal mode as well as from a directly written USB stick, and the Ventoy stick itself is never offered as an install target.

## Adblock feed descriptions

- Adblock Global settings has no whole-card Edit mode: router DNS and Safe Search switches apply immediately on change with the shared toast while adblock restarts and controls stay locked until it settles.
- Adblock AI feed description controls live on the Ad blocking page in the Global settings card's plain Advanced section: a "Use AI to describe block lists" toggle with `?` help explaining what it does and what it needs, and an "AI API key" field with its `?` help and explanation inside a toggle options card shown only while AI descriptions are on, linking to how to get a key from the current provider. The API key input fills the remaining row width after its label.
- The AI toggle uses a per-field pencil/V/X edit control. Outside edit the toggle is read-only, the key card shows only the saved-key readout, and the API key input is hidden. Activating edit enables the toggle and draft state; the key readout disappears while editing and the API key input appears; saving or cancelling restores the saved-key readout. The toggle shows or hides the key card as a draft, V applies the toggle and key together, and X restores the saved toggle and key with the key card animating back to its saved state.
- Turning AI descriptions on requires a valid key, either already saved or entered in that save. A missing key is rejected without changing settings or the saved key.
- A newly entered key is checked with the AI provider on save. A rejected or uncheckable key reports an error toast without changing settings or the saved key, and the field editor stays open with the draft key for correction.
- Turning AI descriptions off stops new AI text while keeping already saved feed names, help text, and tags, and deletes the saved key.
- Show only a short prefix of a saved key or `<not set>` in the readout; while editing, the input starts blank with a masked placeholder, never displays the saved key, is plain text with no show-password control, and saving a blank field while AI descriptions are on keeps the stored key unchanged. A syntactically invalid replacement is rejected without changing settings or the saved key.
- Adblock Block lists and Always allow/Always block lists have no Edit mode: bundle checkboxes, individual feed checkboxes, and domain add/edit/delete rows apply immediately and refresh the card without a full page navigation while adblock restarts; each allow/block list uses an Add domain button and draft row.
- The Block lists card's Advanced title tools include Refresh descriptions to the left of the Advanced toggle. It is an immediate action that regenerates generated feed labels, help text, and tags while keeping existing generated text visible until replacements are stored; when AI descriptions are off or no API key is set, it reports an error toast and changes nothing. No extra warning or hint copy accompanies the action.

## Text and identifiers

- Human-entered text is UTF-8.
  Do not force ASCII or ban emoji unless the value is a technical identifier.
- Reject newlines, C0 controls, DEL, NEL, and Unicode line/paragraph separators in every single-line human field before trimming or normalization.
  Only deliberately multiline fields accept line breaks.
- Technical identifiers stay ASCII and follow their owning syntax: UCI section/option names, interface and bridge names, MAC addresses, hostnames, ports, and stored adblock domains.
- Firewall display names are human text, but the complete generated label must fit the nft comment budget after `fw4`'s prefix: at most 122 UTF-8 bytes.

## Languages

- Supported UI languages are English and Russian only.
  Do not add French, Hebrew, or other catalogs until explicitly requested.
- Russian top navigation uses the short labels «Фаервол», «Антиреклама», «Контроль детей», and «Эксперт», also used for their page headings.
- The top-chrome language picker shows the current language's flag and name, with a dropdown listing each language's flag and name, and saves the choice in the `ezui_lang` cookie.
  Initial language follows the saved cookie, then `Accept-Language`, then English.
  The language picker sits to the left of Expert mode and Logout on the right side of the desktop header menu.
  On mobile the language picker stays visible on the right side of the header and outside the collapsed hamburger menu; Expert mode and Logout remain in the collapsed menu.
- Server-rendered and browser-generated UI text share the JSON catalogs; a missing Russian translation falls back to English.
- Technical identifiers, command output, and untranslated backend detail remain English.
- Every user-visible string add, change, or removal updates the English and Russian catalogs in the same commit.

## Cards, lists, and actions

- Low-risk actions are immediate and never require whole-card Edit, Save, or Cancel.
  This applies to Firewall cards (zone policies, reach, masquerade, rules, and port forwards), existing Parental child cards (mode, name, schedule windows, and devices), Settings General and SSH keys, the Settings password field editor, immediate Settings week start and per-field timezone, and Adblock global flags, feed selection, and allow/block lists.
  Network cards use per-field edit controls instead of whole-card Edit/Save/Cancel: WAN port, WAN DHCP, LAN/custom ports, network address/prefix, DHCP (toggle and the complete DHCP options card), VLAN (toggle and the complete VLAN options card), and custom network name. Allow internet access is an immediate switch, not a per-field edit.
  Each network field shows a read-only view with a small pencil action; activating it shows that field's editable inputs/selects or unlockable toggle group with V/X actions to save or cancel.
  Per-field edit actions sit immediately beside the field value they edit on desktop, not right-aligned; table action columns remain the exception. Cancelling an edit animates any toggle/control cards it opened or closed back to their saved state.
  Only one field editor is open per card or form at a time; starting another field edit or another action there cancels the open field edit first, restoring its saved value, and continues that action; saving or cancelling it locks that field's controls again without exposing unrelated drafts.
  Only new-network and new-child creation use whole-card draft cards with Save/Cancel; no existing resource uses whole-card Edit or Save.
- Immediate controls save the single changed control, field, or row with explicit desired state to a targeted action endpoint and show the shared toast on outcome.
  An immediate request names only its target and desired value/list; the backend reads canonical current UCI state, validates, and applies only that action. Retries stay idempotent and unrelated fields, rows, hosts, and network settings are untouched.
  A row add, edit, toggle, or delete applies without a card Save; a server or application failure reports through toast or saved-state retry and restores or re-renders canonical state instead of claiming success.
  Immediate list mutations hide and reset their draft row when submitted so a further blank add-row editor never appears beside the saved row.
- Every immediate-action list that creates rows has a direct Add action button (for example Add rule, Add port forward, Pin custom IP, Add time, Add allowed/blocked domain, Add key, Add child) that reveals its draft row or form.
  Draft cards may still use inline add/edit rows for schedules and pinned IPs before the card is saved.
  Places that do not create rows use direct row actions or controls, such as Dashboard Pin/Unpin IP, Devices seen Pin IP, and known-device assignment.
  Immediate draft rows start hidden; dismissing an add-row draft hides and resets it and restores the empty-state sentence when no rows exist.
  Selecting or changing a draft row never saves until its explicit add/save action is used.
- Field editors and draft cards own their edit state independently.
  Editing, saving, or cancelling one card must not open, close, save, or cancel another card.
  Do not invent page-wide UI synchronization; serialize only operations that actually contend for the same UCI or backend resource.
- Entering or leaving a field edit or draft-row edit animates with a short fade and eased height; readout values, inline renames, and the SSH Add key textarea also drift up slightly.
  Editing controls, row edits, draft rows, and action buttons fade without moving, and eased height keeps toggle rows and their revealed toggle options cards anchored; reduced-motion users get the final state immediately.
- Table rows wipe in and out with a short fade when added directly or removed by an action, including rules, port forwards, domains, schedule times, pinned IPs, SSH keys, and device assignments; removing a table's last row wipes the table and its header into the empty-state sentence after server acknowledgement.
  Row deletions wait for server acknowledgement before animating removal, so rejected actions leave the row in place; saving an add-row draft cross-fades the draft row into the saved row instead of wiping.
- Successful immediate card actions update the affected card without a full browser page refresh, using canonical state or a targeted card refresh, and preserve unrelated page and card state.
  A successful draft-card Save or navigation may still perform a normal page load.
- Immediate row delete controls require the shared five-second two-click armed confirmation, keeping their label and flashing while armed; draft-card row deletes remain direct because cancelling the draft card discards them.
- A read-only list with no rows shows one plain empty-state sentence and no table header.
  A draft-card list shows its table, header, rows, and add/draft controls; cancelling the draft card restores the prior empty state.
  An immediate list keeps the empty sentence and Add button until its draft row opens; cancelling or completing the draft restores the empty sentence or the saved-row table.
  Apply this to every list, including pinned IPs, firewall rules, port forwards, global/device rules, adblock domains, SSH keys, and parental devices; the schedule table stays available with its Add time button because rows are its only editing surface.
- Tables share one cell typography, size, color, and wrapping style across the app; do not shrink or mute individual data columns. Action cells right-align their controls on desktop, inline form controls keep their own sizing, and narrow screens use the shared stacked label and action layout.
- Field labels beside values keep the original non-bold ink label text with a trailing colon on desktop; narrow-screen stacked labels use the shared 16px ink label style without a colon.
- Known devices on Dashboard and Devices seen on network cards support clickable column-header sorting.
  Dashboard sorts by Device, Address, Down, and Up; network Devices seen sorts by Name, MAC, and Address.
  First click on a header sorts ascending; clicking the active header toggles descending and back.
  Names sort case-insensitively with natural numeric runs, MACs compare case-insensitively, addresses sort numerically as IPv4, and rates compare numeric bps.
  Missing or invalid values stay last in both directions.
  Sorting is local to each rendered table, resets on reload, leaves server data, filters, and cookies untouched, and remains applied when Dashboard live updates replace device rows.
- Lock only the control and shared state whose desired value is pending.
  Do not use a page-wide busy flag or disable unrelated rows and cards.
  During adblock pause, restart, pending application, or unavailable status, lock the enabled switch, Pause, Restart, and the page's adblock configuration controls until settled.
  Adblock loading alone does not lock configuration.
  While an existing parental child action is pending, lock that child's controls; other children stay usable.
  A disabled control must visibly appear disabled.
- Setting switches share one label style and row layout: 16px ink label text, switch vertically centered with its label and any adjacent help `?` on all screens, native label click toggling, wrapping labels, and static labels that name the setting instead of changing with on/off state.
  Static toggle labels are "Get settings from ISP automatically (DHCP)", "Allow internet access", "Assign IPv6 addresses", "Assign IP addresses automatically (DHCP)", "Use VLAN", "Allow local DNS domains", "Allow SSH access", "Allow SSH password login", "Enable Tailscale", "Block ads", "Allow access to the router", "Allow the router to connect to this network", "Allow the router to use the internet", and "Automatically update router software".
  Help `?` buttons sit outside the switch label; revealed help text appears below the toggle row, left-aligned with the switch, with one sentence per line (short related sentences may share a line with a semicolon).
  Narrow screens align each switch label with field labels at the card's left edge and keep any existing help `?` and the switch as one trailing cluster with `?` immediately left of the switch; clicking help never toggles the setting.
  Exceptions: Advanced and Show IoT are checkbox chips; SSH key enable switches have no visible label; compact TCP/UDP protocol switches keep tighter spacing; section-heading `?` help stays in the heading.
- Narrow screens stack setting fields with the label above a full-width control using the same 16px ink label text as switches; existing field help stays beside its label text even when the label wraps instead of clipping or aligning to the card edge. Network card Port, Ports, and Network fields put their label on its own line above all controls, with port choices and address inputs staying side by side beneath it like on desktop. Single-field edit controls stay on the same row as the edited value, aligned to the right edge of their field; non-editing fields show only the pencil while editing fields show only V/X. On narrow screens every edit, pin, unpin, add, save, cancel, delete, and other action control is icon-only without visible text or button styling, aligned to the right of its owning field or row; table add-row buttons that live on their own row keep their visible labels and button styling.
  Stacked tables and data lists on narrow screens use that same 16px ink label style for column labels, including draft, staged and editing rows; values wrap with no marquee animation. Table row action controls (edit, pin, unpin, save/add, cancel/V/X, and delete) appear at the top-right of the row, aligned right and vertically centered against the first stacked label/value block (`name:<br>[value]`) while the remaining fields continue below full-width; long action labels never show on narrow screens, controls stay icon-only without button styling, and the first cell stays readable. Table add-row buttons at the end of tables keep their visible labels on narrow screens. SSH temporary-access/add-key save and cancel controls are icon-only on the final row aligned right; the Add key button stays labeled and right-aligned.
  Adblock feed list names wrap on narrow screens instead of clipping or marqueeing.
  Section headings, including Tailscale Status/Devices on your Tailscale network and Devices seen on this network, have the shared bottom rule on desktop and mobile.
  Dashboard gauges keep the desktop value/subtext proportion on narrow screens; gauge subtext is 30% larger than the desktop baseline and gauge values round to whole numbers with no decimals.
  Padding and margins are reduced by a quarter across the interface on desktop and mobile for denser spacing, except desktop cards and panels keep the original 1rem outer bottom margin while narrow screens use the reduced 0.75rem margin.
  Page content keeps the reduced desktop and mobile outer padding; only card and panel outer margins differ by viewport size.
- Controls that reveal dependent options in place put only the dependent options inside an inset toggle options card within their owning card, leaving the revealing inline switch or button outside it. This covers the Adblock AI API key, WAN static fields while ISP DHCP is off, network VLAN and DHCP fields (including the IPv6 switch at the end of the DHCP card), Settings auto-update schedule, SSH password login and keys under Allow SSH access, and the SSH temporary-access panel and add-key form. Advanced sections and Settings cards themselves stay plain, not inset cards.
  Help text belonging to a field inside a toggle options card appears inside that card. Toggle options cards wipe down when shown and wipe up when hidden, except the SSH Add key form uses the shared field-edit fade/drift and eased-height transition. Toggling only shows or hides the card and does not enable or disable controls inside it; field-edit locking stays separate.
- Buttons in a shared toolbar or action group have the same height on desktop and mobile whether their labels, icon-only contents, or aria-label tooltip text are shown; the Settings gear uses the standard action icon size.
- Buttons in the armed two-click confirmation state keep their labels and flash slowly between full and half opacity while armed; the confirmation toast explains the second click, and disarming on confirmation, timeout, or cancellation returns full opacity (unless the user prefers reduced motion).
- The login page keeps Sign in right-aligned in its form card and shows failed-login and field-validation messages as separate warning boxes with warning icons under the form card, outside the field grid, so errors have spacing and never squeeze the input fields.
- Dashboard pin/unpin stays on the dashboard and locks only the clicked or queued row.
  On narrow screens the device kind/kid chips sit at the right of the Device-row content, vertically centered against the combined "Device" label and device name block rather than only the name line; the Pin/Unpin IP control follows the shared top-right row-control placement as a plain icon, vertically centered against that first Device block. Unpin IP uses a bobby-pin icon with a diagonal strikethrough on desktop and mobile and requires the shared five-second two-click armed confirmation; it keeps its visible label on desktop and flashes while armed, while remaining icon-only on narrow screens; its confirmation toast explains the second click.
  Tailscale device rows show the status dot immediately after the device name on narrow screens and hide the Online/Offline text there.
  A browser-side queue is a responsiveness optimization, not state ownership.
- Desktop navigation uses compact horizontal spacing and shows a straight faded green underline on hover across links and controls including language and logout, matching the current-page underline, so the destination is clear before clicking. The collapsed mobile menu shows the same current-page and hover underline.
- Frontend controls send explicit desired state.
  Backend does not invert stored state when the request omits a desired value.
  Reject missing or invalid required state without mutation.
- EZUI is single-user.
  Do not build or test multi-writer, rapid-repeat of an action the UI locks, or other UI-prevented behavior.
  A deliberate browser queue for independent controls is allowed only as the responsiveness optimization described above.
- Desired-state actions are idempotent.
  Repeating an identical save, add, remove, or retry produces the same stored state and is a no-op: no duplicate entries, bytes, or queued side effects.
  A draft-card save publishes the complete requested new card; a single-item action publishes the requested end state.
- A pending feature action stays locked until status reports it settled and the actual state matches the requested desired state.
  A failed action clears its unconfirmed desired state and restores controls for retry.
- Every field editor Cancel restores the complete edit-start state of that field's editable controls, including dynamic selects, hidden inputs, readouts, toggles, and widgets; `form.reset()` alone is not sufficient.
  An open inline row Cancel restores that row; an open add-row draft is dismissed and reset.
  Cancelling a field edit animates toggle options cards that it opened or closed back to their saved state.
  Every draft-card Cancel resets the complete new-resource draft and removes the draft card.
  Immediate actions are outside editor state; Save and Cancel never undo a completed action.
- Frontend action outcomes use the shared toast.
  Do not add inline per-card status fields for action results; persistent recovery warnings may stay inline.
- The warning-desc control is a yellow triangle `!` with dark-red explainer text and the same interaction as the existing `?` help control.
  Use it wherever a warning applies, and show the warning wherever the state is visible, including before save.
  Random-MAC devices show their MAC and warning in the device list both before and after saving.
- Settings General has no whole-card Edit/Save/Cancel.
  Router name is read-only with a small pencil action; activating it shows the editable input with V/X actions to save or cancel, and the editing input stays on one line without wrapping.
  Cast & discovery, automatic update enable, automatic update schedule fields, trusted local DNS domains, SSH access, and SSH password login apply immediately on change with the shared toast without a full page reload.
  "Allow SSH access" reveals a toggle options card containing "Allow SSH password login" and SSH keys only while SSH access is on.
  "Automatically update router software" reveals its schedule fields in a toggle options card only while enabled.
  Each SSH option and the SSH Keys heading have `?` help inside that card explaining its effect and safe default.
  SSH password login is one switch writing both Dropbear `PasswordAuth` and `RootPasswordAuth` `on` or `off` and restarting Dropbear.
  Turning password login off requires a second confirming click within the five-second armed window; disabling stays allowed even with no authorized keys because EZUI and LuCI remain available on the LAN.
- Trusted common DNS domains toggle lives directly in Settings General and defaults off in `/etc/ezui/config.yaml`.
  It manages `sslip.io` and `nip.io` in both dnsmasq `rebind_domain` and the adblock allowlist, preserving unrelated expert values, comments, and lines.
  Turning it on adds missing managed entries; turning it off removes only managed entries.
  Toggling it applies dnsmasq reload and adblock restart only when corresponding entries changed; retry application reconciles derived entries from the saved toggle.
  Startup reconciles managed entries to the saved toggle, so configs without the setting start without the managed domains.
  Help explains these domains are usually used for development and attackers can also use them to reach devices on the LAN, so users should keep the switch off unless they need it.
- Settings Password keeps the current-password row always visible: when a password is set the current-password input and show-password control are shown; when none is set an explicit `<empty>` marker is shown.
  The card's pencil field-edit control sits beside the current-password value; activating it opens a toggle options card containing the new and repeat password fields, their live rules, and all associated text. The card disappears when editing is saved or cancelled.
  Cancelling closes the field editor and resets the fields and reveal state. Successful changes update the current-password row, close and reset the field editor, and show the shared toast; invalid client input is blocked before submitting, and backend rejection reports the error while leaving the field editor open for correction.
- SSH keys use the row UI with a disclosure toggle for the full key blob, enable switch, clock button with live countdown, click-to-edit inline comment, type/options chips, Add key button with textarea form, and disabled rows dimmed. The revealed full-key text and temporary-access panel are full-width toggle options cards beneath the key row rather than indented under the disclosure control.
  On narrow screens the temporary-access panel puts Days and Hours labels above their option groups rather than trailing after the option buttons, and its save/cancel controls sit on the final row aligned right as icon-only controls without button styling.
  On narrow screens the key disclosure `>` sits immediately left of the key name on the same line, while the SSH key allow/timer/delete controls align right on the next line as icon-only controls; the add-key form stacks its textarea above the save/cancel controls on the final row aligned right as icon-only controls, and the Add key button is labeled and right-aligned.
  Enabling, disabling, timing, adding, deleting, and commenting keys all apply immediately with success/error toasts and without card Edit mode; existing rows update in place and add/delete re-render the list.
  A key without a comment shows its type and short fingerprint. Each key has an enabled switch and can be given a temporary-access timer using day presets 0 through 7 and hour presets 0, 1, 2, 4, 8, and 12; Dropbear does not enforce expiry, so EZUI stores a deadline token at the end of the key comment and disables due keys at startup and on a periodic five-second scan.
  The clock opens an inline timer panel with no extra hint that a timer enables the key; setting a timer enables the key, and the timer confirmation button is labeled Enable on desktop and icon-only on narrow screens. Deleting an active timer requires a second armed click; disabling a key or removing its timer clears its deadline token, and a saved timer must be removed before another timer is set.
  Turning off or deleting the last enabled login key requires a second confirming click within five seconds and reports a warning toast; deleting a key always arms first.
  The SSH keys section shows a warning when the only enabled login key has a timer or when no login key is enabled; keys with `@cert-authority` or `@revoked` options are preserved and do not count as login keys; invalid key-file lines are counted in a hint and left unchanged.
  Disabled keys are stored as commented `# ` lines in `/etc/dropbear/authorized_keys`; EZUI preserves comments, options, unrelated comment or invalid external lines, and untouched key lines.
  Key changes reject a stale page after the keys file changed.
- Settings Backup and restart has no Advanced control and shows Download backup, Restore backup, Restart, and Restart services centered in one wrapping row.
  Service restart and machine reboot remain separate actions and recovery contracts.
- Every password input has a show-password eye control inside the input at its right edge.
- The parental device pool is live.
  Removing a device from a kid, assigning one from the pool, or deleting a kid with assigned devices updates "Other known devices" immediately without a page reload and saves the existing child immediately.
  Both the child's devices table and the "Other known devices" table show a matching IP address column, leaving it blank when no current address is known.
- Child names are UTF-8 and up to 32 Unicode code points.
  Store and show the full name in the profile and UI.
  Generated firewall labels may truncate only the name portion to stay within the nft comment budget; UCI rule keys remain child-ID based.
- Parental child state is one temporary mode: Schedule, Allow, or Block.
  The all-children control is a bulk action over those child modes; mixed modes are shown as individual, with no separate global block state.
- Parental Schedule/Allow/Block tri-state controls are immediate actions that match regular buttons in height and font; color distinguishes the selected option (white when unselected, colored when selected).
  This is mandatory product behavior, like adblock Pause/Restart; no card Edit mode changes action semantics.
  On narrow screens the tri-state controls show their icons only while keeping accessible labels.
  Individual and all-children mode actions persist and apply the requested mode immediately without touching any other form state.
  Mode is never an editable draft field.
  Existing child cards have no Edit/Save/Cancel: schedule windows (Add time button, inline edit, delete), assigned-device add/remove, click-to-rename, and mode all apply immediately.
  The child name is click-to-rename with Enter/blur commit and Escape cancel; Delete remains on the card header.
  Unsaved new-child draft cards do not show a tri-state control and cannot stage mode changes; a child must exist before mode actions can run; the new-child draft card keeps Save and Cancel for the whole unsaved child.
  Pending actions lock only controls sharing the affected child state until the outcome is known.
  New-child draft card keeps the name input, Save, and Cancel controls on one row on desktop and mobile; the name input fills the remaining width with a minimum of 8rem (half the previous 16rem cap).
- Each child with resolved devices keeps one block rule and its allowed-time rules.
  The block rule is active for Schedule and Block and disabled for Allow; allow rules are active for Schedule and Allow and disabled for Block.
  Allow rules precede the block rule; traffic inside an allowed window is accepted before the block rule is reached.
  Applying a child change replaces that child's allow and block rules; a mode change only toggles `enabled`.
  For a child whose saved policy is not yet applied, a manual mode action applies the complete saved policy.
  The week bars are rendered in the browser from the stored schedule.
- The open global parental API toggle blocks every child; clearing it returns every child to its schedule.

## Copy and presentation

- User-facing copy describes the user's outcome and available controls.
  Do not expose backend mechanisms, file formats, service internals, application order, or recovery implementation in explanatory prose.
- Toggle and field help says what the setting does and when to use it, using everyday words such as "internet" instead of "non-WAN" and "list" instead of "hosts file"; keep technical terms where the setting itself requires them.
  Include when to keep a setting on or off and when to flip it where changing the default can surprise users.
  Do not spend help text on orthogonal controls or on what the setting does not do; phrase per-card copy from the edited item's point of view, such as "devices on this network".
- Use "pinned IP" consistently in user-facing copy for DHCP host reservations, matching the Pin IP action.
- Firewall zone policy switches and rule Allow toggles store `ACCEPT` when on and `REJECT` when off.
  Existing stored `DROP`/Ignore values display as off (blocked) and are normalized to `REJECT` when the card or row is saved; users choose only allow or block.
  Rule tables label the action column "Allow?" and each rule toggle "Allow"; rendered, restored, and saved rule rows keep the Allow toggle enabled.
  The WAN card's description is hidden behind a `?` help control on its title, and all firewall help text describes the toggle/switches rather than an Allow/Block/Ignore dropdown.
  The WAN zone card can also allow access to the router through its Allow access to the router switch.

## Saves and recovery

- Ordinary saves commit and apply immediately.
  Distinguish saved configuration, successful application, and observed traffic enforcement.
  Report partial failure honestly and retry current saved state without duplicate mutation.
- Only LAN address/prefix transitions receive timed rollback.
  The backend restores prior working affected state if the initiating browser does not reconnect and acknowledge the exact change within 60 seconds.
  The watchdog survives request/EZUI restart; ordinary traffic and health probes never confirm a change.
  Startup recovery preserves an active transition without discarding its state or extending its deadline.
- The frontend verifies the intended router/change at the new address before handoff.
  Bound requests and timers; after 90 seconds recover at the original origin if rollback is verified.
  If recovery cannot be verified, expose actual failure and retry guidance.
- Do not add generic confirm/revert timers, automatically move forwards targeting the router itself, rewrite uhttpd listen addresses, or add a Host allow-list.
  Reconnect needs narrowly scoped browser policy, never a global permissive CORS exception.
- Machine reboot and service restart are separate actions and changes.
  An accepted request is not completion.
  Show one success toast only after required recovery is verified; restore usable controls on failure.
- Reboot observation requires ready new boot identity, with outage observation when sampled.
  Changed ready boot can prove fast reboot when polling misses downtime; old healthy boot or transient request failure cannot.
- Service restart covers deliberate OpenWrt runtime service inventory/order, including LuCI and EZUI, without rebooting the machine.
  Require matching completed operation, restarted required services ready, and unchanged boot identity.
  Authoritative restart evidence can prove fast recovery when polling misses interruption.
  Do not blindly restart every init script or fall back to reboot.

## Security and fixed behavior

- Every user-initiated configuration save is logged at INFO level with what changed, such as the UCI config, section, and option with old and new values or the affected file/list entries, and its outcome: saved, applied, queued, or failed.
  Failure and rollback paths are logged too, including rollback-incomplete recovery.
  Passwords, keys, tokens, and other secret values are never logged; logs only record that they changed.
- Bind EZUI only to selected LAN IPv4 addresses.
  Never bind `0.0.0.0` or `::`; refuse WAN-zone interfaces.
  LuCI remains the backup UI on its configured port, normally 8080.
- Authenticated HTML POSTs require a CSRF token.
- Preserve shared EZUI/LuCI root-password behavior.
- LAN reconnect capabilities authorize only the matching transition and never grant a login session.
- A locked root hash (`!` or `*`) has no EZUI unlock path.
  Show a general login error; recovery uses SSH.
- Keep the intentional open LAN parental API/quick controls and `devel_unauth` until deliberately changed.
  Do not turn correctness fixes into an authentication redesign.
- The parental editor and backend support same-day windows only (`start < end`); overnight windows are not supported.
  `00:00–24:00` represents a full day. Overlapping windows are merged for status; identical windows may share one allow rule across days.
- Dashboard gauges refresh every second.
  Compute live CPU/interface rates from consecutive samples; never sleep inside an HTTP request path.
  If no fresh delta is available, reuse the last computed rate for at most 60 seconds, then show no rate.
  Keep polling for this; do not add SSE or another streaming lifecycle for a single-user LAN page.
- Dashboard requests include device inventory and interface uptime only when frontend sends explicit flags on the existing live-status call.
  Keep gauge updates every second and request both on their existing slower cadence.
  Without a flag, backend skips that computation and payload.
- Display router time from backend timestamp, advanced locally using elapsed frontend monotonic time.
  Do not poll backend merely to tick displayed clock.
  Reuse available backend samples; page load or return from background may refresh sample.
- Time settings have no whole-card Edit/Save/Cancel or card Save button.
  Week starts on stays a visible select and saves immediately on change with the shared toast without changing the clock; it has no edit control and keeps its colon on desktop.
  Timezone stays visible as a read-only value with a small pencil action; activating it shows its editable selects with V/X actions to save or cancel. The timezone edit control sits beside its value on desktop, and immediate saves apply the timezone or week start without changing the clock.
  The Use browser time action resolves the browser timezone and week start, saves that timezone and week start immediately, and synchronizes the router clock from current browser time; a browser timezone missing from the router catalog reports a toast and changes nothing.
  Displayed clock remains based on router time until backend applies synchronization.
- Immediate actions, including Adblock and parental tri-state actions, use explicit desired state and the shared `X-EZUI-Submit` JSON response presentation; rejected input changes nothing.

## Firewall semantics

- Firewall objects are typed UCI sections: `zone`, `rule`, `redirect`, `forwarding`.
  EZUI lists and modifies only its own objects.
- Firewall zone input/output/masquerade and reach switches, rule Allow switches, port-forward TCP/UDP switches, port-forward add/edit/delete rows, and zone/global/device rule add/edit/delete rows apply immediately with no whole-card Edit/Save/Cancel; zone settings still refuse disabling input on an EZUI listen interface.
- `ezui_type` is EZUI's deterministic ownership marker for `rule` and `redirect` sections:
  `rule` (regular page rules), `parental` (parental rules), `service` (DNS/DHCP access), `forward` (port forwards).
  Never infer rule/redirect ownership from section names; preserve stock/expert rules and redirects without the marker.
  `fw4` reports it as an unknown option and ignores it; that diagnostic is accepted.
- Zones and forwardings are EZUI-owned by type; expert mode does not create a different zone or forwarding shape.
  Preserve unrelated configuration.
- Immediate zone, rule, and port-forward actions address one zone field or one `ezui_type=rule`/`ezui_type=forward` row with explicit desired state; the backend reads canonical rows and applies only that action.
  Immediate firewall actions refresh affected card state in place without full-page navigation.
  Preserve stock rules, DNS/DHCP service rules, parental `ezui_pc_*` sections, and other EZUI-owned sections.
- Firewall page rule grouping (global/device/zone-rule) is presentation, not domain or business logic.
  The web layer carries an `ezui_section` category (`global`, `device`, `zone`); zone ownership is the rule's `src`, so renames follow existing source rewrites.
  The backend applies the web-provided category and optional source scope; it does not derive the grouping.
- Device rules have specific addresses and take their network from the device.
  Only current owned rule shapes are supported; remove legacy address-only rule handling rather than preserving it.
  Unrelated saves do not add zones.
- Internet access is forwarding to the WAN zone and represents the same setting on network and firewall cards.
  It never changes zone forward policy to `ACCEPT`.
  New networks use forward `REJECT`; LAN stays `ACCEPT`; WAN stays `REJECT` with masquerade enabled.
  Home/WAN cards have no Forward control; an omitted forward leaves the stored value unchanged.
- Access to another network is one forwarding; presence means allowed.
  Advanced contains Input, Output, and masquerade switches; reach remains visible. The WAN description is title help.
- Zone input means access to the router; output means router access to the network.
  Both use on = allow (`ACCEPT`) and off = block (`REJECT`) switches.
- `<any network>` stores `*`; only `<this router>` leaves destination unset.
  Both ends set, including `*`, without a device address means a global network rule.
  Any device on a side is `*` for that side.
  Do not check firewall rules for duplicates.
- Port commas become spaces.
  Empty port matches every port and stores `tcp udp icmp`; a filled port stores `tcp udp`.
  Reject 0, 65536, reversed ranges, empty tokens, and letters.
- A port forward needs a name and TCP or UDP or both.
  Protocol occupies one cell with TCP/UDP switches; destination network follows the chosen device.

## Product proof and validation

- The browser is the product proof.
  Every normal user flow must have a real Playwright scenario against the disposable E2E VM, not a route mock and not only a backend call.
- Backend, unit, and integration tests remain required for invariants, failure injection, rollback, transactions, and security.
  They are supporting evidence, never the only proof that a user-facing flow works.
- If a flow cannot be exercised through the browser, fix the UI or the test environment first; do not call a backend-only test equivalent coverage.
- All fields written to UCI are validated at the core use-case write boundary against the option's contract.
  HTML `pattern`/`maxlength` and editor count limits may be stricter for UX; they do not define backend acceptance.
  Internal fields are validated against actual storage/use requirements; labels do not inherit UCI section-name restrictions merely because they appear in UI.
- Tests assert product behavior, never test-harness values or constants.
- Browser tests cover representative normal flows and visible outcomes.
  Unit and integration tests cover happy paths, boundaries, failure injection, and internal contracts.
