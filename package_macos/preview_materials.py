"""Byte-bound Mac notices and corresponding-source companion preparation.

Public files only; no Git history, installed profiles, credentials or binaries
are exported as application source. Source archives remain inert.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import zipfile

ROOT=Path(__file__).resolve().parents[1]
BASE='2107e5cffc787705dfbbb495995655ebd504dedd'
SOURCE_STATE='Git HEAD plus reviewed shared Qt standard print-dialog overlay'
PRINT_PATHS=frozenset({'desktop/qt_printing.py','desktop/macos_printing.py','desktop/shell.py','desktop/server_browser.py',
    'templates/anki/printable.html','templates/anki/custom.html',
    'tests/outputs/test_qt_printing.py','tests/outputs/gui_qt_printing.py',
    'docs/quality/qt-avery-print-20261019/HANDOFF.md',
    'docs/quality/qt-avery-print-20261019/SOURCE_ACCEPTANCE.md',
    'docs/quality/qt-native-print-20261019/HANDOFF.md'})
SHARED={
 'DLMS-Desktop-3.3.0-preview1-source-python.tar.zst':'40d78ccaad2cb0aadcca96f7f9cfeff06cba11e2de794ec45146954190b141f1',
 'DLMS-Desktop-3.3.0-preview1-source-qt-pyside.tar':'2d5f30392243200188b7df70563ba9d40e9847d695c979f628e38543d9d6ff73',
}
NOTICES_SHA='47f1164a762cb4336ad3f8fa69e3914f6d04547b058b0193b50c3ec929d0e03c'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def files(root):
    root=Path(root)
    for path in sorted(root.rglob('*')):
        if path.is_symlink(): raise ValueError('Material aliases refused')
        if path.is_file(): yield path
        elif not path.is_dir(): raise ValueError('Nonregular recipient material')


def _member(name):
    path=Path(name)
    if path.is_absolute() or '..' in path.parts or '\\' in name:
        raise ValueError('Unsafe source/notice member')
    return path


def verified_source(root=ROOT, expected_head=None):
    """Bind the actual pinned Git HEAD and complete explicitly reviewed overlay."""
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=root)
    head=git('rev-parse','HEAD').decode().strip()
    if expected_head is not None and head!=expected_head:
        raise ValueError('Unexpected release source HEAD')
    if git('ls-files','--others','--exclude-standard','-z'):
        raise ValueError('Untracked source must be reviewed before packaging')
    changed=git('diff','--name-only','-z','HEAD','--').decode().split('\0')
    changed=sorted(name for name in changed if name)
    from desktop.build_info import application_version
    if application_version(root) in ('3.3.1', '3.3.2 RC1', '3.3.2', '3.3.3', '3.3.4', '3.3.5', '3.3.6', '3.3.7', '3.3.8', '3.3.9', '3.3.10', '3.3.11', '3.3.12', '3.3.13', '3.4.0', '3.4.1'):
        if changed:
            raise ValueError('Maintenance candidates require clean committed source; no overlay is accepted')
        return {'application_base': head, 'source_state': 'Clean committed maintenance source',
                'clean_unmodified_build': True, 'reviewed_runtime_changes': [],
                'packaging_patch': {'file': 'PACKAGING_CHANGES.patch',
                    'sha256': hashlib.sha256(b'').hexdigest(), 'changed_files': [],
                    'format': 'git diff --binary HEAD'}}, b''
    if head != BASE:
        raise ValueError('Unexpected release source HEAD')
    if not changed or any(name not in PRINT_PATHS and not name.startswith(
            ('package_macos/','docs/macos-preview/','tests/macos/')) for name in changed):
        raise ValueError('Expected only the reviewed Qt printing and Mac packaging overlay')
    patch=git('diff','--binary','HEAD','--')
    source={'application_base':head,'source_state':SOURCE_STATE,
            'clean_unmodified_build':False,
            'reviewed_runtime_changes':[name for name in changed if name.startswith(('desktop/','templates/'))],
            'packaging_patch':{'file':'PACKAGING_CHANGES.patch',
                               'sha256':hashlib.sha256(patch).hexdigest(),
                               'changed_files':changed,'format':'git diff --binary HEAD'}}
    return source,patch


def write_handoff(notices, source, candidate):
    from desktop.build_info import application_version
    from package_macos.preview_bundle import bundle_versions

    version = application_version(ROOT)
    short, build = bundle_versions(version, candidate['release'], candidate['bundle_build'])
    commit = source['application_base']
    if (candidate['application_version'] != version or candidate['bundle_short_version'] != short
            or candidate['application_base'] != commit
            or not re.fullmatch(commit + r'\+snapshot:[0-9a-f]{64}', candidate['source_commit'])):
        raise ValueError('Mac handoff does not match the candidate source or version')
    docs = ROOT / 'docs/macos-preview'
    shutil.copyfile(docs / 'REDISTRIBUTION.md', notices / 'REDISTRIBUTION.md')
    instructions = (docs / 'BUILD_AND_REPLACEMENT.md').read_text()
    (notices / 'BUILD_AND_REPLACEMENT.md').write_text(instructions.format(**candidate))
    (notices / 'RELEASE_PROPOSAL.md').write_text(
        f"# DLMS Desktop {version} for Apple Silicon\n\n"
        f"Candidate `{candidate['release']}` uses bundle version `{short}`, build `{build}`.\n\n"
        f"Source and runtime snapshot `{candidate['source_commit']}`\n\n"
        f"{candidate['target']}\n\n{candidate['support']}\n\n"
        "See BUILD_AND_REPLACEMENT.md for the matching build and library replacement steps.\n")


def prepare(stage, inputs, cache, *, candidate, source=None, patch=None):
    """Require native-source completion and collect exact notice/source bindings."""
    # Split Qt wheels require new exact source bytes, not the historical Qt donor.
    refreshed = any('pyside6_webengine-6.12.' in name for name in inputs['wheels'])
    actual,actual_patch=verified_source()
    if source is None and patch is None:
        source,patch=actual,actual_patch
    if source!=actual or patch!=actual_patch:
        raise ValueError('Packaging source changed before notice preparation')
    identity,overlay=source,patch
    native=cache/'sources/native'
    index=json.loads((native/'NATIVE_SOURCES.json').read_text())
    if index.get('complete') is not True or index.get('unresolved')!=[]:
        raise ValueError('Mac native source material unresolved: '+repr(index.get('unresolved')))
    for producer in index['producers']:
        source=producer['source']
        if digest(native/_member(source['file']))!=source['sha256']:
            raise ValueError('Native source changed: '+producer['name'])
        if producer['name']=='tesseract':
            from package_macos.source_built_ocr import verify_source_built_ocr
            verify_source_built_ocr(cache, index)
            continue  # the current Tesseract producer is not a Homebrew formula or bottle
        if digest(native/_member(producer['formula']))!=producer['formula_sha256']:
            raise ValueError('Native producer formula changed')
        for patch in producer.get('patches',[]):
            if digest(native/_member(patch['file']))!=patch['sha256']:
                raise ValueError('Native producer patch changed')
    model=index['english_model']
    if digest(native/_member(model['file']))!=model['sha256']:
        raise ValueError('Exact English OCR model changed')
    wheel_native=cache/'sources/wheel-native'
    wheel_index=json.loads((wheel_native/'WHEEL_NATIVE_SOURCES.json').read_text())
    if wheel_index.get('complete') is not True or wheel_index.get('unresolved')!=[]:
        raise ValueError('Mac wheel-native source material unresolved')
    for source in wheel_index['sources']:
        if digest(wheel_native/_member(source['file']))!=source['sha256']:
            raise ValueError('Wheel-native corresponding source changed')
    # Verify current installed native inputs rather than reusing a stale source index.
    from sysconfig import get_path
    from package_macos.native_materials import verify_ffmpeg_index
    verify_ffmpeg_index(wheel_index, get_path('purelib'))
    notices=stage/'notices';notices.mkdir()
    sources=[]
    for name,sha in SHARED.items():
        if refreshed and 'source-qt-pyside' in name:
            continue
        source=cache/'sources/shared'/name
        if digest(source)!=sha: raise ValueError('Shared source companion changed')
        sources.append({'file':name,'bytes':source.stat().st_size,'sha256':sha,
                        'role':'Unmodified verified public Qt/Python source companion; Mac differences indexed separately'})
    source_notices=cache/'sources/shared/DLMS-Desktop-3.3.0-preview1-notices.tar.zst'
    if digest(source_notices)!=NOTICES_SHA:
        raise ValueError('Published upstream notice companion changed')
    # Only reusable upstream license texts; never Linux binary/source mappings.
    prefixes=('distribution-kit/upstream-texts/Qt-6.11.2/',
              'distribution-kit/upstream-texts/PySide-Shiboken-6.11.2/',
              'distribution-kit/upstream-texts/Chromium-source-metadata/',
              'distribution-kit/common-licenses/')
    if refreshed:
        prefixes=('distribution-kit/common-licenses/',)
        from package_fedora.qt_refresh_materials import collect
        qt=collect(cache/'sources/qt-refresh', Path(inputs['wheelhouse']), 'macos', notices/'qt-refresh')
        sources.extend({**row, 'role':'Matching official split Qt/PySide/WebEngine source archive'} for row in qt['sources'])
    with tarfile.open(source_notices) as archive:
        for item in archive:
            if item.isfile() and item.name.startswith(prefixes):
                relative=_member(item.name).relative_to('distribution-kit')
                target=notices/relative
                target.parent.mkdir(parents=True,exist_ok=True)
                with archive.extractfile(item) as stream: target.write_bytes(stream.read())
    wheelhouse=Path(inputs['wheelhouse']); wheels=[]
    for name,sha in inputs['wheels'].items():
        wheel=wheelhouse/name
        if digest(wheel)!=sha: raise ValueError('Pinned Mac wheel changed: '+name)
        wheels.append({'file':name,'sha256':sha})
        with zipfile.ZipFile(wheel) as archive:
            for item in archive.namelist():
                leaf=Path(item).name.lower()
                if item.endswith('/') or not (re.search(r'license|copying|notice|copyright',leaf) or '/sboms/' in item
                        or leaf in ('metadata','wheel','sbom.json','sbom.spdx.json')): continue
                relative=_member(item)
                target=notices/'wheels'/name/relative
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(archive.read(item))
    # Exact native producer texts/recipes/patches; archives are separate companions.
    for path in files(native):
        if path.name.endswith(('.part','.tar.gz','.tar.xz','.tar.bz2','.tar.zst','.tgz','.zip','.traineddata')): continue
        target=notices/'native'/path.relative_to(native)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,target)
    for path in files(wheel_native):
        if path.name.endswith(('.tar.gz','.tar.xz','.tar.bz2','.tar.zst','.tgz','.zip','.part')): continue
        target=notices/'wheel-native'/path.relative_to(wheel_native)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(path,target)
    for name in ('LICENSE','desktop_assets/ICON_PROVENANCE.md'):
        shutil.copyfile(ROOT/name,notices/Path(name).name)
    write_handoff(notices, identity, candidate)
    (notices/'PACKAGING_CHANGES.patch').write_bytes(overlay)
    (notices/'PACKAGING_SOURCE.json').write_text(json.dumps(identity,sort_keys=True,indent=2)+'\n')
    exact={'format':1,'platform':'macos-arm64-preview',**identity,
           'wheels':wheels,'native_producers':index,'wheel_native':wheel_index,
           'shared_source_archives':sources,
           'scope':'Technical correspondence; not a claim of reproducible vendor binaries or legal certification',
           'excluded_mappings':['Linux ELF/Ubuntu/AppImage mappings','Windows PE/conda/Microsoft mappings'],
           'signing':'ad hoc only; no Developer ID or notarization',
           'selected_files':'Consent/origin/path/descriptor/hash safeguards retained; malicious same-user native process excluded from guarantee'}
    (notices/'EXACT_INPUTS.json').write_text(json.dumps(exact,sort_keys=True,indent=2)+'\n')
    (notices/'SOURCE_MATERIALS.json').write_text(json.dumps({'format':1,**identity,
        'shared_archives':sources,'native_index':'native/NATIVE_SOURCES.json',
        'wheel_native_index':'wheel-native/WHEEL_NATIVE_SOURCES.json','unresolved':[]},indent=2)+'\n')
    manifest={p.relative_to(notices).as_posix():digest(p) for p in files(notices)}
    (notices/'MANIFEST.json').write_text(json.dumps({'format':1,'platform':'macos-arm64-preview','sha256':manifest},indent=2)+'\n')
    return notices,index


def verify(root):
    root=Path(root)
    value=json.loads((root/'MANIFEST.json').read_text())
    actual={p.relative_to(root).as_posix():digest(p) for p in files(root) if p!=root/'MANIFEST.json'}
    if value.get('platform')!='macos-arm64-preview' or value.get('sha256')!=actual:
        raise ValueError('Mac recipient materials differ from exact manifest')
    required={'REDISTRIBUTION.md','BUILD_AND_REPLACEMENT.md','RELEASE_PROPOSAL.md',
              'LICENSE','ICON_PROVENANCE.md','EXACT_INPUTS.json','SOURCE_MATERIALS.json',
              'native/NATIVE_SOURCES.json','wheel-native/WHEEL_NATIVE_SOURCES.json',
              'PACKAGING_SOURCE.json','PACKAGING_CHANGES.patch'}
    if not required<=actual.keys(): raise ValueError('Required Mac recipient materials missing')
    source=json.loads((root/'SOURCE_MATERIALS.json').read_text())
    if source.get('unresolved')!=[]: raise ValueError('Mac corresponding source unresolved')
    identity=json.loads((root/'PACKAGING_SOURCE.json').read_text())
    exact=json.loads((root/'EXACT_INPUTS.json').read_text())
    historical = (identity.get('application_base') == BASE and identity.get('clean_unmodified_build') is False
                  and identity.get('source_state') == SOURCE_STATE)
    maintenance_head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    maintenance = (identity.get('application_base') == maintenance_head
                   and isinstance(identity.get('application_base'), str)
                   and re.fullmatch(r'[0-9a-f]{40}', identity['application_base']) is not None
                   and identity.get('clean_unmodified_build') is True
                   and identity.get('source_state') == 'Clean committed maintenance source'
                   and identity.get('packaging_patch', {}).get('changed_files') == []
                   and (root/'PACKAGING_CHANGES.patch').read_bytes() == b'')
    if (not (historical or maintenance)
            or identity.get('packaging_patch',{}).get('sha256')!=digest(root/'PACKAGING_CHANGES.patch')
            or any(record.get(key)!=item for record in (source,exact) for key,item in identity.items())):
        raise ValueError('Incorrect application source or packaging overlay identity')
    return value


def deliver_companions(stage,cache,delivery):
    """Export source and notices only after the artifact is qualified separately."""
    from desktop.build_info import application_version
    verify(stage/'notices')
    identity,patch=verified_source()
    if (json.loads((stage/'notices/PACKAGING_SOURCE.json').read_text())!=identity
            or (stage/'notices/PACKAGING_CHANGES.patch').read_bytes()!=patch):
        raise ValueError('Source changed since the qualified build')
    delivery=Path(delivery);delivery.mkdir(mode=0o700,parents=True,exist_ok=False)
    source_materials=json.loads((stage/'notices/SOURCE_MATERIALS.json').read_text())
    for row in source_materials['shared_archives']:
        name=_member(row['file'])
        input_root=cache/'sources/shared' if row['file'] in SHARED else cache/'sources/qt-refresh'
        source=input_root/name
        if digest(source)!=row['sha256']:
            raise ValueError('Source companion changed after qualification')
        shutil.copyfile(source,delivery/name)
    with tarfile.open(delivery/f'DLMS-Desktop-{application_version()}-macos-source-native.tar.zst','x:zst') as archive:
        native=cache/'sources/native'
        for path in files(native):
            if path.name.endswith('.part'): raise ValueError('Incomplete native source download')
            archive.add(path,arcname='native-sources/'+path.relative_to(native).as_posix(),recursive=False)
    with tarfile.open(delivery/f'DLMS-Desktop-{application_version()}-macos-source-wheel-native.tar.zst','x:zst') as archive:
        wheel_native=cache/'sources/wheel-native'
        for path in files(wheel_native):
            if path.name.endswith('.part'): raise ValueError('Incomplete wheel-native source download')
            archive.add(path,arcname='wheel-native-sources/'+path.relative_to(wheel_native).as_posix(),recursive=False)
    with tarfile.open(delivery/f'DLMS-Desktop-{application_version()}-macos-notices.tar.zst','x:zst') as archive:
        for path in files(stage/'notices'):
            archive.add(path,arcname='notices/'+path.relative_to(stage/'notices').as_posix(),recursive=False)
    tracked=subprocess.check_output(['git','ls-files','-z'],cwd=ROOT).decode().split('\0')
    untracked=subprocess.check_output(['git','ls-files','--others','--exclude-standard','-z'],cwd=ROOT).decode().split('\0')
    selected=sorted(set(p for p in tracked+untracked if p))
    source_manifest={}
    with tarfile.open(delivery/f'DLMS-Desktop-{application_version()}-macos-source-application.tar.zst','x:zst') as archive:
        for name in selected:
            relative=_member(name)
            if relative.parts[0] in ('.git','.gate1','.venv','dist','build','profiles','backups'):
                raise ValueError('Private/build path in source export')
            path=ROOT/relative
            if path.is_symlink() or not path.is_file(): raise ValueError('Nonregular source input')
            source_manifest[name]=digest(path)
            archive.add(path,arcname='DLMS-source/'+name,recursive=False)
        for name in ('PACKAGING_SOURCE.json','PACKAGING_CHANGES.patch'):
            if name in source_manifest: raise ValueError('Generated source identity conflicts with source file')
            path=stage/'notices'/name
            source_manifest[name]=digest(path)
            archive.add(path,arcname='DLMS-source/'+name,recursive=False)
    (delivery/'APPLICATION_SOURCE_MANIFEST.json').write_text(json.dumps(source_manifest,sort_keys=True,indent=2)+'\n')
    return delivery
