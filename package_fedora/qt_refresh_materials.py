"""Collect exact split Qt source and wheel notices without resolving dependencies.

The vendor source archives stay separate distribution companions. The manifest
binds their exact bytes; collecting notices is not a license-clearance claim.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import tarfile
import zipfile

INPUTS = Path(__file__).with_name('qt-refresh-inputs.json')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def checked_file(folder, row):
    path = folder / row['file']
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != row['bytes']
            or digest(path) != row['sha256']):
        raise ValueError('Qt source/wheel input differs: ' + row['file'])
    return path


def notice_path(name):
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts or '\\' in name or not path.parts:
        raise ValueError('Unsafe Qt notice member')
    return path


def selected_notice(name):
    path = notice_path(name)
    leaf = path.name.lower()
    return ('LICENSES' in path.parts or 'sboms' in path.parts or
            leaf.startswith(('license', 'copying', 'notice', 'copyright')) or
            leaf in {'metadata', 'wheel', 'readme.chromium', 'qt_attribution.json', 'chromium_version'} or
            (len(path.parts) == 2 and leaf.startswith('readme')))


def collect(source_dir, wheelhouse, platform, output):
    """Verify all source/wheel bytes before retaining license/provenance texts."""
    pins = json.loads(INPUTS.read_text())
    sources = [(row, checked_file(source_dir, row)) for row in pins['sources']]
    wheels = [(row, checked_file(wheelhouse, row)) for dist in pins['distributions'].values()
              for row in [dist['wheel'][platform]]]
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    gathered = {}
    # License texts and SBOMs remain complete, not silently truncated.
    def save(prefix, name, stream, size):
        path = output / prefix / notice_path(name)
        if size > 64 * 1024 * 1024:
            raise ValueError('Unexpectedly large Qt notice: ' + name)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError('Incorrect Qt notice size: ' + name)
        with path.open('xb') as target:
            target.write(data)
        gathered[path.relative_to(output).as_posix()] = hashlib.sha256(data).hexdigest()
    for row, source in sources:
        with tarfile.open(source, 'r|xz') as archive:
            for member in archive:
                if member.isfile() and selected_notice(member.name):
                    with archive.extractfile(member) as stream:
                        save('source-texts/' + row['file'], member.name, stream, member.size)
    for row, wheel in wheels:
        with zipfile.ZipFile(wheel) as archive:
            for member in archive.infolist():
                if not member.is_dir() and selected_notice(member.filename):
                    with archive.open(member) as stream:
                        save('wheel-texts/' + row['file'], member.filename, stream, member.file_size)
    if not any(name.endswith('/CHROMIUM_VERSION') for name in gathered):
        raise ValueError('Missing Chromium source version')
    if not any('/sboms/' in name for name in gathered):
        raise ValueError('Missing split-wheel SBOMs')
    record = {'format': 1, 'platform': platform, 'sources': [row for row, _ in sources],
              'wheels': [row for row, _ in wheels], 'sha256': gathered,
              'scope': 'Verified public version sources/notice texts; final retained native correspondence and redistribution review remain separate.'}
    (output / 'QT_REFRESH_MATERIALS.json').write_text(json.dumps(record, indent=2, sort_keys=True)+'\n')
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source-dir', 'wheelhouse', 'output'):
        parser.add_argument('--'+name, required=True, type=Path)
    parser.add_argument('--platform', required=True, choices=('linux', 'macos', 'windows'))
    a = parser.parse_args()
    record = collect(a.source_dir, a.wheelhouse, a.platform, a.output)
    print(json.dumps({'platform': a.platform, 'source_archives': len(record['sources']),
                      'wheels': len(record['wheels']), 'notice_files': len(record['sha256'])}))


if __name__ == '__main__':
    main()
