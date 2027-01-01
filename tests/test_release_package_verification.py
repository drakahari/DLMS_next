import io
import os
import hashlib
import plistlib
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import package_release as RELEASE_PACKAGER
import verify_release_package as PACKAGE_VERIFIER


SCRIPT = ROOT / "tools" / "verify_release_package.py"
PACKAGER = ROOT / "tools" / "package_release.py"
CHECKSUMMER = ROOT / "tools" / "generate_sha256sums.py"
VERSION = PACKAGE_VERIFIER.release_version(ROOT)
FILE_VERSION = VERSION.replace(" ", "-")


def elf_x86_64() -> bytes:
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    header[18:20] = struct.pack("<H", 62)
    return bytes(header)


def pe_x86_64() -> bytes:
    binary = bytearray(256)
    binary[:2] = b"MZ"
    binary[0x3C:0x40] = struct.pack("<I", 0x80)
    binary[0x80:0x84] = b"PE\0\0"
    binary[0x84:0x86] = struct.pack("<H", 0x8664)
    return bytes(binary)


def macho_arm64() -> bytes:
    return b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x0100000C) + b"\0" * 24


def add_tar_file(archive, name, contents, mode=0o644):
    info = tarfile.TarInfo(name)
    info.size = len(contents)
    info.mode = mode
    archive.addfile(info, io.BytesIO(contents))


def add_zip_file(archive, name, contents, mode=0o644):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | mode) << 16
    archive.writestr(info, contents)


def add_zip_symlink(archive, name, target):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    archive.writestr(info, target)


def canonical_lf(payload: bytes) -> bytes:
    return payload.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def as_crlf(payload: bytes) -> bytes:
    return canonical_lf(payload).replace(b"\n", b"\r\n")


class ReleasePackageVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dlms-package-verification-")
        self.root = Path(self.temporary.name)
        self.readme = (ROOT / "release_assets" / "README.txt").read_bytes()
        self.sample = (ROOT / "release_assets" / "sample_quiz.txt").read_bytes()

    def tearDown(self):
        self.temporary.cleanup()

    def verify(self, package, source_root=ROOT):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(package),
                "--source-root",
                str(source_root),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def make_linux(self, platform_name, *, executable_mode=0o755, extra=None, readme=None):
        wrapper = f"DLMS-{FILE_VERSION}-{platform_name}"
        path = self.root / f"{wrapper}.tar.gz"
        with tarfile.open(path, "w:gz") as archive:
            directory = tarfile.TarInfo(wrapper)
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            archive.addfile(directory)
            add_tar_file(archive, f"{wrapper}/{wrapper}", elf_x86_64(), executable_mode)
            add_tar_file(archive, f"{wrapper}/README.txt", self.readme if readme is None else readme)
            add_tar_file(archive, f"{wrapper}/sample_quiz.txt", self.sample)
            if extra:
                add_tar_file(archive, f"{wrapper}/{extra}", b"unwanted")
        return path

    def make_windows(
        self,
        *,
        archive_name=None,
        executable_name=None,
        include_readme=True,
        include_sample=True,
        readme=None,
        sample=None,
        wrapper=None,
        extra_executable=None,
    ):
        expected_wrapper = f"DLMS-{FILE_VERSION}-windows11-x86_64"
        wrapper = expected_wrapper if wrapper is None else wrapper
        path = self.root / (archive_name or f"{expected_wrapper}.zip")
        executable_name = executable_name or f"{expected_wrapper}.exe"
        with zipfile.ZipFile(path, "w") as archive:
            add_zip_file(archive, f"{wrapper}/{executable_name}", pe_x86_64())
            if include_readme:
                add_zip_file(
                    archive,
                    f"{wrapper}/README.txt",
                    self.readme if readme is None else readme,
                )
            if include_sample:
                add_zip_file(
                    archive,
                    f"{wrapper}/sample_quiz.txt",
                    self.sample if sample is None else sample,
                )
            if extra_executable:
                add_zip_file(
                    archive, f"{wrapper}/{extra_executable}", pe_x86_64()
                )
        return path

    def make_macos(
        self,
        *,
        wrapped=False,
        include_readme=True,
        include_sample=True,
        readme=None,
        identifier="io.github.drakahari.DLMS",
        symlink_target=None,
        runtime_member=None,
        include_dist_info_license=False,
        extra_root_file=None,
    ):
        archive_name = f"DLMS-{FILE_VERSION}-macos-arm64.zip"
        path = self.root / archive_name
        prefix = f"DLMS-{FILE_VERSION}-macos-arm64/" if wrapped else ""
        plist = plistlib.dumps(
            {
                "CFBundleExecutable": "DLMS",
                "CFBundleIdentifier": identifier,
                "CFBundleGetInfoString": f"DLMS {VERSION}",
                "CFBundleShortVersionString": PACKAGE_VERIFIER._macos_bundle_versions(VERSION)[0],
                "CFBundleVersion": PACKAGE_VERIFIER._macos_bundle_versions(VERSION)[1],
            }
        )
        with zipfile.ZipFile(path, "w") as archive:
            if include_readme:
                add_zip_file(
                    archive,
                    f"{prefix}README.txt",
                    self.readme if readme is None else readme,
                )
            if include_sample:
                add_zip_file(archive, f"{prefix}sample_quiz.txt", self.sample)
            if extra_root_file:
                add_zip_file(archive, f"{prefix}{extra_root_file}", b"unexpected")
            add_zip_file(
                archive,
                f"{prefix}DLMS.app/Contents/Info.plist",
                plist,
            )
            add_zip_file(
                archive,
                f"{prefix}DLMS.app/Contents/MacOS/DLMS",
                macho_arm64(),
                0o755,
            )
            add_zip_file(
                archive,
                f"{prefix}DLMS.app/Contents/Resources/static/style.css",
                b"body {}",
            )
            add_zip_file(
                archive,
                f"{prefix}DLMS.app/Contents/Resources/templates/content_packs/index.html",
                b"immutable template",
            )
            add_zip_file(
                archive,
                f"{prefix}DLMS.app/Contents/Resources/templates/law/overview.html",
                b"immutable template",
            )
            if runtime_member is not None:
                add_zip_file(archive, f"{prefix}{runtime_member}", b"must not ship")
            if include_dist_info_license:
                add_zip_file(
                    archive,
                    f"{prefix}DLMS.app/Contents/Resources/neutral_dependency-9.4.dist-info/licenses/data/platform/NOTICE.txt",
                    b"immutable dependency license",
                )
            if symlink_target is not None:
                add_zip_symlink(
                    archive,
                    f"{prefix}DLMS.app/Contents/Frameworks/Current",
                    symlink_target,
                )
        return path

    def make_staged_artifacts(self):
        staging = self.root / "staging"
        staging.mkdir()
        for platform_name in (
            "fedora44-x86_64",
            "ubuntu24.04-x86_64",
            "ubuntu26.04-x86_64",
            "omarchy-quattro-x86_64",
        ):
            artifact = staging / f"DLMS-{FILE_VERSION}-{platform_name}"
            artifact.write_bytes(elf_x86_64())
            artifact.chmod(0o755)
        (staging / f"DLMS-{FILE_VERSION}-windows11-x86_64.exe").write_bytes(pe_x86_64())
        macos = staging / f"DLMS-{FILE_VERSION}-macos-arm64.zip"
        plist = plistlib.dumps(
            {
                "CFBundleExecutable": "DLMS",
                "CFBundleIdentifier": "io.github.drakahari.DLMS",
                "CFBundleGetInfoString": f"DLMS {VERSION}",
                "CFBundleShortVersionString": PACKAGE_VERIFIER._macos_bundle_versions(VERSION)[0],
                "CFBundleVersion": PACKAGE_VERIFIER._macos_bundle_versions(VERSION)[1],
            }
        )
        with zipfile.ZipFile(macos, "w") as archive:
            add_zip_file(archive, "DLMS.app/Contents/Info.plist", plist)
            add_zip_file(
                archive,
                "DLMS.app/Contents/MacOS/DLMS",
                macho_arm64(),
                0o755,
            )
            add_zip_file(
                archive,
                "DLMS.app/Contents/Resources/static/style.css",
                b"body {}",
            )
            add_zip_symlink(
                archive,
                "DLMS.app/Contents/Frameworks/Current",
                "Versions/Current",
            )
        return staging

    def make_source_root(self, name, *, readme, sample):
        source_root = self.root / name
        assets = source_root / "release_assets"
        assets.mkdir(parents=True)
        (source_root / "app.py").write_text(
            f'APP_VERSION = "{VERSION}"\n', encoding="utf-8"
        )
        (assets / "README.txt").write_bytes(readme)
        (assets / "sample_quiz.txt").write_bytes(sample)
        return source_root

    def test_complete_final_package_set_has_only_expected_payload(self):
        packages = [
            self.make_linux("fedora44-x86_64"),
            self.make_linux("ubuntu24.04-x86_64"),
            self.make_linux("ubuntu26.04-x86_64"),
            self.make_windows(),
            self.make_macos(),
            self.make_linux("omarchy-quattro-x86_64"),
        ]

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                *(str(package) for package in packages),
                "--complete-set",
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("Verified release package:"), 6)

        manifest = self.root / "SHA256SUMS.txt"
        generated = subprocess.run(
            [
                sys.executable,
                str(CHECKSUMMER),
                "--output",
                str(manifest),
                *(str(package) for package in packages),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(generated.returncode, 0, generated.stderr)
        checked = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                *(str(package) for package in packages),
                "--complete-set",
                "--checksums",
                str(manifest),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("Verified checksum manifest:", checked.stdout)

    def test_macos_final_zip_has_app_and_release_assets_at_archive_root(self):
        package = self.make_macos()
        passed = self.verify(package)

        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        with zipfile.ZipFile(package) as archive:
            top_level = {
                info.filename.rstrip("/").split("/", 1)[0]
                for info in archive.infolist()
            }
            self.assertEqual(
                top_level, {"DLMS.app", "README.txt", "sample_quiz.txt"}
            )

    def test_macos_final_zip_still_rejects_runtime_data(self):
        failed = self.verify(
            self.make_macos(
                runtime_member="DLMS.app/Contents/Resources/content_packs/user.json"
            )
        )

        self.assertEqual(failed.returncode, 1)
        self.assertIn("forbidden development or runtime content", failed.stdout)

    def test_macos_final_zip_accepts_dist_info_license_data_directory(self):
        passed = self.verify(self.make_macos(include_dist_info_license=True))

        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)

    def test_macos_versioned_wrapper_regression_is_rejected(self):
        failed = self.verify(self.make_macos(wrapped=True))

        self.assertEqual(failed.returncode, 1)
        self.assertIn("outside the required DLMS.app/ root", failed.stdout)
        self.assertIn("macOS package is missing", failed.stdout)

    def test_macos_release_documents_are_required_and_must_match_sources(self):
        for omitted, options in (
            ("README.txt", {"include_readme": False}),
            ("sample_quiz.txt", {"include_sample": False}),
        ):
            with self.subTest(omitted=omitted):
                failed = self.verify(self.make_macos(**options))
                self.assertEqual(failed.returncode, 1)
                self.assertIn(f"macOS package is missing: {omitted}", failed.stdout)

        stale = self.verify(self.make_macos(readme=b"stale README"))
        self.assertEqual(stale.returncode, 1)
        self.assertIn(
            "packaged README.txt does not match release_assets/README.txt",
            stale.stdout,
        )

    def test_macos_unexpected_root_file_is_rejected(self):
        failed = self.verify(self.make_macos(extra_root_file="notes.txt"))

        self.assertEqual(failed.returncode, 1)
        self.assertIn("outside the required DLMS.app/ root", failed.stdout)
        self.assertIn("unexpected root file", failed.stdout)

    def test_macos_bundle_identifier_is_enforced(self):
        failed = self.verify(self.make_macos(identifier="invalid.example.DLMS"))

        self.assertEqual(failed.returncode, 1)
        self.assertIn("CFBundleIdentifier", failed.stdout)

    def test_macos_bundle_symlink_must_remain_inside_app(self):
        self.assertEqual(
            self.verify(self.make_macos(symlink_target="Versions/Current")).returncode,
            0,
        )
        failed = self.verify(self.make_macos(symlink_target="../../../../etc"))

        self.assertEqual(failed.returncode, 1)
        self.assertIn("symlink escapes DLMS.app", failed.stdout)

    def test_windows_stable_archive_and_executable_names_pass(self):
        passed = self.verify(self.make_windows())

        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)

    def test_final_package_names_derive_from_release_version(self):
        version = "4.1.0"
        packages = PACKAGE_VERIFIER.expected_packages(version)

        windows_name = f"DLMS-{version}-windows11-x86_64.zip"
        self.assertIn(windows_name, packages)
        self.assertEqual(
            packages[windows_name].executable,
            f"DLMS-{version}-windows11-x86_64.exe",
        )
        self.assertIn(f"DLMS-{version}-macos-arm64.zip", packages)

    def test_windows_incorrect_archive_name_fails(self):
        failed = self.verify(
            self.make_windows(archive_name=f"DLMS-{FILE_VERSION}-windows-x86_64.zip")
        )

        self.assertEqual(failed.returncode, 1)
        self.assertIn("unexpected final package filename", failed.stdout)

    def test_windows_generic_or_stale_executable_name_fails(self):
        for executable_name in ("DLMS.exe", f"DLMS-{FILE_VERSION}-windows-x86_64.exe"):
            with self.subTest(executable_name=executable_name):
                failed = self.verify(
                    self.make_windows(executable_name=executable_name)
                )
                self.assertEqual(failed.returncode, 1)
                self.assertIn("Windows package is missing", failed.stdout)
                self.assertIn("Windows package contains extra files", failed.stdout)

    def test_windows_requires_both_release_documents(self):
        for option in ("include_readme", "include_sample"):
            with self.subTest(missing=option):
                arguments = {option: False}
                failed = self.verify(self.make_windows(**arguments))
                self.assertEqual(failed.returncode, 1)
                self.assertIn("Windows package is missing", failed.stdout)

    def test_windows_duplicate_executable_name_fails(self):
        failed = self.verify(self.make_windows(extra_executable="DLMS.exe"))

        self.assertEqual(failed.returncode, 1)
        self.assertIn("Windows package contains extra files", failed.stdout)

    def test_windows_incorrect_wrapper_fails(self):
        failed = self.verify(self.make_windows(wrapper="DLMS"))

        self.assertEqual(failed.returncode, 1)
        self.assertIn("outside the required", failed.stdout)

    def test_windows_rejects_unsafe_and_case_colliding_members(self):
        package = self.make_windows()
        wrapper = f"DLMS-{FILE_VERSION}-windows11-x86_64"
        with zipfile.ZipFile(package, "a") as archive:
            add_zip_file(archive, "../DLMS.exe", pe_x86_64())
            add_zip_file(archive, f"{wrapper}/README.TXT", self.readme)

        failed = self.verify(package)

        self.assertEqual(failed.returncode, 1)
        self.assertIn("unsafe archive member path", failed.stdout)
        self.assertIn("case-colliding or duplicate members", failed.stdout)

    def test_linux_package_requires_preserved_executable_permission(self):
        package = self.make_linux("fedora44-x86_64", executable_mode=0o644)

        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(package), "--source-root", str(ROOT)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("execute permission bit", result.stdout)

    def test_linux_archive_rejects_stale_embedded_release_instructions(self):
        stale = self.readme.replace(
            b"Package guide for Original DLMS.",
            b"Provisional package guide for Original DLMS. Native qualification is pending.",
            1,
        )
        self.assertNotEqual(stale, self.readme)
        result = self.verify(self.make_linux("fedora44-x86_64", readme=stale))
        self.assertEqual(result.returncode, 1)
        self.assertIn("packaged README.txt does not match release_assets/README.txt", result.stdout)

    def test_package_rejects_development_or_runtime_junk(self):
        package = self.make_linux("ubuntu24.04-x86_64", extra="results.db")

        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(package), "--source-root", str(ROOT)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("forbidden", result.stdout)
        self.assertIn("extra files", result.stdout)

    def test_packaged_documents_must_match_authoritative_sources(self):
        package = self.make_windows(readme=b"stale README")

        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(package), "--source-root", str(ROOT)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match release_assets/README.txt", result.stdout)

    def test_lf_package_matches_crlf_release_asset_checkout(self):
        readme = canonical_lf(self.readme)
        sample = canonical_lf(self.sample)
        package = self.make_windows(readme=readme, sample=sample)
        source_root = self.make_source_root(
            "crlf-source", readme=as_crlf(readme), sample=as_crlf(sample)
        )

        result = self.verify(package, source_root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_crlf_package_matches_lf_release_asset_checkout(self):
        readme = canonical_lf(self.readme)
        sample = canonical_lf(self.sample)
        package = self.make_windows(
            readme=as_crlf(readme), sample=as_crlf(sample)
        )
        source_root = self.make_source_root(
            "lf-source", readme=readme, sample=sample
        )

        result = self.verify(package, source_root)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_newline_normalization_does_not_hide_text_changes(self):
        readme = canonical_lf(self.readme)
        sample = canonical_lf(self.sample)
        package = self.make_windows(readme=readme, sample=sample)
        source_root = self.make_source_root(
            "changed-source",
            readme=as_crlf(readme + b"Changed text\n"),
            sample=as_crlf(sample),
        )

        result = self.verify(package, source_root)

        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match release_assets/README.txt", result.stdout)

    def test_only_known_text_assets_receive_newline_normalization(self):
        self.assertTrue(
            PACKAGE_VERIFIER._release_asset_bytes_match(
                "README.txt", b"line one\rline two\r\n", b"line one\nline two\n"
            )
        )
        self.assertFalse(
            PACKAGE_VERIFIER._release_asset_bytes_match(
                "application.bin", b"line one\r\n", b"line one\n"
            )
        )

    def test_checksum_manifest_must_cover_exact_supplied_package_set(self):
        package = self.make_linux("omarchy-quattro-x86_64")
        manifest = self.root / "SHA256SUMS.txt"
        manifest.write_text("0" * 64 + "  unrelated.zip\n", encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(package),
                "--checksums",
                str(manifest),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("checksum manifest is missing", result.stdout)
        self.assertIn("checksum manifest contains unexpected files", result.stdout)

    def test_packager_consumes_staged_artifacts_without_modifying_them(self):
        staging = self.make_staged_artifacts()
        def fingerprints():
            return {
                path.name: (
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    stat.S_IMODE(path.stat().st_mode),
                    path.stat().st_mtime_ns,
                )
                for path in staging.iterdir()
            }

        before = fingerprints()
        output = self.root / "final"

        result = subprocess.run(
            [
                sys.executable,
                str(PACKAGER),
                str(staging),
                str(output),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(list(output.iterdir())), 6)
        self.assertEqual(
            result.stdout.count("Created and structurally verified final package:"),
            6,
        )
        self.assertIn("Native clean-extraction smoke is still required", result.stdout)
        self.assertEqual(before, fingerprints())
        macos_package = output / f"DLMS-{FILE_VERSION}-macos-arm64.zip"
        staged_macos = staging / macos_package.name
        with zipfile.ZipFile(staged_macos) as staged_archive:
            staged_members = {
                info.filename: (
                    staged_archive.read(info),
                    info.date_time,
                    info.compress_type,
                    info.flag_bits,
                    info.external_attr,
                    info.internal_attr,
                    info.create_system,
                    info.create_version,
                    info.extract_version,
                    info.extra,
                    info.comment,
                )
                for info in staged_archive.infolist()
            }
        self.assertNotEqual(
            hashlib.sha256(macos_package.read_bytes()).hexdigest(),
            hashlib.sha256(staged_macos.read_bytes()).hexdigest(),
        )
        with zipfile.ZipFile(macos_package) as archive:
            names = {info.filename.rstrip("/") for info in archive.infolist()}
            self.assertTrue(
                all(
                    name in {"README.txt", "sample_quiz.txt"}
                    or name == "DLMS.app"
                    or name.startswith("DLMS.app/")
                    for name in names
                )
            )
            self.assertEqual(archive.read("README.txt"), self.readme)
            self.assertEqual(archive.read("sample_quiz.txt"), self.sample)
            for name, staged_member in staged_members.items():
                info = archive.getinfo(name)
                self.assertEqual(
                    (
                        archive.read(info),
                        info.date_time,
                        info.compress_type,
                        info.flag_bits,
                        info.external_attr,
                        info.internal_attr,
                        info.create_system,
                        info.create_version,
                        info.extract_version,
                        info.extra,
                        info.comment,
                    ),
                    staged_member,
                )
            symlink_name = "DLMS.app/Contents/Frameworks/Current"
            symlink = archive.getinfo(symlink_name)
            self.assertTrue(stat.S_ISLNK(symlink.external_attr >> 16))
            self.assertEqual(archive.read(symlink), b"Versions/Current")

        second = subprocess.run(
            [
                sys.executable,
                str(PACKAGER),
                str(staging),
                str(output),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(second.returncode, 1)
        self.assertIn("refusing to overwrite", second.stderr)

    def test_single_target_packaging_creates_verified_native_final_packages(self):
        staging = self.make_staged_artifacts()
        cases = (
            (
                "fedora44-x86_64",
                f"DLMS-{FILE_VERSION}-fedora44-x86_64",
                f"DLMS-{FILE_VERSION}-fedora44-x86_64.tar.gz",
            ),
            (
                "windows11-x86_64",
                f"DLMS-{FILE_VERSION}-windows11-x86_64.exe",
                f"DLMS-{FILE_VERSION}-windows11-x86_64.zip",
            ),
            (
                "macos-arm64",
                f"DLMS-{FILE_VERSION}-macos-arm64.zip",
                f"DLMS-{FILE_VERSION}-macos-arm64.zip",
            ),
        )

        for target, artifact_name, package_name in cases:
            with self.subTest(target=target):
                artifact = staging / artifact_name
                before = (
                    hashlib.sha256(artifact.read_bytes()).hexdigest(),
                    stat.S_IMODE(artifact.stat().st_mode),
                    artifact.stat().st_mtime_ns,
                )
                output = self.root / f"single-{target}"

                result = subprocess.run(
                    [
                        sys.executable,
                        str(PACKAGER),
                        "--target",
                        target,
                        "--artifact",
                        str(artifact),
                        "--output-dir",
                        str(output),
                        "--source-root",
                        str(ROOT),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                package = output / package_name
                self.assertTrue(package.is_file())
                self.assertEqual(
                    PACKAGE_VERIFIER.verify_release_package(package, ROOT), []
                )
                digest = hashlib.sha256(package.read_bytes()).hexdigest()
                self.assertIn(f"SHA-256: {digest}  {package.name}", result.stdout)
                self.assertEqual(
                    before,
                    (
                        hashlib.sha256(artifact.read_bytes()).hexdigest(),
                        stat.S_IMODE(artifact.stat().st_mode),
                        artifact.stat().st_mtime_ns,
                    ),
                )

        linux = self.root / "single-fedora44-x86_64" / (
            f"DLMS-{FILE_VERSION}-fedora44-x86_64.tar.gz"
        )
        with tarfile.open(linux, "r:gz") as archive:
            executable = archive.getmember(
                f"DLMS-{FILE_VERSION}-fedora44-x86_64/"
                f"DLMS-{FILE_VERSION}-fedora44-x86_64"
            )
            self.assertEqual(executable.mode, 0o755)
            readme = archive.extractfile(
                f"DLMS-{FILE_VERSION}-fedora44-x86_64/README.txt"
            ).read()
            self.assertEqual(readme, self.readme)
            self.assertIn(
                b"Check the matching release notes for available\n"
                b"downloads and the platforms tested for that release.",
                readme,
            )
            self.assertIn(b"UPGRADING AN EXISTING ORIGINAL PROFILE TO SCHEMA 14", readme)
            self.assertIn(b"--upgrade-history-offline", readme)
            self.assertIn(b"portable pre-upgrade backup", readme)
            self.assertIn(b"Applications limited to schema 13 or earlier cannot open an upgraded profile.", readme.replace(b"\n", b" "))
            self.assertNotIn(b"Schema 12 cannot be rolled back", readme)
            self.assertNotIn(b"Native qualification is pending", readme)
            self.assertNotIn(b"Public downloads remain at", readme)


        macos = self.root / "single-macos-arm64" / (
            f"DLMS-{FILE_VERSION}-macos-arm64.zip"
        )
        with zipfile.ZipFile(macos) as archive:
            top_level = {
                info.filename.rstrip("/").split("/", 1)[0]
                for info in archive.infolist()
            }
            self.assertEqual(
                top_level, {"DLMS.app", "README.txt", "sample_quiz.txt"}
            )

    def test_single_target_outputs_form_the_canonical_combined_checksum_set(self):
        staging = self.make_staged_artifacts()
        output = self.root / "single-complete-set"
        packages = []

        for target in RELEASE_PACKAGER.RELEASE_TARGETS:
            _, artifact_name, _ = RELEASE_PACKAGER._single_target_contract(
                target, VERSION
            )
            packages.append(
                RELEASE_PACKAGER.package_single_target(
                    target, staging / artifact_name, output, ROOT
                )
            )

        manifest = output / "SHA256SUMS.txt"
        generated = subprocess.run(
            [
                sys.executable,
                str(CHECKSUMMER),
                "--output",
                str(manifest),
                *(str(package) for package in packages),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)

        verified = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                *(str(package) for package in packages),
                "--complete-set",
                "--checksums",
                str(manifest),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertIn("Verified checksum manifest:", verified.stdout)

    def test_single_target_packaging_rejects_mismatched_or_invalid_artifacts(self):
        staging = self.make_staged_artifacts()
        output = self.root / "single-invalid"
        windows_artifact = staging / f"DLMS-{FILE_VERSION}-windows11-x86_64.exe"

        mismatch = subprocess.run(
            [
                sys.executable,
                str(PACKAGER),
                "--target",
                "fedora44-x86_64",
                "--artifact",
                str(windows_artifact),
                "--output-dir",
                str(output),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(mismatch.returncode, 1)
        self.assertIn("requires canonical native artifact name", mismatch.stderr)
        self.assertFalse(output.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX executable permission bits cannot be constructed with Windows chmod; Windows PE validation remains in this suite')
    def test_single_target_packaging_rejects_nonexecutable_linux_artifact(self):
        staging = self.make_staged_artifacts()
        output = self.root / "single-nonexecutable"
        linux_artifact = staging / f"DLMS-{FILE_VERSION}-fedora44-x86_64"
        linux_artifact.chmod(0o644)
        invalid = subprocess.run(
            [
                sys.executable,
                str(PACKAGER),
                "--target",
                "fedora44-x86_64",
                "--artifact",
                str(linux_artifact),
                "--output-dir",
                str(output),
                "--source-root",
                str(ROOT),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(invalid.returncode, 1)
        self.assertIn("not marked executable", invalid.stderr)
        self.assertFalse(output.exists())

    def test_single_target_smokes_temporary_final_package_before_publication(self):
        staging = self.make_staged_artifacts()
        artifact = staging / f"DLMS-{FILE_VERSION}-fedora44-x86_64"
        output = self.root / "single-smoke"
        expected = output / f"DLMS-{FILE_VERSION}-fedora44-x86_64.tar.gz"

        def assert_temporary_package(package, source_root):
            self.assertTrue(package.is_file())
            self.assertNotEqual(package, expected)
            self.assertEqual(source_root, ROOT.resolve())
            self.assertEqual(
                PACKAGE_VERIFIER.verify_release_package(package, ROOT), []
            )
            return []

        with mock.patch.object(
            RELEASE_PACKAGER,
            "clean_extract_and_smoke",
            side_effect=assert_temporary_package,
        ) as smoke:
            package = RELEASE_PACKAGER.package_single_target(
                "fedora44-x86_64", artifact, output, ROOT, smoke=True
            )

        self.assertEqual(package, expected)
        self.assertTrue(expected.is_file())
        smoke.assert_called_once()

    def test_single_target_smoke_failure_does_not_publish_package(self):
        staging = self.make_staged_artifacts()
        artifact = staging / f"DLMS-{FILE_VERSION}-fedora44-x86_64"
        output = self.root / "single-smoke-failure"
        expected = output / f"DLMS-{FILE_VERSION}-fedora44-x86_64.tar.gz"

        with mock.patch.object(
            RELEASE_PACKAGER,
            "clean_extract_and_smoke",
            return_value=["simulated smoke failure"],
        ):
            with self.assertRaisesRegex(ValueError, "simulated smoke failure"):
                RELEASE_PACKAGER.package_single_target(
                    "fedora44-x86_64", artifact, output, ROOT, smoke=True
                )

        self.assertFalse(expected.exists())

    def test_single_target_requires_distinct_output_and_release_assets(self):
        staging = self.make_staged_artifacts()
        artifact = staging / f"DLMS-{FILE_VERSION}-macos-arm64.zip"

        with self.assertRaisesRegex(ValueError, "must differ"):
            RELEASE_PACKAGER.package_single_target(
                "macos-arm64", artifact, staging, ROOT
            )

        source_root = self.make_source_root(
            "missing-asset-source", readme=self.readme, sample=self.sample
        )
        (source_root / "release_assets" / "sample_quiz.txt").unlink()
        with self.assertRaisesRegex(ValueError, "missing authoritative release asset"):
            RELEASE_PACKAGER.package_single_target(
                "macos-arm64", artifact, self.root / "missing-asset-output", source_root
            )

    def test_linux_final_package_is_clean_extracted_before_smoke(self):
        package = self.make_linux("fedora44-x86_64")
        spec = PACKAGE_VERIFIER.expected_packages(VERSION)[package.name]
        extraction_root = self.root / "linux-extracted"

        PACKAGE_VERIFIER._extract_final_package(package, spec, extraction_root)
        executable, errors = PACKAGE_VERIFIER.verify_extracted_release_package(
            package, extraction_root, spec, ROOT
        )

        self.assertEqual(errors, [])
        self.assertEqual(
            executable.relative_to(extraction_root).as_posix(),
            f"DLMS-{FILE_VERSION}-fedora44-x86_64/DLMS-{FILE_VERSION}-fedora44-x86_64",
        )

    @unittest.skipIf(os.name == 'nt', 'POSIX executable mode propagation; Windows PE package verification remains in this suite')
    def test_clean_extraction_preserves_linux_executable_mode(self):
        package = self.make_linux("fedora44-x86_64")
        spec = PACKAGE_VERIFIER.expected_packages(VERSION)[package.name]
        extraction_root = self.root / "linux-executable-mode"
        PACKAGE_VERIFIER._extract_final_package(package, spec, extraction_root)
        executable, errors = PACKAGE_VERIFIER.verify_extracted_release_package(
            package, extraction_root, spec, ROOT
        )
        self.assertEqual(errors, [])
        self.assertTrue(executable.stat().st_mode & stat.S_IXUSR)

    def test_macos_clean_extraction_requires_root_app_and_validates_bundle(self):
        package = self.make_macos()
        spec = PACKAGE_VERIFIER.expected_packages(VERSION)[package.name]
        extraction_root = self.root / "macos-extracted"
        extraction_root.mkdir()
        with zipfile.ZipFile(package) as archive:
            archive.extractall(extraction_root)
        executable = extraction_root / "DLMS.app/Contents/MacOS/DLMS"
        executable.chmod(0o755)

        resolved, errors = PACKAGE_VERIFIER.verify_extracted_release_package(
            package, extraction_root, spec, ROOT
        )

        self.assertEqual(errors, [])
        self.assertEqual(resolved, executable)

    def test_windows_clean_extraction_validates_stable_wrapper_and_files(self):
        package = self.make_windows()
        spec = PACKAGE_VERIFIER.expected_packages(VERSION)[package.name]
        extraction_root = self.root / "windows-extracted"
        extraction_root.mkdir()
        with zipfile.ZipFile(package) as archive:
            archive.extractall(extraction_root)

        executable, errors = PACKAGE_VERIFIER.verify_extracted_release_package(
            package, extraction_root, spec, ROOT
        )

        self.assertEqual(errors, [])
        self.assertEqual(
            executable.name, f"DLMS-{FILE_VERSION}-windows11-x86_64.exe"
        )

    def test_windows_final_extraction_uses_expand_archive(self):
        package = self.make_windows()
        spec = PACKAGE_VERIFIER.expected_packages(VERSION)[package.name]
        extraction_root = self.root / "powershell-extracted"
        powershell = self.root / "powershell.exe"
        powershell.write_bytes(b"test")

        with mock.patch.object(
            PACKAGE_VERIFIER, "WINDOWS_POWERSHELL", powershell
        ), mock.patch.object(
            PACKAGE_VERIFIER.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ) as run:
            PACKAGE_VERIFIER._extract_final_package(
                package, spec, extraction_root
            )

        command = run.call_args.args[0]
        environment = run.call_args.kwargs["env"]
        self.assertIn("Expand-Archive", command[-1])
        self.assertEqual(environment["DLMS_RELEASE_ARCHIVE"], str(package))
        self.assertEqual(
            environment["DLMS_RELEASE_DESTINATION"], str(extraction_root)
        )

    def test_macos_final_extraction_uses_ditto(self):
        package = self.make_macos()
        spec = PACKAGE_VERIFIER.expected_packages(VERSION)[package.name]
        extraction_root = self.root / "ditto-extracted"
        ditto = self.root / "ditto"
        ditto.write_bytes(b"test")

        with mock.patch.object(
            PACKAGE_VERIFIER, "MACOS_DITTO", ditto
        ), mock.patch.object(
            PACKAGE_VERIFIER.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ) as run:
            PACKAGE_VERIFIER._extract_final_package(
                package, spec, extraction_root
            )

        self.assertEqual(
            run.call_args.args[0],
            [str(ditto), "-x", "-k", str(package), str(extraction_root)],
        )

    def test_native_smoke_receives_executable_from_clean_final_extraction(self):
        package = self.make_linux("ubuntu24.04-x86_64")

        with mock.patch.object(
            PACKAGE_VERIFIER, "_assert_smoke_host"
        ), mock.patch.object(
            PACKAGE_VERIFIER, "smoke_test_executable"
        ) as smoke:
            errors = PACKAGE_VERIFIER.clean_extract_and_smoke(package, ROOT)

        self.assertEqual(errors, [])
        extracted_executable = smoke.call_args.args[0]
        self.assertEqual(VERSION, smoke.call_args.args[2])
        self.assertEqual(
            extracted_executable.name,
            f"DLMS-{FILE_VERSION}-ubuntu24.04-x86_64",
        )
        self.assertIn("dlms-final-package-extraction-", str(extracted_executable))

    def test_checksum_generation_rejects_invalid_canonical_package(self):
        packages = [
            self.make_linux("fedora44-x86_64"),
            self.make_linux("ubuntu24.04-x86_64"),
            self.make_linux("ubuntu26.04-x86_64"),
            self.make_windows(include_readme=False),
            self.make_macos(),
            self.make_linux("omarchy-quattro-x86_64"),
        ]
        manifest = self.root / "SHA256SUMS.txt"

        result = subprocess.run(
            [
                sys.executable,
                str(CHECKSUMMER),
                "--output",
                str(manifest),
                *(str(package) for package in packages),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("failed validation", result.stderr)
        self.assertFalse(manifest.exists())


if __name__ == "__main__":
    unittest.main()
