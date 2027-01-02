"""Verify the reviewed source-built Mac OCR pair before preparing a release.

The previous Homebrew Tesseract bottle remains a historical donor only. The
current executable and its matching library come from a separately built,
protected cache; never install or replace the host's Homebrew package.
"""
from __future__ import annotations

import json
import tarfile
from pathlib import Path

from package_macos import native_materials as native
from tools.pyinstaller_ocr import validate_tesseract_bundle

SOURCE_SHA = '75aa3e9a671cb7ed60fd38cf4d88bac65aa0041236da224352b065b4b0338a1f'
SOURCE_COMMIT = '6c1a8129e2c60544df5234543cdd7c98836b358c'
SOURCE_TREE = '5f55f5bc130e83cf4d3f3b0f8f9700c5ee94df28'
TAG_OBJECT = '9971bee93a0e790bdd3d3ec9fc1dc5cd3669648a'
SOURCE_FILE = 'tesseract-5.5.7/tesseract-5.5.7.tar.gz'
PAIR = ('bin/tesseract', 'bin/libtesseract.5.5.dylib')


def _regular(root, relative):
    name = Path(relative)
    if name.is_absolute() or '..' in name.parts or not name.parts:
        raise ValueError('Unsafe Mac source-built OCR material path')
    path = root / name
    if any(p.is_symlink() for p in (path, *path.parents) if p != root and p.is_relative_to(root)) or not path.is_file():
        raise ValueError('Missing or unsafe Mac source-built OCR material')
    return path


def _bound(root, item, expected_file=None):
    if expected_file is not None and item.get('file') != expected_file:
        raise ValueError('Unexpected Mac source-built OCR material name')
    path = _regular(root, item['file'])
    if native.sha256(path) != item['sha256']:
        raise ValueError('Mac source-built OCR material digest changed')
    return path


def verify_source_built_ocr(cache, index=None):
    """Bind exact source-built OCR inputs, source recipe, and retained donor closure."""
    cache = Path(cache).resolve(strict=True)
    source_root = cache / 'sources/native'
    root = cache / 'ocr-source-built'
    if source_root.parent.is_symlink() or source_root.is_symlink() or root.is_symlink():
        raise ValueError('Unsafe Mac source-built OCR cache')
    if index is None:
        index = json.loads(_regular(source_root, 'NATIVE_SOURCES.json').read_text())
    if index.get('complete') is not True or index.get('unresolved') != []:
        raise ValueError('Mac native source material unresolved')
    entries = [p for p in index.get('producers', []) if p.get('name') == 'tesseract']
    if len(entries) != 1 or entries[0].get('pkg_version') != '5.5.7' or entries[0].get('producer_kind') != 'source-built':
        raise ValueError('Mac release requires the source-built Tesseract 5.5.7 producer, not a prior bottle')
    if (source_root / 'tesseract-5.5.3').exists():
        raise ValueError('Historical Tesseract producer material must not be mixed into the current source companion')
    producer = entries[0]
    source = producer.get('source', {})
    if (source.get('sha256'), source.get('commit'), source.get('tree'), source.get('tag_object')) != (
            SOURCE_SHA, SOURCE_COMMIT, SOURCE_TREE, TAG_OBJECT):
        raise ValueError('Unexpected source-built Mac Tesseract source binding')
    archive = _bound(source_root, source, SOURCE_FILE)
    recipe = json.loads(_bound(source_root, producer['recipe'], 'tesseract-5.5.7/BUILD_RECIPE.json').read_text())
    receipt = json.loads(_bound(source_root, producer['receipt'], 'tesseract-5.5.7/BUILD_RECEIPT.json').read_text())
    for record in (recipe, receipt):
        if record.get('source_commit') != SOURCE_COMMIT or record.get('source_archive_sha256') != SOURCE_SHA:
            raise ValueError('Mac Tesseract build recipe/receipt source mismatch')
    if (recipe.get('target'), recipe.get('minimum_macos'), recipe.get('neutral_prefix'), recipe.get('cmake_wheel_sha256')) != ('macos-arm64', '26.6.2', 'dlms-ocr-build', '8604578dd087631b1c829315e78e6c81d9549708df2085c89722d5be6174a71f'):
        raise ValueError('Mac source-built Tesseract target or path normalization changed')
    config_files = recipe.get('config_files', [])
    if {item.get('file') for item in config_files} != {'tesseract-5.5.7/LeptonicaConfig.cmake', 'tesseract-5.5.7/LeptonicaConfigVersion.cmake'} or len(config_files) != 2:
        raise ValueError('Mac source-built Tesseract donor configuration is incomplete')
    for item in config_files:
        _bound(source_root, item)
    if receipt.get('frozen_probe_version') != '5.5.7' or receipt.get('frozen_probe_recognized') is not True or receipt.get('portable_string_scan_passed') is not True or receipt.get('packaged_pair_rpath_only_and_system_links') is not True:
        raise ValueError('Mac source-built OCR qualification receipt is incomplete')
    tag = json.loads(_bound(source_root, producer['tag_receipt'], 'tesseract-5.5.7/tag-object.json').read_text())
    if (tag.get('sha'), tag.get('tag'), tag.get('object', {}).get('sha'), tag.get('verification', {}).get('verified')) != (TAG_OBJECT, '5.5.7', SOURCE_COMMIT, True):
        raise ValueError('Mac OCR source tag verification receipt does not match the reviewed signed tag')
    if any(text in json.dumps((recipe, receipt)) for text in ('/Users/', '/home/', '/private/var/folders/')):
        raise ValueError('Mac OCR build receipt contains a private producer path')
    licenses = {item['file']: _bound(source_root, item) for item in producer['licenses']}
    names = {'tesseract-5.5.7/source-LICENSE': 'tesseract-LICENSE.txt',
             'tesseract-5.5.7/tessdata-LICENSE.txt': 'tessdata-LICENSE.txt',
             'tesseract-5.5.7/leptonica-LICENSE.txt': 'leptonica-LICENSE.txt'}
    if set(licenses) != set(names):
        raise ValueError('Incomplete Mac OCR source-built license binding')
    for name, bundled in names.items():
        if licenses[name].read_bytes() != _regular(root, 'licenses/' + bundled).read_bytes():
            raise ValueError('Mac OCR source-built bundled license differs from the source companion')
    with tarfile.open(archive) as source_tar:
        member = source_tar.getmember('tesseract-5.5.7/LICENSE')
        if not member.isfile() or source_tar.extractfile(member).read() != licenses['tesseract-5.5.7/source-LICENSE'].read_bytes():
            raise ValueError('Mac OCR corresponding source license does not match the signed-tag archive')
    paths = validate_tesseract_bundle(root, platform_name='macos')
    members = {str(path.relative_to(root)): native.sha256(_regular(root, str(path.relative_to(root)))) for path in paths.values()}
    members[PAIR[1]] = native.sha256(_regular(root, PAIR[1]))
    if set(path.name for path in (root / 'bin').iterdir()) != {Path(name).name for name in PAIR}:
        raise ValueError('Unexpected or obsolete Mac OCR helper library in the paired cache')
    if receipt.get('prepared_inputs') != members or producer.get('prepared_inputs') != members:
        raise ValueError('Mac source-built OCR prepared input hashes changed')
    binaries = {}
    donor_roots = set()
    for name in PAIR:
        path = _regular(root, name)
        # The source build must not leak private producer paths into the bundle.
        data = path.read_bytes()
        if any(value in data for value in (b'/Users/', b'/home/', b'/private/var/folders/', str(cache).encode())):
            raise ValueError('Mac OCR input retains a private producer path')
        architecture = native._output('/usr/bin/lipo', '-archs', str(path)).strip()
        if architecture != 'arm64':
            raise ValueError('Mac source-built OCR helper must be arm64')
        links = native._links(path)
        pair_link = '@loader_path/libtesseract.5.5.dylib' if name == PAIR[0] else '@rpath/libtesseract.5.5.dylib'
        if pair_link not in links:
            raise ValueError('Mac OCR executable and matching library have lost their paired linkage')
        for link in links:
            if link == pair_link or link.startswith(('/usr/lib/', '/System/Library/')):
                continue
            if not link.startswith('/opt/homebrew/'):
                raise ValueError('Unexpected Mac OCR source-built native dependency')
            donor_roots.add(Path(link).resolve(strict=True))
        binaries[name] = {'sha256': members[name], 'architecture': architecture, 'links': links}
    if producer.get('native_inputs') != binaries:
        raise ValueError('Mac source-built OCR native input inventory changed')
    # Re-read the actual transitive retained Homebrew donors, not only a prior
    # historical producer receipt. The new Tesseract pair itself is not a bottle.
    retained = {p['name']: p for p in index['producers'] if p['name'] != 'tesseract'}
    for path, facts in native.native_closure(donor_roots).items():
        package, version, *parts = path.relative_to(native.CELLAR).parts
        entry = retained.get(package, {})
        if entry.get('pkg_version') != version or entry.get('native_inputs', {}).get('/'.join(parts)) != facts:
            raise ValueError('Mac OCR retained native donor source/byte binding changed: ' + package)
    version = native._output(str(root / PAIR[0]), '--version').splitlines()
    if version[:2] != ['tesseract 5.5.7', ' leptonica-1.87.0']:
        raise ValueError('Unexpected Mac OCR source-built runtime version')
    if members['tessdata/eng.traineddata'] != index['english_model']['sha256']:
        raise ValueError('Mac OCR English model no longer matches its exact source')
    return root
