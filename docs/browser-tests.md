# Browser tests

Headless [Playwright](https://playwright.dev/python/) tests under `tests/browser/`
against a disposable EZUI router (`make test-browser`).

## Stack

- **pytest** / **pytest-bdd**: Gherkin in `tests/browser/features/`
- **Playwright**: Chromium
- **QEMU**: disposable OpenWrt VM built by `make vm`

Test responsibilities follow [CODING.md](../CODING.md#testing-and-delivery) and [DESIGN.md](../DESIGN.md#product-proof-and-validation).

## Environment

`make test-browser` boots a fresh QEMU overlay of the E2E template and sets the
connection variables for the test process:

| Variable | Purpose |
|----------|---------|
| `EZUI_BASE_URL` | Forwarded EZUI HTTP base on a loopback address |
| `EZUI_ROUTER` | SSH target inside the VM's loopback forward |
| `EZUI_LAB_SSH_COMMAND` | SSH options for that VM |
| `EZUI_LAB_SSH_IDENTITY` | Optional explicit SSH identity |

The QEMU harness owns the VM, deploys the current bundle, provisions test-only
config and mock clients, forwards management ports, and removes the overlay on
exit. Do not point these variables at the staging VM or a real router.

## Commands

```bash
make -o .venv/bin/python verify
make -o .venv/bin/python test
make -o .venv/bin/python vm
make -o .venv/bin/python test-browser
```

`make test-browser` depends on `make vm`, which builds or refreshes the latest
OpenWrt template under `.local/e2e/templates/` and keeps the pinned older
template for upgrade tests.

## Helpers (`tests/browser/support/`)

- **config**: environment
- **session**: Chromium; fails on uncaught console errors
- **auth**: authenticated shell
- **navigation**: cache-bypass `goto`
- **waits**: slow UCI-backed saves
- **lab_router**: SSH ownership/baseline checks, owned-resource cleanup, root password teardown

## Adding scenarios

1. Steps in `tests/browser/steps/`
2. `@scenario(...)` in `tests/browser/test_*.py`
3. `make test-browser`

## Selection and ownership

Select checks and record evidence under [AGENTS.md completeness loop](../AGENTS.md#completeness-loop).

Each test command owns its disposable VM and overlay.
The router script and browser session still acquire the in-guest run lock and fail if another run holds it.
Browser preflight refuses pre-existing reserved network/rule/host names rather than deleting them.
Cleanup requires active ownership; it never sweeps all parental rules.
Created child IDs are tracked separately; baseline profiles and management keys/forwards remain protected.
Cleanup and password-reset failures fail command.
After an interrupted process, the next run removes stale VM run directories whose owner is gone.

Firewall mutation scenarios use `slow`, not `smoke`.
Package/topology prerequisite markers are enforced before scenario execution.
Scenarios with unavailable device-row prerequisites report explicit skip.
Each scenario checks console errors and protected baseline after cleanup.
Failure diagnostics are disposable test output: input-masked screenshot, URL without query/fragment, and UCI fields selected to exclude secrets.
