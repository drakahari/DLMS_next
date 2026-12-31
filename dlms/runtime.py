"""Pure runtime-option and browser-selection helpers for DLMS."""

import os
import re
import sys
from ipaddress import IPv6Address


DLMS_SERVER_HOST = "127.0.0.1"
DLMS_DEFAULT_PORT = 9001
DLMS_ORIGINAL_USAGE = """Usage: python app.py [options]  (or DLMS [options] for packaged Original)

  -h, --help           Show this help without opening or changing a profile.
  --host HOST          Bind to an IP address or hostname (default: 127.0.0.1).
                       The --host=HOST spelling also works.
  --browser            Open the default browser after the server is ready.
  --no-browser         Start without opening a browser.
  --upgrade-history-offline
                       With ALL prior DLMS/WSGI workers stopped, make a verified
                       pre-upgrade backup, migrate the profile, and exit.

Original listens on port 9001. Desktop manages its own local port.
DLMS_NO_BROWSER=1 also disables browser launch and overrides --browser.
Other launcher arguments are ignored for compatibility; they do not configure DLMS.
"""


def _desktop_or_default_port(environ=None):
    """Retain the web default; honor only the isolated Desktop launcher."""
    env = os.environ if environ is None else environ
    if not env.get("DLMS_DESKTOP_PROFILE"):
        return DLMS_DEFAULT_PORT
    if not env.get("DLMS_DESKTOP_NONCE"):
        raise ValueError("Desktop port requires launcher ownership")
    try:
        port = int(env.get("DLMS_DESKTOP_PORT", ""))
    except (TypeError, ValueError):
        raise ValueError("Invalid Desktop loopback port") from None
    if not 1024 <= port <= 65535:
        raise ValueError("Invalid Desktop loopback port")
    return port


def _dlms_write_cli(message, *, error=False):
    """Write to an attached stream even if a frozen launcher omits Python's."""
    stream = sys.stderr if error else sys.stdout
    if stream is not None:
        print(message, file=stream, end="" if message.endswith("\n") else "\n")
        return
    # Windowed launchers can have no console. Do not open one just for help.
    try:
        with os.fdopen(os.dup(2 if error else 1), "w", encoding="utf-8") as console:
            print(message, file=console, end="" if message.endswith("\n") else "\n")
    except OSError:
        pass


def _dlms_validate_server_host(value):
    """Validate an explicit Flask bind host without resolving it over DNS."""
    host = str(value or "").strip()
    # A colon only belongs to a raw IPv6 address, never hostname:port.
    if ":" in host:
        try:
            if not re.fullmatch(r"[0-9A-Fa-f:.]+", host):
                raise ValueError
            IPv6Address(host)
        except ValueError:
            raise ValueError(
                "Invalid --host value. Use a hostname, IPv4 address, or unbracketed IPv6 "
                "address without a port. Original listens on port 9001."
            ) from None
    if (
        not host
        or len(host) > 255
        or host.startswith("-")
        or re.search(r"\s", host)
        or not re.fullmatch(r"[A-Za-z0-9_.:-]+", host)
    ):
        raise ValueError(
            "Invalid --host value. Use an IP address or hostname, such as "
            "127.0.0.1 or 0.0.0.0."
        )
    return host


def _dlms_is_loopback_host(host):
    """Return True only for host values that unambiguously bind to loopback."""
    host = str(host or "").strip().lower()
    if host == "localhost":
        return True
    try:
        import ipaddress
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# Binding the server and opening a browser are separate decisions. An explicit opt-out still wins on an interactive desktop.
def _dlms_parse_startup_options(argv=None, environ=None, desktop_available=None, *, allow_help=False):
    """Resolve bind and browser options while keeping those choices independent."""
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    # Unlike ignored legacy launcher options, an explicit migration command
    # must stand alone. It never starts a normal browser or server.
    if allow_help and any(arg in {"-h", "--help"} for arg in args):
        return None
    if any(arg.partition("=")[0] == "--upgrade-history-offline" for arg in args):
        if args != ["--upgrade-history-offline"]:
            raise ValueError("--upgrade-history-offline must be used alone, after stopping every old DLMS/WSGI worker.")
        return {"upgrade_history_offline": True}
    host = DLMS_SERVER_HOST
    force_browser = False
    disable_browser = False

    index = 0
    while index < len(args):
        arg = args[index]
        if allow_help and arg in {"-h", "--help"}:
            return None
        if arg == "--browser":
            force_browser = True
        elif arg == "--no-browser":
            disable_browser = True
        elif arg == "--host":
            index += 1
            if index >= len(args) or args[index].startswith("-"):
                raise ValueError("--host requires an IP address or hostname.")
            host = _dlms_validate_server_host(args[index])
        elif arg.startswith("--host="):
            host = _dlms_validate_server_host(arg.split("=", 1)[1])
        elif arg.partition("=")[0] == "--port":
            raise ValueError("--port is not supported by Original; it listens on port 9001.")
        elif "=" in arg and arg.partition("=")[0] in {"--browser", "--no-browser", "--help", "-h"}:
            raise ValueError(f"{arg.partition('=')[0]} does not take a value.")
        elif arg.partition("=")[0] == "--no_browser":
            raise ValueError("Use --no-browser to disable automatic browser launch.")
        index += 1

    env_no_browser = str(env.get("DLMS_NO_BROWSER") or "").strip().lower()
    disable_browser = disable_browser or env_no_browser in {"1", "true", "yes", "on"}
    if desktop_available is None:
        desktop_available = _dlms_desktop_browser_available()
    open_browser = not disable_browser and (force_browser or bool(desktop_available))

    return {
        "host": host,
        "force_browser": force_browser,
        "disable_browser": disable_browser,
        "open_browser": open_browser,
    }


def _dlms_detect_lan_ip():
    """Best-effort LAN address discovery for the console access summary."""
    try:
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # UDP connect does not transmit application data; it asks the OS
            # which local interface it would use for an external destination.
            sock.connect(("8.8.8.8", 80))
            candidate = sock.getsockname()[0]
        finally:
            sock.close()
        if candidate and not candidate.startswith("127."):
            return candidate
    except Exception:
        pass
    try:
        import socket
        candidate = socket.gethostbyname(socket.gethostname())
        if candidate and not candidate.startswith("127."):
            return candidate
    except Exception:
        pass
    return None


def _dlms_desktop_browser_available():
    """Return True when this looks like an interactive desktop session."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    if sys.platform == "win32" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _dlms_url_host(host):
    """Format an IPv6 bind address for use in a displayed HTTP URL."""
    host = str(host or "")
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


# Wildcard binds describe where to listen, not a destination the user should navigate to.
def _dlms_browser_host(bind_host):
    """Choose an address the local browser can use for the selected bind."""
    if bind_host in {"0.0.0.0", "::"}:
        return "127.0.0.1"
    return bind_host
