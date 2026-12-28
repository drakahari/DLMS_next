"""Windows identity extraction and explicit optional installer integration."""
from pathlib import Path

import pytest

from package_windows_webview2.build import ROOT, source_backend_version


def test_captured_backend_identity_is_literal_without_import():
    assert source_backend_version() == '3.3.11'


@pytest.mark.parametrize('version', ['3.3.1', '3.3.2 RC1', '3.4.0 RC12'])
def test_captured_backend_supports_bounded_release_candidate_labels(tmp_path, version):
    path = tmp_path / 'app.py'
    path.write_text(f'APP_VERSION = {version!r}\n')
    assert source_backend_version(path) == version


@pytest.mark.parametrize('body', [
    'APP_VERSION = discover_version()',
    "APP_VERSION = '3.3.0'\nAPP_VERSION = discover_version()",
    "APP_VERSION = '3.3.0'\nAPP_VERSION = '9.9.9'",
    "APP_VERSION = '3.3.0\\nsecret'",
    "APP_VERSION = '3.3.2 RC0'",
    "APP_VERSION = '3.3.2 RC1000'",
    "APP_VERSION = '3.3.2 arbitrary label'",
    'APP_VERSION = 3',
])
def test_ambiguous_or_nonliteral_backend_identity_refused(tmp_path, body):
    path = tmp_path / 'captured.py'
    path.write_text(body, encoding='utf-8')
    with pytest.raises(ValueError, match='bounded literal'):
        source_backend_version(path)


def installer_integration(script, test_scope):
    """Select only the real Inno integration branch; refuse unknown guards."""
    section = '[Tasks]' + script.split('[Tasks]', 1)[1].split('[Code]', 1)[0]
    return select_installer_guards(section, test_scope)


def select_installer_guards(section, test_scope):
    """Select named, reviewed build guards; unknown guards need review."""
    active = [True]
    selected = []
    values = {'TestScope': test_scope, 'PublicPreview': True}
    for line in section.splitlines():
        directive = line.strip()
        if directive.startswith('#ifdef '):
            name = directive.split()[1]
            assert name in values, 'Review new installer integration guard'
            active.append(active[-1] and values[name])
        elif directive == '#else':
            assert len(active) > 1
            active[-1] = active[-2] and not active[-1]
        elif directive == '#endif':
            assert len(active) > 1
            active.pop()
        else:
            assert not directive.startswith('#'), 'Review new installer integration guard'
            if active[-1]:
                selected.append(line)
    assert active == [True]
    return '\n'.join(selected)


def icon_entries(section):
    """Read the concrete Name/Filename/Parameters/Tasks of each icon entry."""
    icons = section.split('[Icons]', 1)[1].split('[Run]', 1)[0]
    entries = {}
    for line in icons.splitlines():
        if not line.startswith('Name:'):
            continue
        fields = {}
        for item in line.split(';'):
            key, value = item.strip().split(':', 1)
            value = value.strip()
            if value.startswith('"'):
                assert value.endswith('"')
                value = value[1:-1]
            assert key not in fields
            fields[key] = value
        name = fields.pop('Name')
        assert name not in entries
        entries[name] = fields
    return entries


def test_shortcut_is_optional_unchecked_and_test_scope_is_app_private():
    script = (ROOT / 'package_windows_webview2/installer.iss').read_text()
    ordinary = installer_integration(script, False)
    task = next(line for line in ordinary.splitlines() if line.startswith('Name: "desktopicon"'))
    assert 'Flags: unchecked' in task
    assert '{userdesktop}\\DLMS Desktop WebView2 Candidate' in ordinary
    assert 'Tasks: desktopicon' in ordinary
    assert '{group}\\DLMS Desktop' in ordinary
    assert '[Run]' in ordinary and 'Flags: nowait postinstall skipifsilent; Check: LaunchConfigurationReady' in ordinary
    startmenu = next(line for line in ordinary.splitlines() if line.startswith('Name: "startmenu"'))
    assert 'unchecked' not in startmenu
    assert 'Parameters: "{code:MenuProfileParameters}"' in ordinary
    assert 'Parameters: "{code:DesktopProfileParameters}"' in ordinary

    # Four intended purposes, not just an entry count: always-available guarded
    # app launcher, optional menu launcher/uninstaller, and optional desktop.
    # Assert exact targets/profile callbacks and task ownership for both builds.
    application = {
        'Filename': '{app}\\versions\\{#Release}\\DLMS-Desktop-WebView2.exe',
        'Parameters': '{code:MenuProfileParameters}',
        'WorkingDir': '{app}\\versions\\{#Release}',
        'AppUserModelID': 'io.github.drakahari.DLMSDesktop.WebView2Candidate',
    }
    assert icon_entries(ordinary) == {
        '{app}\\Launch DLMS Desktop': application,
        '{group}\\DLMS Desktop': application | {'Tasks': 'startmenu'},
        '{group}\\Uninstall DLMS Desktop': {
            'Filename': '{uninstallexe}', 'Tasks': 'startmenu'},
        '{userdesktop}\\DLMS Desktop WebView2 Candidate': application | {
            'Parameters': '{code:DesktopProfileParameters}', 'Tasks': 'desktopicon'},
    }

    # TestScope must never create real user menu/desktop/registry integration.
    # Its menu macro defaults inside {app}; its explicit override is confined to
    # a TestScope build for the separately accepted unsafe-parent fixture.
    isolated = installer_integration(script, True)
    assert '{group}' not in isolated and '{userdesktop}' not in isolated
    assert '[Run]' not in isolated
    assert icon_entries(isolated) == {
        '{app}\\Launch DLMS Desktop': application,
        '{#TestMenuRoot}\\DLMS Desktop': application | {'Tasks': 'startmenu'},
        '{#TestMenuRoot}\\Uninstall DLMS Desktop': {
            'Filename': '{uninstallexe}', 'Tasks': 'startmenu'},
        '{app}\\synthetic-desktop\\DLMS Desktop': application | {
            'Parameters': '{code:DesktopProfileParameters}', 'Tasks': 'desktopicon'},
    }
    assert '#ifdef TestScope\n  #ifndef TestMenuRoot\n    #define TestMenuRoot "{app}\\synthetic-menu"\n  #endif\n  #ifndef TestDataRoot\n    #define TestDataRoot "{app}\\synthetic-data"\n  #endif\n#endif' in script
    setup = script.split('[Setup]', 1)[1].split('[Files]', 1)[0]
    for scope, expected in ((True, 'no'), (False, 'yes')):
        selected = select_installer_guards(setup, scope)
        assert [line for line in selected.splitlines() if line.startswith('CreateUninstallRegKey=')] == [
            'CreateUninstallRegKey=' + expected]
    # The exact profile is selected/validated once, then shared by app and menu
    # launchers; an existing optional desktop can preserve its own valid profile.
    assert 'begin Result := SavedMenuParameters; end;' in script
    assert 'begin Result := SavedDesktopParameters; end;' in script
    assert "SavedMenuParameters := '--profile ' + SelectedProfile;" in script
    assert 'if not CaptureShortcutProfile(AppLaunchPath, PreviousParameters, False) then Exit;' in script
    assert "not CaptureShortcutProfile(MenuPath, PreviousParameters, True) then begin" in script
    assert 'if FileExists(DesktopPath) then SavedDesktopParameters := PreviousParameters;' in script


def test_distribution_wheels_match_all_windows_pins():
    import json
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name, parse_wheel_filename

    requirements = {}
    for folder in ("package_fedora", "package_windows"):
        for line in (ROOT / folder / "requirements-build-lock.txt").read_text().splitlines():
            if line and not line.startswith(("#", "-r")):
                requirement = Requirement(line)
                requirements[canonicalize_name(requirement.name)] = requirement.specifier
    wheels = json.loads((ROOT / "package_windows/wheels-lock.json").read_text())
    assert len(wheels) == len(requirements)
    for wheel in wheels:
        name, version, _, _ = parse_wheel_filename(wheel["file"])
        assert version in requirements.pop(name)
    assert not requirements


def test_public_windows_version_resource_and_setup_name():
    import json
    import textwrap

    root = ROOT / "package_windows_webview2"
    build = (root / "build.py").read_text()
    recipe = build[build.index("        version_text="):build.index("        (run/'version-preview.txt')")]
    scope = dict(ROOT=ROOT, source_backend_version=source_backend_version,
                 __package__="package_windows_webview2")
    exec(textwrap.dedent(recipe), scope)
    resource = scope["version_text"]
    assert "flags=0x0" in resource and resource.count("(3,3,11,0)") == 2
    assert "'FileVersion', '3.3.11.0'" in resource and "'ProductVersion', '3.3.11'" in resource
    assert "Preview" not in resource and "Candidate" not in resource
    script = (root / "installer.iss").read_text()
    assert "AppVerName=DLMS Desktop {#BackendVersion} ({#Release}) (unsigned)" in script
    filename = script.split("OutputBaseFilename=")[1].splitlines()[0] + ".exe"
    # Pin the separately verified name on the published 3.3.7 Windows release.
    assert filename.replace("{#Release}", "windows-337-stable1") == (
        "DLMS-Desktop-WebView2-Windows-x86_64-windows-337-stable1-Setup.exe"
    )
    # Keep checking the older historical layout too; it is not a 3.3.7 manifest.
    layout = json.loads((ROOT / "tools/release_layouts.json").read_text())
    assert filename.replace("{#Release}", "windows-334-stable1") in layout["desktop-v3.3.4-windows"]["assets"]
