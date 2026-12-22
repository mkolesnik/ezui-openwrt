# Browser tests

Headless [Playwright](https://playwright.dev/python/) tests under `tests/browser/`
against a live EZUI router (`make test-browser`).

## Stack

- **pytest** / **pytest-bdd**: Gherkin in `tests/browser/features/`
- **Playwright**: Chromium

Test responsibilities follow [CODING.md](../CODING.md#testing-and-delivery) and [DESIGN.md](../DESIGN.md#product-proof-and-validation).

## Environment

Set by `make test-browser` from Makefile `ROUTER`:

| Variable | Purpose |
|----------|---------|
| `EZUI_BASE_URL` | Router HTTP base |
| `EZUI_ROUTER` | SSH target for lab teardown |
| `EZUI_ADMIN_PASSWORD` | Only if router has root password |
| `EZUI_LAB_SSH_COMMAND` | SSH executable/options, exported from Makefile `SSH` |
| `EZUI_LAB_SSH_IDENTITY` | Explicit SSH identity; takes precedence |

Lab password teardown requirements are in [AGENTS.md](../AGENTS.md#commands).

## Commands

```bash
make -o .venv/bin/python verify
make -o .venv/bin/python test
make -o .venv/bin/python test-browser ROUTER=root@lab-host
```

## Helpers (`tests/browser/support/`)

- **config**: environment
- **session**: Chromium; fails on uncaught console errors
- **auth**: authenticated shell
- **navigation**: cache-bypass `goto`
- **waits**: slow UCI-backed saves
- **lab_router**: SSH ownership/baseline checks, owned-resource cleanup, lab password teardown

## Adding scenarios

1. Steps in `tests/browser/steps/`
2. `@scenario(...)` in `tests/browser/test_*.py`
3. `make test-browser`

## Selection and ownership

Select checks and record evidence under [AGENTS.md completeness loop](../AGENTS.md#completeness-loop).

Run one suite at a time per lab.
Router script and browser session acquire same lab lock and fail if another run holds it.
Browser preflight refuses pre-existing reserved network/rule/host names rather than deleting them.
Cleanup requires active ownership; it never sweeps all parental rules.
Created child IDs are tracked separately; baseline profiles and management keys/forwards remain protected.
Cleanup and password-reset failures fail command.
After interrupted process, inspect remaining lock/resources before manually removing exact owned leftovers.

Firewall mutation scenarios use `slow`, not `smoke`.
Package/topology prerequisite markers are enforced before scenario execution.
Scenarios with unavailable device-row prerequisites report explicit skip.
Each scenario checks console errors and protected baseline after cleanup.
Failure diagnostics are disposable test output: input-masked screenshot, URL without query/fragment, and UCI fields selected to exclude secrets.
