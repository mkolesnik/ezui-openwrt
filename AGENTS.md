# EZUI agent guide

All agents must read this file, [CODING.md](CODING.md), and [DESIGN.md](DESIGN.md) completely before reviewing or changing code.
Always adhere to CODING.md core principles and DESIGN.md product decisions during implementation, testing, and review.
CODING.md is canonical for coding rules; DESIGN.md is canonical for product/UI design decisions, and newer DESIGN decisions override older ones. This guide contains repository operations and task workflow.

EZUI is a simple OpenWrt web UI based mostly on: FastAPI + Jinja2. It runs on LAN HTTP port 80. LuCI stays as a backup on port 8080.

Local scratch (notes, dumps, one-off scripts) goes only under `.local/` (gitignored). Do not add other ignored scratch trees.

## Layout

- `ezui/paths.py`: `p("/etc/...")` reads `EZUI_ROOT` each call (tests set it).
- `ezui/config.py`: `/etc/ezui/config.yaml`.
- `ezui/core/`: OpenWrt and business logic.
- `ezui/web/`: routes.
- `ezui/templates/`, `ezui/static/style.css`.
- `packaging/ezui.init`: procd script.
- Register new routes in `ezui/main.py`; page templates use `base.html` and `_macros.html`.
- Test VM: SSH via Makefile `ROUTER` (pass `ROUTER=root@<router-ip>`; local lab details live in `.local/lab.md` when present). Do not hardcode router addresses in tests or scripts.

## Commands

`make help`, `make verify` (lint/format/forbidden only), `make test` (unit), `make test-browser` (Playwright under `tests/browser/`), `make test-integration` (system integ under `tests/integration/`: router HTTP/UCI, live feeds; disk image construction and live installer tests run only with `EZUI_DISK_TESTS=1`), `make dist`, `make install` (SSH target from `ROUTER`), `make install-on-disk DEVICE=…`, `make uninstall`, `make logs`. Prefer `test-integration` over mock-heavy unit tests for router-facing behavior. Pass `ROUTER=root@<router-ip>` for router targets.

HTTP integration, live feeds, and image construction belong under integration; classify and report them there.

Use `make -o .venv/bin/python verify` / `test` / etc. with existing virtualenv to avoid recreating it through Make's interpreter prerequisite.
If copied virtualenv needs external Python libraries, use available compatible runtime through explicit environment overrides and record them.
Do not rebuild shared runtime or disable unit guards to obtain a pass.
A configured-target wrapper pass does not establish independence from router environment variables.

`LAB=1` is off unless you pass it. `make install` alone does not open WAN. A test-VM deploy, from the repo root, is `rm -f build/ezui.tar.gz && make -o .venv/bin/python install ROUTER=root@<router-ip> LAB=1`. That lab install clears the root password so the VM stays first-run / passwordless while we develop. After a meaningful EZUI change, deploy that way without asking.

When running lab browser tests: `make -o .venv/bin/python test-browser ROUTER=root@<router-ip>` (full `tests/browser/`). Session teardown clears the lab root password. Never set `EZUI_SKIP_LAB_PASSWORD_RESET`.

Router Python is 3.13 (`PY_VER`). The dev container is 3.12. Do not use syntax newer than 3.12.

## Lab

Local lab topology, host setup, and access details belong in untracked `.local/lab.md` when present.
Do not commit lab-specific hostnames, addresses, keys, or device identifiers.
Do not reboot lab outside dedicated restart acceptance scenario authorized as part of that implementation stage.
Only controlled LAN-address rollback scenario may temporarily change stock LAN address, with detached VM-side recovery prepared before connectivity is lost.
Current WAN-forwarded access can validate automatic rollback, not successful direct-LAN browser handoff; do not move management forwards to manufacture success.
Keep lab passwordless while developing (`make install ROUTER=root@<router-ip> LAB=1` and browser teardown clear it).
Do not test WAN port changes for now.
Use disposable custom networks for ordinary network coverage; do not change LAN/WAN addressing outside dedicated recovery acceptance.
Attach dummy devices to custom networks where a flow needs a client.
LAB setup owns TCP22/80/8080 forwards to current LAN router address.
Lab setup manages current canonical forwards only; add no migration, legacy-forward adoption, or obsolete-section cleanup.
Preserve management reachability and verify known host and VM identity through current SSH forward when validating lab setup changes.
Confirm expected installed public-key presence separately; passwordless Dropbear may accept none authentication.
On designated development VM, configuration/test state outside OpenWrt defaults and current lab-script resources is disposable residue.
Inventory and semantically classify it before normalization under lab ownership lock.
Scope normalization to router configuration/test state, not unrelated files or infrastructure.
Do not create production wipe policy or reset filesystem, network addresses, clock, or credentials.
Record exact normalization and resulting baseline in project ledger.

## Task workflow

`git add` explicit paths. Do not `git add ezui`.
Never track plans, status documents, or other working artifacts unless the user explicitly asks.
Plans and working notes stay local and must not be referenced from tracked agent documentation.
Main agent reviews every diff and owns final decisions.
Use a review subagent required by the completeness loop below.
Run review subagents on a model the maintainer approves. Never substitute an unapproved or paid model, provider, or fallback; if no approved review model is available or works, stop and ask the maintainer.

Cut releases from a clean `main` with `make release VERSION=x.y.z`, then push `main` and the `vX.Y.Z` tag. See [docs/releasing.md](docs/releasing.md).

### Stage admission

Start work only when the stage has at least one of:

- a reproducible user-visible or data-integrity defect;
- a named, measurable cost, such as idle UCI calls or unbounded reads;
- proven dead code or redundant tests to delete.

State the concrete defect or reduction in one line before editing.
Pure relocation, adapter flattening, abstraction introduction, and broad coverage expansion are deferred.
A change that adds a helper or layer must remove at least one existing path.
Prefer deletion; keep local duplication when sharing adds indirection.

### Completeness loop

Apply this loop to each implementation stage of an authorized plan.
Writing or updating a plan does not authorize starting its implementation.

Select checks by affected behavior before running them; record exact commands and omitted areas with reasons in stage ledger.
Changes confined to unit tests or unit-test support libraries require verification, unit tests, and fresh adversarial review.
Do not deploy or run integration/browser tests for those changes.
Dead-code-only production deletion also uses verification and full units; deploy only if import/runtime proof needs the lab.
Production libraries follow checks for affected runtime behavior.
Full offline unit suite remains normal gate, including pure feed/LLM/image units even when their modules are unchanged.
Conditional specialty selection applies only to live/integration checks; units never call external LLM/network.
Run live feed/LLM tests only when corresponding production logic or area-specific integration tests/harness materially change.
Run image-writing integration only when corresponding production logic or area-specific integration tests/harness materially change.
A shared-file change alone does not justify unrelated specialty tests; identify concrete impact.
Browser/integration test-only changes exercise relevant classification; deploy only if runtime artifacts change or validation needs deployment.
When aggregate target includes unrelated specialty cases, select relevant existing pytest paths or selectors and existing router script instead.
Do not add automatic Git-diff selection framework.

Tests protect a named defect or real single-user action.
Use one representative case per behavior and one boundary per invalid class.
Do not enumerate Cartesian products or simulate simultaneous writers, rapid-repeat of an action the UI locks, or other UI-prevented behavior.
Deliberate independent-control queue behavior is product behavior covered by DESIGN.md browser proof.
Assert each fact at one owning layer.
Browser coverage follows DESIGN.md product proof; add non-browser end-to-end coverage only for persistence, application, recovery, or cross-layer contracts.
Delete superseded or redundant tests instead of growing the suite.

1. Implement stage and simplify affected code.
   Keep changes in scope; remove unnecessary complexity without unrelated cleanup.
   Add only tests for the specific defect or behavior; prefer deleting a redundant test.
   Main agent reviews pending diff.
2. Run `make -o .venv/bin/python verify` and `make -o .venv/bin/python test`.
   Apply CODING.md test-isolation requirements.
   If checks fail, fix cause and restart loop.
3. When affected runtime behavior requires lab validation, deploy current pending code to designated lab VM using documented `LAB=1` workflow and explicit `ROUTER` override when needed.
   Rebuild bundle so deployment includes pending changes; verify deployed source matches tested checkout.
   Preserve management SSH key/forward, stock LAN/WAN, and unrelated lab resources.
4. Run applicable integration and browser checks against that deployment when needed by affected behavior.
   Run affected browser journeys; run the full browser suite only when shared navigation, layout, authentication, session, or several feature pages change.
   Omit unrelated feed/LLM and image cases under selection rules above.
   Complete stage-specific acceptance checks too.
   Verify cleanup, management reachability, and passwordless lab end state.
   If any required check fails, fix cause and restart loop from step 1.
5. Only after checks pass, run an adversarial review subagent against entire pending stage diff, related callers, tests, and validation evidence.
   Start fresh reviewer without implementer's conversation context; provide stage scope, comparison revision, and final evidence for independent inspection.
   Reviewer looks for correctness defects, regressions, missing scenarios, unsafe effects, and unnecessary complexity.
   Assess simplification against CODING.md and product behavior against DESIGN.md: identify removed paths/responsibilities and justify any added state, fallback, helper, or ownership layer.
   Reviewer reports severity and file/line evidence; it does not edit, deploy, mutate lab, or commit.
   Main agent evaluates findings and fixes every substantive issue, then restarts loop from step 1 with applicable checks, deployment when needed, and fresh review.
6. Finish stage only when reviewer finds no issues or only minor nits.
   Correctness, security, data loss, management lockout, and test-isolation defects are never minor.
   Record any accepted minor findings and rationale.
   Any further code change restarts loop; do not commit an unreviewed revision.
7. Review `git status`, staged diff, and `git diff --check`.
   Commit explicit stage paths when stage commits are authorized, then move to next stage.
   Do not push without explicit request.

Missing stage-required prerequisites and unavailable review agents are blockers, not passing checks.
Do not skip required coverage, expand host/NAS privileges, or silently waive gate to finish stage.
Report genuine prerequisite skips within existing classification explicitly; they never provide passing evidence for required scenario.
Keep completion record for every stage in active plan or project memory:

- Final reviewed revision and what was simplified, including removed paths/responsibilities.
- Exact final check commands/results, omitted checks with reasons, and any remaining acceptance limits.
- Deployed source identity when applicable, plus cleanup and management-reachability evidence.
- Adversarial review rounds, resolved substantive findings, and accepted minor findings with rationale.
- Final commit ID, recorded only after unchanged reviewed revision passes required gates.

Completion record accompanies simplify/test/review/commit loop; historical results never replace final revision's evidence.

## Verified OpenWrt facts (25.12.5, x86_64 test VM)

- `uci -X show` prints real names for anonymous sections (`firewall.cfg02dc81=zone`).
- Single-item UCI lists look like options (`network.lan.ipaddr='192.168.1.1'`). Multi-item lists are shell words (`network='wan' 'wan6'`).
- LAN is `network.lan` on `br-lan` (`eth0`). WAN is `network.wan` proto dhcp on `eth1`.
- `dhcp.lan` start 100, limit 150, leasetime `12h`. `dhcp.wan.ignore=1`.
- Firewall zones `lan` (input ACCEPT, forward ACCEPT) and `wan` (input REJECT, forward REJECT, masq 1). Forwarding lan to wan.
- uhttpd `listen_http` is `0.0.0.0:80` and `[::]:80`, `redirect_https=0`, LuCI lua prefix `/cgi-bin/luci=...`.
- `/etc/shadow` root hash is empty when no password is set.
- musl `crypt()` is in libc. `ctypes.CDLL(None)` verifies `$1$` and `$6$` hashes. No `spwd`/`crypt` modules (Python 3.13.15).
- `apk` 3.0.5. `python3` 3.13.15, `conntrack` 1.4.8, `adblock` 4.5.8 exist in the feed. No fastapi/pydantic packages; PyYAML 6.0.3 is packaged but we bundle wheels instead.
- BusyBox `ip` has no `-brief`/`-json`. Use `ip addr`, `ip neigh show`, `ip link`.
- `ip-full` is installed on the test VM only (for the namespace test client), not an EZUI dependency.
- Timezone file `/etc/TZ` contains `GMT0`. `date` follows it.
- Root filesystem was grown to ~990 MB. Stock images are ~100 MB; install must check free space.
- DHCP lease line: `expiry mac ip hostname clientid`.
- `passwd root` reads the new password twice from stdin. Verified: `printf 'pass\npass\n' | passwd root` sets a `$5$` hash. `passwd -d root` clears it. The test VM root password is empty again.
