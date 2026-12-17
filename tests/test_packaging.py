"""pyproject.toml and requirements.txt must pin the same runtime dependencies.

Some hosts (Vercel among them) install from pyproject.toml, others from
requirements.txt. If the lists drift apart, a deployment can start without
FastAPI installed at all.
"""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _requirements() -> dict[str, str]:
    pins = {}
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, version = line.split("==")
            pins[name.lower()] = version
    return pins


def test_runtime_dependencies_match_requirements():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = dict(dep.lower().split("==") for dep in project["dependencies"])
    pinned = _requirements()
    assert declared, "pyproject.toml declares no runtime dependencies"
    for name, version in declared.items():
        assert pinned.get(name) == version, f"{name}: pyproject {version}, requirements {pinned.get(name)}"
    for runtime in ["fastapi", "pydantic", "pydantic-settings", "sqlalchemy", "uvicorn"]:
        assert runtime in declared, f"{runtime} missing from pyproject.toml dependencies"
