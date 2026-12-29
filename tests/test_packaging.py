"""Release metadata must stay consistent with the renamed, general-purpose project."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _project() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)["project"]


def test_distribution_and_entry_points_are_renamed() -> None:
    project = _project()
    assert project["name"] == "rakedb"
    assert project["scripts"] == {
        "rakedb": "rakedb.cli.app:app",
        "rakedb-web": "rakedb.web.app:run",
    }


def test_dependencies_do_not_include_unused_pydantic() -> None:
    deps = _project()["dependencies"]
    assert not any(dep.lower().startswith("pydantic") for dep in deps)


def test_wheel_includes_static_and_vendor_assets() -> None:
    package_data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "setuptools"
    ]["package-data"]["rakedb"]
    assert "web/templates/*.html" in package_data
    assert "web/static/vendor/*" in package_data
    assert "web/static/img/*" in package_data
