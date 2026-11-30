#!/usr/bin/env python3
"""Pack, verify, fetch, and publish runtime DDS asset bundles via GitHub Releases.

Uses only the Python standard library so open-source contributors can fetch runtime
mod graphics immediately after `git clone` without extra dependencies.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import ssl
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST_PATH = REPO_ROOT / "data" / "runtime_assets_manifest.json"
DEFAULT_OUT_DIR = REPO_ROOT / "build" / "release_assets"
DEFAULT_GITHUB_REPO = "HLJSXK/eu5-great-projects"
GITHUB_TOKEN_ENV_VAR = "GITHUB_TOKEN"
DETERMINISTIC_ZIP_DATE = (2026, 1, 1, 0, 0, 0)
CHUNK_SIZE = 1024 * 1024

DEFAULT_PACK_SPECS: tuple[dict[str, str], ...] = (
    {
        "name": "wonder_art",
        "target_dir": "src/main_menu/gfx/interface/icons/towards_victory/wonders",
        "description": "Runtime DDS wonder illustrations and icons.",
    },
    {
        "name": "building_icons",
        "target_dir": "src/main_menu/gfx/interface/icons/buildings",
        "description": "Runtime DDS building icons for Great Projects modules.",
    },
)

_AUTH_RE = re.compile(r"(?i)(Bearer\s+|token\s+|access_token=)[^\s&\"']+")


class ToolError(RuntimeError):
    """Raised on manifest, download, verification, or publish failures."""


@dataclass(frozen=True)
class PackRecord:
    name: str
    target_dir: str
    release_tag: str
    asset_name: str
    url: str
    sha256: str
    archive_bytes: int
    file_count: int
    unpacked_bytes: int
    content_sha256: str
    description: str = ""

    def resolved_target_dir(self, repo_root: Path = REPO_ROOT) -> Path:
        rel = Path(self.target_dir)
        if not self.target_dir or rel.is_absolute() or ".." in rel.parts:
            raise ToolError(f"Invalid target_dir for pack '{self.name}': {self.target_dir!r}")
        return (repo_root / rel).resolve()


@dataclass(frozen=True)
class RuntimeAssetsManifest:
    version: int
    repo: str
    packs: dict[str, PackRecord]


@dataclass(frozen=True)
class PackStatus:
    pack: PackRecord
    state: str  # "synced" | "missing" | "outdated"
    local_file_count: int
    local_bytes: int
    local_content_sha256: str


def _read_windows_user_env(var_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg_key:
            value, _ = winreg.QueryValueEx(reg_key, var_name)
    except OSError:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def read_github_token(
    *,
    env: Mapping[str, str] | None = None,
    registry_reader: Callable[[str], str | None] | None = None,
) -> str | None:
    mapping = os.environ if env is None else env
    raw = mapping.get(GITHUB_TOKEN_ENV_VAR)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    reader = _read_windows_user_env if registry_reader is None else registry_reader
    reg_val = reader(GITHUB_TOKEN_ENV_VAR)
    if isinstance(reg_val, str) and reg_val.strip():
        return reg_val.strip()
    return None


def redact_secret(message: Any, secret: str | None = None) -> str:
    text = _AUTH_RE.sub(r"\1<REDACTED>", str(message))
    if isinstance(secret, str) and secret.strip():
        cleaned = secret.strip()
        for variant in sorted(
            {cleaned, urllib.parse.quote(cleaned, safe=""), urllib.parse.quote_plus(cleaned)},
            key=len,
            reverse=True,
        ):
            if variant:
                text = text.replace(variant, "<REDACTED>")
    return text


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def compute_directory_digest(directory: Path) -> tuple[int, int, str]:
    """Return `(file_count, total_bytes, deterministic_content_sha256)`."""
    if not directory.exists():
        return 0, 0, ""
    files = sorted(p for p in directory.rglob("*") if p.is_file())
    if not files:
        return 0, 0, ""
    manifest_hash = hashlib.sha256()
    total_bytes = 0
    for path in files:
        rel = path.relative_to(directory).as_posix()
        size = path.stat().st_size
        total_bytes += size
        file_hash = sha256_file(path)
        manifest_hash.update(f"{rel}\0{size}\0{file_hash}\n".encode("utf-8"))
    return len(files), total_bytes, manifest_hash.hexdigest()


def load_manifest(manifest_path: Path = DEFAULT_MANIFEST_PATH) -> RuntimeAssetsManifest:
    if not manifest_path.exists():
        raise ToolError(f"Missing runtime assets manifest: {manifest_path}")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError(f"Failed to read manifest {manifest_path}: {exc}") from None

    if not isinstance(raw, dict):
        raise ToolError(f"Manifest {manifest_path} must be a JSON object.")

    repo = str(raw.get("repo") or DEFAULT_GITHUB_REPO).strip()
    raw_packs = raw.get("packs")
    if not isinstance(raw_packs, dict) or not raw_packs:
        raise ToolError("Manifest must contain a non-empty 'packs' object.")

    packs: dict[str, PackRecord] = {}
    for name, entry in raw_packs.items():
        if not isinstance(entry, dict):
            raise ToolError(f"Pack '{name}' must be a JSON object.")
        packs[name] = PackRecord(
            name=name,
            target_dir=str(entry.get("target_dir") or "").strip(),
            release_tag=str(entry.get("release_tag") or "").strip(),
            asset_name=str(entry.get("asset_name") or "").strip(),
            url=str(entry.get("url") or "").strip(),
            sha256=str(entry.get("sha256") or "").strip().lower(),
            archive_bytes=int(entry.get("archive_bytes") or 0),
            file_count=int(entry.get("file_count") or 0),
            unpacked_bytes=int(entry.get("unpacked_bytes") or 0),
            content_sha256=str(entry.get("content_sha256") or "").strip().lower(),
            description=str(entry.get("description") or "").strip(),
        )

    return RuntimeAssetsManifest(
        version=int(raw.get("version") or 1),
        repo=repo,
        packs=packs,
    )


def save_manifest(manifest: RuntimeAssetsManifest, manifest_path: Path = DEFAULT_MANIFEST_PATH) -> None:
    payload = {
        "version": manifest.version,
        "repo": manifest.repo,
        "packs": {
            name: {
                "target_dir": pack.target_dir,
                "release_tag": pack.release_tag,
                "asset_name": pack.asset_name,
                "url": pack.url,
                "sha256": pack.sha256,
                "archive_bytes": pack.archive_bytes,
                "file_count": pack.file_count,
                "unpacked_bytes": pack.unpacked_bytes,
                "content_sha256": pack.content_sha256,
                "description": pack.description,
            }
            for name, pack in manifest.packs.items()
        },
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def select_packs(
    manifest: RuntimeAssetsManifest,
    requested: Sequence[str] | None = None,
) -> list[PackRecord]:
    if not requested:
        return list(manifest.packs.values())
    unknown = [name for name in requested if name not in manifest.packs]
    if unknown:
        valid = ", ".join(manifest.packs)
        raise ToolError(f"Unknown pack(s): {', '.join(unknown)}. Valid packs: {valid}")
    seen: set[str] = set()
    selected: list[PackRecord] = []
    for name in requested:
        if name not in seen:
            selected.append(manifest.packs[name])
            seen.add(name)
    return selected


def inspect_pack_status(pack: PackRecord, *, repo_root: Path = REPO_ROOT) -> PackStatus:
    target = pack.resolved_target_dir(repo_root)
    count, total_bytes, digest = compute_directory_digest(target)
    if count == 0:
        state = "missing"
    elif count == pack.file_count and digest == pack.content_sha256:
        state = "synced"
    else:
        state = "outdated"
    return PackStatus(
        pack=pack,
        state=state,
        local_file_count=count,
        local_bytes=total_bytes,
        local_content_sha256=digest,
    )


def verify_local_assets(
    manifest_path: Path = DEFAULT_MANIFEST_PATH,
    *,
    repo_root: Path = REPO_ROOT,
) -> list[PackStatus]:
    manifest = load_manifest(manifest_path)
    return [inspect_pack_status(pack, repo_root=repo_root) for pack in manifest.packs.values()]


def build_pack_archive(
    *,
    name: str,
    target_dir: str,
    release_tag: str,
    repo: str,
    out_dir: Path,
    description: str = "",
    repo_root: Path = REPO_ROOT,
) -> tuple[PackRecord, Path]:
    source_dir = (repo_root / Path(target_dir)).resolve()
    if not source_dir.is_dir():
        raise ToolError(f"Source asset directory does not exist for pack '{name}': {source_dir}")

    file_count, unpacked_bytes, content_sha256 = compute_directory_digest(source_dir)
    if file_count == 0:
        raise ToolError(f"Source asset directory is empty for pack '{name}': {source_dir}")

    slug = name.replace("_", "-")
    asset_name = f"great-projects-{slug}-{release_tag}.zip"
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = (out_dir / asset_name).resolve()

    files = sorted(p for p in source_dir.rglob("*") if p.is_file())
    with zipfile.ZipFile(archive_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in files:
            arcname = path.relative_to(source_dir).as_posix()
            info = zipfile.ZipInfo(filename=arcname, date_time=DETERMINISTIC_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())

    archive_sha256 = sha256_file(archive_path)
    archive_bytes = archive_path.stat().st_size
    url = f"https://github.com/{repo}/releases/download/{release_tag}/{asset_name}"
    record = PackRecord(
        name=name,
        target_dir=Path(target_dir).as_posix(),
        release_tag=release_tag,
        asset_name=asset_name,
        url=url,
        sha256=archive_sha256,
        archive_bytes=archive_bytes,
        file_count=file_count,
        unpacked_bytes=unpacked_bytes,
        content_sha256=content_sha256,
        description=description,
    )
    return record, archive_path


def _extract_archive_safely(archive_path: Path, target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    resolved_target = target_dir.resolve()
    extracted_paths: set[Path] = set()

    with zipfile.ZipFile(archive_path, mode="r") as zf:
        members = zf.infolist()
        for info in members:
            if info.is_dir():
                continue
            member_rel = Path(info.filename)
            if member_rel.is_absolute() or ".." in member_rel.parts:
                raise ToolError(f"Unsafe archive entry path: {info.filename!r}")
            dest = (resolved_target / member_rel).resolve()
            try:
                dest.relative_to(resolved_target)
            except ValueError:
                raise ToolError(f"Archive entry escapes target directory: {info.filename!r}") from None

        for info in members:
            if info.is_dir():
                continue
            dest = (resolved_target / Path(info.filename)).resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, mode="r") as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=CHUNK_SIZE)
            extracted_paths.add(dest)

    # Remove stale files no longer present in the archive.
    for existing in sorted(resolved_target.rglob("*"), reverse=True):
        if existing.is_file() and existing.resolve() not in extracted_paths:
            existing.unlink()
        elif existing.is_dir() and not any(existing.iterdir()):
            existing.rmdir()


def _default_ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _open_request(
    request: urllib.request.Request,
    *,
    timeout: float,
    opener: Callable[..., Any] | None = None,
) -> Any:
    if opener is not None:
        return opener(request, timeout=timeout)
    return urllib.request.urlopen(request, timeout=timeout, context=_default_ssl_context())


def _download_url(
    url: str,
    dest_path: Path,
    *,
    timeout: float = 120.0,
    opener: Callable[..., Any] | None = None,
) -> None:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "eu5-great-projects-runtime-assets/1.0"},
        method="GET",
    )
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _open_request(request, timeout=timeout, opener=opener) as response, dest_path.open("wb") as out:
            shutil.copyfileobj(response, out, length=CHUNK_SIZE)
    except urllib.error.HTTPError as exc:
        raise ToolError(f"HTTP {exc.code} downloading {url}: {exc.reason}") from None
    except urllib.error.URLError as exc:
        raise ToolError(f"Network error downloading {url}: {exc.reason}") from None
    except (OSError, TimeoutError) as exc:
        raise ToolError(f"Failed downloading {url}: {exc}") from None


def _resolve_local_source_dir(source_root: Path, pack: PackRecord) -> Path | None:
    rel_target = Path(pack.target_dir)
    # Support passing a repo root (`src/main_menu/gfx/...`), a packaged mod root (`main_menu/gfx/...`),
    # or the direct target folder itself.
    candidates = [source_root / rel_target]
    if rel_target.parts and rel_target.parts[0] == "src":
        candidates.append(source_root / Path(*rel_target.parts[1:]))
    candidates.append(source_root / rel_target.name)
    candidates.append(source_root)
    for candidate in candidates:
        if candidate.is_dir() and any(p.is_file() for p in candidate.rglob("*")):
            return candidate
    return None


def fetch_pack(
    pack: PackRecord,
    *,
    repo_root: Path = REPO_ROOT,
    force: bool = False,
    from_local: Path | None = None,
    cache_dir: Path | None = None,
    mirror_prefix: str = "",
    timeout: float = 120.0,
    opener: Callable[..., Any] | None = None,
) -> PackStatus:
    current = inspect_pack_status(pack, repo_root=repo_root)
    if current.state == "synced" and not force:
        print(f"[{pack.name}] already synced ({pack.file_count} files)", flush=True)
        return current

    target_dir = pack.resolved_target_dir(repo_root)
    if from_local is not None:
        source_dir = _resolve_local_source_dir(from_local.resolve(), pack)
        if source_dir is None:
            raise ToolError(
                f"Could not find pack '{pack.name}' assets under local directory: {from_local}"
            )
        if source_dir.resolve() != target_dir:
            if target_dir.exists():
                shutil.rmtree(target_dir)
            shutil.copytree(source_dir, target_dir)
        after = inspect_pack_status(pack, repo_root=repo_root)
        if after.state != "synced":
            raise ToolError(
                f"Local copy for '{pack.name}' does not match manifest digest "
                f"(files={after.local_file_count}/{pack.file_count})."
            )
        print(f"[{pack.name}] imported from {source_dir} ({after.local_file_count} files)", flush=True)
        return after

    download_url = f"{mirror_prefix.rstrip('/')}/{pack.url}" if mirror_prefix.strip() else pack.url
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        archive_path = cache_dir / pack.asset_name
        temp_cleanup = False
    else:
        tmp_dir = Path(tempfile.mkdtemp(prefix="gp_runtime_assets_"))
        archive_path = tmp_dir / pack.asset_name
        temp_cleanup = True

    try:
        need_download = force or not archive_path.is_file() or sha256_file(archive_path) != pack.sha256
        if need_download:
            print(
                f"[{pack.name}] downloading {pack.asset_name} ({_format_mb(pack.archive_bytes)})...",
                flush=True,
            )
            _download_url(download_url, archive_path, timeout=timeout, opener=opener)

        actual_sha = sha256_file(archive_path)
        if actual_sha != pack.sha256:
            if not temp_cleanup and archive_path.exists():
                archive_path.unlink()
            raise ToolError(
                f"SHA256 mismatch for {pack.asset_name}: expected {pack.sha256}, got {actual_sha}"
            )

        _extract_archive_safely(archive_path, target_dir)
    finally:
        if temp_cleanup and archive_path.parent.exists():
            shutil.rmtree(archive_path.parent, ignore_errors=True)

    after = inspect_pack_status(pack, repo_root=repo_root)
    if after.state != "synced":
        raise ToolError(
            f"Extracted pack '{pack.name}' failed content verification "
            f"(files={after.local_file_count}/{pack.file_count})."
        )
    print(f"[{pack.name}] fetched and verified ({after.local_file_count} files)", flush=True)
    return after


def _github_api_json(
    method: str,
    url: str,
    *,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 60.0,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "eu5-great-projects-runtime-assets/1.0",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _open_request(request, timeout=timeout, opener=opener) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            detail = str(exc.reason)
        raise ToolError(
            f"GitHub API {method} {url} failed with HTTP {exc.code}: {redact_secret(detail, token)}"
        ) from None
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
        raise ToolError(f"GitHub API request failed: {redact_secret(exc, token)}") from None


def publish_release_assets(
    manifest: RuntimeAssetsManifest,
    packs: Sequence[PackRecord],
    *,
    out_dir: Path = DEFAULT_OUT_DIR,
    token: str | None = None,
    timeout: float = 600.0,
    opener: Callable[..., Any] | None = None,
) -> list[str]:
    resolved_token = token if token is not None else read_github_token()
    if not resolved_token:
        raise ToolError(
            f"Missing {GITHUB_TOKEN_ENV_VAR} in process env or Windows HKCU\\Environment. "
            "Either set GITHUB_TOKEN or upload the zip files manually in GitHub Releases."
        )

    uploaded_urls: list[str] = []

    by_tag: dict[str, list[PackRecord]] = {}
    for pack in packs:
        by_tag.setdefault(pack.release_tag, []).append(pack)

    for tag, tag_packs in by_tag.items():
        release_url = f"https://api.github.com/repos/{manifest.repo}/releases/tags/{tag}"
        try:
            release = _github_api_json("GET", release_url, token=resolved_token, opener=opener)
        except ToolError as exc:
            if "HTTP 404" not in str(exc):
                raise
            release = _github_api_json(
                "POST",
                f"https://api.github.com/repos/{manifest.repo}/releases",
                token=resolved_token,
                payload={
                    "tag_name": tag,
                    "name": f"Runtime Assets ({tag})",
                    "body": "Versioned runtime DDS graphics bundles managed by `scripts/runtime_assets.py`.",
                    "draft": False,
                    "prerelease": False,
                },
                opener=opener,
            )

        upload_template = str(release.get("upload_url") or "")
        upload_base = upload_template.split("{", 1)[0]
        if not upload_base:
            raise ToolError(f"GitHub release '{tag}' response missing upload_url.")

        existing_assets = {
            str(item.get("name")): item.get("id")
            for item in (release.get("assets") or [])
            if isinstance(item, dict) and item.get("name")
        }

        for pack in tag_packs:
            archive_path = out_dir / pack.asset_name
            if not archive_path.is_file():
                raise ToolError(f"Missing packed archive to upload: {archive_path}. Run `pack` first.")
            if sha256_file(archive_path) != pack.sha256:
                raise ToolError(f"Archive {archive_path} SHA256 does not match manifest; re-run `pack`.")

            if pack.asset_name in existing_assets:
                asset_id = existing_assets[pack.asset_name]
                _github_api_json(
                    "DELETE",
                    f"https://api.github.com/repos/{manifest.repo}/releases/assets/{asset_id}",
                    token=resolved_token,
                    opener=opener,
                )

            upload_url = f"{upload_base}?name={urllib.parse.quote(pack.asset_name, safe='')}"
            print(
                f"[{pack.name}] uploading {pack.asset_name} ({_format_mb(pack.archive_bytes)}) to {tag}...",
                flush=True,
            )
            data = archive_path.read_bytes()
            request = urllib.request.Request(
                upload_url,
                data=data,
                headers={
                    "Authorization": f"Bearer {resolved_token}",
                    "Accept": "application/vnd.github+json",
                    "Content-Type": "application/zip",
                    "Content-Length": str(len(data)),
                    "User-Agent": "eu5-great-projects-runtime-assets/1.0",
                },
                method="POST",
            )
            try:
                with _open_request(request, timeout=timeout, opener=opener) as response:
                    body = json.loads(response.read().decode("utf-8"))
                    uploaded_urls.append(str(body.get("browser_download_url") or pack.url))
            except urllib.error.HTTPError as exc:
                raise ToolError(
                    f"Upload failed for {pack.asset_name} (HTTP {exc.code}): "
                    f"{redact_secret(exc.reason, resolved_token)}"
                ) from None
            except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
                raise ToolError(
                    f"Upload failed for {pack.asset_name}: {redact_secret(exc, resolved_token)}"
                ) from None

    return uploaded_urls


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Pack, verify, fetch, and publish Great Projects runtime DDS asset bundles."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST_PATH,
        help="Path to runtime assets manifest JSON.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    status_p = sub.add_parser("status", help="Show sync status of each runtime asset pack.")
    status_p.add_argument("--pack", action="append", dest="packs", help="Filter pack name(s).")

    verify_p = sub.add_parser("verify", help="Exit 0 only if all local runtime packs match manifest.")
    verify_p.add_argument("--pack", action="append", dest="packs", help="Filter pack name(s).")

    fetch_p = sub.add_parser("fetch", help="Download and verify missing/outdated runtime asset packs.")
    fetch_p.add_argument("--pack", action="append", dest="packs", help="Filter pack name(s).")
    fetch_p.add_argument("--force", action="store_true", help="Re-download and re-extract even if synced.")
    fetch_p.add_argument(
        "--from-local",
        "--from-workshop",
        dest="from_local",
        type=Path,
        default=None,
        help="Import assets from a local mod/Workshop directory instead of downloading.",
    )
    fetch_p.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Optional directory to retain downloaded zip files for reuse across worktrees.",
    )
    fetch_p.add_argument(
        "--mirror",
        default="",
        help="Optional URL prefix prepended to GitHub Release download URLs.",
    )

    pack_p = sub.add_parser("pack", help="Build deterministic zip archive(s) from local runtime assets.")
    pack_p.add_argument("--tag", required=True, help="Release tag (e.g. runtime-assets-20261130).")
    pack_p.add_argument("--pack", action="append", dest="packs", help="Only rebuild specific pack(s).")
    pack_p.add_argument("--repo", default=DEFAULT_GITHUB_REPO, help="GitHub owner/repo slug.")
    pack_p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for zip files.")
    pack_p.add_argument(
        "--write-manifest",
        action="store_true",
        help="Write updated hashes and URLs into the manifest JSON.",
    )

    pub_p = sub.add_parser("publish", help="Upload packed zips to GitHub Releases using GITHUB_TOKEN.")
    pub_p.add_argument("--pack", action="append", dest="packs", help="Only publish specific pack(s).")
    pub_p.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Directory containing packed zips.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            existing_manifest = load_manifest(args.manifest) if args.manifest.exists() else None
            repo = args.repo or (existing_manifest.repo if existing_manifest else DEFAULT_GITHUB_REPO)
            specs_by_name: dict[str, dict[str, str]] = {
                spec["name"]: dict(spec) for spec in DEFAULT_PACK_SPECS
            }
            if existing_manifest is not None:
                for name, rec in existing_manifest.packs.items():
                    specs_by_name.setdefault(
                        name,
                        {
                            "name": name,
                            "target_dir": rec.target_dir,
                            "description": rec.description,
                        },
                    )
            target_names = args.packs if args.packs else list(specs_by_name)
            unknown = [name for name in target_names if name not in specs_by_name]
            if unknown:
                raise ToolError(f"Unknown pack(s): {', '.join(unknown)}")

            updated_packs: dict[str, PackRecord] = (
                dict(existing_manifest.packs) if existing_manifest is not None else {}
            )
            built_archives: list[Path] = []
            for name in target_names:
                spec = specs_by_name[name]
                record, archive_path = build_pack_archive(
                    name=name,
                    target_dir=spec["target_dir"],
                    release_tag=args.tag,
                    repo=repo,
                    out_dir=args.out_dir,
                    description=spec.get("description", ""),
                )
                updated_packs[name] = record
                built_archives.append(archive_path)
                print(
                    f"[{name}] packed {record.file_count} files: "
                    f"{_format_mb(record.unpacked_bytes)} -> {_format_mb(record.archive_bytes)} "
                    f"({archive_path.name}, sha256={record.sha256[:12]}...)",
                    flush=True,
                )

            if args.write_manifest:
                save_manifest(
                    RuntimeAssetsManifest(version=1, repo=repo, packs=updated_packs),
                    args.manifest,
                )
                print(f"Updated manifest: {args.manifest}", flush=True)
            return 0

        manifest = load_manifest(args.manifest)
        selected = select_packs(manifest, getattr(args, "packs", None))

        if args.command in ("status", "verify"):
            statuses = [inspect_pack_status(pack) for pack in selected]
            for st in statuses:
                print(
                    f"[{st.pack.name:15s}] {st.state:8s} "
                    f"local={st.local_file_count:3d}/{st.pack.file_count:3d} files "
                    f"({_format_mb(st.local_bytes):>9s})  tag={st.pack.release_tag}"
                )
            if args.command == "verify" and any(st.state != "synced" for st in statuses):
                print(
                    "ERROR: Runtime assets are missing or outdated. Run:\n"
                    f"  {sys.executable} scripts/runtime_assets.py fetch",
                    file=sys.stderr,
                )
                return 2
            return 0

        if args.command == "fetch":
            for pack in selected:
                fetch_pack(
                    pack,
                    force=bool(args.force),
                    from_local=args.from_local,
                    cache_dir=args.cache_dir,
                    mirror_prefix=args.mirror,
                )
            return 0

        if args.command == "publish":
            urls = publish_release_assets(manifest, selected, out_dir=args.out_dir)
            for url in urls:
                print(f"Published: {url}")
            return 0

        raise ToolError(f"Unsupported command: {args.command}")
    except ToolError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
