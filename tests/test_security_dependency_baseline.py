"""Keep release locks and platform downloads consistent with reviewed runtime pins."""
import json
from pathlib import Path
import shlex

import yaml

from tools.check_release_dependencies import IMPORT_NAMES, locked_requirements

ROOT = Path(__file__).resolve().parents[1]


def test_security_fixed_runtime_is_identical_in_build_test_and_desktop():
    runtime = locked_requirements(ROOT / "requirements-lock.txt")
    expected = {"pillow": "13.0.0", "pypdf": "7.4.2", "cryptography": "50.0.2",
                "cffi": "2.1.1", "pycparser": "3.12"}
    for path in ("requirements-lock.txt", "requirements-build.txt", "requirements-test.txt",
                 "package_fedora/requirements-build-lock.txt", "desktop/requirements-lock.txt",
                 "package_macos/requirements-lock.txt", "package_macos/requirements-resolved.txt",
                 "package_windows/requirements-build-lock.txt", "package_windows_webview2/requirements-build-lock.txt"):
        pins = locked_requirements(ROOT / path)
        assert all(pins[name] == version for name, version in expected.items())
        assert all(pins[name] == version for name, version in runtime.items())
    assert IMPORT_NAMES["cryptography"] == "cryptography.hazmat.primitives.ciphers"


def test_pypdf_downloads_match_the_reviewed_runtime():
    # A lock update alone can leave native builders fetching the old parser.
    version = locked_requirements(ROOT / "requirements-lock.txt")["pypdf"]
    wheel = f"pypdf-{version}-py3-none-any.whl"
    source = f"pypdf-{version}.tar.gz"
    windows = json.loads((ROOT / "package_windows/wheels-lock.json").read_text())
    mac = json.loads((ROOT / "package_macos/input-hashes.json").read_text())
    row, = [item for item in windows if item["file"].startswith("pypdf-")]
    assert row["file"] == wheel
    assert row["publisher_url"].startswith("https://files.pythonhosted.org/packages/")
    assert row["publisher_url"].endswith("/" + wheel)
    assert [name for name in mac["wheels"] if name.startswith("pypdf-")] == [wheel]
    assert mac["wheels"][wheel] == row["sha256"]
    assert [name for name in mac["sources"] if name.startswith("pypdf-")] == [source]


def test_each_dependency_set_is_audited_even_after_another_set_fails():
    workflow = yaml.safe_load((ROOT / ".github/workflows/dependency-audit.yml").read_text())
    steps = workflow["jobs"]["python-dependencies"]["steps"]
    audits = [step for step in steps if "python -m pip_audit" in step.get("run", "")]
    expected = {
        "requirements-lock.txt", "requirements-build.txt", "requirements-test.txt",
        "package_fedora/requirements-build-lock.txt",
        "package_macos/requirements-resolved.txt",
        "package_windows_webview2/requirements-build-lock.txt",
    }
    platform_locks = {
        "package_macos/requirements-resolved.txt",
        "package_windows_webview2/requirements-build-lock.txt",
    }
    assert len(audits) == len(expected)
    actual = set()
    for step in audits:
        args = shlex.split(step["run"])
        assert args[:3] == ["python", "-m", "pip_audit"]
        assert args.count("--requirement") == 1
        requirement = args[args.index("--requirement") + 1]
        assert requirement not in actual
        actual.add(requirement)
        assert step["if"] == "${{ !cancelled() }}"
        assert "continue-on-error" not in step
        assert "--ignore-vuln" not in step["run"]
        expected_args = ["python", "-m", "pip_audit", "--requirement", requirement]
        if requirement in platform_locks:
            expected_args += ["--no-deps", "--disable-pip", "--strict"]
        # Reject audit modes which skip the finding check or hide its failure.
        assert args == expected_args + ["--progress-spinner", "off"]
    assert actual == expected

    # A no-resolution audit is only complete for exact, recursively pinned input.
    # Ensure the reviewed resolved locks cover all the platform-specific sets,
    # including the base Windows closure inherited by the WebView2 producer.
    audited_pins = set().union(*(
        set(locked_requirements(ROOT / requirement).items()) for requirement in actual
    ))
    for path in ("desktop/requirements-lock.txt",
                 "package_macos/requirements-lock.txt", "package_macos/requirements-resolved.txt",
                 "package_windows/requirements-build-lock.txt", "package_windows_webview2/requirements-build-lock.txt"):
        pins = locked_requirements(ROOT / path)
        assert set(pins.items()) <= audited_pins
    windows = locked_requirements(ROOT / "package_windows_webview2/requirements-build-lock.txt")
    windows_base = locked_requirements(ROOT / "package_windows/requirements-build-lock.txt")
    assert set(windows_base.items()) <= set(windows.items())
    macos = locked_requirements(ROOT / "package_macos/requirements-resolved.txt")
    assert set(locked_requirements(ROOT / "package_macos/requirements-lock.txt").items()) <= set(macos.items())
