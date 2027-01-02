"""Require a complete, byte-bound Windows recipient-material kit before freezing."""
import hashlib
import json
import re
from pathlib import Path

OCR_SOURCE_LOCK = Path(__file__).resolve().parents[1] / "package_windows/ocr-source-lock.json"
WHEEL_LOCK = Path(__file__).resolve().parents[1] / "package_windows/wheels-lock.json"



def split_qt_inputs(wheels):
    """Return the exact Windows split Qt source/wheel records or historical None."""
    from package_fedora.qt_refresh_materials import INPUTS
    pins = json.loads(INPUTS.read_text())
    expected = [entry["wheel"]["windows"] for entry in pins["distributions"].values()]
    expected_names = {row["file"] for row in expected}
    prefixes = ("pyside6-", "pyside6_addons-", "pyside6_essentials-",
                "pyside6_webengine-", "pyside6_pdf-", "shiboken6-")
    qt_rows = [row for row in wheels if row.get("file", "").lower().startswith(prefixes)]
    active = any(row["file"] in expected_names or row["file"].lower().startswith(
        ("pyside6_webengine-", "pyside6_pdf-")) for row in qt_rows)
    if not active:
        return None
    if len(qt_rows) != len(expected) or {row["file"]: row for row in qt_rows} != {
            row["file"]: row for row in expected}:
        raise ValueError("Windows split Qt wheel/source pins are incomplete or stale")
    return pins["sources"], expected


def verify_split_qt(root, exact, index, actual):
    """Require split-source custody, inner notice inventory and outer kit binding."""
    pins = split_qt_inputs(exact.get("wheels", []))
    manifest_path = "qt-refresh/QT_REFRESH_MATERIALS.json"
    if pins is None:
        if "qt_refresh" in exact or any(name.startswith("qt-refresh/") for name in actual):
            raise ValueError("Qt refresh materials do not match Windows wheel pins")
        return
    sources, wheels = pins
    if manifest_path not in actual or "qt_refresh" not in exact:
        raise ValueError("Windows split Qt materials are missing")
    record = json.loads((root / manifest_path).read_text(encoding="utf-8"))
    if (record != exact["qt_refresh"] or record.get("format") != 1
            or record.get("platform") != "windows" or record.get("sources") != sources
            or record.get("wheels") != wheels):
        raise ValueError("Windows split Qt material manifest differs from exact pins")
    inner = {name.removeprefix("qt-refresh/"): value for name, value in actual.items()
             if name.startswith("qt-refresh/") and name != manifest_path}
    if (record.get("sha256") != inner
            or not any(name.endswith("/CHROMIUM_VERSION") for name in inner)
            or not any("/sboms/" in name for name in inner)):
        raise ValueError("Windows split Qt notice/SBOM inventory differs")
    legacy = ("upstream-texts/Qt-6.11.2/", "upstream-texts/PySide-Shiboken-6.11.2/",
              "upstream-texts/Chromium-source-metadata/")
    archives = {row["file"]: row for row in index["archives"]}
    if any(name.startswith(legacy) for name in actual) or any(
            name.endswith("shared-source-qt-pyside.tar") for name in archives):
        raise ValueError("Historical Qt source materials cannot accompany refreshed Windows Qt")
    for row in sources:
        candidate = archives.get(row["file"], {})
        if (candidate.get("bytes") != row["bytes"] or candidate.get("sha256") != row["sha256"]
                or candidate.get("source_url") != row["url"]
                or candidate.get("official_hash_url") != row["official_hash_url"]):
            raise ValueError("Missing or stale Windows split Qt source companion: " + row["file"])


def source_ocr_records(lock, version):
    """Current source lock, not kit metadata, determines OCR correspondence."""
    source = lock["source"]
    prior = lock["prior_source_companion"]
    build = {"source": source, "lock_sha256": hashlib.sha256(OCR_SOURCE_LOCK.read_bytes()).hexdigest(),
             "raw_executable": lock["raw_executable"],
             "manifest_adaptation": lock["manifest_adaptation"],
             "runtime_producers": lock["runtime_producers"]}
    sources = [
        {"file": source["file"], "bytes": source["bytes"], "sha256": source["sha256"],
         "role": "Exact signed-tag-derived Tesseract build source", "git_commit": source["git_commit"]},
        {"file": f"DLMS-Desktop-{version}-windows-source-native.zip",
         "bytes": prior["bytes"], "sha256": prior["sha256"], "source_url": prior["url"],
         "role": "Historical source superset; correspondence only for indexed retained OCR and independent root DLL producers"}]
    if "upstream_publisher_archive" in source:
        sources[0]["upstream_publisher_archive"] = source["upstream_publisher_archive"]
    return build, sources


def current_root_rows(lock):
    """Root OpenSSL is independent from OCR; UCRT is shared with its retained closure."""
    ucrt = next(row for row in lock["retained_source_rows"] if row["package"] == "ucrt")
    openssl = {"package": "openssl", "version": "3.6.5",
        "producer_archive_sha256": "bc44625e0c6d83f3e02b5f6adc01e0e3ca7001d3d94e24959591a57f5a011b9a",
        "producer_url": "https://conda.anaconda.org/conda-forge/win-64/openssl-3.6.5-hf411b9b_0.conda",
        "binaries": ["libcrypto-3-x64.dll"], "recipe_included": True,
        "sources": [{"file": "openssl\\openssl-3.6.5.tar.gz", "sha256": "a2157c2830efdec3788939b00c9b0638306d3f0bbb76dc4832ee503bb397df98",
                     "url": "https://github.com/openssl/openssl/releases/download/openssl-3.6.5/openssl-3.6.5.tar.gz"}]}
    pins = {r["name"]: r for r in json.loads((Path(__file__).resolve().parents[1] / "package_windows/ocr-lock.json").read_text())["packages"]}
    for row in (ucrt, openssl):
        pin = pins[row["package"]]
        if (row["version"], row["producer_archive_sha256"], row["producer_url"]) != (pin["version"], pin["sha256"], pin["url"]):
            raise ValueError("Independent Windows root supplier pin differs")
    return [ucrt, openssl]


def verify_source_ocr(root, exact, index, actual):
    if not OCR_SOURCE_LOCK.is_file():
        if "ocr_source_build" in exact:
            raise ValueError("Unexpected source-built OCR kit for historical source lock")
        return
    from .build import source_backend_version
    lock = json.loads(OCR_SOURCE_LOCK.read_text(encoding="utf-8"))
    build, rows = source_ocr_records(lock, source_backend_version())
    roots = current_root_rows(lock)
    if (exact.get("ocr_source_build") != build or exact.get("ocr_native") != lock["retained_source_rows"]
            or exact.get("root_native") != roots):
        raise ValueError("Windows source-built OCR producer mapping differs")
    archives = {row["file"]: row for row in index["archives"]}
    for row in rows:
        if archives.get(row["file"]) != row:
            raise ValueError("Windows source-built OCR source companion differs")
    allowed = {r["package"] for r in lock["retained_source_rows"] + roots} | {"tesseract-5.5.7-source-built"}
    found = {name.split("/")[1] for name in actual if name.startswith("native/") and len(name.split("/")) > 2}
    if found != allowed:
        raise ValueError("Windows OCR notices differ from retained producer closure")
    for name in ("LICENSE", "AUTHORS"):
        if "native/tesseract-5.5.7-source-built/" + name not in actual:
            raise ValueError("Source-built Tesseract notice missing")


def verify(root):
    root = Path(root)
    if root.is_symlink() or getattr(root.lstat(), 'st_file_attributes', 0) & 0x400:
        raise ValueError('Material aliases are refused')
    data = json.loads((root / 'MANIFEST.json').read_text(encoding='utf-8'))
    if data.get('format') != 1 or data.get('platform') != 'windows-x86_64-preview':
        raise ValueError('Expected Windows preview materials')
    required = {'REDISTRIBUTION.md', 'BUILD_AND_REPLACEMENT.md', 'SOURCE_MATERIALS.json', 'EXACT_INPUTS.json'}
    actual = {}
    for path in root.rglob('*'):
        if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400:
            raise ValueError('Material aliases are refused')
        if path.is_file() and path != root / 'MANIFEST.json':
            actual[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != data['sha256'] or not required <= actual.keys():
        raise ValueError('Windows materials differ from their complete manifest')
    index = json.loads((root / 'SOURCE_MATERIALS.json').read_text())
    if index.get('unresolved') != [] or not index.get('archives'):
        raise ValueError('Windows corresponding-source materials are unresolved')
    names=set()
    for row in index['archives']:
        name=row.get('file')
        if (not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*',name)
                or name in names or not re.fullmatch(r'[0-9a-f]{64}',row.get('sha256',''))
                or type(row.get('bytes')) is not int or row['bytes']<=0):
            raise ValueError('Invalid source companion binding')
        names.add(name)
    exact = json.loads((root / "EXACT_INPUTS.json").read_text(encoding="utf-8"))
    authoritative_wheels = json.loads(WHEEL_LOCK.read_text(encoding="utf-8"))
    if exact.get("wheels") != authoritative_wheels:
        raise ValueError("Windows material wheels differ from the authoritative source wheel lock")
    verify_split_qt(root, exact, index, actual)
    verify_source_ocr(root, exact, index, actual)
    return data
