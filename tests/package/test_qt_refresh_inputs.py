"""The split Qt closure and its public source identities must agree across platforms."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import zipfile

import pytest
from tools.check_release_dependencies import locked_requirements
from package_fedora import qt_refresh_materials as materials

ROOT = Path(__file__).resolve().parents[2]


def test_split_qt_supplier_manifest_matches_all_desktop_locks():
    manifest = json.loads(materials.INPUTS.read_text())
    assert (manifest['qt'], manifest['webengine'], manifest['chromium_security_patch']) == (
        '6.12.1', '6.140.0', '157.0.8103.50')
    assert len(manifest['sources']) == 3
    pins = {name.lower().replace('_','-'): row['version'] for name,row in manifest['distributions'].items()}
    assert len(pins) == 6
    for name in ('desktop/requirements-lock.txt', 'package_fedora/requirements-build-lock.txt',
                 'package_macos/requirements-lock.txt', 'package_windows_webview2/requirements-build-lock.txt'):
        lock = locked_requirements(ROOT/name)
        assert {k: lock[k] for k in pins} == pins
    win = {row['file']: row for row in json.loads((ROOT/'package_windows/wheels-lock.json').read_text())}
    mac = json.loads((ROOT/'package_macos/input-hashes.json').read_text())['wheels']
    for row in manifest['distributions'].values():
        assert win[row['wheel']['windows']['file']] == row['wheel']['windows']
        assert mac[row['wheel']['macos']['file']] == row['wheel']['macos']['sha256']
        assert 'macosx_14_0' in row['wheel']['macos']['file']


def test_notice_collector_verifies_inputs_and_preserves_texts(tmp_path, monkeypatch):
    source = tmp_path/'source.tar.xz'
    with tarfile.open(source,'w:xz') as tar:
        for name, data in [('release/CHROMIUM_VERSION',b'version'),('release/LICENSES/LGPL.txt',b'license')]:
            m=tarfile.TarInfo(name);m.size=len(data);tar.addfile(m,io.BytesIO(data))
    wheel = tmp_path/'sample.whl'
    with zipfile.ZipFile(wheel,'w') as z:
        z.writestr('x.dist-info/sboms/sample.json','{}')
    def row(path):
        return {'file':path.name,'bytes':path.stat().st_size,'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    manifest=tmp_path/'pins.json';manifest.write_text(json.dumps({'sources':[row(source)],'distributions':{'x':{'wheel':{'linux':row(wheel)}}}}))
    monkeypatch.setattr(materials,'INPUTS',manifest)
    output=tmp_path/'notices'
    receipt=materials.collect(tmp_path,tmp_path,'linux',output)
    assert len(receipt['sha256'])==3
    for name, digest in receipt['sha256'].items():
        assert hashlib.sha256((output/name).read_bytes()).hexdigest()==digest
    source.write_bytes(b'changed')
    with pytest.raises(ValueError,match='differs'):
        materials.collect(tmp_path,tmp_path,'linux',tmp_path/'rejected')
    assert not (tmp_path/'rejected').exists()
    with pytest.raises(ValueError,match='Unsafe'):
        materials.notice_path('../outside')


def test_graphs2d_is_the_existing_unused_family_not_a_wildcard():
    from package_fedora.minimal_bundle import exclusion, prune
    from package_macos.preview_bundle import exclusion as mac_exclusion
    from package_windows_webview2.preview_bundle import exclusion as win_exclusion
    library = ('PySide6/Qt/lib/libQt6Graphs2DImpl.so.6','lib','BINARY')
    plugin = ('PySide6/Qt/qml/QtGraphs2D/impl/libqtgraphs2dimplplugin.so','plugin','BINARY')
    kept, _, removed=prune([library,plugin],[],lambda source: ['libQt6Graphs2DImpl.so.6'] if source=='plugin' else [])
    assert not kept and len(removed)==2
    for check in (exclusion,mac_exclusion,win_exclusion):
        assert check('PySide6/Qt/qml/QtGraphs2D/impl/qmldir')
        assert not check('PySide6/Qt/qml/QtGraphs2DExtra/qmldir')
        assert not check('PySide6/Qt/qml/QtQuick/Controls/qmldir')
    protected=('PySide6/Qt/lib/libQt6WebEngineCore.so.6','required','BINARY')
    with pytest.raises(ValueError,match='Unexpected retained dependency'):
        prune([library,protected],[],lambda source: ['libQt6Graphs2DImpl.so.6'] if source=='required' else [])
