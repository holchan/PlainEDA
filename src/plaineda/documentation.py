"""Serve the bundled manual from a checkout or installed distribution."""

from __future__ import annotations

import contextlib
import errno
import functools
import http.server
import os
import socket
import socketserver
import webbrowser
from pathlib import Path


class LocalServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    """Serve concurrent local documentation requests."""

    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        """Reserve the listening address so Windows cannot share an active port."""
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def manual_path(checkout: Path | None = None, explicit: Path | None = None) -> Path:
    """Locate a built manual without depending on the caller's working directory."""
    site = explicit or (checkout / "docs/site" if checkout else Path(__file__).parent / "_manual")
    site = site.resolve()
    if not (site / "index.html").is_file():
        raise ValueError(
            "The HTML manual is missing. In a source checkout, run "
            "'npm ci --prefix tools' and 'python tools/repo.py docs', "
            "or use a distribution containing the built manual."
        )
    return site


def _create_server(site: Path, port: int) -> LocalServer:
    """Bind an available loopback port without disturbing an existing listener."""
    if not 0 <= port <= 65535:
        raise ValueError("Port must be between 0 and 65535.")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(site))
    try:
        return LocalServer(("127.0.0.1", port), handler)
    except OSError as exc:
        # Windows also reports WSAEACCES for ports reserved by another listener.
        if exc.errno != errno.EADDRINUSE and not (
            os.name == "nt" and getattr(exc, "winerror", None) == 10013
        ):
            raise
        return LocalServer(("127.0.0.1", 0), handler)


def serve_manual(site: Path, port: int = 8765, open_browser: bool = True) -> None:
    """Serve only the manual on loopback; preserve occupied ports."""
    server = _create_server(site, port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"PlainEDA documentation: {url}\nPress Ctrl+C to stop.", flush=True)
    if open_browser:
        webbrowser.open(url)
    with server, contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
