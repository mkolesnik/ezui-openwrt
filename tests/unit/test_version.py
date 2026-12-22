"""Version metadata consistency tests."""

import re
import tomllib
from pathlib import Path

from ezui import __version__

ROOT = Path(__file__).resolve().parents[2]


def test_version_is_semver_and_matches_pyproject():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["version"] == __version__
