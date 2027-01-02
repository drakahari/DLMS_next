"""Prepare and verify the reviewed Windows-local OCR source build; no downloads.

The current source lock intentionally separates Tesseract from the historical
conda OCR/root-DLL lock. The latter still supplies independent Desktop inputs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "package_windows/ocr-source-lock.json"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_lock():
    return json.loads(LOCK.read_text(encoding="utf-8"))


def checked(path, row):
    if (path.is_symlink() or not path.is_file()
            or getattr(path.lstat(), "st_file_attributes", 0) & 0x400
            or path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]):
        raise ValueError("Windows OCR input differs: " + path.name)
    return path


def safe_parts(name):
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or ".." in path.parts
            or any(":" in item or "\\" in item for item in path.parts)):
        raise ValueError("Unsafe Windows OCR archive member")
    return path.parts


def bundle_inventory(lock, form):
    rows = {row["path"]: dict(row) for row in lock["prepared_inventory"]}
    if len(rows) != len(lock["prepared_inventory"]):
        raise ValueError("Duplicate source-built OCR inventory path")
    if form == "raw":
        rows["bin/tesseract.exe"].update(lock["raw_executable"])
    elif form != "prepared":
        raise ValueError("Expected raw or prepared OCR form")
    return rows


def verify_bundle(bundle, form, *, lock=None):
    """Check exact qualified members; raw and UTF-8-prepared EXEs are distinct."""
    lock = load_lock() if lock is None else lock
    bundle = Path(bundle)
    if bundle.is_symlink() or getattr(bundle.lstat(), "st_file_attributes", 0) & 0x400:
        raise ValueError("Windows OCR material aliases refused")
    expected = bundle_inventory(lock, form)
    actual = {}
    for path in bundle.rglob("*"):
        if path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("Windows OCR material aliases refused")
        if path.is_file():
            rel = path.relative_to(bundle).as_posix()
            actual[rel] = {"path": rel, "bytes": path.stat().st_size, "sha256": digest(path)}
        elif not path.is_dir():
            raise ValueError("Nonregular Windows OCR input")
    if actual != expected:
        raise ValueError("Source-built Windows OCR bundle differs from exact " + form + " inventory")
    return expected


def verify_source_companion(path, lock):
    row = lock["prior_source_companion"]
    checked(path, row)
    with zipfile.ZipFile(path) as archive:
        names = [name for name in archive.namelist() if name.endswith("SOURCE_INDEX_FINAL.json")]
        if len(names) != 1:
            raise ValueError("Ambiguous prior producer source index")
        rows = json.loads(archive.read(names[0]))
        index = {row["package"]: row for row in rows}
        for row in lock["retained_source_rows"]:
            if index.get(row["package"]) != row:
                raise ValueError("Retained Windows OCR producer source differs: " + row["package"])
            for source in row["sources"]:
                if "file" in source:
                    name = source["file"].replace("\\", "/")
                    safe_parts(name)
                    with archive.open(name) as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != source["sha256"]:
                            raise ValueError("Retained Windows OCR source member differs: " + name)


def extract_build_inputs(cache, prefix, lock):
    """Keep exact pinned compile inputs separately from the smaller PE closure."""
    from compression.zstd import ZstdFile
    prefix.mkdir()
    for row in lock["build_producer_inputs"]:
        archive_path = checked(cache / row["url"].rsplit("/", 1)[-1],
                               {"bytes": row["size"], "sha256": row["sha256"]})
        with zipfile.ZipFile(archive_path) as archive:
            members = [name for name in archive.namelist()
                       if name.startswith("pkg-") and name.endswith(".tar.zst")]
            if len(members) != 1:
                raise ValueError("Ambiguous pinned producer payload")
            with archive.open(members[0]) as packed, ZstdFile(packed) as raw, \
                    tarfile.open(fileobj=raw, mode="r|") as payload:
                for item in payload:
                    parts = safe_parts(item.name)
                    if len(parts) < 3 or parts[:2] not in {
                            ("Library", "bin"), ("Library", "include"), ("Library", "lib")}:
                        continue
                    if item.isdir():
                        continue
                    if not item.isfile():
                        raise ValueError("Nonregular pinned OCR compile input")
                    target = prefix.joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with payload.extractfile(item) as stream:
                        data = stream.read()
                    if target.exists():
                        if target.read_bytes() != data:
                            raise ValueError("Conflicting pinned OCR compile input: " + item.name)
                    else:
                        with target.open("xb") as output:
                            output.write(data)


def curated_environment(build_tools, prefix, lock):
    """Use the existing checked MSVC environment, not the remote agent's PATH."""
    root = Path(os.environ["SYSTEMROOT"])
    cmake = build_tools / "Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe"
    ninja = build_tools / "Common7/IDE/CommonExtensions/Microsoft/CMake/Ninja/ninja.exe"
    vcvars = build_tools / "VC/Auxiliary/Build/vcvars64.bat"
    toolchain = lock["toolchain"]
    for path, name in ((cmake, "cmake"), (ninja, "ninja"), (vcvars, "vcvars")):
        if digest(path) != toolchain[name + "_sha256"]:
            raise ValueError("Unreviewed Windows OCR build tool: " + name)
    # The approved producer has a no-space MSVC path. Reject command metacharacters
    # rather than interpolating arbitrary paths into a shell command.
    if any(char.isspace() or char in '&|%<>"^' for char in str(vcvars)):
        raise ValueError("Use the verified no-space MSVC build-tools location")
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join(map(str, (root / "System32", root, root / "System32/Wbem",
        root / "System32/WindowsPowerShell/v1.0", Path("C:/Program Files/Git/cmd"))))
    env.pop("CMAKE_PREFIX_PATH", None)
    result = subprocess.run([str(root / "System32/cmd.exe"), "/d", "/s", "/c",
                             f"call {vcvars} >nul && set"], env=env,
                            capture_output=True, text=True, timeout=60, check=True)
    for line in result.stdout.splitlines():
        if "=" in line and not line.startswith("="):
            key, value = line.split("=", 1)
            env[key.upper()] = value
    env["PATH"] = str(prefix / "Library/bin") + os.pathsep + env["PATH"]
    compiler = Path(shutil.which("cl.exe", path=env["PATH"]) or "")
    if (not compiler.is_relative_to(build_tools) or digest(compiler) != toolchain["compiler_sha256"]
            or digest(compiler.with_name("link.exe")) != toolchain["linker_sha256"]):
        raise ValueError("Unreviewed Windows OCR compiler/linker")
    return cmake, ninja, env


def verify_pe_closure(bundle, lock):
    """Re-read normal and delay imports and require the qualified transitive graph."""
    import pefile
    actual_names = {path.name.lower() for path in (bundle / "bin").iterdir()}
    closure = lock["runtime_pe_closure"]
    if actual_names != set(closure):
        raise ValueError("Source-built Windows OCR PE closure differs")
    system = Path(os.environ["SYSTEMROOT"]) / "System32"
    observed_system = set()
    for name, record in closure.items():
        path = bundle / "bin" / name
        with pefile.PE(str(path), fast_load=True) as image:
            if image.FILE_HEADER.Machine != 0x8664:
                raise ValueError("Windows OCR executable is not x64")
            image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"]])
            imports = sorted({row.dll.decode("ascii").lower()
                              for group in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
                              for row in getattr(image, group, [])})
            if imports != record["imports"] or int(image.OPTIONAL_HEADER.DllCharacteristics) != record["dll_characteristics"]:
                raise ValueError("Windows OCR native import/security metadata differs: " + name)
        for dep in imports:
            if dep not in closure:
                if not (dep.startswith(("api-ms-win-", "ext-ms-win-")) or (system / dep).is_file()):
                    raise ValueError("Unresolved Windows OCR native dependency: " + dep)
                observed_system.add(dep)
    if observed_system != set(lock["system_imports"]):
        raise ValueError("Windows OCR system import closure differs")


def build(args):
    from package_windows.ocr_manifest import adapt
    lock = load_lock()
    checked(args.source_archive, lock["source"])
    verify_source_companion(args.prior_source_companion, lock)
    out = args.output.resolve()
    out.mkdir()  # Never overwrite a previous producer.
    source_parent = out / "source"
    source_parent.mkdir()
    with tarfile.open(args.source_archive, "r:gz") as archive:
        members = archive.getmembers()
        for item in members:
            safe_parts(item.name)
            if not (item.isfile() or item.isdir()):
                raise ValueError("Nonregular Tesseract source archive member")
        archive.extractall(source_parent, members=members, filter="data")
    source, = source_parent.iterdir()
    prefix = out / "prefix"
    extract_build_inputs(args.native_cache, prefix, lock)
    cmake, ninja, environment = curated_environment(args.build_tools.resolve(), prefix, lock)
    build_dir = out / "build-neutral-r2"
    mapping = "/experimental:deterministic /pathmap:" + str(out) + "=C:\\DLMS-OCR-BUILD /Brepro"
    configure = [str(cmake), "-S", str(source), "-B", str(build_dir), "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_MAKE_PROGRAM=" + str(ninja),
        "-DCMAKE_PREFIX_PATH=" + str(prefix / "Library"),
        "-DLeptonica_DIR=" + str(prefix / "Library/lib/cmake/leptonica"),
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF", "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=OFF",
        "-DFETCHCONTENT_FULLY_DISCONNECTED=ON", "-DDISABLE_ARCHIVE=ON", "-DDISABLE_CURL=ON",
        "-DBUILD_TRAINING_TOOLS=OFF", "-DBUILD_TESTS=OFF", "-DGRAPHICS_DISABLED=ON",
        "-DOPENMP_BUILD=OFF", "-DENABLE_NATIVE=OFF", "-DENABLE_CCACHE=OFF", "-DBUILD_SHARED_LIBS=ON",
        "-DCMAKE_CXX_FLAGS=/DWIN32 /D_WINDOWS /EHsc " + mapping,
        "-DCMAKE_C_FLAGS=/DWIN32 /D_WINDOWS " + mapping,
        "-DCMAKE_EXE_LINKER_FLAGS=/machine:x64 /Brepro /PDBALTPATH:%_PDB%",
        "-DCMAKE_SHARED_LINKER_FLAGS=/machine:x64 /Brepro /PDBALTPATH:%_PDB%"]
    command = [str(cmake), "--build", str(build_dir), "--target", "tesseract", "--parallel", str(args.jobs)]
    for name, argv, timeout in (("configure", configure, 120), ("build", command, 900)):
        with (out / (name + ".log")).open("wb") as log:
            subprocess.run(argv, env=environment, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=timeout)
    raw = out / "raw"
    raw.mkdir()
    for rel, row in bundle_inventory(lock, "raw").items():
        parts = safe_parts(rel)
        target = raw.joinpath(*parts)
        if parts[0] == "bin":
            original = (build_dir / "bin" / parts[-1] if parts[-1] in ("tesseract.exe", "tesseract55.dll")
                        else prefix / lock["runtime_pe_closure"][parts[-1].lower()]["member"]["path"])
        elif rel == "licenses/tesseract-LICENSE.txt":
            original = source / "LICENSE"
        elif rel == "licenses/tesseract-AUTHORS.txt":
            original = source / "AUTHORS"
        elif rel == "tessdata/configs/tsv":
            original = ROOT / "package_windows/ocr-tsv.txt"
        else:
            # Only the pinned language model and exact retained dependency notices
            # are read; no historical Tesseract executable can enter this branch.
            original = args.prior_ocr_bundle.joinpath(*parts)
        checked(original, row)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, target)
    verify_bundle(raw, "raw", lock=lock)
    verify_pe_closure(raw, lock)
    prepared = out / "prepared"
    shutil.copytree(raw, prepared)
    if adapt(prepared / "bin/tesseract.exe") != lock["manifest_adaptation"]:
        raise ValueError("Windows OCR UTF-8 manifest adaptation differs from qualification")
    verify_bundle(prepared, "prepared", lock=lock)
    verify_pe_closure(prepared, lock)
    receipt = {"format": 1, "source": lock["source"], "toolchain": lock["toolchain"],
               "input_lock_sha256": digest(LOCK), "runtime_producers": lock["runtime_producers"],
               "raw_inventory": list(bundle_inventory(lock, "raw").values()),
               "prepared_inventory": lock["prepared_inventory"], "manifest_adaptation": lock["manifest_adaptation"]}
    (out / "SOURCE_BUILD_RECEIPT.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print("Verified exact raw and UTF-8-prepared Windows OCR source build")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--bundle", type=Path, required=True)
    v.add_argument("--form", choices=("raw", "prepared"), required=True)
    b = sub.add_parser("build")
    for name in ("source-archive", "native-cache", "prior-ocr-bundle", "prior-source-companion",
                 "build-tools", "output"):
        b.add_argument("--" + name, type=Path, required=True)
    b.add_argument("--jobs", type=int, choices=range(1, 9), default=4)
    args = p.parse_args()
    if args.command == "verify":
        lock = load_lock()
        verify_bundle(args.bundle, args.form, lock=lock)
        verify_pe_closure(args.bundle, lock)
        print("Verified exact source-built Windows OCR " + args.form + " inventory")
    else:
        build(args)


if __name__ == "__main__":
    main()
