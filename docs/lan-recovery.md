# LAN address recovery

Recovery contract and 60-second backend/90-second frontend deadlines live in [DESIGN.md](../DESIGN.md#saves-and-recovery).
This document describes implementation and acceptance boundaries.

Browser receives reconnect page before network changes apply and keeps original context while probing.
You may need to log in again after address change, prefix change, or rollback because server rebind can restart session storage.
Final navigation follows verified confirmation; reconnect controller does not survive failed final page navigation.

Before activation, LAN transition builds a durable private before/candidate byte journal for affected `network`, `dhcp`, and `firewall` packages.
Public files are published with same-filesystem temporary files, atomic replacement, and parent-directory fsyncs.
Worker restart can resume partial publication without relying on shared `/tmp/.uci` deltas or anonymous UCI section names.
Recovery accepts exact before/candidate mixture and refuses unknown bytes, metadata, staged state, symlinks, or existing UCI recovery marker.
External edits anywhere in affected package block automatic recovery and retain evidence for SSH inspection rather than overwriting it.
Private journal files are excluded from backup imports.
Extra selected listener address changes, renames, and deletions remain unsupported where recovery cannot be provided.
Archive network/Wi-Fi equality restriction remains; LAN-card recovery does not cover arbitrary archive device dependencies.
LAN port and DHCP field edits apply immediately; only address/prefix field edits use timed recovery.

LuCI remains separate backup service on configured port; EZUI does not rewrite its listen addresses or guarantee LuCI follows LAN change.
Disposable E2E VM topology validates automatic rollback only; successful direct-LAN handoff needs a LAN-reachable acceptance environment.
