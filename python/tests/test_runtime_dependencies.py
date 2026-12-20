"""Update checks must validate runtime dependencies, not unrelated Debian tools."""

import importlib.util
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "runtime_dependencies", ROOT / "scripts/check_runtime_dependencies.py"
)
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)
pytestmark = pytest.mark.unit


def check(tmp_path, requirements, packages):
    path = tmp_path / "requirements.txt"
    path.write_text(requirements)

    def distribution(name):
        if name not in packages:
            raise PackageNotFoundError(name)
        version, requires = packages[name]
        return SimpleNamespace(version=version, requires=requires)

    return checker.check_requirements(path, distribution)


def test_unrelated_broken_system_packages_do_not_block_update(tmp_path):
    assert (
        check(
            tmp_path,
            "app==1\n",
            {"app": ("1", ["dep>=2"]), "dep": ("2", []), "os-tool": ("1", ["missing"])},
        )
        == []
    )


@pytest.mark.parametrize(
    "packages, expected",
    [
        ({}, "application requires app==1: not installed"),
        ({"app": ("2", [])}, "application requires app==1: installed 2"),
        ({"app": ("1", ["dep>=2"])}, "app requires dep>=2: not installed"),
        (
            {"app": ("1", ["dep>=2"]), "dep": ("1", [])},
            "app requires dep>=2: installed 1",
        ),
    ],
)
def test_application_dependency_failures_still_block_update(
    tmp_path, packages, expected
):
    assert expected in check(tmp_path, "app==1\n", packages)


def test_markers_extras_and_cycles_are_followed(tmp_path):
    packages = {
        "app": ("1", ["dep[feature]", 'missing; python_version < "2"']),
        "dep": ("1", ["app", 'extra-dep>=2; extra == "feature"']),
        "extra-dep": ("1", []),
    }
    assert check(tmp_path, "# comment\napp==1\ndep\n", packages) == [
        'dep requires extra-dep>=2; extra == "feature": installed 1'
    ]


def test_shared_dependency_checks_every_version_constraint(tmp_path):
    packages = {
        "app": ("1", ["left", "right"]),
        "left": ("1", ["shared>=2"]),
        "right": ("1", ["shared>=1"]),
        "shared": ("1", []),
    }
    assert check(tmp_path, "app==1\n", packages) == [
        "left requires shared>=2: installed 1"
    ]


@pytest.mark.parametrize("version, expected", [((3, 11), 1), ((3, 13), 0)])
def test_update_requires_trixie_python(tmp_path, monkeypatch, version, expected):
    (tmp_path / "python").mkdir()
    (tmp_path / "python/requirements-trixie.txt").write_text("")
    monkeypatch.setattr(
        checker.sys, "argv", ["check_runtime_dependencies.py", "--repo", str(tmp_path)]
    )
    monkeypatch.setattr(checker.sys, "version_info", version)
    assert checker.main() == expected
