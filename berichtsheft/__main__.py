"""
Start the local Berichtsheft server and open it in the browser.

    python -m berichtsheft [--port 8765] [--no-browser] [--file PATH]
"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import threading
import urllib.request
import webbrowser

from werkzeug.serving import make_server

from berichtsheft import __version__
from berichtsheft.app import APP_ID, create_app
from berichtsheft.config import Config

DEFAULT_PORT = 8765


def _running_instance(host: str, port: int) -> bool:
    """Check whether this app is already running on the given port."""
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/ping", timeout=1.5) as resp:
            return json.load(resp).get("app") == APP_ID
    except Exception:
        return False


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="berichtsheft", description="bApp Berichtsheft (lokal)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Port (Standard: {DEFAULT_PORT})")
    parser.add_argument("--host", default="127.0.0.1", help="Adresse (Standard: 127.0.0.1, nur lokal)")
    parser.add_argument("--no-browser", action="store_true", help="Browser nicht automatisch öffnen")
    parser.add_argument("--file", help="Diese Berichtsheft-Datei öffnen")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)

    host, port = args.host, args.port
    if _running_instance(host, port) and not args.file:
        print(f"Die Anwendung läuft bereits: http://{host}:{port}/")
        if not args.no_browser:
            webbrowser.open(f"http://{host}:{port}/")
        return 0
    if not _port_free(host, port):
        for candidate in range(port + 1, port + 50):
            if _port_free(host, candidate):
                port = candidate
                break
        else:
            print("Kein freier Port gefunden.", file=sys.stderr)
            return 1

    config = Config()
    if args.file:
        config.set_data_file(args.file)

    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if host not in ("127.0.0.1", "localhost", "::1"):
        allowed_hosts = None  # explicitly exposed: accept any host header
    app = create_app(config, allowed_hosts=allowed_hosts)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    server = make_server(host, port, app, threaded=True)
    app.config["STATE"].shutdown_callback = server.shutdown

    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    print(f"bApp Berichtsheft {__version__} läuft unter {url}")
    print("Zum Beenden dieses Fenster schließen, Strg+C drücken oder in der App auf 'Beenden' klicken.")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    print("Beendet.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
