"""Source-built Windows OCR packaging contracts; no real compiler invoked here."""
import hashlib
from pathlib import Path

import pytest

from package_windows.prepare_ocr_source import bundle_inventory, load_lock, safe_parts, verify_bundle


def _row(name, data):
    return {"path": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_source_built_ocr_exact_raw_and_prepared_forms(tmp_path):
    raw = b"neutral source build"
    prepared = b"UTF8 application manifest"
    dll = b"qualified OCR DLL"
    lock = {"prepared_inventory": [_row("bin/tesseract.exe", prepared), _row("bin/tesseract55.dll", dll)],
            "raw_executable": {k: v for k, v in _row("", raw).items() if k != "path"}}
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "tesseract.exe").write_bytes(raw)
    (bindir / "tesseract55.dll").write_bytes(dll)
    assert verify_bundle(tmp_path, "raw", lock=lock)
    with pytest.raises(ValueError, match="prepared inventory"):
        verify_bundle(tmp_path, "prepared", lock=lock)
    (bindir / "tesseract.exe").write_bytes(prepared)
    assert verify_bundle(tmp_path, "prepared", lock=lock)
    (bindir / "unexpected.dll").write_bytes(b"ambient dependency")
    with pytest.raises(ValueError, match="prepared inventory"):
        verify_bundle(tmp_path, "prepared", lock=lock)


@pytest.mark.parametrize("path", ("../escape", "/absolute", "Library/bin/C:bad.dll", "Library/bin/a\\b"))
def test_unsafe_archive_paths_are_rejected(path):
    with pytest.raises(ValueError, match="Unsafe"):
        safe_parts(path)


def test_reviewed_source_lock_is_local_ocr_without_archive_or_network_cli():
    lock = load_lock()
    assert lock["source"]["release"] == "5.5.7"
    assert len(lock["runtime_pe_closure"]) == 30
    assert all("archive" not in name and "curl" not in name for name in lock["runtime_pe_closure"])
    assert "tesseract-5.5.7-source-built" in lock["runtime_producers"]
    assert "tesseract" not in lock["runtime_producers"]
    assert lock["language_data_donor"]["name"] == "tesseract"
    assert set(lock["runtime_pe_closure"]) == {Path(name).name.lower() for name in bundle_inventory(lock, "raw") if name.startswith("bin/")}
    assert {row["package"] for row in lock["retained_source_rows"]} == set(lock["runtime_producers"]) - {"tesseract-5.5.7-source-built"}
