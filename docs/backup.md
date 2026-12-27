# Backup and restore

Coding and ownership requirements follow [CODING.md](../CODING.md); product behavior follows [DESIGN.md](../DESIGN.md).
This page documents current behavior and limits, rather than a separate implementation plan.

Restore overlays archived files.
Omitted files remain unchanged; omission never deletes profiles or packages.
Backup contains UCI packages, EZUI configuration (including the AI API key), child profiles, `/etc/config/tailscale`, and the Tailscale node state `/etc/tailscale/tailscaled.state` (published with mode 600; Tailscale auth keys are never stored).
Treat backup files as secrets because they contain the AI API key and Tailscale node identity/login state.
Derived cache, process locks, recovery evidence, installer backups and local test identity are excluded.
Recognized derived artifacts in older backups are read but not published.

Export and import share limits: compressed20MiB, member8MiB, payload40MiB, raw tar48MiB,1024 members and1MiB headers/extensions.
YAML allows200000 parser events and32 nesting levels; aliases are refused.
Larger valid model documents remain supported within those limits.
Accepted bytes are preserved.
Links, sparse/special files, duplicate destinations, unsupported schemas and unsafe paths are refused.
Exactly one complete gzip stream and zero-padded tar termination are required.

Browser upload accepts one file and CSRF field, with20MiB+64KiB multipart bound before parsing.
Content-Type is bounded to1024 characters and boundary to70 printable nonspace ASCII characters.
Normal quoted browser boundaries and CRLF termination are accepted.
Multipart epilogues are deliberately refused; closing delimiter must end request, optionally followed by CRLF.
This completeness restriction does not replace multipart grammar or provide general header CPU bound.

Entire archive is validated/staged before publication.
One owner snapshots every affected present/absent path under policy then UCI ownership.
Failed publication attempts every recovery; incomplete recovery retains protected evidence and blocks mutation/application pending deliberate SSH inspection.
Publication is not a crash-atomic multi-file transaction.
Application follows file commit and preserves saved files if service action fails.
Application retry uses current saved state and never replays archive.

Supported application covers network, DHCP, firewall, SSH, LuCI, hostname/time, parental enforcement, checked adblock restart/completion, and Tailscale service state/state-file restart.
Other UCI packages are saved without claiming arbitrary services are active.
EZUI restart is requested after response; acceptance does not prove completion.

Restore temporarily requires imported network and wireless packages to match current ordered semantics completely.
Guest, network and Wi-Fi changes cannot currently be restored; omitted packages remain untouched; this includes adding the Tailscale network interface on a router whose current network package does not already match the backup.
Listener identity/port changes are also refused.
LAN-card recovery covers selected LAN address/prefix field changes only; port and DHCP edits apply immediately.
General archive network/Wi-Fi recovery remains unsupported and needs separate design and validation.
Real-router firewall restore remains user-selected policy and can affect connectivity; no arbitrary reachability guarantee is provided.
Restore has no test-specific policy and does not interpret installer-local test identity.
Test baseline protection and acceptance limits are documented in [test VM guide](test-vm.md#restore-acceptance-and-ownership).
