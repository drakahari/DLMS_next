"""Downloaded-release acceptance with real archives and offline GitHub fixtures."""
import hashlib
import importlib
import io
import json
from pathlib import Path
import plistlib
import shutil
import stat
import struct
import subprocess
import tarfile
from types import SimpleNamespace
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAC_ORIGINAL_APPLICATION = "c90e68478f6b203c517fca70855267bcfef884fd"
MAC_ORIGINAL_PACKAGING = "b5370e19389f1776e3809c4388dd03a185a63030"
MAC_ORIGINAL_ASSET = "DLMS-3.3.4-macos-arm64.zip"


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return importlib.import_module("accept_downloaded_release")


def make_package(path, platform, version="3.2.1"):
    if path.name.endswith(".tar.gz"):
        # Only archive layout and the ELF header are exercised. No binary runs.
        wrapper = path.name.removesuffix(".tar.gz")
        header = bytearray(64)
        header[:6] = b"\x7fELF\x02\x01"
        header[18:20] = struct.pack("<H", 62)
        with tarfile.open(path, "w:gz") as archive:
            for name, data in ((wrapper, header), ("README.txt", b"README.txt"), ("sample_quiz.txt", b"sample_quiz.txt")):
                entry = tarfile.TarInfo(f"{wrapper}/{name}")
                entry.mode = 0o755 if name == wrapper else 0o644
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        return
    with zipfile.ZipFile(path, "w") as archive:
        def add(name, payload, mode=0o644):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, payload)
        prefix = "" if platform == "macos-arm64" else path.stem + "/"
        for name in ("README.txt", "sample_quiz.txt"):
            add(prefix + name, name.encode())
        if platform == "macos-arm64":
            add("DLMS.app/Contents/MacOS/DLMS",
                b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x0100000C) + b"\0" * 24, 0o755)
            add("DLMS.app/Contents/Resources/icon.icns", b"icon")
            add("DLMS.app/Contents/Info.plist", plistlib.dumps({
                "CFBundleShortVersionString": version, "CFBundleVersion": version,
                "CFBundleExecutable": "DLMS", "CFBundleIdentifier": "io.github.drakahari.DLMS",
            }))
        else:
            binary = bytearray(256)
            binary[:2] = b"MZ"
            binary[0x3C:0x40] = struct.pack("<I", 0x80)
            binary[0x80:0x84] = b"PE\0\0"
            binary[0x84:0x86] = struct.pack("<H", 0x8664)
            add(prefix + path.stem + ".exe", binary)


@pytest.fixture(params=["windows11-x86_64", "macos-arm64"])
def scenario(tool, tmp_path, monkeypatch, request):
    asset = f"DLMS-3.2.1-{request.param}.zip"
    remote = tmp_path / "remote"
    remote.mkdir()
    make_package(remote / asset, request.param)
    digest = hashlib.sha256((remote / asset).read_bytes()).hexdigest()
    # A multi-platform release manifest must allow verifying a single asset.
    manifest = remote / "SHA256SUMS.txt"
    manifest.write_text(f"{digest}  {asset}\n{'a' * 64}  another-package.zip\n")

    def source(repository, tag, destination, *, raw_objects=False):
        assert not raw_objects
        (destination / "app.py").write_text('APP_VERSION = "3.2.1"\n')
        (destination / "release_assets").mkdir()
        for name in ("README.txt", "sample_quiz.txt"):
            (destination / "release_assets" / name).write_text(name)
        return "a" * 40

    calls = []
    def download(repo, tag, name, destination):
        calls.append((repo, tag, name))
        shutil.copyfile(remote / name, destination / name)

    monkeypatch.setattr(tool, "tagged_source", source)
    monkeypatch.setattr(tool, "download", download)
    args = SimpleNamespace(repo="drakahari/DLMS_next", tag="v3.2.1", asset=asset,
                           source_root=ROOT, output_dir=tmp_path / "acceptance", smoke=False)
    return args, remote, calls


def test_success_evidence_and_manual_status(tool, scenario):
    args, remote, calls = scenario
    record, evidence = tool.accept(args)
    assert record["automated_acceptance"] == "PASSED"
    assert record["checksum_manifest_result"] == record["package_verification_result"] == "PASS"
    assert record["manual_platform_check"] == "REQUIRED"
    assert record["native_smoke_result"] == "NOT_RUN"
    assert record["asset_sha256"] == tool.sha256_file(remote / args.asset)
    assert record["checksum_manifest_sha256"] == tool.sha256_file(remote / "SHA256SUMS.txt")
    assert json.loads(evidence.read_text()) == record
    assert calls == [(args.repo, args.tag, args.asset), (args.repo, args.tag, "SHA256SUMS.txt")]
    assert "Automated acceptance: PASSED" in tool.report(record, evidence)
    assert "Manual platform check: REQUIRED" in tool.report(record, evidence)


@pytest.mark.parametrize("failure", ["mismatch", "missing_asset", "missing_manifest",
                                    "malformed", "empty", "duplicate", "missing_entry", "package"])
def test_failures_recorded_without_acceptance(tool, scenario, failure, monkeypatch):
    args, remote, _ = scenario
    manifest = remote / "SHA256SUMS.txt"
    if failure == "mismatch":
        (remote / args.asset).write_bytes(b"changed bytes")
    elif failure == "missing_asset":
        (remote / args.asset).unlink()
    elif failure == "missing_manifest":
        manifest.unlink()
    elif failure == "malformed":
        manifest.write_text("not a checksum manifest\n")
    elif failure == "empty":
        manifest.write_text("")
    elif failure == "duplicate":
        manifest.write_text(manifest.read_text() * 2)
    elif failure == "missing_entry":
        manifest.write_text(f"{'a' * 64}  another-package.zip\n")
    else:
        (remote / args.asset).write_bytes(b"not a ZIP")
        manifest.write_text(f"{tool.sha256_file(remote / args.asset)}  {args.asset}\n")
    monkeypatch.setattr(tool, "clean_extract_and_smoke", lambda *a: pytest.fail("must not launch"))
    args.smoke = True
    record, evidence = tool.accept(args)
    assert record["automated_acceptance"] == "FAILED"
    assert record["errors"]
    assert record["manual_platform_check"] == "REQUIRED"
    assert record["native_smoke_result"] == "NOT_RUN"
    assert json.loads(evidence.read_text()) == record
    if failure == "package":
        assert record["checksum_manifest_result"] == "PASS"
        assert record["package_verification_result"] == "FAIL"


@pytest.mark.parametrize("errors", [[], ["foreign host or native smoke failed"]])
def test_native_smoke_is_composed_and_never_clears_manual_gate(tool, scenario, monkeypatch, errors):
    args, _, _ = scenario
    args.smoke = True
    calls = []
    def smoke(package, source):
        calls.append(package)
        assert tool.release_version(source) == "3.2.1"
        return errors
    monkeypatch.setattr(tool, "clean_extract_and_smoke", smoke)
    record, _ = tool.accept(args)
    assert calls == [args.output_dir / args.asset]
    assert record["native_smoke_result"] == ("FAIL" if errors else "PASS")
    assert record["automated_acceptance"] == ("FAILED" if errors else "PASSED")
    assert record["manual_platform_check"] == "REQUIRED"


def test_duplicate_output_is_preserved(tool, scenario):
    args, _, calls = scenario
    _, evidence = tool.accept(args)
    before = evidence.read_bytes()
    with pytest.raises(FileExistsError):
        tool.accept(args)
    assert evidence.read_bytes() == before
    assert len(calls) == 2


def test_cli_status_and_output(tool, scenario, capsys):
    args, _, _ = scenario
    command = ["--repo", args.repo, "--tag", args.tag, "--asset", args.asset,
               "--output-dir", str(args.output_dir)]
    assert tool.main(command) == 0
    assert "Automated acceptance: PASSED" in capsys.readouterr().out
    assert tool.main(command) == 1


@pytest.mark.parametrize("field,value", [("repo", "--evil"), ("tag", "latest"),
                                         ("asset", "../escape.zip"), ("asset", "*.zip")])
def test_argument_validation(tool, field, value):
    values = dict(repo="owner/repo", tag="v3.2.1", asset="DLMS-3.2.1-macos-arm64.zip")
    values[field] = value
    with pytest.raises(SystemExit) as error:
        tool.main([f"--{key}={value}" for key, value in values.items()])
    assert error.value.code == 2


def test_github_download_contract(tool, tmp_path, monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        (tmp_path / "SHA256SUMS.txt").write_text("download")
    monkeypatch.setattr(tool.subprocess, "run", run)
    tool.download("owner/repo", "v3.2.1", "SHA256SUMS.txt", tmp_path)
    command, options = calls[0]
    assert command == ["gh", "release", "download", "v3.2.1", "--repo", "github.com/owner/repo",
                       "--pattern", "SHA256SUMS.txt", "--dir", str(tmp_path)]
    assert options["check"] is True and options["timeout"] == 600
    assert options["env"]["GH_HOST"] == "github.com"


def test_missing_download_despite_success(tool, tmp_path, monkeypatch):
    monkeypatch.setattr(tool.subprocess, "run", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="did not produce"):
        tool.download("owner/repo", "v3.2.1", "SHA256SUMS.txt", tmp_path)


def test_tagged_source_uses_immutable_commit(tool, tmp_path, monkeypatch):
    calls = []
    def git(command, **kwargs):
        calls.append(command)
        if "rev-parse" in command:
            return "a" * 40 + "\n"
        return b'APP_VERSION = "3.2.1"\n' if command[-1].endswith(":app.py") else b"support asset"
    monkeypatch.setattr(tool.subprocess, "check_output", git)
    assert tool.tagged_source(ROOT, "v3.2.1", tmp_path) == "a" * 40
    assert calls[0][-1] == "refs/tags/v3.2.1^{commit}"
    assert all(call[-1].startswith("a" * 40 + ":") for call in calls[1:])
    assert (tmp_path / "release_assets/README.txt").read_bytes() == b"support asset"


def test_source_failure_has_evidence(tool, scenario, monkeypatch):
    args, _, calls = scenario
    def fail(*a, **kw):
        assert not kw.get("raw_objects")
        raise subprocess.CalledProcessError(128, ["git", "rev-parse"], stderr=b"private details")
    monkeypatch.setattr(tool, "tagged_source", fail)
    record, evidence = tool.accept(args)
    assert record["automated_acceptance"] == "FAILED"
    assert not calls
    assert "private details" not in evidence.read_text()


def mapped_download(tool, tmp_path, monkeypatch, tag, asset, *, bad_map=False, mac_fault=None):
    """Synthetic release bytes and independent source/build receipts. No GitHub I/O."""
    layout = tool.LAYOUTS[tag]
    spec = layout["assets"][asset]
    mac_original = (tag, asset) == ("v3.3.4", MAC_ORIGINAL_ASSET)
    commit = layout.get("tag_commit", MAC_ORIGINAL_APPLICATION if mac_original else "a" * 40)
    packaging_child = tag in ("desktop-v3.3.2-windows", "desktop-v3.3.3-windows", "desktop-v3.3.4-windows")
    base = layout.get("application_commit", "b" * 40 if packaging_child else commit)
    remote = tmp_path / "remote"
    remote.mkdir()
    plan = dict(repository="drakahari/DLMS_next", tag=tag, asset=asset, edition=layout["edition"],
                version=layout["version"], application_commit=base, tag_commit=commit,
                packaging_commit=commit, build_id="historical")
    plan.update(spec)
    if mac_original:
        plan["packaging_commit"] = MAC_ORIGINAL_PACKAGING
    app = f'APP_VERSION = "{plan["version"]}"\n'.encode()

    def git(command, **kwargs):
        # Exact Mac Original only: raw tag, each base file and packaging query.
        assert ("--no-replace-objects" in command) == mac_original
        assert command[:2] == (["git", "--no-replace-objects"] if mac_original else ["git", "-C"])
        if "rev-parse" in command:
            if mac_fault == "wrong_tag_commit":
                return "f" * 40 + "\n"
            return (base if command[-1] == commit + "^" else commit) + "\n"
        if "cat-file" in command:
            assert mac_original and "--no-replace-objects" in command
            assert command[-2:] == ["commit", MAC_ORIGINAL_PACKAGING]
            if mac_fault == "missing_child":
                raise subprocess.CalledProcessError(1, command)
            parents = {
                "wrong_parent": ["d" * 40],
                "merge_child": [commit, "d" * 40],
                "root_child": [],
            }.get(mac_fault, [commit])
            return (
                "tree " + "e" * 40 + "\n"
                + "".join(f"parent {p}\n" for p in parents)
                + f"\nTest message, not a header:\nparent {commit}\n"
            ).encode()
        if mac_fault == "different_app" and command[-1] == MAC_ORIGINAL_PACKAGING + ":app.py":
            return b"changed application"
        return app if command[-1].endswith(":app.py") else Path(command[-1]).name.encode()

    monkeypatch.setattr(tool.subprocess, "check_output", git)
    monkeypatch.setattr(tool, "download", lambda repo, tag, name, dest: shutil.copyfile(remote / name, dest / name))
    args = SimpleNamespace(repo=plan["repository"], tag=tag, asset=asset, source_root=ROOT,
                           manifest=tmp_path / "local.json", output_dir=tmp_path / "result", smoke=False)
    if tag == "v3.3.2-rc1":
        args.package_readme = tmp_path / "overlay"
        args.package_readme.write_bytes(b"README.txt")
        plan["readme_sha256"] = tool.sha256_file(args.package_readme)
    if layout["edition"] == "Original":
        make_package(remote / asset, spec["target"], plan["version"])
    else:
        (remote / asset).write_bytes(b"synthetic Desktop bytes")
    for name in layout["companions"] + ([spec["notices"]] if "notices" in spec else []):
        (remote / name).write_bytes(name.encode())
    hashes = {p.name: tool.sha256_file(p) for p in remote.iterdir()}
    if plan["version"] in ("3.3.2", "3.3.3", "3.3.4"):
        hashes.pop("SOURCE_MAP.json")
        row = dict(plan, sha256=hashes)
        if bad_map:
            row["application_commit"] = "f" * 40
        if mac_fault == "wrong_map_packaging":
            row["packaging_commit"] = commit
        source_map = remote / "SOURCE_MAP.json"
        source_map.write_text(json.dumps({"assets": {asset: row}}))
        hashes[source_map.name] = tool.sha256_file(source_map)
    sums = remote / "SHA256SUMS.txt"
    sums.write_text("".join(f"{h}  {n}\n" for n, h in hashes.items()))
    hashes[sums.name] = tool.sha256_file(sums)
    args.manifest.write_text(json.dumps(dict(plan, sha256=hashes)))
    return args, remote


@pytest.mark.parametrize("tag,asset", [
    ("v3.3.1", "DLMS-3.3.1-windows11-x86_64.zip"),
    ("v3.3.2-rc1", "DLMS-3.3.2-RC1-windows11-x86_64.zip"),
    ("desktop-v3.3.1-preview1-macos", "DLMS-Desktop-3.3.1-macos-arm64-preview1-candidate.dmg"),
    ("desktop-v3.3.2-preview1-macos", "DLMS-Desktop-3.3.2.RC1-macos-arm64-preview1-candidate.dmg"),
    ("desktop-v3.3.2-preview1-windows", "DLMS-Desktop-WebView2-Windows-x86_64-windows-332-preview1-candidate2-Setup.exe"),
    ("desktop-v3.3.2-preview1-linux", "DLMS-Desktop-3.3.2-preview1-candidate1-linux-x86_64.AppImage"),
    ("desktop-v3.3.2-preview1-linux", "DLMS-Desktop-3.3.2-preview1-candidate1-managed-linux-x86_64.tar.zst"),
    ("v3.3.2", "DLMS-3.3.2-windows11-x86_64.zip"),
    ("desktop-v3.3.2-macos", "DLMS-Desktop-3.3.2-macos-arm64.dmg"),
    ("desktop-v3.3.2-windows", "DLMS-Desktop-WebView2-Windows-x86_64-windows-332-stable1-Setup.exe"),
    ("desktop-v3.3.2-linux", "DLMS-Desktop-3.3.2-linux-x86_64.AppImage"),
    ("desktop-v3.3.2-linux", "DLMS-Desktop-3.3.2-managed-linux-x86_64.tar.zst"),
    ("v3.3.3", "DLMS-3.3.3-windows11-x86_64.zip"),
    ("desktop-v3.3.3-macos", "DLMS-Desktop-3.3.3-macos-arm64.dmg"),
    ("desktop-v3.3.3-windows", "DLMS-Desktop-WebView2-Windows-x86_64-windows-333-stable1-Setup.exe"),
    ("desktop-v3.3.3-linux", "DLMS-Desktop-3.3.3-linux-x86_64.AppImage"),
    ("desktop-v3.3.3-linux", "DLMS-Desktop-3.3.3-managed-linux-x86_64.tar.zst"),
    ("v3.3.4", "DLMS-3.3.4-fedora44-x86_64.tar.gz"),
    ("v3.3.4", "DLMS-3.3.4-ubuntu24.04-x86_64.tar.gz"),
    ("v3.3.4", "DLMS-3.3.4-ubuntu26.04-x86_64.tar.gz"),
    ("v3.3.4", "DLMS-3.3.4-windows11-x86_64.zip"),
    ("v3.3.4", "DLMS-3.3.4-macos-arm64.zip"),
    ("desktop-v3.3.4-macos", "DLMS-Desktop-3.3.4-macos-arm64.dmg"),
    ("desktop-v3.3.4-windows", "DLMS-Desktop-WebView2-Windows-x86_64-windows-334-stable1-Setup.exe"),
    ("desktop-v3.3.4-linux", "DLMS-Desktop-3.3.4-linux-x86_64.AppImage"),
    ("desktop-v3.3.4-linux", "DLMS-Desktop-3.3.4-managed-linux-x86_64.tar.zst"),
])
def test_exact_download_variants(tool, tmp_path, monkeypatch, tag, asset):
    args, _ = mapped_download(tool, tmp_path, monkeypatch, tag, asset)
    record, _ = tool.accept(args)
    assert record["automated_acceptance"] == "PASSED", record["errors"]
    assert record["recipient_materials_result"] == "PASS"
    assert record["package_verification_result"] == ("NOT_RUN" if tag.startswith("desktop") else "PASS")
    assert record["native_smoke_result"] == "NOT_RUN"


@pytest.mark.parametrize("fault", [
    "tag", "version", "repository", "asset", "target", "build_id", "application_commit",
    "tag_commit", "packaging_commit", "edition", "no_manifest", "map", "omit_notices",
    "modify_source", "missing_notices", "modify_notices", "missing_source", "modified_asset",
    "wrong_name", "duplicate", "rehashed",
])
def test_manifest_refuses_wrong_inputs(tool, tmp_path, monkeypatch, fault):
    args, remote = mapped_download(tool, tmp_path, monkeypatch, "v3.3.2",
                                   "DLMS-3.3.2-windows11-x86_64.zip", bad_map=fault == "map")
    data = json.loads(args.manifest.read_text())
    notices = remote / "DLMS-3.3.2-original-windows11-x86_64-source-notices.tar.zst"
    source = remote / "DLMS-3.3.2-source.tar.gz"
    if fault in data:
        data[fault] = "f" * 40
    elif fault == "omit_notices":
        del data["sha256"][notices.name]
    elif fault.startswith("missing_"):
        (source if fault.endswith("source") else notices).unlink()
    elif fault.startswith("modify_"):
        (source if fault.endswith("source") else notices).write_bytes(b"tampered")
    elif fault in ("modified_asset", "rehashed"):
        (remote / args.asset).write_bytes(b"changed")
        if fault == "rehashed":
            sums = remote / "SHA256SUMS.txt"
            sums.write_text(sums.read_text().replace(data["sha256"][args.asset], tool.sha256_file(remote / args.asset)))
    elif fault == "wrong_name":
        args.asset = "DLMS-3.3.2-macos-arm64.zip"
    args.manifest.write_text(json.dumps(data))
    if fault == "no_manifest":
        args.manifest = None
    if fault == "duplicate":
        args.manifest.write_text('{"tag":"other",' + args.manifest.read_text()[1:])
    record, _ = tool.accept(args)
    assert record["automated_acceptance"] == "FAILED"
    assert record["package_verification_result"] == "NOT_RUN"
    assert record["errors"]
    if fault == "map":
        assert "Source map identity mismatch" in record["errors"][0]


@pytest.mark.parametrize("fault", ["packaging_as_application", "map"])
def test_windows_desktop_requires_application_parent_and_matching_map(tool, tmp_path, monkeypatch, fault):
    args, _ = mapped_download(tool, tmp_path, monkeypatch, "desktop-v3.3.4-windows",
                              "DLMS-Desktop-WebView2-Windows-x86_64-windows-334-stable1-Setup.exe",
                              bad_map=fault == "map")
    if fault == "packaging_as_application":
        receipt = json.loads(args.manifest.read_text())
        receipt["application_commit"] = receipt["packaging_commit"]
        args.manifest.write_text(json.dumps(receipt))
    record, _ = tool.accept(args)
    assert record["automated_acceptance"] == "FAILED"
    expected = "Source map identity mismatch" if fault == "map" else "Release identity mismatch: application_commit"
    assert expected in record["errors"][0]


@pytest.mark.parametrize("fault, error", [
    ("wrong_tag_commit", "application/tag commit mismatch"),
    ("missing_child", "cat-file"),
    ("wrong_parent", "must have the application as its sole parent"),
    ("merge_child", "must have the application as its sole parent"),
    ("root_child", "must have the application as its sole parent"),
    ("different_app", "Application differs at packaging_commit"),
    ("wrong_map_packaging", "Source map identity mismatch"),
    ("wrong_manifest_packaging", "Release identity mismatch: packaging_commit"),
    ("base_as_packaging", "Release identity mismatch: packaging_commit"),
    ("short_packaging", "Release identity mismatch: packaging_commit"),
    ("child_as_application", "Release identity mismatch: application_commit"),
])
def test_mac_original_334_requires_exact_packaging_lineage(tool, tmp_path, monkeypatch, fault, error):
    args, _ = mapped_download(tool, tmp_path, monkeypatch, "v3.3.4", MAC_ORIGINAL_ASSET, mac_fault=fault)
    plan = json.loads(args.manifest.read_text())
    if fault == "wrong_manifest_packaging":
        plan["packaging_commit"] = "f" * 40
    elif fault == "base_as_packaging":
        plan["packaging_commit"] = MAC_ORIGINAL_APPLICATION
    elif fault == "short_packaging":
        plan["packaging_commit"] = MAC_ORIGINAL_PACKAGING[:12]
    elif fault == "child_as_application":
        plan["application_commit"] = MAC_ORIGINAL_PACKAGING
    args.manifest.write_text(json.dumps(plan))
    record, _ = tool.accept(args)
    assert record["automated_acceptance"] == "FAILED"
    assert record["package_verification_result"] == "NOT_RUN"
    assert error in record["errors"][0]
    if fault != "wrong_map_packaging":
        assert not record["asset_sha256"]


@pytest.mark.parametrize("tag,asset", [
    ("v3.3.3", "DLMS-3.3.3-macos-arm64.zip"),
    ("v3.3.4", "DLMS-3.3.4-windows11-x86_64.zip"),
    ("v3.3.4", "DLMS-3.3.4-ubuntu24.04-x86_64.tar.gz"),
    ("desktop-v3.3.4-macos", "DLMS-Desktop-3.3.4-macos-arm64.dmg"),
])
def test_mac_original_334_child_does_not_apply_to_other_assets(tool, tmp_path, monkeypatch, tag, asset):
    args, _ = mapped_download(tool, tmp_path, monkeypatch, tag, asset)
    plan = json.loads(args.manifest.read_text())
    plan["packaging_commit"] = MAC_ORIGINAL_PACKAGING
    args.manifest.write_text(json.dumps(plan))
    record, _ = tool.accept(args)
    assert record["automated_acceptance"] == "FAILED"
    assert "Release identity mismatch: packaging_commit" in record["errors"][0]
    assert record["asset_sha256"] is None


@pytest.mark.parametrize("version", ["3.3.2", "3.3.3", "3.3.4"])
def test_stable_original_platform_notices_and_filenames(tool, version):
    assets = tool.LAYOUTS[f"v{version}"]["assets"]
    assert set(assets) == {k for k in tool.expected_packages(version) if "omarchy" not in k}
    for name, spec in assets.items():
        assert spec["target"] in name
        assert spec["notices"] == f"DLMS-{version}-original-{spec['target']}-source-notices.tar.zst"
