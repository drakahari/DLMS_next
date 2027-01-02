"""Packaging-only checks; no Qt import or installed application is required."""
from pathlib import Path
import hashlib
import io
import os
import plistlib
import sys
from types import SimpleNamespace
import json
import tarfile
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from package_macos.preview_bundle import (
    FAMILIES, QML, OPTIONAL_PLUGINS, exclusion, needed, prune, verify_payload,
)


class PreviewBundleTests(unittest.TestCase):
    def test_reviewed_frameworks_bindings_dylibs_and_qml(self):
        for family in FAMILIES:
            for name in (
                f'PySide6/Qt/lib/Qt{family}.framework/Versions/A/Qt{family}',
                f'Contents/Resources/PySide6/Qt/lib/Qt{family}.framework/Resources/Info.plist',
                f'libQt6{family}.6.dylib', f'PySide6/Qt{family}.abi3.so',
                f'@rpath/Qt{family}',
            ):
                with self.subTest(name=name):
                    self.assertIsNotNone(exclusion(name))
            for root in QML[family]:
                self.assertIsNotNone(exclusion(f'PySide6/Qt/qml/{root}/qmldir'))
                self.assertIsNotNone(exclusion(f'Contents/Resources/PySide6/Qt/qml/{root}/qmldir'))

    def test_family_satellites_are_excluded(self):
        for name in ('QtGraphsWidgets.abi3.so',
                     'PySide6/Qt/lib/QtQuick3DUtils.framework/Versions/A/QtQuick3DUtils',
                     'libQt6QuickTimelineBlendTrees.6.dylib'):
            self.assertIsNotNone(exclusion(name))

    def test_webengine_quick_qml_pdf_and_ocr_are_retained(self):
        for name in (
            'PySide6/Qt/lib/QtWebEngineCore.framework/Versions/A/QtWebEngineCore',
            'PySide6/Qt/lib/QtQuick.framework/Versions/A/QtQuick',
            'PySide6/Qt/lib/QtQml.framework/Versions/A/QtQml',
            'PySide6/Qt/qml/QtQuick/Controls/libqtquickcontrols2plugin.dylib',
            'PySide6/Qt/qml/QtQuick/TimelineExtras/qmldir',
            'PySide6/Qt/lib/QtPdf.framework/Versions/A/QtPdf',
            'ocr/tesseract/bin/tesseract', 'libtiff.6.dylib',
            'static/Quick3D-notes.html',
        ):
            with self.subTest(name=name):
                self.assertIsNone(exclusion(name))

    def test_only_reviewed_optional_consumers_are_removed(self):
        core = ('PySide6/Qt/lib/QtWebEngineCore.framework/Versions/A/QtWebEngineCore', 'core', 'BINARY')
        plugins = [(name, 'plugin', 'BINARY') for name in sorted(OPTIONAL_PLUGINS)]
        kept, data, removed = prune([core, *plugins], [], lambda source: [])
        self.assertEqual(kept, [core])
        self.assertEqual(data, [])
        self.assertEqual({row['path'] for row in removed}, OPTIONAL_PLUGINS)

    def test_unexpected_framework_consumer_fails_closed(self):
        core = ('PySide6/Qt/lib/QtWebEngineCore.framework/Versions/A/QtWebEngineCore', 'core', 'BINARY')
        with self.assertRaisesRegex(ValueError, 'Unexpected retained dependency'):
            prune([core], [], lambda source: ['@rpath/QtCharts.framework/Versions/A/QtCharts'])

    def test_unknown_qml_or_data_consumer_is_not_silently_removed(self):
        for kind in ('BINARY', 'DATA'):
            row = ('PySide6/Qt/qml/QtQuick/Controls/plugin.dylib', 'consumer', kind)
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'Unexpected retained dependency'):
                prune([], [row], lambda source: ['@rpath/QtGraphs.framework/Versions/A/QtGraphs'])

    def test_framework_aliases_and_data_alias_chain_are_removed(self):
        library = ('PySide6/Qt/lib/QtCharts.framework/Versions/A/QtCharts', 'library', 'BINARY')
        alias = ('QtCharts', library[0], 'SYMLINK')
        chain = ('renamed-native', 'QtCharts', 'SYMLINK')
        resource = ('PySide6/Qt/lib/QtCharts.framework/Resources', 'Versions/A/Resources', 'SYMLINK')
        kept = ('QtCore', 'PySide6/Qt/lib/QtCore.framework/Versions/A/QtCore', 'SYMLINK')
        b, d, removed = prune([library, kept], [chain, alias, resource], lambda source: [])
        self.assertEqual(b, [kept])
        self.assertEqual(d, [])
        self.assertEqual(len(removed), 4)

    def test_dependency_on_renamed_removed_alias_is_rejected(self):
        library = ('PySide6/Qt/lib/QtCharts.framework/Versions/A/QtCharts', 'library', 'BINARY')
        alias = ('renamed-native', library[0], 'SYMLINK')
        consumer = ('unknown.dylib', 'consumer', 'BINARY')
        with self.assertRaisesRegex(ValueError, 'Unexpected retained dependency'):
            prune([library, consumer], [alias],
                  lambda source: ['@rpath/renamed-native'] if source == 'consumer' else [])

    def test_escaping_and_cyclic_aliases_fail(self):
        cases = [[('evil', '../../outside', 'SYMLINK')],
                 [('evil', '/outside', 'SYMLINK')],
                 [('a', 'b', 'SYMLINK'), ('b', 'a', 'SYMLINK')]]
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                prune([], rows, lambda source: [])

    def test_load_command_parser_includes_weak_reexport_and_upward_not_id(self):
        output = '''Load command 1
          cmd LC_ID_DYLIB
      cmdsize 72
         name @rpath/self.dylib (offset 24)
Load command 2
          cmd LC_LOAD_DYLIB
         name @rpath/QtCore.framework/Versions/A/QtCore (offset 24)
Load command 3
          cmd LC_LOAD_WEAK_DYLIB
         name /usr/lib/libSystem.B.dylib (offset 24)
Load command 4
          cmd LC_REEXPORT_DYLIB
         name @loader_path/dep.dylib (offset 24)
Load command 5
          cmd LC_LOAD_UPWARD_DYLIB
         name @rpath/up.dylib (offset 24)
'''
        with tempfile.TemporaryDirectory() as directory:
            native = Path(directory) / 'native'
            native.write_bytes(b'\xcf\xfa\xed\xfe' + b'fake')
            completed = subprocess.CompletedProcess([], 0, stdout=output)
            with patch('package_macos.preview_bundle.subprocess.run', return_value=completed) as run:
                self.assertEqual(needed(native), [
                    '@rpath/QtCore.framework/Versions/A/QtCore', '/usr/lib/libSystem.B.dylib',
                    '@loader_path/dep.dylib', '@rpath/up.dylib'])
                run.assert_called_once_with(['/usr/bin/otool', '-l', str(native)],
                                            capture_output=True, text=True, check=True)

    def test_non_native_data_does_not_call_otool(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / 'resource'
            data.write_bytes(b'resource')
            with patch('package_macos.preview_bundle.subprocess.run') as run:
                self.assertEqual(needed(data), [])
                run.assert_not_called()
            with self.assertRaises(FileNotFoundError):
                needed(data.with_name('missing'))

    def test_payload_rejects_excluded_framework_resources(self):
        with tempfile.TemporaryDirectory() as directory:
            resource = Path(directory) / 'Contents/Resources/PySide6/Qt/lib/QtCharts.framework/Resources/Info.plist'
            resource.parent.mkdir(parents=True)
            resource.write_bytes(b'plist')
            with self.assertRaisesRegex(ValueError, 'Excluded component remains'):
                verify_payload(directory)

    def test_payload_dependencies_and_alias_containment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'app'
            root.mkdir()
            native = root / 'native'
            native.write_bytes(b'synthetic')
            (root / 'alias').symlink_to('native')
            verify_payload(root, lambda source: ['/usr/lib/libSystem.B.dylib',
                                                  '/System/Library/Frameworks/AppKit.framework/AppKit',
                                                  '@rpath/QtCore.framework/Versions/A/QtCore'])
            for bad in ('/opt/homebrew/lib/libtiff.dylib', '/Users/builder/lib.dylib',
                        '/usr/lib-untrusted/lib.dylib', 'relative.dylib',
                        '@rpath/QtCharts.framework/Versions/A/QtCharts'):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    verify_payload(root, lambda source: [bad])
            outside = Path(directory) / 'outside'
            outside.write_bytes(b'outside')
            (root / 'escape').symlink_to(outside)
            with self.assertRaisesRegex(ValueError, 'Escaping packaged alias'):
                verify_payload(root, lambda source: [])

    def test_payload_refuses_dangling_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / 'dangling').symlink_to('missing')
            with self.assertRaises(FileNotFoundError):
                verify_payload(directory)


class CandidateMetadataTests(unittest.TestCase):
    def _recipe(self, version, release, build):
        """Run the real spec through BUNDLE without collecting any native inputs."""
        from desktop import build_info
        from package_macos import build as builder
        spec = builder.ROOT / 'package_macos/DLMS-Desktop.spec'
        hooks = SimpleNamespace(collect_data_files=lambda _: [], collect_submodules=lambda _: [],
                                copy_metadata=lambda _: [])
        analysis = SimpleNamespace(datas=[], binaries=[], pure=[], scripts=[])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            info = root / 'desktop_assets/build-info.json'
            info.parent.mkdir()
            builder.write_build_info(info, dict(application_version=version, release=release,
                                               source_commit='a'*40, target='arm64', support='test',
                                               bundle_build=build))
            with patch.object(sys, 'frozen', True, create=True), patch.object(sys, '_MEIPASS', directory, create=True):
                about = build_info.information()
            self.assertEqual((about['application_version'], about['release']), (version, release))
            env = dict(DLMS_MACOS_BUILD_INFO=str(info), DLMS_MACOS_BUNDLE_BUILD=build,
                       DLMS_MACOS_NOTICES=directory, DLMS_MACOS_EXCLUSIONS=str(root / 'excluded.json'))
            bundle = Mock()
            with patch.dict(os.environ, env), patch.object(sys, 'path', sys.path.copy()), \
                    patch.dict(sys.modules, {'PyInstaller.utils.hooks': hooks}), \
                    patch('tools.pyinstaller_ocr.collect_tesseract_bundle', return_value=([], [])):
                exec(compile(spec.read_text(), str(spec), 'exec'),
                     dict(SPEC=str(spec), Analysis=Mock(return_value=analysis),
                          PYZ=Mock(), EXE=Mock(), BUNDLE=bundle))
            return bundle.call_args.kwargs

    def test_numeric_plist_and_display_label(self):
        for label, release, build in [('8.7.6 RC2', 'macos-876-preview1-candidate2', '412'),
                                      ('8.7.6', 'macos-876-stable2', '413')]:
            with self.subTest(label=label):
                recipe = self._recipe(label, release, build)
                plist = plistlib.loads(plistlib.dumps(recipe['info_plist']))
                self.assertEqual(recipe['version'], '8.7.6')
                self.assertEqual(plist['CFBundleShortVersionString'], '8.7.6')
                self.assertEqual(plist['CFBundleVersion'], build)
                self.assertEqual(plist['CFBundleGetInfoString'], 'DLMS Desktop ' + label)

    def test_invalid_versions_and_mismatched_release_are_refused(self):
        release = 'macos-876-preview1-candidate2'
        for version, name, build in [
                ('8.7.6 RC2', 'macos-875-preview1-candidate2', '412'),
                ('8.7.6', 'windows-876-stable1', '413'),
                ('3.3.2', 'macos-332-preview1-candidate', '413'),
                ('3.3.2 RC1', 'macos-332-stable1', '413'),
                ('8.7.6', '', '413'), ('8.7.6', release, '3.4 RC2'),
                ('8.7.6', release, '0'), ('8.7.6', release, '10000'),
                ('8.7.6 RC0', release, '412'), ('8.7.6 RC256', release, '412'),
                ('8.7.6 beta', release, '412'), ('8.7.6.1', release, '412'),
                ('8.100.6', 'macos-81006-preview1-candidate', '412')]:
            with self.subTest(version=version, release=name, build=build), self.assertRaises(ValueError):
                self._recipe(version, name, build)

    def test_release_is_required_before_native_work(self):
        from package_macos import build
        with patch.object(sys, 'argv', ['builder', '--expected-commit', 'a'*40, '--bundle-build', '412']), \
                patch('sys.stderr', new_callable=io.StringIO) as errors, self.assertRaises(SystemExit) as exc:
            build.main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn('required: --release', errors.getvalue())

    def test_stale_release_rejected_before_native_work(self):
        from package_macos import build
        args = ['builder', '--expected-commit', 'a'*40, '--bundle-build', '412',
                '--release', 'macos-875-preview1-candidate2']
        with patch.object(sys, 'argv', args), patch('desktop.build_info.application_version', return_value='8.7.6 RC2'):
            with self.assertRaisesRegex(ValueError, 'Mac release'):
                build.main()


class PackagingIdentityTests(unittest.TestCase):
    def test_prepare_preserves_application_identity_through_dependency_loops(self):
        from package_macos import preview_materials as materials
        identity, overlay = materials.verified_source()
        self._check_materials(identity, overlay)

    def test_candidate_handoff(self):
        from package_macos import preview_materials as materials
        head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=materials.ROOT, text=True).strip()
        identity = dict(application_base=head, clean_unmodified_build=True,
                        source_state='Clean committed maintenance source',
                        packaging_patch=dict(changed_files=[], sha256=hashlib.sha256(b'').hexdigest()))
        for label in ('8.7.6', '8.7.6 RC2', '3.3.10', '3.3.11', '3.3.12', '3.3.13', '3.4.0', '3.4.1'):
            with self.subTest(label=label), patch.object(materials, 'verified_source', return_value=(identity, b'')), \
                    patch('desktop.build_info.application_version', return_value=label):
                self._check_materials(identity, b'')

    def _assert_no_stale_identity(self, document):
        # Match the old release number itself, not the shared prefix of newer
        # releases such as 3.3.10 and 3.3.11.
        self.assertNotRegex(document, r'(?<![0-9])3\.3\.1(?![0-9])')
        self.assertNotRegex(document, r'macos-331(?![0-9])')

    def test_stale_identity_exclusions_match_complete_release_numbers(self):
        for current in ('Application 3.3.10, macos-3310-stable1',
                        'Application 3.3.11, macos-3311-stable1'):
            with self.subTest(current=current):
                self._assert_no_stale_identity(current)
        for stale in ('Application 3.3.1 RC1', 'macos-331-stable1'):
            with self.subTest(stale=stale), self.assertRaises(AssertionError):
                self._assert_no_stale_identity(stale)

    def _check_materials(self, identity, overlay):
        from package_macos import preview_materials as materials
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); cache = root / 'cache'; stage = root / 'stage'; stage.mkdir()
            native = cache / 'sources/native'; native.mkdir(parents=True)
            wheel_native = cache / 'sources/wheel-native'; wheel_native.mkdir()
            shared = cache / 'sources/shared'; shared.mkdir()
            for name in ('source.tar.gz', 'formula.rb', 'producer.patch', 'eng.traineddata'):
                (native / name).write_text('synthetic ' + name)
            index = {'complete': True, 'unresolved': [], 'producers': [{
                'name': 'fixture', 'source': {'file': 'source.tar.gz', 'sha256': materials.digest(native / 'source.tar.gz')},
                'formula': 'formula.rb', 'formula_sha256': materials.digest(native / 'formula.rb'),
                'patches': [{'file': 'producer.patch', 'sha256': materials.digest(native / 'producer.patch')}]}],
                'english_model': {'file': 'eng.traineddata', 'sha256': materials.digest(native / 'eng.traineddata')}}
            (native / 'NATIVE_SOURCES.json').write_text(json.dumps(index))
            (wheel_native / 'wheel-source.tar.gz').write_bytes(b'synthetic wheel source')
            (wheel_native / 'WHEEL_NATIVE_SOURCES.json').write_text(json.dumps(
                {'complete': True, 'unresolved': [], 'sources': [{
                    'file': 'wheel-source.tar.gz', 'sha256': materials.digest(wheel_native / 'wheel-source.tar.gz')}]}))
            (shared / 'upstream-source.tar').write_bytes(b'synthetic upstream')
            archive = shared / 'DLMS-Desktop-3.3.0-preview1-notices.tar.zst'
            with tarfile.open(archive, 'w:zst'):
                pass
            from desktop.build_info import application_version
            version = application_version()
            short = version.split()[0]
            release = 'macos-' + short.replace('.', '') + ('-preview1-candidate2' if ' RC' in version else '-stable1')
            candidate = dict(application_version=version, release=release,
                             bundle_short_version=short, bundle_build='412',
                             application_base=identity['application_base'],
                             source_commit=identity['application_base'] + '+snapshot:' + 'b'*64,
                             target='Apple Silicon test target', support='Synthetic preview')
            with patch.object(materials, 'SHARED', {'upstream-source.tar': materials.digest(shared / 'upstream-source.tar')}), \
                    patch.object(materials, 'NOTICES_SHA', materials.digest(archive)), \
                    patch('package_macos.native_materials.verify_ffmpeg_index'):
                notices, _ = materials.prepare(stage, {'wheels': {}, 'wheelhouse': str(root)}, cache,
                                                source=identity, patch=overlay, candidate=candidate)
                materials.verify(notices)
            handoff = (notices / 'BUILD_AND_REPLACEMENT.md').read_text()
            proposal = (notices / 'RELEASE_PROPOSAL.md').read_text()
            for document in (handoff, proposal):
                self._assert_no_stale_identity(document)
                for field in (version, release, candidate['source_commit'], '412'):
                    self.assertIn(field, document)
            self.assertIn('--expected-commit ' + identity['application_base'], handoff)
            self.assertIn('--release ' + release, handoff)
            self.assertIn('--bundle-build 412', handoff)
            self.assertIn('Qt/PySide', handoff)
            self.assertIn('Gatekeeper', handoff)
            self.assertIn(candidate['target'], handoff)
            self.assertIn(candidate['target'], proposal)
            self.assertIn(candidate['support'], proposal)
            with self.assertRaisesRegex(ValueError, 'Mac release'):
                materials.write_handoff(notices, identity, {**candidate, 'release': 'macos-111-preview1-candidate'})
            with self.assertRaisesRegex(ValueError, 'Mac handoff'):
                materials.write_handoff(notices, identity, {**candidate, 'source_commit': 'a'*40})
            self.assertEqual((notices / 'PACKAGING_CHANGES.patch').read_bytes(), overlay)
            for name in ('EXACT_INPUTS.json', 'SOURCE_MATERIALS.json', 'PACKAGING_SOURCE.json'):
                record = json.loads((notices / name).read_text())
                self.assertEqual(record['application_base'], identity['application_base'])
                self.assertEqual(record['packaging_patch'], identity['packaging_patch'])

    def test_actual_head_and_exact_overlay_are_separate(self):
        from package_macos.preview_materials import BASE, ROOT, verified_source
        source, overlay = verified_source()
        actual = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT).decode().strip()
        self.assertEqual(source['application_base'], actual)
        self.assertEqual(source['source_state'], 'Clean committed maintenance source')
        self.assertIs(source['clean_unmodified_build'], True)
        self.assertEqual(source['packaging_patch']['sha256'], hashlib.sha256(overlay).hexdigest())
        self.assertEqual(source['packaging_patch']['changed_files'], [])
        self.assertEqual(overlay, b'')

    def test_wrong_head_is_refused(self):
        from package_macos.preview_materials import verified_source
        with self.assertRaisesRegex(ValueError, 'Unexpected release source HEAD'):
            verified_source(expected_head='0' * 40)

    def test_untracked_and_unreviewed_runtime_changes_are_refused(self):
        from package_macos.preview_materials import BASE, verified_source
        for results in ([BASE.encode(), b'unreviewed.py\0'],
                        [BASE.encode(), b'', b'desktop/backend.py\0']):
            with self.subTest(results=results), patch(
                    'package_macos.preview_materials.subprocess.check_output', side_effect=results):
                with self.assertRaises(ValueError):
                    verified_source()

    def test_rehashed_false_metadata_and_changed_overlay_are_refused(self):
        from package_macos.preview_materials import verified_source, verify
        source, overlay = verified_source()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('REDISTRIBUTION.md', 'BUILD_AND_REPLACEMENT.md', 'RELEASE_PROPOSAL.md',
                         'LICENSE', 'ICON_PROVENANCE.md', 'native/NATIVE_SOURCES.json',
                         'wheel-native/WHEEL_NATIVE_SOURCES.json'):
                path = root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('fixture')
            def write_materials(identity, exact, patch_bytes):
                for name, value in (('PACKAGING_SOURCE.json', identity), ('EXACT_INPUTS.json', exact),
                                    ('SOURCE_MATERIALS.json', {**identity, 'unresolved': []})):
                    (root / name).write_text(json.dumps(value))
                (root / 'PACKAGING_CHANGES.patch').write_bytes(patch_bytes)
                manifest = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                            for p in root.rglob('*') if p.is_file() and p.name != 'MANIFEST.json'}
                (root / 'MANIFEST.json').write_text(json.dumps(
                    {'format': 1, 'platform': 'macos-arm64-preview', 'sha256': manifest}))
            write_materials(source, source, overlay)
            verify(root)
            stale = {**source, 'application_base': '717dd01a5efa9c6cbc8f95f463e70714ec198597'}
            for identity, exact, patch_bytes in ((source, stale, overlay), (stale, stale, overlay),
                                                  (source, source, overlay + b'changed')):
                with self.subTest(identity=identity['application_base'], exact=exact['application_base']):
                    write_materials(identity, exact, patch_bytes)
                    with self.assertRaisesRegex(ValueError, 'Incorrect application source'):
                        verify(root)


class MaintenanceInputTests(unittest.TestCase):
    def test_macos_lock_matches_the_retained_wheels_and_sources(self):
        from packaging.requirements import Requirement
        from packaging.utils import canonicalize_name
        from package_macos import build

        root = build.ROOT / 'package_macos'
        inputs = json.loads((root / 'input-hashes.json').read_text())
        versions = {}
        for file in ('requirements-lock.txt', 'requirements-resolved.txt'):
            for line in (root / file).read_text().splitlines():
                if line and not line.startswith(('#', '-r')):
                    req = Requirement(line)
                    versions[canonicalize_name(req.name)] = next(iter(req.specifier)).version
        versions.pop('pip')  # Bootstrap tool outside the captured wheelhouse.
        self.assertEqual(len(versions), len(inputs['wheels']))
        with patch('importlib.metadata.version', side_effect=versions.pop):
            build.verify_maintenance_inputs(**inputs)
        self.assertFalse(versions)
        for key in ('wheels', 'sources'):
            with self.assertRaisesRegex(ValueError, 'maintenance pins'):
                build.verify_maintenance_inputs(**{**inputs, key: {}})


if __name__ == '__main__':
    unittest.main()
