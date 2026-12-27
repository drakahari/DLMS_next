"""Entry point for the macOS Original bundle only."""

import os
from socketserver import TCPServer
import sys
import threading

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


def main():
    import app as dlms

    try:
        startup = dlms._dlms_parse_startup_options()
    except ValueError as exc:
        print(f"[DLMS] Startup error: {exc}", file=sys.stderr)
        raise SystemExit(2)

    host = startup["host"]
    port = dlms.DLMS_SERVER_PORT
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
    main()
