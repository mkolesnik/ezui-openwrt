#!/bin/sh
# Bump the EZUI version, verify the tree, commit, and create the release tag.
set -eu

version=${1:-}
if [ -z "$version" ]; then
    echo "usage: make release VERSION=x.y.z" >&2
    exit 1
fi

python3 - "$version" <<'PY'
import re
import sys
import tomllib
from pathlib import Path

version = sys.argv[1]
if not re.fullmatch(r"\d+\.\d+\.\d+", version):
    raise SystemExit("VERSION must be MAJOR.MINOR.PATCH (for example 0.2.0)")
current = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"][
    "version"
]
if tuple(int(part) for part in version.split(".")) <= tuple(
    int(part) for part in current.split(".")
):
    raise SystemExit(f"VERSION must be greater than current version {current}")
PY

branch=$(git rev-parse --abbrev-ref HEAD)
if [ "$branch" != "main" ]; then
    echo "releases must be cut from the main branch (current: $branch)" >&2
    exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
    echo "working tree must be clean" >&2
    exit 1
fi
if git rev-parse -q --verify "refs/tags/v$version" >/dev/null 2>&1; then
    echo "tag v$version already exists" >&2
    exit 1
fi

if [ -x .venv/bin/python ]; then
    make -o .venv/bin/python verify
    make -o .venv/bin/python test
else
    make verify
    make test
fi

python3 - "$version" <<'PY'
import re
import sys
import tomllib
from pathlib import Path

version = sys.argv[1]
init_path = Path("ezui/__init__.py")
pyproject_path = Path("pyproject.toml")
init_text = init_path.read_text(encoding="utf-8")
pyproject_text = pyproject_path.read_text(encoding="utf-8")
init_match = re.search(r'(?m)^__version__ = "([^"]+)"$', init_text)
if not init_match:
    raise SystemExit("cannot find __version__ in ezui/__init__.py")
current = init_match.group(1)
project_version = tomllib.loads(pyproject_text)["project"]["version"]
if project_version != current:
    raise SystemExit(
        f"version mismatch: ezui/__init__.py {current} != pyproject.toml {project_version}"
    )
new_init, count = re.subn(
    r'(?m)^__version__ = "[^"]+"$', f'__version__ = "{version}"', init_text, count=1
)
if count != 1:
    raise SystemExit("cannot update __version__ in ezui/__init__.py")
new_pyproject, count = re.subn(
    r'(?m)^version = "[^"]+"$', f'version = "{version}"', pyproject_text, count=1
)
if count != 1:
    raise SystemExit("cannot update version in pyproject.toml")
init_path.write_text(new_init, encoding="utf-8")
pyproject_path.write_text(new_pyproject, encoding="utf-8")
print(f"bumped {current} -> {version}")
PY

git add ezui/__init__.py pyproject.toml
git commit -m "Release v$version"
git tag -a "v$version" -m "Release v$version"
printf 'Created release commit and tag v%s.\n' "$version"
printf 'Push to trigger the release workflow:\n  git push origin main v%s\n' "$version"
