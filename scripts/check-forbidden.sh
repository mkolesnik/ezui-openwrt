#!/bin/sh
# Fail if production code breaks the hard rules.
set -e
cd "$(dirname "$0")/.."
fail=0
check() {
    pattern=$1
    extra=$2
    hits=$(grep -RInE "$pattern" ezui packaging scripts --include='*.py' --include='*.sh' --include='*.init' 2>/dev/null \
        | grep -v 'scripts/check-forbidden.sh' || true)
    if [ -n "$extra" ]; then
        hits=$(printf '%s\n' "$hits" | grep -v "$extra" || true)
    fi
    if [ -n "$hits" ]; then
        echo "forbidden: $pattern"
        echo "$hits"
        fail=1
    fi
}
check 'shell=True' ''
check 'os\.system' ''
check '\bubus\b' ''
check '\bopkg\b' ''
check '\biptables\b' ''
check '0\.0\.0\.0' ''
check 'import subprocess' 'ezui/core/run.py'
# Browser/lab harness must not reference mutating router authorized_keys (see AGENTS.md).
lab_keys=$(grep -RIn '/etc/dropbear/authorized_keys' tests/browser --include='*.py' 2>/dev/null \
    | grep -v 'tests/browser/support/lab_router.py' || true)
if [ -n "$lab_keys" ]; then
    echo "forbidden: tests/browser must not touch /etc/dropbear/authorized_keys (lab SSH rule)"
    echo "$lab_keys"
    fail=1
fi
if [ "$fail" -ne 0 ]; then
    exit 1
fi
echo "forbidden-pattern check ok"
