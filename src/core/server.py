"""
Lightweight local HTTP static server with full CORS and HTTP Range support.
Enables web viewers like BIM-Scope (https://wwbim.github.io/BIM-Scope/)
to stream Potree 2.x octree chunks or single-file COPC (.copc.laz) point clouds directly.
"""

import os
import re
import posixpath
import threading
import webbrowser
from pathlib import Path
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse

from .logging_utils import get_logger

DEFAULT_BIM_SCOPE_URL = "https://wwbim.github.io/BIM-Scope/"
ALLOWED_SERVE_FILES = frozenset({"metadata.json", "octree.bin", "hierarchy.bin", "log.txt"})
logger = get_logger("server")


def _extract_origin(url: str) -> str:
    """Validate an HTTP(S) viewer URL and return its normalized origin."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid viewer URL (expected http or https with host): {url}")
    return f"{parsed.scheme}://{parsed.netloc}"


class CORSAndRangeRequestHandler(SimpleHTTPRequestHandler):
    """
    HTTP Request Handler with:
    1. Origin-restricted CORS + Private Network Access headers (defaulting to BIM-Scope origin).
    2. HTTP Byte Range support (mandatory for potree-core and copc.js chunk streaming).
    3. Strict file allowlist with directory listing disabled.
    """

    allowed_origins: frozenset[str] = frozenset({_extract_origin(DEFAULT_BIM_SCOPE_URL)})
    allowed_files: frozenset[str] = ALLOWED_SERVE_FILES

    def _get_allowed_origin(self) -> str | None:
        origin = self.headers.get("Origin")
        if origin and origin in self.allowed_origins:
            return origin
        return None

    def guess_type(self, path):
        if str(path).lower().endswith(".laz"):
            return "application/octet-stream"
        return super().guess_type(path)

    def end_headers(self):
        # Restricted CORS headers (only echo allowed origins)
        allowed_origin = self._get_allowed_origin()
        if allowed_origin:
            self.send_header("Access-Control-Allow-Origin", allowed_origin)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Range, Origin, Content-Type, Accept, X-Requested-With",
        )
        self.send_header(
            "Access-Control-Expose-Headers",
            "Content-Range, Content-Length, Accept-Ranges, Content-Type",
        )
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        super().end_headers()

    def do_OPTIONS(self):
        """Respond to preflight CORS check."""
        self.send_response(HTTPStatus.NO_CONTENT)
        self.end_headers()

    def send_head(self):
        """Custom send_head adding strict file allowlist and HTTP 206 Range support."""
        self._remaining_bytes: int | None = None
        req_path = unquote(urlparse(self.path).path)
        norm_path = posixpath.normpath(req_path)
        rel_name = norm_path.lstrip("/")

        if not rel_name or norm_path.endswith("/"):
            self.send_error(HTTPStatus.FORBIDDEN, "Directory listing disabled")
            return None

        if "/" in rel_name or rel_name not in self.allowed_files:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None

        path = self.translate_path(f"/{rel_name}")
        f = None
        if os.path.isdir(path):
            self.send_error(HTTPStatus.FORBIDDEN, "Directory listing disabled")
            return None

        try:
            f = open(path, "rb")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None

        try:
            fs = os.fstat(f.fileno())
            total_size = fs[6]

            # Check for 'Range' header
            range_header = self.headers.get("Range")
            if range_header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
                if match:
                    start_str, end_str = match.groups()
                    invalid_range = False
                    if start_str == "" and end_str == "":
                        invalid_range = True
                    elif start_str == "":
                        # Suffix byte range: bytes=-N
                        suffix = int(end_str)
                        if suffix <= 0 or total_size == 0:
                            invalid_range = True
                        else:
                            start = max(0, total_size - suffix)
                            end = total_size - 1
                    else:
                        start = int(start_str)
                        end = int(end_str) if end_str else total_size - 1
                        if total_size == 0 or start >= total_size or start > end:
                            invalid_range = True
                        elif end >= total_size:
                            # RFC 9110: clamp end to last byte position
                            end = total_size - 1

                    if invalid_range:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        f.close()
                        return None

                    length = end - start + 1
                    f.seek(start)
                    self._remaining_bytes = length

                    self.send_response(HTTPStatus.PARTIAL_CONTENT)
                    self.send_header("Content-Type", self.guess_type(path))
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    return f

            # Regular full-file response
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", self.guess_type(path))
            self.send_header("Content-Length", str(total_size))
            self.end_headers()
            return f
        except Exception:
            if f:
                f.close()
            raise

    def copyfile(self, source, outputfile):
        """Copy exactly _remaining_bytes for 206 responses; otherwise copy full stream."""
        remaining = getattr(self, "_remaining_bytes", None)
        if remaining is None:
            return super().copyfile(source, outputfile)

        self._remaining_bytes = None
        chunk_size = 64 * 1024
        while remaining > 0:
            buf = source.read(min(chunk_size, remaining))
            if not buf:
                break
            outputfile.write(buf)
            remaining -= len(buf)

    def log_message(self, format, *args):
        """Log only non-2xx HTTP responses and errors to avoid spamming normal chunk traffic."""
        status_code = None
        if len(args) >= 2:
            try:
                status_code = int(args[1])
            except (TypeError, ValueError):
                status_code = None
        if status_code is None or status_code >= 400:
            origin = self.headers.get("Origin", "-") if getattr(self, "headers", None) else "-"
            logger.warning("HTTP %s origin=%s - %s", self.client_address[0], origin, format % args)


class LocalPointcloudServer:
    """Thread-safe background server serving a Potree directory or a single COPC file."""

    def __init__(
        self,
        root_dir: Path | str,
        port: int = 0,
        allowed_origins: frozenset[str] | set[str] | None = None,
        allowed_files: frozenset[str] | set[str] | None = None,
    ):
        self.root_dir = Path(root_dir).resolve()
        self.port = port
        self.allowed_origins = (
            frozenset(allowed_origins)
            if allowed_origins is not None
            else frozenset({_extract_origin(DEFAULT_BIM_SCOPE_URL)})
        )
        self.allowed_files = (
            frozenset(allowed_files) if allowed_files is not None else ALLOWED_SERVE_FILES
        )
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.actual_port: int = 0

    def start(self) -> int:
        """Start the server in a daemon thread. Returns bound port."""
        if self.server:
            return self.actual_port

        origins = self.allowed_origins
        files = self.allowed_files

        class _BoundHandler(CORSAndRangeRequestHandler):
            allowed_origins = origins
            allowed_files = files

        def handler(*args, **kwargs):
            return _BoundHandler(*args, directory=str(self.root_dir), **kwargs)

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), handler)
        self.actual_port = self.server.server_port

        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self.actual_port

    def stop(self):
        """Shutdown the server and join its background thread."""
        srv = self.server
        thr = self.thread
        self.server = None
        self.thread = None
        if srv:
            srv.shutdown()
            srv.server_close()
        if thr and thr.is_alive():
            thr.join(timeout=2)


_global_server: LocalPointcloudServer | None = None
_server_lock = threading.Lock()


def stop_pointcloud_server() -> None:
    """Stop the shared local point cloud HTTP server if running."""
    global _global_server
    with _server_lock:
        srv = _global_server
        _global_server = None
    if srv:
        srv.stop()


def serve_pointcloud(
    target_path: Path | str,
    preferred_port: int = 9005,
    allowed_origins: frozenset[str] | set[str] | None = None,
) -> tuple[str, int]:
    """
    Ensure a Potree 2.x folder or single .copc.laz file is served via HTTP with CORS & Range support.
    Returns (pointcloud_entry_url, port).
    """
    global _global_server
    path = Path(target_path).resolve()

    if path.is_file() and path.name.lower().endswith(".copc.laz"):
        serve_dir = path.parent
        allowed_files = frozenset({path.name})
        entry_rel = quote(path.name, safe="")
    else:
        serve_dir = path.parent if path.is_file() else path
        if not (serve_dir / "metadata.json").is_file():
            raise FileNotFoundError(f"Point cloud metadata.json not found in: {serve_dir}")
        allowed_files = ALLOWED_SERVE_FILES
        entry_rel = "metadata.json"

    origins = (
        frozenset(allowed_origins)
        if allowed_origins is not None
        else frozenset({_extract_origin(DEFAULT_BIM_SCOPE_URL)})
    )

    with _server_lock:
        if (
            _global_server
            and _global_server.root_dir == serve_dir
            and _global_server.server
            and _global_server.allowed_origins == origins
            and _global_server.allowed_files == allowed_files
        ):
            port = _global_server.actual_port
        else:
            if _global_server:
                _global_server.stop()
            _global_server = LocalPointcloudServer(
                serve_dir,
                port=preferred_port,
                allowed_origins=origins,
                allowed_files=allowed_files,
            )
            try:
                port = _global_server.start()
            except OSError:
                logger.warning("Preferred port %s unavailable; falling back to ephemeral port.", preferred_port)
                _global_server = LocalPointcloudServer(
                    serve_dir,
                    port=0,
                    allowed_origins=origins,
                    allowed_files=allowed_files,
                )
                port = _global_server.start()
            logger.info(
                "Serving point cloud %s (files=%s) on 127.0.0.1:%s (origins=%s)",
                serve_dir,
                sorted(allowed_files),
                port,
                sorted(origins),
            )

    entry_url = f"http://127.0.0.1:{port}/{entry_rel}"
    return entry_url, port


def open_in_bim_scope(
    target_path: Path | str,
    viewer_base_url: str = DEFAULT_BIM_SCOPE_URL,
    preferred_port: int = 9005,
    auto_open_browser: bool = True,
) -> str:
    """
    Start local CORS/Range server for the converted Potree folder or COPC file and open in BIM-Scope.
    Returns the target browser URL.
    """
    viewer_origin = _extract_origin(viewer_base_url)
    entry_url, _ = serve_pointcloud(
        target_path,
        preferred_port=preferred_port,
        allowed_origins={viewer_origin},
    )
    encoded_param = quote(entry_url, safe="")
    target_url = f"{viewer_base_url.rstrip('/')}/?pointcloud={encoded_param}"

    if auto_open_browser:
        opened = webbrowser.open(target_url)
        if not opened:
            raise RuntimeError(f"Failed to launch default web browser for URL: {target_url}")

    return target_url
