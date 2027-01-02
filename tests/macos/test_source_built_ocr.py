"""Source-built Mac OCR acceptance must never silently fall back to a bottle."""
from pathlib import Path
import tempfile
import unittest

from package_macos.source_built_ocr import verify_source_built_ocr


class MacSourceBuiltOCRTests(unittest.TestCase):
    def test_missing_unresolved_legacy_or_wrong_source_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            native = cache / 'sources/native'
            native.mkdir(parents=True)
            (cache / 'ocr-source-built').mkdir()
            complete = {'complete': True, 'unresolved': []}
            for index, message in (
                ({**complete, 'producers': []}, 'requires the source-built'),
                ({**complete, 'producers': [{'name': 'tesseract', 'pkg_version': '5.5.3'}]}, 'requires the source-built'),
                ({**complete, 'producers': [{'name': 'tesseract', 'pkg_version': '5.5.7', 'producer_kind': 'source-built', 'source': {}}]}, 'source binding'),
                ({**complete, 'complete': False}, 'unresolved')):
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    verify_source_built_ocr(cache, index)
            (native / 'tesseract-5.5.3').mkdir()
            index = {**complete, 'producers': [{'name': 'tesseract', 'pkg_version': '5.5.7', 'producer_kind': 'source-built'}]}
            with self.assertRaisesRegex(ValueError, 'Historical Tesseract'):
                verify_source_built_ocr(cache, index)
