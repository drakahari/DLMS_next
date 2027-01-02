"""Mac wheel-native FFmpeg release input and stale-index guards (no GUI)."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from package_macos import native_materials as native


class MacFFmpegMaterialTests(unittest.TestCase):
    def test_exact_component_aliases_and_digest_required(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a = root / 'libavutil.61.1.102.dylib'
            b = root / 'libavutil.61.dylib'
            for p in (a, b):
                p.write_bytes(b'fixture')
            digest = hashlib.sha256(b'fixture').hexdigest()
            self.assertEqual(native._ffmpeg_component_paths(root, 'avutil', [61, 1, 102], digest), [a, b])
            b.write_bytes(b'different')
            with self.assertRaisesRegex(ValueError, 'exact Qt-wheel FFmpeg component'):
                native._ffmpeg_component_paths(root, 'avutil', [61, 1, 102], digest)
            b.write_bytes(b'fixture')
            (root / 'libavutil.59.dylib').write_bytes(b'fixture')
            with self.assertRaisesRegex(ValueError, 'exact Qt-wheel FFmpeg component'):
                native._ffmpeg_component_paths(root, 'avutil', [61, 1, 102], digest)

    def test_current_index_rejects_stale_source_headers_and_runtime(self):
        facts = [{'fixture': 'current'}]
        versions = [{'component': name, 'source_version': version,
                     'binary_reported_version': version, 'matches': True}
                    for name, (version, _) in native.FFMPEG_COMPONENTS.items()]
        valid = {'sources': [dict(native.FFMPEG_SOURCE)],
                 'source_header_version_comparison': versions, 'ffmpeg_native_inputs': facts}
        with patch.object(native, '_ffmpeg_facts', return_value=facts) as check:
            native.verify_ffmpeg_index(valid, '/synthetic-site')
            check.assert_called_once_with(Path('/synthetic-site/PySide6/Qt/lib'))
            for index, message in (
                ({**valid, 'sources': [dict(native.FFMPEG_SOURCE, version='7.1.5')]}, 'source does not match'),
                ({**valid, 'source_header_version_comparison': []}, 'correspondence changed'),
                ({**valid, 'ffmpeg_native_inputs': []}, 'does not match installed')):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    native.verify_ffmpeg_index(index, '/synthetic-site')
