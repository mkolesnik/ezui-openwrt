# EZUI OpenWrt. Run: make help

# Host tools derive HTTP/SSH from ROUTER; do not hardcode the IP elsewhere.
ROUTER ?=## SSH target for install/uninstall/logs/test-browser/test-integration (e.g. root@192.168.1.1)
PY_VER ?= 3.13## Router Python major.minor (wheels for musllinux)
LAB ?=## 1 = open WAN, clear root password, DEBUG logs, lab clients
DEVICE ?=## Block device or image file for install-on-disk
UEFI ?=## Non-empty = EFI combined image (default BIOS)
PURGE ?=## 1 = uninstall also deletes /etc/ezui
VERSION ?=## Release version x.y.z for make release

SSH ?= ssh -o StrictHostKeyChecking=accept-new
VENV := .venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
WHEELS := build/site.$(PY_VER).done
ROUTER_HOST := $(lastword $(subst @, ,$(ROUTER)))
APK_STAMP := build/apk.$(ROUTER_HOST)
SRC := $(shell find ezui packaging -type f ! -path '*/__pycache__/*' ! -name '*~' ! -name '*.pyc') LICENSE

.PHONY: help venv verify test test-browser test-integration
.PHONY: dist release install live-cd install-on-disk uninstall logs

help: ## Show targets and variables
	@echo "Targets:"
	@awk -F'##' '/^[a-zA-Z0-9_./-]+:.*##/ { \
		n = $$1; sub(/:.*/,"",n); gsub(/^ +/,"",$$2); \
		printf "  %-28s %s\n", n, $$2 }' $(MAKEFILE_LIST)
	@echo ""
	@echo "Variables:"
	@awk -F'##' '/^[A-Z][A-Z0-9_]*[[:space:]]*\?=.*##/ { \
		gsub(/ +$$/,"",$$1); sub(/[[:space:]]*\?=[[:space:]]*/,"=",$$1); \
		gsub(/^ +/,"",$$2); printf "  %-36s %s\n", $$1, $$2 }' $(MAKEFILE_LIST)

venv: $(VENV)/bin/python ## Create .venv and install requirements-dev.txt

$(VENV)/bin/python: requirements.txt requirements-dev.txt
	python3 -m venv --copies --clear $(VENV)
	$(PIP) install -q -r requirements-dev.txt
	touch $(VENV)/bin/python

verify: venv ## Lint/format/forbidden (no tests)
	$(VENV)/bin/ruff check ezui tests scripts
	$(VENV)/bin/ruff format --check ezui tests scripts
	sh scripts/check-forbidden.sh
	@for file in ezui/static/*.js tests/js/*.cjs; do node --check "$$file" || exit $$?; done
	@for file in ezui/*.sh scripts/*.sh tests/lab/*.sh packaging/ezui.init packaging/board.d-*; do sh -n "$$file" || exit $$?; done

test: venv ## Unit tests (offline pytest; no browser, no system integ)
	node tests/js/port_checks.cjs
	node tests/js/device_sort_checks.cjs
	node tests/js/reconnect_checks.cjs
	node tests/js/reboot_checks.cjs
	node tests/js/service_restart_checks.cjs
	PYTHONDONTWRITEBYTECODE=1 $(PY) -m pytest -q tests/unit

test-browser: venv ## Full Playwright suite under tests/browser/ against ROUTER
	@test -n "$(ROUTER)" || { echo "set ROUTER=root@ip"; exit 1; }
	EZUI_ROUTER="$(ROUTER)" EZUI_BASE_URL="http://$(ROUTER_HOST)" EZUI_LAB_SSH_COMMAND="$(SSH)" \
		$(PY) -m pytest -q tests/browser

test-integration: venv dist ## System integ: router HTTP/UCI + live feeds + install-on-disk smoke
	@test -n "$(ROUTER)" || { echo "set ROUTER=root@ip"; exit 1; }
	$(SSH) $(ROUTER) 'cat > /tmp/ezui_lab_env.py' < tests/lab_env.py
	$(SSH) $(ROUTER) 'cat > /tmp/ezui_integration.py' < tests/integration/router.py
	$(SSH) $(ROUTER) 'PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site:/tmp python3 /tmp/ezui_integration.py'
	EZUI_ROUTER="$(ROUTER)" EZUI_BASE_URL="http://$(ROUTER_HOST)" EZUI_LAB_SSH_COMMAND="$(SSH)" \
		$(PY) -m pytest -q tests/integration

$(WHEELS): requirements.txt | $(VENV)/bin/python
	rm -rf build/site
	mkdir -p build/site
	$(PIP) install -q --target build/site --only-binary=:all: --implementation cp \
		--python-version $(PY_VER) \
		--platform musllinux_1_2_x86_64 --platform musllinux_1_1_x86_64 \
		-r requirements.txt
	touch $@

dist: build/ezui.tar.gz ## Build build/ezui.tar.gz (router wheels)

live-cd: build/ezui.tar.gz ## Build minimal bootable live CD ISO in build/live-cd/
	python3 scripts/install_on_disk.py --build-live-cd build/live-cd --ezui-tar build/ezui.tar.gz

build/ezui.tar.gz: $(WHEELS) $(SRC) Makefile
	rm -rf build/stage
	mkdir -p build/stage
	cp -a ezui packaging/ezui.init LICENSE build/stage/
	$(PY) -c 'import json, sys; from ezui import __version__; print(json.dumps({"python": sys.argv[1], "version": __version__, "commit": sys.argv[2], "dirty": sys.argv[3] == "true"}, separators=(",", ":")))' "$(PY_VER)" "$$(git rev-parse HEAD 2>/dev/null || echo unknown)" "$$(test -n "$$(git status --porcelain 2>/dev/null)" && echo true || echo false)" > build/stage/build_info.json
	cp -a build/site build/stage/site
	find build/stage -type d -name __pycache__ -prune -exec rm -rf {} +
	find build/stage -type f \( -name '*.pyc' -o -name '*~' \) -delete
	tar -czf $@ -C build/stage .
	@echo "built $@"

release: ## Cut a release version commit and tag (VERSION=x.y.z)
	@test -n "$(VERSION)" || { echo "set VERSION=x.y.z"; exit 1; }
	sh scripts/release.sh "$(VERSION)"

$(APK_STAMP):
	@test -n "$(ROUTER)" || { echo "set ROUTER=root@ip"; exit 1; }
	mkdir -p build
	$(SSH) $(ROUTER) 'apk update && apk add python3 adblock conntrack lm-sensors mdns-repeater'
	touch $@

install: build/ezui.tar.gz $(APK_STAMP) ## Deploy dist to ROUTER (LAB=1 for lab extras)
	@test -n "$(ROUTER)" || { echo "set ROUTER=root@ip"; exit 1; }
	$(SSH) $(ROUTER) 'cat > /tmp/ezui.tar.gz' < build/ezui.tar.gz
	$(SSH) $(ROUTER) 'rm -rf /tmp/ezui.new && \
		mkdir /tmp/ezui.new && tar -xzf /tmp/ezui.tar.gz -C /tmp/ezui.new && \
		PYTHONPATH=/tmp/ezui.new:/tmp/ezui.new/site $(if $(LAB),EZUI_LAB=1 ,)python3 -m ezui.setup install /tmp/ezui.new && \
		/etc/init.d/ezui restart && sleep 3'
	$(if $(LAB),$(SSH) $(ROUTER) 'sh -s' < tests/lab/lab-wan.sh)
	$(if $(LAB),$(SSH) $(ROUTER) 'sh -s' < tests/lab/lab-clients.sh)

install-on-disk: build/ezui.tar.gz ## Flash OpenWrt+EZUI to DEVICE= (UEFI=1 for EFI)
	@test -n "$(DEVICE)" || { echo "set DEVICE=/dev/sdX or DEVICE=/tmp/ezui/disk.img"; exit 1; }
	python3 scripts/install_on_disk.py --device "$(DEVICE)" \
		$(if $(UEFI),--uefi,) --ezui-tar build/ezui.tar.gz

uninstall: ## Remove EZUI from ROUTER (PURGE=1 deletes /etc/ezui)
	@test -n "$(ROUTER)" || { echo "set ROUTER=root@ip"; exit 1; }
	$(SSH) $(ROUTER) 'PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -m ezui.setup uninstall $(if $(PURGE),--purge)'

logs: ## Follow EZUI logs on ROUTER
	@test -n "$(ROUTER)" || { echo "set ROUTER=root@ip"; exit 1; }
	$(SSH) $(ROUTER) 'logread -e ezui -f'
