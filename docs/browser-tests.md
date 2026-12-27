# Browser tests

Headless [Playwright](https://playwright.dev/python/) tests under `tests/browser/`
against disposable EZUI routers (`make test-browser`).

## Stack

- **pytest** / **pytest-bdd**: Gherkin in `tests/browser/features/`
- **Playwright**: Chromium
- **QEMU**: disposable OpenWrt VMs built by `make vm`

Test responsibilities follow [CODING.md](../CODING.md#testing-and-delivery) and [DESIGN.md](../DESIGN.md#product-proof-and-validation).

## Environment

`make test-browser` boots fresh QEMU overlays of the shared E2E template (three
main-suite shards plus the auth VM by default) in parallel and sets the
connection variables for each test process:

| Variable | Purpose |
|----------|---------|
| `EZUI_BASE_URL` | EZUI HTTP origin for this VM |
| `EZUI_ROUTER` | SSH target inside the VM's loopback forward |
| `EZUI_LAB_SSH_COMMAND` | SSH options for that VM |
| `EZUI_LAB_SSH_IDENTITY` | Optional explicit SSH identity |
| `EZUI_E2E_MODE` | `auth` only for the real-login suite; set by the runner |

The QEMU harness owns each VM, deploys the current bundle, provisions test-only
config and mock clients, forwards management ports, and removes the overlay on
exit. Do not point these variables at the staging VM or a real router.

Timeout budgets are in seconds, default tightly for local runs, and overridden
higher in the CI `e2e` job for slower VM runners:

| Variable | Default | Scope |
|----------|---------|-------|
| `BROWSER_TIMEOUT` | `30` | Playwright actions and expectations |
| `E2E_NETWORK_TIMEOUT` | `60` | DHCP/ARP, bridges, DNS, health, cleanup |
| `E2E_SERVICE_TIMEOUT` | `180` | Adblock, service restart, restore/upgrade waits |
| `E2E_VM_TIMEOUT` | `240` | VM boot, provisioning, and SSH scripts |

## Suites

`make test-browser` runs the main suite sharded across parallel disposable VMs
plus the auth suite on its own VM, each with a distinct loopback address, ports,
and overlay:

- **main** (`tests/browser/`): the existing product journeys with
  `devel_unauth: true`, so login is bypassed. Representative scenarios start
  directly on their target page; shards preserve all collected tests.
- **auth** (`tests/browser/auth/`): real first-run setup, login/logout, session
  persistence, and Settings password change with `devel_unauth: false` and an
  empty root password. It checks the actual `/etc/shadow` state and password
  replacement through the VM, not UI text alone.

The command exits nonzero if any shard or suite fails and prints all suite
logs. Each VM is removed on success or failure. The auth suite is excluded from
the main suite; its `EZUI_E2E_MODE=auth` marker is set only by the runner, and
auth-mode lab actions refuse non-loopback targets.

## Commands

```bash
make -o .venv/bin/python test-browser
make -o .venv/bin/python verify
make -o .venv/bin/python test
```

`make vm` builds or refreshes the latest E2E OpenWrt template and keeps the
pinned older template for upgrade tests in the shared temp cache
`/tmp/ezui-e2e/templates`; a global lock lets one session build while others
reuse the validated result.

## Test boundaries

| Layer | Owns | Does not own |
|-------|------|--------------|
| Unit (`tests/unit/`, JS checks) | Pure rules, parsers, validation, state machines, failure contracts with narrow mocks | Browser interaction, real router/UCI/service effects |
| Integration (`make test-integration`) | HTTP/application lifecycles, UCI persistence, transactions, rollback, service apply, failure injection, boundary/value matrices, security/rate limits, real network/DHCP/DNS effects | Representative browser interaction and visible UI states |
| Browser main (`tests/browser/`) | Representative UI flow per user-facing behavior; visible outcome **and** realized router state (UCI/runtime/file) after mutation; representative UI lock/draft/recovery states | Exhaustive boundary permutations, backend-only contracts already owned below |
| Browser auth (separate VM) | Real first-run setup, login/logout/session, password-change validation and visible errors, actual `/etc/shadow` and old/new login outcome | Exhaustive auth validation/rate-limit math owned by unit/integration |

Rules for browser scenarios:

- A browser test that mutates state proves the black-box outcome: perform the
  action through the UI, then verify the effect realized on the router. Visible
  success text or a row in the page is supporting evidence, never proof by
  itself.
- Read router state after the action/apply and assert it immediately in that
  test. One batched remote read per outcome is fine; assert all expected fields
  against that snapshot, and take a fresh snapshot after every later mutation.
  Never share snapshots between tests or assert deferred state at teardown.
- Prefer one representative browser path per behavior. Value/boundary matrices,
  backend failure injection, rollback, and internal contracts stay in
  unit/integration tests; keep only representative visible error/lock/recovery
  states in the browser where the UI behavior is the contract.
- Tests must remain independent of order. Register cleanup after acquiring
  resources; cleanup failures fail the command; preserve stock rules, unrelated
  state, management keys/forwards, and established dummy clients.

## Performance rules

- Main-suite scenarios navigate directly to their page; no shared dashboard
  bootstrap load is needed under `devel_unauth`.
- Do not use `networkidle` (`wait_until`, `wait_for_load_state`, or reloads) or
  fixed sleeps. Wait for an explicit element/condition, an expected response or
  navigation, or advance Playwright's fake clock for timer expiry/confirm
  behavior. Poll product state conditions or cheap router state instead of
  reloading a full page in a loop.
- Reuse one browser process and context per suite VM; isolate tests with fresh
  pages or cleared cookies/storage. Keep static assets cacheable: do not send
  blanket `Cache-Control: no-cache`/`Pragma` headers or cache-bust `/static/*`
  URLs. Product templates already version static assets with `asset_v()`.
- Batch state reads within one test outcome and reuse shared helpers in
  `tests/browser/support/`; do not add per-assertion full-config SSH reads.
- Browser VMs start the read-only helper by default at runtime, copied into the
  disposable VM and exposing only allowlisted read-only state endpoints; it
  never modifies product code or templates. Integration VMs keep the SSH path.
- Measure the full `make test-browser` duration when changing browser tests or
  harness. Run timing measurements sequentially without concurrent E2E suites,
  record both pytest-reported duration and end-to-end wall time, and compare
  with the previous accepted revision. A performance phase is kept when it
  reduces suite time by at least 5%, or when the maintainer accepts it as a
  simplification that removes redundant browser scenarios/code, without
  reducing product proof, adding skips, or weakening fail-closed cleanup.
  Borderline timing results are re-run or grouped with a related phase;
  otherwise revert them.

## Helpers

- **`tests/browser/support/config`**: environment
- **`tests/browser/support/session`**: Chromium lifecycle; fails on uncaught
  console errors
- **`tests/browser/support/navigation`**: direct navigation helper preserving
  document freshness
- **`tests/browser/support/waits`**: immediate-action, armed-delete, and form-save
  completion helpers using real request and UI readiness
- **`tests/browser/support/lab_router`**: SSH ownership/baseline checks,
  owned-resource cleanup, root password teardown for the main profile, and
  guarded password/session reset for the auth profile
- **`tests/browser/auth/support`**: first-run setup, login, logout, and health
  helpers for the auth suite
- **`tests/e2e/helper_server` / `helper_client`**: read-only helper for
  allowlisted UCI/state reads inside disposable browser VMs

## Adding scenarios

1. Classify the fact with the boundary table; choose the owning layer.
2. Steps in `tests/browser/steps/`
3. `@scenario(...)` in `tests/browser/test_*.py`
4. Run affected browser scenarios; run the full `make test-browser` for shared
   harness/navigation/cleanup changes and record timing.

Prefer extending or merging an existing representative scenario over adding
another similar browser scenario. Real-auth coverage belongs in
`tests/browser/auth/` and runs only on the auth VM.

## Selection and ownership

Select checks and record evidence under [AGENTS.md completeness loop](../AGENTS.md#completeness-loop).

Each suite shard owns its disposable VM and overlay; browser shards and suites
never share a VM. The router script and browser session still acquire the
in-guest run lock and fail if another run holds it.

The main profile requires `devel_unauth` and keeps the existing protected
baseline, owned-resource sweep, and password teardown. The auth profile instead
requires `devel_unauth` to be off, an explicit runner-owned auth marker, and a
loopback SSH/HTTP target; it resets the empty root password and restarts EZUI
between auth tests so sessions and login rate limits never leak across tests.
It clears the password again at suite end. Both profiles refuse pre-existing
reserved network/rule/host names rather than deleting them; cleanup requires
active ownership and never sweeps all parental rules. Created child IDs are
tracked separately; baseline profiles and management keys/forwards remain
protected. Cleanup and password-reset failures fail the command.
After an interrupted process, the next run removes stale VM run directories
whose owner is gone.

Firewall mutation scenarios use `slow`, not `smoke`.
Package/topology prerequisite markers are enforced before scenario execution.
Scenarios with unavailable device-row prerequisites report explicit skip.
Each scenario checks console errors and protected baseline after cleanup.
Failure diagnostics are disposable test output: input-masked screenshot, URL without query/fragment, and UCI fields selected to exclude secrets.
