"""
Automated GitHub Release Publisher for Las2Web.
Reads GitHub token from GH_TOKEN/GITHUB_TOKEN or Windows Credential Manager,
creates or updates GitHub Release, and safely replaces Deliverables/Las2Web_win64.zip
along with its SHA-256 checksum sidecar.
"""

import argparse
import ctypes
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path

API_TIMEOUT_SECONDS = 60
UPLOAD_TIMEOUT_SECONDS = 300
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
TAG_PATTERN = re.compile(r"^v[0-9A-Za-z._-]+$")
ASSET_NAME = "Las2Web_win64.zip"
TEMP_ASSET_NAME = "Las2Web_win64.zip.new"
CHECKSUM_ASSET_NAME = "Las2Web_win64.zip.sha256"


class CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_byte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def decode_credential_blob(blob: bytes) -> str:
    """Decode GCM credential blob preferring UTF-8 to avoid garbling even-length ASCII tokens."""
    if not blob:
        return ""
    if b"\x00" not in blob:
        try:
            return blob.decode("utf-8").strip()
        except UnicodeDecodeError:
            pass
    try:
        return blob.decode("utf-16-le").strip()
    except UnicodeDecodeError:
        return blob.decode("utf-8", errors="ignore").strip()


def get_github_token() -> str:
    """Get GitHub token from environment or Windows Credential Manager."""
    for env_key in ("GH_TOKEN", "GITHUB_TOKEN"):
        token = os.environ.get(env_key, "").strip()
        if token:
            return token

    if sys.platform != "win32":
        raise RuntimeError("Set GH_TOKEN or GITHUB_TOKEN environment variable on non-Windows hosts.")

    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(CREDENTIAL)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None

    pcred = ctypes.POINTER(CREDENTIAL)()
    res = advapi32.CredReadW("git:https://github.com", 1, 0, ctypes.byref(pcred))
    if not res:
        raise RuntimeError("Could not read GitHub credential from Windows Credential Manager")

    try:
        cred = pcred.contents
        blob = bytes(ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize))
        token = decode_credential_blob(blob)
    finally:
        advapi32.CredFree(pcred)

    if not token:
        raise RuntimeError("GitHub credential token is empty.")
    return token


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file using streaming reads."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(64 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def validate_inputs(tag: str, repo: str) -> None:
    if not REPO_PATTERN.fullmatch(repo):
        raise ValueError(f"Invalid repository identifier (expected owner/name): {repo}")
    if not TAG_PATTERN.fullmatch(tag):
        raise ValueError(f"Invalid release tag format (expected v*): {tag}")


def _upload_file_asset(upload_base: str, name: str, file_path: Path, content_type: str, token: str) -> dict:
    size = file_path.stat().st_size
    upload_url = f"{upload_base}?name={name}"
    up_headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Las2Web-Publisher",
        "Content-Type": content_type,
        "Content-Length": str(size),
    }
    with open(file_path, "rb") as f:
        up_req = urllib.request.Request(upload_url, data=f, headers=up_headers, method="POST")
        with urllib.request.urlopen(up_req, timeout=UPLOAD_TIMEOUT_SECONDS) as resp:
            if resp.status not in (200, 201):
                raise RuntimeError(f"Unexpected upload status {resp.status} for {name}")
            return json.loads(resp.read().decode("utf-8"))


def _upload_bytes_asset(upload_base: str, name: str, payload: bytes, content_type: str, token: str) -> dict:
    upload_url = f"{upload_base}?name={name}"
    up_headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Las2Web-Publisher",
        "Content-Type": content_type,
        "Content-Length": str(len(payload)),
    }
    up_req = urllib.request.Request(upload_url, data=payload, headers=up_headers, method="POST")
    with urllib.request.urlopen(up_req, timeout=API_TIMEOUT_SECONDS) as resp:
        if resp.status not in (200, 201):
            raise RuntimeError(f"Unexpected upload status {resp.status} for {name}")
        return json.loads(resp.read().decode("utf-8"))


def _rename_asset(asset_url: str, new_name: str, headers: dict[str, str]) -> dict:
    payload = json.dumps({"name": new_name}).encode("utf-8")
    req = urllib.request.Request(
        asset_url,
        data=payload,
        headers={**headers, "Content-Type": "application/json"},
        method="PATCH",
    )
    with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _delete_asset(asset_url: str, headers: dict[str, str]) -> None:
    del_req = urllib.request.Request(asset_url, headers=headers, method="DELETE")
    with urllib.request.urlopen(del_req, timeout=API_TIMEOUT_SECONDS):
        pass


def publish_release(tag: str = "v2.0.0", repo: str = "wwbim/Las2Web", dry_run: bool = False):
    validate_inputs(tag, repo)

    base_dir = Path(__file__).resolve().parent.parent
    zip_path = base_dir / "Deliverables" / ASSET_NAME

    if not zip_path.is_file():
        print(f"Error: Release asset not found at {zip_path}", file=sys.stderr)
        sys.exit(1)

    zip_size = zip_path.stat().st_size
    zip_size_mb = zip_size / (1024 * 1024)
    sha256_hex = compute_sha256(zip_path)
    checksum_content = f"{sha256_hex}  {ASSET_NAME}\n".encode("utf-8")

    print(f"Repository:   {repo}")
    print(f"Release tag:  {tag}")
    print(f"Target asset: {zip_path.name} ({zip_size_mb:.2f} MB, {zip_size} bytes)")
    print(f"SHA-256:      {sha256_hex}")

    if dry_run:
        print("[DRY-RUN] Validation complete. No GitHub API requests were sent.")
        return

    token = get_github_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "Las2Web-Publisher",
        "Accept": "application/vnd.github+json",
    }

    # 1. Check or create release
    rel_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    rel_data = None
    try:
        req = urllib.request.Request(rel_url, headers=headers)
        with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as resp:
            rel_data = json.loads(resp.read().decode("utf-8"))
            print(f"Found existing release (ID: {rel_data['id']})")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            print("Release not found. Creating release...")
        else:
            raise

    if not rel_data:
        body_text = (
            "## Las2Web v2.0.0 - Dual-Format Point Cloud Converter (COPC 1.0 + Potree 2.x)\n\n"
            "### What's New in v2.0.0\n"
            "- **COPC 1.0 Default Export (`.copc.laz`)**: Generates spec-compliant cloud-native LAS 1.4 Format 6/7/8 `.copc.laz` files with variable LAZ chunks and paged hierarchy EVLRs (verified with BIM-Scope & QGIS).\n"
            "- **Dual-Format Single-Pass Export (`Both`)**: Read disk once and sort once to output both `.copc.laz` and Potree 2.x (`metadata.json`, `octree.bin`, `hierarchy.bin`).\n"
            "- **Native C++20 + CUDA Engine (`Las2WebCudaConverter.exe`)**: Dynamically accelerates on any NVIDIA GPU (Ampere / Ada / Hopper / Blackwell RTX PRO) with a bit-exact multi-threaded CPU Morton fallback.\n"
            "- **16-Thread Parallel `.laz` / `.copc.laz` Input**: Powered by statically linked `laz-perf 3.4.0` (Apache-2.0) with sequential streaming for cloud/virtual drives (Google Drive / OneDrive).\n"
            "- **Multi-File / Folder Drag-and-Drop**: Merge into a single octree or convert separately as a batch queue, with local NVMe `--chunkdir` isolation and zero-copy non-ASCII path handling.\n"
            "- **BIM-Scope Integration & Fluent 2 UI**: Built-in CORS / Private Network Access / HTTP `206 Range` server supports both Potree folders and single `.copc.laz` files; Fluent 2 Light/Dark bilingual GUI.\n"
            "- **Zero Client Dependency & Licensing**: Bundles VC++ 2015-2022 runtimes, `PotreeConverter 2.1.5`, `Las2WebCudaConverter.exe`, and full licenses (GPL-3.0, Apache-2.0, BSD-2-Clause, LGPL-2.1).\n\n"
            f"### SHA-256\n`{sha256_hex}  {ASSET_NAME}`\n"
        )
        payload = json.dumps({
            "tag_name": tag,
            "name": f"Las2Web {tag} - Standalone Portable (Win64)",
            "body": body_text,
            "draft": False,
            "prerelease": False,
        }).encode("utf-8")
        post_req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases",
            data=payload,
            headers={**headers, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(post_req, timeout=API_TIMEOUT_SECONDS) as resp:
            rel_data = json.loads(resp.read().decode("utf-8"))
            print(f"Created release (ID: {rel_data['id']})")

    upload_base = rel_data["upload_url"].split("{")[0]
    existing_assets = rel_data.get("assets", [])

    # 2. Clean any leftover staging asset name from an interrupted prior run
    for a in existing_assets:
        if a["name"] == TEMP_ASSET_NAME:
            print(f"Removing leftover staging asset {TEMP_ASSET_NAME}...")
            _delete_asset(a["url"], headers)

    # 3. Upload new ZIP under staging name BEFORE removing old production asset
    print(f"Uploading {zip_path.name} ({zip_size_mb:.2f} MB) as {TEMP_ASSET_NAME}...")
    new_asset = _upload_file_asset(upload_base, TEMP_ASSET_NAME, zip_path, "application/zip", token)
    if new_asset.get("size") != zip_size:
        raise RuntimeError(
            f"Uploaded asset size mismatch: local={zip_size}, remote={new_asset.get('size')}"
        )

    # 4. Remove old asset(s), then rename staging asset into place
    for a in existing_assets:
        if a["name"] == ASSET_NAME:
            print(f"Deleting older asset {a['name']}...")
            _delete_asset(a["url"], headers)

    final_asset = _rename_asset(new_asset["url"], ASSET_NAME, headers)

    # 5. Upload SHA-256 sidecar asset
    for a in existing_assets:
        if a["name"] == CHECKSUM_ASSET_NAME:
            _delete_asset(a["url"], headers)
    _upload_bytes_asset(upload_base, CHECKSUM_ASSET_NAME, checksum_content, "text/plain; charset=utf-8", token)

    print("Upload SUCCESS!")
    print("Download URL:", final_asset.get("browser_download_url"))
    print("Release URL: ", rel_data.get("html_url"))


def main():
    parser = argparse.ArgumentParser(description="Publish Las2Web portable package to GitHub Releases.")
    parser.add_argument("tag", nargs="?", default="v2.0.0", help="Release tag (e.g. v2.0.0)")
    parser.add_argument("--repo", default="wwbim/Las2Web", help="GitHub repository (owner/name)")
    parser.add_argument("--dry-run", action="store_true", help="Validate inputs and checksum without calling API")
    args = parser.parse_args()
    publish_release(tag=args.tag, repo=args.repo, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
