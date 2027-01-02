import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.server import (
    _extract_origin,
    open_in_bim_scope,
    serve_pointcloud,
    stop_pointcloud_server,
)


def raw_http_get(port: int, path: str, headers: dict[str, str] | None = None):
    headers = headers or {}
    lines = [f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", "Connection: close"]
    for k, v in headers.items():
        lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(raw_req)
        chunks = []
        while True:
            buf = s.recv(4096)
            if not buf:
                break
            chunks.append(buf)
    raw = b"".join(chunks)
    head, body = raw.split(b"\r\n\r\n", 1)
    head_lines = head.decode("iso-8859-1").split("\r\n")
    status = int(head_lines[0].split()[1])
    hdrs = {}
    for hl in head_lines[1:]:
        k, v = hl.split(":", 1)
        hdrs[k.strip().lower()] = v.strip()
    return status, hdrs, body


class ServerTests(unittest.TestCase):
    def tearDown(self):
        stop_pointcloud_server()

    def test_range_exact_bytes_clean_416_and_access_controls(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            payload = bytes(range(100))
            (root / "metadata.json").write_text('{"version":"2.0"}', encoding="utf-8")
            (root / "octree.bin").write_bytes(payload)
            (root / "log.txt").write_text("ok", encoding="utf-8")
            (root / "secret.txt").write_text("secret", encoding="utf-8")

            _, port = serve_pointcloud(root, preferred_port=0)

            st, hdrs, body = raw_http_get(
                port,
                "/octree.bin",
                {"Origin": "https://wwbim.github.io", "Range": "bytes=10-25"},
            )
            self.assertEqual(st, 206)
            self.assertEqual(hdrs["content-range"], "bytes 10-25/100")
            self.assertEqual(hdrs["content-length"], "16")
            self.assertEqual(hdrs["access-control-allow-origin"], "https://wwbim.github.io")
            self.assertEqual(hdrs["access-control-allow-private-network"], "true")
            self.assertNotIn("authorization", hdrs.get("access-control-allow-headers", "").lower())
            self.assertEqual(len(body), 16)
            self.assertEqual(body, payload[10:26])

            # Clamped end
            st, hdrs, body = raw_http_get(port, "/octree.bin", {"Range": "bytes=80-9999"})
            self.assertEqual(st, 206)
            self.assertEqual(hdrs["content-range"], "bytes 80-99/100")
            self.assertEqual(body, payload[80:])

            # Suffix range
            st, hdrs, body = raw_http_get(port, "/octree.bin", {"Range": "bytes=-10"})
            self.assertEqual(st, 206)
            self.assertEqual(hdrs["content-range"], "bytes 90-99/100")
            self.assertEqual(body, payload[90:])

            # Clean single-header 416
            st, hdrs, body = raw_http_get(port, "/octree.bin", {"Range": "bytes=200-300"})
            self.assertEqual(st, 416)
            self.assertEqual(hdrs["content-range"], "bytes */100")
            self.assertEqual(hdrs["content-length"], "0")
            self.assertEqual(body, b"")

            # Disallowed origin gets no ACAO or PNA header
            st, hdrs, _ = raw_http_get(port, "/metadata.json", {"Origin": "https://evil.example"})
            self.assertEqual(st, 200)
            self.assertNotIn("access-control-allow-origin", hdrs)
            self.assertNotIn("access-control-allow-private-network", hdrs)

            # Directory listing & non-allowlisted files blocked
            self.assertEqual(raw_http_get(port, "/")[0], 403)
            self.assertEqual(raw_http_get(port, "/secret.txt")[0], 404)
            self.assertEqual(raw_http_get(port, "/../secret.txt")[0], 404)

    def test_serve_single_copc_file_with_range_and_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            payload = bytes(range(128))
            copc = root / "scan.copc.laz"
            sibling = root / "other.las"
            copc.write_bytes(payload)
            sibling.write_bytes(b"SECRET")

            entry_url, port = serve_pointcloud(copc, preferred_port=0)
            self.assertTrue(entry_url.endswith("/scan.copc.laz"))

            st, hdrs, body = raw_http_get(
                port,
                "/scan.copc.laz",
                {"Origin": "https://wwbim.github.io", "Range": "bytes=16-47"},
            )
            self.assertEqual(st, 206)
            self.assertEqual(hdrs["content-type"], "application/octet-stream")
            self.assertEqual(hdrs["content-range"], "bytes 16-47/128")
            self.assertEqual(hdrs["access-control-allow-origin"], "https://wwbim.github.io")
            self.assertEqual(hdrs["access-control-allow-private-network"], "true")
            self.assertEqual(body, payload[16:48])

            # Sibling file in the same directory MUST remain blocked (404)
            self.assertEqual(raw_http_get(port, "/other.las")[0], 404)
            self.assertEqual(raw_http_get(port, "/")[0], 403)

    def test_url_scheme_and_metadata_validation(self):
        with self.assertRaises(ValueError):
            _extract_origin("file:///C:/Windows/win.ini")
        self.assertEqual(_extract_origin("https://wwbim.github.io/BIM-Scope/"), "https://wwbim.github.io")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(FileNotFoundError):
                serve_pointcloud(root, preferred_port=0)

            (root / "metadata.json").write_text('{"version":"2.0"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                open_in_bim_scope(root, viewer_base_url="javascript:alert(1)", auto_open_browser=False)

            with patch("src.core.server.webbrowser.open", return_value=False):
                with self.assertRaises(RuntimeError):
                    open_in_bim_scope(root, preferred_port=0, auto_open_browser=True)


if __name__ == "__main__":
    unittest.main()
