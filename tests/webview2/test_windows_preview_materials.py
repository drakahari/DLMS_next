"""Windows preview receipts do not accept Linux-only or substituted material kits."""
import hashlib
import json

import pytest

from package_windows_webview2 import preview_materials
from package_windows_webview2.preview_materials import verify
from package_windows_webview2.preview_bundle import exclusion


@pytest.fixture(autouse=True)
def isolate_qt_axis(tmp_path, monkeypatch):
    monkeypatch.setattr(preview_materials, "OCR_SOURCE_LOCK", tmp_path / "historical-ocr-lock")


def kit(root):
    root.mkdir()
    for name in ('REDISTRIBUTION.md', 'BUILD_AND_REPLACEMENT.md', 'EXACT_INPUTS.json'):
        (root/name).write_text('synthetic material')
    (root/'EXACT_INPUTS.json').write_text(json.dumps({'wheels': []}))
    (root/'SOURCE_MATERIALS.json').write_text(json.dumps({'archives': [{'file':'source.zip','sha256':'a'*64,'bytes':1}], 'unresolved':[]}))
    manifest={'format':1,'platform':'windows-x86_64-preview','sha256': {
        p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}}
    (root/'MANIFEST.json').write_text(json.dumps(manifest))
    return root


@pytest.fixture
def historical_lock(tmp_path, monkeypatch):
    # Historical mode is valid only when the source itself has the same historical lock.
    wheels = [{"file": "pyside6-6.11.2-cp310-abi3-win_amd64.whl", "bytes": 1, "sha256": "a" * 64}]
    lock = tmp_path / "old-wheel-lock.json"
    lock.write_text(json.dumps(wheels))
    monkeypatch.setattr(preview_materials, "WHEEL_LOCK", lock)
    return wheels


def test_exact_windows_materials_and_changed_notice(tmp_path, historical_lock):
    root=kit(tmp_path/'materials')
    (root / "EXACT_INPUTS.json").write_text(json.dumps({"wheels": historical_lock}))
    seal(root)
    assert verify(root)['platform']=='windows-x86_64-preview'
    (root/'REDISTRIBUTION.md').write_text('changed')
    with pytest.raises(ValueError, match='differ'):
        verify(root)


def test_linux_material_manifest_is_not_windows_clearance(tmp_path):
    root=kit(tmp_path/'materials')
    data=json.loads((root/'MANIFEST.json').read_text());data['platform']='linux-x86_64'
    (root/'MANIFEST.json').write_text(json.dumps(data))
    with pytest.raises(ValueError, match='Windows'):
        verify(root)



def seal(root):
    files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in root.rglob("*") if p.is_file() and p.name != "MANIFEST.json"}
    (root / "MANIFEST.json").write_text(json.dumps(
        {"format": 1, "platform": "windows-x86_64-preview", "sha256": files}))


def refreshed(root):
    from package_fedora.qt_refresh_materials import INPUTS
    pins = json.loads(INPUTS.read_text())
    wheels = [row["wheel"]["windows"] for row in pins["distributions"].values()]
    sources = pins["sources"]
    notices = {"source-texts/qtwebengine/CHROMIUM_VERSION": b"synthetic version",
               "wheel-texts/webengine/sboms/fixture.json": b"synthetic SBOM"}
    for name, data in notices.items():
        p = root / "qt-refresh" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    record = {"format": 1, "platform": "windows", "sources": sources, "wheels": wheels,
              "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in notices.items()}}
    (root / "qt-refresh/QT_REFRESH_MATERIALS.json").write_text(json.dumps(record))
    authoritative_wheels = json.loads(preview_materials.WHEEL_LOCK.read_text())
    (root / "EXACT_INPUTS.json").write_text(json.dumps({"wheels": authoritative_wheels, "qt_refresh": record}))
    (root / "SOURCE_MATERIALS.json").write_text(json.dumps({"unresolved": [],
        "archives": [{"file": row["file"], "bytes": row["bytes"], "sha256": row["sha256"],
                      "source_url": row["url"], "official_hash_url": row["official_hash_url"]}
                      for row in sources]}))
    seal(root)
    return root


def test_exact_refreshed_windows_qt_kit_and_stale_historical_rejection(tmp_path):
    root = refreshed(kit(tmp_path / "qt"))
    assert verify(root)["platform"] == "windows-x86_64-preview"
    index = json.loads((root / "SOURCE_MATERIALS.json").read_text())
    index["archives"].append({"file": "DLMS-Desktop-3.4.1-windows-shared-source-qt-pyside.tar",
                              "bytes": 1, "sha256": "a" * 64})
    (root / "SOURCE_MATERIALS.json").write_text(json.dumps(index))
    seal(root)
    with pytest.raises(ValueError, match="Historical Qt"):
        verify(root)


@pytest.mark.parametrize("change,match", [("source", "source companion"),
    ("missing", "materials are missing"), ("wheel", "authoritative source wheel lock"),
    ("notice", "notice/SBOM inventory"), ("platform", "manifest differs")])
def test_refreshed_qt_rejects_resealed_incomplete_or_stale_materials(tmp_path, change, match):
    root = refreshed(kit(tmp_path / "qt"))
    exact = root / "EXACT_INPUTS.json"
    manifest = root / "qt-refresh/QT_REFRESH_MATERIALS.json"
    source = root / "SOURCE_MATERIALS.json"
    if change == "source":
        data = json.loads(source.read_text()); data["archives"].pop(); source.write_text(json.dumps(data))
    elif change == "missing":
        manifest.unlink()
    elif change == "wheel":
        data = json.loads(exact.read_text()); data["wheels"].pop(); exact.write_text(json.dumps(data))
    elif change == "notice":
        (root / "qt-refresh/wheel-texts/webengine/sboms/fixture.json").write_text("different")
    elif change == "platform":
        data = json.loads(exact.read_text()); data["qt_refresh"]["platform"] = "linux"
        exact.write_text(json.dumps(data)); manifest.write_text(json.dumps(data["qt_refresh"]))
    seal(root)
    with pytest.raises(ValueError, match=match):
        verify(root)



@pytest.mark.parametrize("legacy", [False, True])
def test_current_source_lock_refuses_fully_resealed_legacy_or_missing_all_qt(tmp_path, legacy):
    root = kit(tmp_path / "old-style")
    wheels = json.loads(preview_materials.WHEEL_LOCK.read_text())
    qt_prefixes = ("pyside6-", "pyside6_addons-", "pyside6_essentials-",
                   "pyside6_webengine-", "pyside6_pdf-", "shiboken6-")
    wheels = [row for row in wheels if not row["file"].lower().startswith(qt_prefixes)]
    if legacy:
        wheels.extend({"file": f"{dist}-6.11.2-cp310-abi3-win_amd64.whl",
                       "bytes": 1, "sha256": "a" * 64}
                      for dist in ("pyside6", "pyside6_addons", "pyside6_essentials", "shiboken6"))
    (root / "EXACT_INPUTS.json").write_text(json.dumps({"wheels": wheels}))
    seal(root)
    with pytest.raises(ValueError, match="authoritative source wheel lock"):
        verify(root)


@pytest.mark.parametrize('path', ['PySide6/Qt6Charts.dll','PySide6/QtQuick3D.pyd',
    'PySide6/qml/QtQuick/Timeline/plugins.dll','PySide6/Qt/qml/QtGraphs/qmldir',
    '_internal/PySide6/Qt6VirtualKeyboard.dll', 'PySide6/Qt6Quick3DRuntimeRender.dll',
    'PySide6/Qt6Quick3DAssetImport.dll', 'PySide6/QtQuick3DUtils.pyd',
    'PySide6/plugins/platforminputcontexts/qtvirtualkeyboardplugin.dll',
    'PySide6/plugins/qmltooling/qmldbg_quick3dprofiler.dll'])
def test_windows_unused_family_exclusions(path):
    assert exclusion(path)


@pytest.mark.parametrize('path', ['PySide6/Qt6Widgets.dll','PySide6/Qt6WebEngineCore.dll',
    'PySide6/qml/QtQuick/Controls/qmldir','PySide6/QtSvg.pyd'])
def test_required_qt_runtime_is_retained(path):
    assert exclusion(path) is None


def test_unreviewed_native_consumer_of_excluded_family_stops_freeze(monkeypatch):
    import sys
    from types import SimpleNamespace
    from package_windows_webview2.preview_bundle import prune
    class Image:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def parse_data_directories(self,**kwargs):pass
        DIRECTORY_ENTRY_IMPORT=[SimpleNamespace(dll=b'Qt6Charts.dll')]
    monkeypatch.setitem(sys.modules,'pefile',SimpleNamespace(PE=lambda *args,**kwargs:Image(),
        DIRECTORY_ENTRY={'IMAGE_DIRECTORY_ENTRY_IMPORT':1,'IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT':13}))
    with pytest.raises(ValueError,match='Retained Windows binary requires excluded'):
        prune([('PySide6/Qt6Charts.dll','unused.dll','BINARY'),
               ('unknown-consumer.dll','retained.dll','BINARY')],[])


@pytest.mark.parametrize("change,match", [
    (None, None), ("missing_mapping", "producer mapping"), ("legacy", "producer mapping"),
    ("missing_source", "source companion"), ("stale_source", "source companion"),
    ("missing_notice", "notices differ"), ("legacy_notice", "notices differ")])
def test_current_ocr_requires_exact_source_and_retained_mapping(tmp_path, monkeypatch, change, match):
    from package_windows.prepare_ocr_source import LOCK, load_lock
    monkeypatch.setattr(preview_materials, "OCR_SOURCE_LOCK", LOCK)
    lock = load_lock()
    root = refreshed(kit(tmp_path / "ocr"))
    exact_path = root / "EXACT_INPUTS.json"
    source_path = root / "SOURCE_MATERIALS.json"
    exact = json.loads(exact_path.read_text())
    index = json.loads(source_path.read_text())
    from package_windows_webview2.build import source_backend_version
    build, rows = preview_materials.source_ocr_records(lock, source_backend_version())
    roots = preview_materials.current_root_rows(lock)
    exact.update(ocr_source_build=build, ocr_native=lock["retained_source_rows"], root_native=roots)
    index["archives"].extend(rows)
    for package in {r["package"] for r in lock["retained_source_rows"] + roots} | {"tesseract-5.5.7-source-built"}:
        target = root / "native" / package / "LICENSE"
        target.parent.mkdir(parents=True)
        target.write_text("synthetic license")
    (root/"native/tesseract-5.5.7-source-built/AUTHORS").write_text("synthetic authors")
    if change == "missing_mapping":
        del exact["ocr_source_build"]
    elif change == "legacy":
        exact["ocr_native"] = [{"package": "tesseract", "version": "5.5.3"}]
    elif change == "missing_source":
        index["archives"].pop(-2)
    elif change == "stale_source":
        index["archives"][-2]["sha256"] = "a"*64
    elif change == "missing_notice":
        (root/"native/giflib/LICENSE").unlink()
    elif change == "legacy_notice":
        target = root/"native/tesseract/LICENSE"
        target.parent.mkdir(parents=True)
        target.write_text("old")
    exact_path.write_text(json.dumps(exact))
    source_path.write_text(json.dumps(index))
    seal(root)
    if match is None:
        assert verify(root)["platform"] == "windows-x86_64-preview"
    else:
        with pytest.raises(ValueError, match=match):
            verify(root)
