import re
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None

ROOT = Path(__file__).resolve().parent.parent


def _load_pyproject() -> dict:
    if tomllib is None:
        pytest.skip("tomllib is required to parse pyproject.toml")
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)


def _requirement_name(spec: str) -> str:
    match = re.match(r"^\s*([A-Za-z0-9_.-]+)", spec)
    assert match is not None, f"could not parse requirement: {spec!r}"
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def _read_requirements(filename: str) -> set[str]:
    lines = (ROOT / filename).read_text(encoding="utf-8").splitlines()
    return {
        line.strip()
        for line in lines
        if line.strip() and not line.lstrip().startswith("#")
    }


def test_core_dependencies_exclude_sentence_transformers():
    pyproject = _load_pyproject()
    core_names = {
        _requirement_name(dep) for dep in pyproject["project"]["dependencies"]
    }
    assert "sentence-transformers" not in core_names

    requirement_names = {
        _requirement_name(line) for line in _read_requirements("requirements.txt")
    }
    assert "sentence-transformers" not in requirement_names


def test_embeddings_extra_includes_sentence_transformers():
    pyproject = _load_pyproject()
    extras = pyproject["project"]["optional-dependencies"]
    assert "embeddings" in extras
    extra_names = {_requirement_name(dep) for dep in extras["embeddings"]}
    assert "sentence-transformers" in extra_names


def test_requirements_files_match_pyproject_dependency_groups():
    pyproject = _load_pyproject()
    extras = pyproject["project"]["optional-dependencies"]

    assert set(pyproject["project"]["dependencies"]) == _read_requirements(
        "requirements.txt"
    )
    assert set(extras["embeddings"]) == _read_requirements(
        "requirements-embeddings.txt"
    )
