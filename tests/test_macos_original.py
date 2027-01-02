"""Check the Original macOS launcher without touching a real profile or browser."""

import http.client
import socket
import threading
from unittest.mock import Mock, patch

import pytest
from flask import Flask

from tools import macos_original as launcher


def test_numeric_server_uses_bound_address_without_reverse_lookup():
    app = Flask(__name__)

    @app.get("/")
    def index():
        from flask import request
        return f"{request.host} {request.is_multithread}"

    with patch("socket.gethostbyaddr", side_effect=AssertionError("reverse lookup")):
        with launcher.NumericLoopbackServer("127.0.0.1", 0, app) as server:
            address = server.socket.getsockname()
            assert address == ("127.0.0.1", server.port)
            assert (server.server_name, server.server_port) == address
            server.timeout = 3
            thread = threading.Thread(target=server.handle_request)
            thread.start()
            client = http.client.HTTPConnection(*address, timeout=3)
            try:
                client.request("GET", "/")
                response = client.getresponse()
                assert response.status == 200
                assert response.read() == f"127.0.0.1:{server.port} True".encode()
            finally:
                client.close()
                thread.join(4)
            assert not thread.is_alive()


def test_numeric_server_rejects_other_addresses_and_occupied_port():
    with pytest.raises(ValueError, match="loopback"):
        launcher.NumericLoopbackServer("127.0.0.2", 0, Mock())
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(SystemExit) as error:
            launcher.NumericLoopbackServer(*listener.getsockname(), Mock())
        assert error.value.code == 1


@pytest.mark.parametrize("host", ["localhost", "::1", "0.0.0.0", "127.0.0.2", "study.local"])
def test_other_hosts_keep_flask_startup(host):
    app = Mock()
    launcher.serve(app, host, 9001)
    app.run.assert_called_once_with(host=host, port=9001, debug=False, use_reloader=False)


@pytest.mark.parametrize("flag", ["--browser", "--no-browser"])
def test_default_startup_and_browser_selection(flag, monkeypatch):
    import app as dlms

    monkeypatch.setattr("sys.argv", ["DLMS", flag])
    monkeypatch.delenv("DLMS_NO_BROWSER", raising=False)
    monkeypatch.delenv("FLASK_RUN_FROM_CLI", raising=False)
    monkeypatch.setattr(dlms, "start_browser_presence_monitor", Mock())
    monkeypatch.setattr(dlms, "_dlms_wait_and_open_browser", Mock())
    with patch.object(launcher, "NumericLoopbackServer") as server, patch.object(
        launcher.threading, "Thread"
    ) as thread:
        launcher.main()
        dlms.start_browser_presence_monitor.assert_called_once_with("127.0.0.1")
        server.assert_called_once_with("127.0.0.1", 9001, dlms.app)
        server.return_value.__enter__.return_value.serve_forever.assert_called_once_with()
        assert dlms.app.debug is False
        if flag == "--browser":
            thread.assert_called_once_with(
                target=dlms._dlms_wait_and_open_browser,
                args=(9001, "127.0.0.1"),
                daemon=True,
            )
            thread.return_value.start.assert_called_once_with()
        else:
            thread.assert_not_called()


@pytest.mark.parametrize(("argv", "rc", "evidence"), [
    (["--help"], 0, "Usage:"),
    (["--port", "9123"], 2, "listens on port 9001"),
    (["--host=127.0.0.1:1234"], 2, "without a port"),
    (["--host", "--help"], 2, "--host requires"),
    (["--upgrade-history-offline", "--no-browser"], 2, "must be used alone"),
    (["--upgrade-history-offline=yes"], 2, "must be used alone"),
])
def test_packaged_entry_checks_cli_before_flask_and_profile(argv, rc, evidence, tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    source = Path(__file__).resolve().parents[1]
    data = tmp_path / "must-not-exist"
    env = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
           "QUIZAPP_DATA_DIR": str(data), "PATH": os.defpath}
    script = ("import runpy, sys; source = sys.argv.pop(1); sys.path.insert(0, source); "
              "sys.frozen = True; sys._MEIPASS = source; "
              "runpy.run_path(source + '/tools/macos_original.py', run_name='__main__')")
    result = subprocess.run([sys.executable, "-S", "-c", script, str(source), *argv],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == rc, result.stderr
    assert evidence in (result.stdout if rc == 0 else result.stderr)
    assert not data.exists()


def test_offline_entry_uses_canonical_upgrade_before_flask(tmp_path):
    """Exercise the real canonical migration on disposable v13 data, then exit."""
    import os
    import socket
    import subprocess
    import sys
    from pathlib import Path
    from tests.test_history_upgrade_startup import fixture, hashes
    from dlms.persistence import history_upgrade as upgrade

    source = Path(__file__).resolve().parents[1]
    profile = fixture(tmp_path / "old-profile")
    before = hashes(profile)
    logical = upgrade._logical_digest(profile / "results.db")
    # Test-only port substitution avoids interfering with any running app.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    script = (
        "import runpy,sys; source=sys.argv.pop(1); sys.path.insert(0,source); "
        "port=int(sys.argv.pop(1)); from dlms.persistence import history_upgrade as h; "
        "h._ORIGINAL_PORT=port; sys.argv=['DLMS',*sys.argv[1:]]; "
        "assert 'flask' not in sys.modules; "
        "runpy.run_path(source+'/tools/macos_original.py',run_name='__main__')"
    )
    env = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
           "QUIZAPP_DATA_DIR": str(profile), "PATH": os.defpath}
    ordinary = subprocess.run([sys.executable, "-B", "-c", script, str(source), str(port), "--no-browser"],
                              cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert ordinary.returncode == 2
    assert "--upgrade-history-offline" in ordinary.stderr and "Traceback" not in ordinary.stderr
    assert hashes(profile) == before
    result = subprocess.run([sys.executable, "-B", "-c", script, str(source), str(port), "--upgrade-history-offline"],
                            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "Verified pre-upgrade backup" in result.stdout
    assert upgrade.inspect(profile) == 14
    backup, = (profile / "backups").glob("*.zip")
    with upgrade._archive_database(backup) as restored:
        assert upgrade._version(restored) == 13
        assert upgrade._logical_digest(restored) == logical
    after = hashes(profile)
    assert all(after[k] == v for k, v in before.items() if k not in {".dlms-data-root", "results.db"})
