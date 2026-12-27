# Install EZUI on OpenWrt 25.12+ x86_64

EZUI replaces LuCI on port 80. LuCI stays available at `http://<lan-ip>:8080/cgi-bin/luci/`.

## Requirements

- OpenWrt 25.12 or newer, x86_64
- The router can reach the internet (`apk`)
- SSH as root (enabled by default)
- About 150 MB free on `/`. Stock x86 images are too small. See below.

## SSH key

```sh
cat ~/.ssh/id_ed25519.pub | ssh root@192.168.1.1 'cat >> /etc/dropbear/authorized_keys'
```

Dropbear reads `/etc/dropbear/authorized_keys`.

## Install

On the build machine, in this repository:

```sh
make install ROUTER=root@192.168.1.1
```

Open `http://192.168.1.1/`. A router with no root password shows a page to set one (typed twice). That password is also the LuCI password.

EZUI installs its core adblock, cast/discovery helper, Tailscale (`tailscale`, `kmod-tun`), and `openssl-util` packages during setup; there is no separate package install step on those pages.

LuCI backup: `http://192.168.1.1:8080/cgi-bin/luci/`.

## Adblock feed descriptions

EZUI fills adblock feed names, help text, and tags with Pollinations' free text models.
Create a secret key at https://enter.pollinations.ai/keys and save it in the AI API Key field on the Ad blocking page under Global settings, Advanced. EZUI stores it root-only at `/etc/ezui/pollinations.key`; leave the key field blank when saving the AI description setting to keep the current key while AI descriptions stay on. Turning AI descriptions on requires a key, and turning them off deletes the stored key. Saving a new key checks it with Pollinations first; a rejected or unverifiable key shows an error toast and leaves the saved settings unchanged.

You can also write the key over SSH:

```sh
ssh root@192.168.1.1 'umask 077; cat > /etc/ezui/pollinations.key'
# paste the key, then press Ctrl-D
```

EZUI discovers the free text models automatically and keeps the key with `/etc/ezui` across upgrades.
Turn off "Use AI to describe block lists" to stop AI descriptions, delete the stored key, and keep saved descriptions.
Use "Refresh descriptions" in the Block lists card's Advanced controls to regenerate them.
EZUI backup archives include the key; treat backup files as secrets. `make uninstall PURGE=1` deletes it.

## Install onto a disk (x86_64)

Flash OpenWrt x86_64 ext4 combined image, grow root filesystem, put every `eth*` on LAN as the initial bridge, retain unbound `wan`/`wan6` interfaces and the WAN zone for EZUI's WAN card, bake Python and core runtime packages (including adblock, mdns-repeater, openssl-util, tailscale, and kmod-tun), and stage EZUI for first boot. Choose the WAN port in EZUI; applying a changed WAN port moves that physical port out of LAN or another network.
Disk installer supports OpenWrt `25.12.x` with bundle Python `3.13`.
It checks latest release and refuses incompatible release families without falling back silently.

```sh
make install-on-disk DEVICE=/dev/sdX
# UEFI firmware:
make install-on-disk DEVICE=/dev/sdX UEFI=1
# File image (CI / qemu); padded to 512 MiB so EZUI fits:
make install-on-disk DEVICE=/tmp/ezui/disk.img
```

Build machine needs Linux, root/chroot permission, Python 3.12+, and `sfdisk`, `dd`, `e2fsck`, `resize2fs`, `debugfs`, `mkfs.ext4`, and `chroot`.
`mkfs.ext4` must support disabling the newer `orphan_file` and `metadata_csum_seed` ext4 features.
Source image and block destination must use 512-byte logical sectors.
Installer never mounts images or uses loop devices.
OpenWrt images are cached in `/tmp/ezui/`.
Cache directories and ancestors must have trusted ownership and protected permissions; root-owned sticky `/tmp` is allowed.
Cached images must be owned regular files without links or group/other write access.
Installer rejects unsafe cache state rather than repairing it.
Cached and downloaded images must match exact filename entry in official release `sha256sums` retrieved over HTTPS.
Image downloads are limited to 32 MiB compressed and reject redirects away from pinned source.
This uses HTTPS checksum provenance; it does not independently verify release signatures.
Image-native APK solves complete Python dependency closure from three signed local catalogs.
Build machine downloads exact catalog-selected archives; fresh native fetch authenticates their catalog digests before offline installation by pinned package identities.
It selects factory `ca-bundle` provider explicitly for virtual `ca-certs` dependency.
Private APK staging is removed after installation.
APK inputs are limited to 128 packages, 64 MiB compressed and 192 MiB installed data.
Private rootfs work follows standard `TMPDIR` selection; prepared file image uses destination filesystem for atomic publication.
Destination parent directory must already exist; default cache directory is created automatically.
Allow space for stock image, APK cache, expanded tree, filesystem, and simultaneous private image copies.
Sparse logical sizes alone do not establish sufficient free storage or RAM.

Before publication, installer validates gzip stream, partition geometry, bundle members/build metadata, APK dependency closure, filesystem, and image Python/native bundle imports.
APK installation runs offline with package scripts and commit hooks disabled inside private image tree, without live `/dev`, `/proc`, or `/sys` resources.
Installed package alternative metadata is applied without running package scripts, and required alternatives (coreutils sort and gawk awk) are verified before publication.
Catalog and archive downloads need internet access from build machine.
Chrooted package operations use local repositories with network disabled.
Image inputs must be trusted OpenWrt artifacts; chroot is not a sandbox for hostile code.
Preparation failures leave existing destination bytes intact.
File publication preserves existing owner and mode and replaces file atomically.

Block devices require interactive `y` confirmation (default N) after preparation.
Non-interactive sessions refuse block devices.
Partition targets, mounted descendants/holders, active swap, active loop backing files, and unknown inspection states are refused.
Block flashing refuses mounted Btrfs or anonymous swapfile backing identities when membership cannot be established.
Regular file-image publication remains supported on those filesystems.
Installer rechecks destination identity and safety after confirmation immediately before writing.
It does not exclude concurrent administrator changes; keep destination unused throughout operation.
Once block writing starts, hardware or runtime failures can leave partially written disk.

After first boot, EZUI takes port 80; LuCI moves to 8080.

## Minimal live CD

Build a single bootable hybrid BIOS+UEFI ISO that already contains both baked images and the installer:

```sh
make live-cd
```

`build/live-cd/` contains `ezui-<version>-x86-64-live.iso` and `sha256sums`.
Write the ISO to a USB stick with `dd` or attach it as a CD/DVD; the build machine needs root or `CAP_SYS_CHROOT` for image construction, network access to download the official Alpine virt ISO and tool packages, plus the image construction tools above and `xorriso` on `PATH`.
Boot the target x86_64 machine from the ISO (written with `dd` or added as a file to a Ventoy USB stick). It starts a minimal offline Alpine environment, finds the payload under `/media`, and automatically runs `install_live.sh` on the console (auto-detecting UEFI from `/sys/firmware/efi`). It needs no network during install.
Ventoy's normal boot mode is supported; the Ventoy stick itself is not offered as an install target.
The live environment includes the installer tools and payload under `/ezui-live`; it is a single hybrid ISO supporting BIOS and UEFI boot (disable UEFI Secure Boot if the firmware refuses the unsigned live bootloader).
After the installer exits, is cancelled, or is quit with `q` at the disk prompt, it opens a root shell. To override the target firmware mode, run the installer from the mounted ISO path printed on exit (for example `/media/sr0` or `/media/dm-0` under Ventoy):

```sh
sh /media/sr0/ezui-live/install_live.sh --bios
sh /media/sr0/ezui-live/install_live.sh --uefi
```

## Upgrade

Use the Dashboard Overview's **Check for updates** and confirmed **Update now**, or enable **Automatically update router software** in Settings General. The combined updater verifies signed EZUI GitHub Releases and uses `owut` for OpenWrt and package updates. EZUI updates first when available and restart only EZUI, so your networks keep working; when a router OS or package update is included, `owut` installs it afterwards and the router restarts, with traffic down until it returns. `/etc/ezui` configuration and profiles are kept in both cases.

You can still run `make install ROUTER=root@192.168.1.1` manually; it replaces the bundle while keeping `/etc/ezui`.

After a firmware upgrade (sysupgrade), EZUI stays installed: `/etc/ezui/`, `/usr/lib/ezui/`, `/etc/init.d/ezui`, and `/etc/rc.d/S99ezui` are listed in `/etc/sysupgrade.conf`. Upgrading through Attended Sysupgrade (`owut` or LuCI) also keeps EZUI's runtime packages, but on x86 images with a grown root partition pass the matching ASU root filesystem size (`owut --rootfs-size` or the LuCI advanced option) so the new image keeps enough space for EZUI and its configuration; default ASU x86 images have a much smaller root filesystem. EZUI's automatic updater passes the computed root filesystem size for the disk. Settings Operations has no update or check actions; Settings General only configures the automatic update schedule. If you flash an image without EZUI's packages, run `make install` again to restore the runtime packages and EZUI.

## Uninstall

```sh
make uninstall ROUTER=root@192.168.1.1
```

`make uninstall ROUTER=root@192.168.1.1 PURGE=1` also deletes `/etc/ezui`.

## Recovery

If port 80 does not answer, use LuCI on port 8080, or SSH and `logread -e ezui`.

To put LuCI back on port 80 by hand:

```sh
cp /etc/ezui/backup/uhttpd /etc/config/uhttpd
/etc/init.d/uhttpd restart
```

## Grow a small root partition

Only needed when `df -h /` shows about 100 MB. This matches the OpenWrt x86 combined image after `qemu-img resize` (or a larger disk):

```sh
apk update
apk add parted losetup resize2fs
parted -f -s /dev/sda resizepart 2 100%
reboot
```

The disk name may be `/dev/vda` or `/dev/sda`. After reboot:

```sh
LOOP=$(losetup -f)
losetup $LOOP /dev/sda2
resize2fs -f $LOOP
reboot
```

`df -h /` should then show the larger size.
