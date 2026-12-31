"""Entry point for the macOS Original bundle only."""

import os
from socketserver import TCPServer
import threading

from dlms.runtime import (DLMS_ORIGINAL_USAGE, _desktop_or_default_port,
                          _dlms_parse_startup_options, _dlms_write_cli)


def _read_startup():
    """Handle help and malformed arguments without importing Flask or opening a profile."""
    try:
        startup = _dlms_parse_startup_options(allow_help=True)
        if startup is None:
            _dlms_write_cli(DLMS_ORIGINAL_USAGE)
            raise SystemExit(0)
        if startup.get("upgrade_history_offline"):
            # Run the canonical Original CLI admission unchanged, as __main__.
            # It exits before importing Flask or serving; importing app normally
            # would instead enter ordinary startup and refuse the old profile.
            from runpy import run_module
            run_module("app", run_name="__main__")
            # A migration command must never fall through to the web server.
            raise RuntimeError("Offline history upgrade unexpectedly returned")
        return startup, _desktop_or_default_port()
    except ValueError as exc:
        _dlms_write_cli(f"[DLMS] Startup error: {exc} Run with --help for usage.", error=True)
        raise SystemExit(2)


# PyInstaller runs this entry directly; keep all app imports after the check.
if __name__ == "__main__":
    _launch_options = _read_startup()


from flask import cli
from flask.helpers import get_load_dotenv
from werkzeug.serving import ThreadedWSGIServer


class NumericLoopbackServer(ThreadedWSGIServer):
    def server_bind(self):
        # HTTPServer resolves a reverse name before listen, even for 127.0.0.1.
        if self.server_address[0] != "127.0.0.1":
            raise ValueError("Expected numeric IPv4 loopback")
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def serve(app, host, port):
    if host != "127.0.0.1" or os.environ.get("FLASK_RUN_FROM_CLI") == "true":
        return app.run(host=host, port=port, debug=False, use_reloader=False)

    if get_load_dotenv():
        cli.load_dotenv()
    app.debug = False
    cli.show_server_banner(app.debug, app.name)
    with NumericLoopbackServer(host, port, app) as server:
        server.log_startup()
        server.serve_forever()


def main(options=None):
    startup, port = options if options is not None else _read_startup()
    from dlms.persistence.history_upgrade import UpgradeRequired
    try:
        import app as dlms
    except UpgradeRequired as exc:
        # The shared app's ordinary import raises this typed refusal; match
        # its direct Original CLI's message and status without a GUI traceback.
        _dlms_write_cli(f"[DLMS] {exc}", error=True)
        raise SystemExit(2)

    host = startup["host"]
    dlms.start_browser_presence_monitor(host)
    dlms._dlms_print_access_urls(host, port)
    if startup["disable_browser"]:
        print("[DLMS] Automatic browser launch disabled (--no-browser / DLMS_NO_BROWSER).")
    elif startup["open_browser"]:
        print("[DLMS] Browser will open after the local server is ready. Use --no-browser to disable this behavior.")
        threading.Thread(
            target=dlms._dlms_wait_and_open_browser,
            args=(port, dlms._dlms_browser_host(host)),
            daemon=True,
        ).start()
    else:
        print("[DLMS] Headless/server session detected; browser launch skipped. Use --browser to force it.")
    serve(dlms.app, host, port)


if __name__ == "__main__":
    main(_launch_options)
