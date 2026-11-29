#!/usr/bin/env python3
"""Synchronize maintainer-private binary assets with Tencent Cloud COS.

Credentials (`TENCENT_COS_SECRET_ID` and `TENCENT_COS_SECRET_KEY`) are read strictly
in memory from process environment variables with Windows `HKCU\\Environment` fallback.
Never pass secrets on the command line or store them in config files or Git.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import sys
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG_PATH = REPO_ROOT / "data" / "cos_assets.json"
DEFAULT_SECRET_ID_ENV = "TENCENT_COS_SECRET_ID"
DEFAULT_SECRET_KEY_ENV = "TENCENT_COS_SECRET_KEY"
UPLOAD_PART_SIZE_MB = 20
DOWNLOAD_PART_SIZE_MB = 20
DEFAULT_WORKERS = 4
DEFAULT_TIMEOUT = 60

_AUTH_PARAM_RE = re.compile(
    r"(?i)([?&](?:key|secret|secret_id|secret_key|sign|signature|token|q-ak|q-signature)=)[^&\s\"']+"
)
_AUTH_HEADER_RE = re.compile(
    r"(?i)(q-ak=|q-signature=|Authorization\s*:\s*)[^\s,;&\"']+"
)
_MD5_HEX_RE = re.compile(r"^[0-9a-f]{32}$")


class ToolError(RuntimeError):
    """Raised on configuration, credential, or COS transfer failures."""


@dataclass(frozen=True)
class ScopeSpec:
    name: str
    local_dir: Path
    remote_prefix: str
    default_sync: bool
    description: str


@dataclass(frozen=True)
class CosAssetsConfig:
    bucket: str
    region: str
    prefix: str
    secret_id_env: str
    secret_key_env: str
    scopes: dict[str, ScopeSpec]


@dataclass(frozen=True)
class RemoteObject:
    key: str
    rel_path: str
    size: int
    etag: str


@dataclass(frozen=True)
class ScopeDiff:
    scope: ScopeSpec
    to_upload: list[tuple[str, Path, str, int]]
    to_download: list[tuple[str, Path, RemoteObject]]
    modified: list[tuple[str, Path, RemoteObject, int]]
    synced_count: int
    synced_bytes: int


def _read_windows_user_env(var_name: str) -> str | None:
    """Read `HKCU\\Environment\\<var_name>` on Windows strictly in memory."""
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


def read_user_env(
    var_name: str,
    *,
    env: Mapping[str, str] | None = None,
    registry_reader: Callable[[str], str | None] | None = None,
) -> str | None:
    """Return an env variable from process env first, then Windows User registry."""
    mapping = os.environ if env is None else env
    raw_env = mapping.get(var_name)
    if isinstance(raw_env, str) and raw_env.strip():
        return raw_env.strip()

    reader = _read_windows_user_env if registry_reader is None else registry_reader
    reg_value = reader(var_name)
    if isinstance(reg_value, str) and reg_value.strip():
        return reg_value.strip()
    return None


def read_cos_credentials(
    *,
    secret_id_env: str = DEFAULT_SECRET_ID_ENV,
    secret_key_env: str = DEFAULT_SECRET_KEY_ENV,
    env: Mapping[str, str] | None = None,
    registry_reader: Callable[[str], str | None] | None = None,
) -> tuple[str | None, str | None]:
    """Read COS credentials in memory without logging or persisting them."""
    secret_id = read_user_env(secret_id_env, env=env, registry_reader=registry_reader)
    secret_key = read_user_env(secret_key_env, env=env, registry_reader=registry_reader)
    return secret_id, secret_key


def redact_secrets(message: Any, secrets: Sequence[str | None] = ()) -> str:
    """Scrub secret tokens and signed query/header fields from error/log text."""
    text = str(message)
    text = _AUTH_PARAM_RE.sub(r"\1<REDACTED>", text)
    text = _AUTH_HEADER_RE.sub(r"\1<REDACTED>", text)

    variants: set[str] = set()
    for secret in secrets:
        if isinstance(secret, str) and secret.strip():
            cleaned = secret.strip()
            variants.add(cleaned)
            variants.add(urllib.parse.quote(cleaned, safe=""))
            variants.add(urllib.parse.quote_plus(cleaned))

    for token in sorted(variants, key=len, reverse=True):
        if token:
            text = text.replace(token, "<REDACTED>")
    return text


def _normalize_prefix(value: str) -> str:
    return value.strip().strip("/")


def load_config(
    config_path: Path = DEFAULT_CONFIG_PATH,
    *,
    repo_root: Path = REPO_ROOT,
) -> CosAssetsConfig:
    if not config_path.exists():
        raise ToolError(f"Missing COS asset config: {config_path}")
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError(f"Failed to read COS asset config {config_path}: {exc}") from None

    if not isinstance(raw, dict):
        raise ToolError(f"COS asset config {config_path} must be a JSON object.")

    bucket = str(raw.get("bucket") or "").strip()
    region = str(raw.get("region") or "").strip()
    prefix = _normalize_prefix(str(raw.get("prefix") or ""))
    if not bucket or not region:
        raise ToolError("COS asset config must define non-empty 'bucket' and 'region'.")

    cred_vars = raw.get("credential_env_vars") or {}
    if not isinstance(cred_vars, dict):
        raise ToolError("'credential_env_vars' must be a JSON object.")
    secret_id_env = str(cred_vars.get("secret_id") or DEFAULT_SECRET_ID_ENV).strip()
    secret_key_env = str(cred_vars.get("secret_key") or DEFAULT_SECRET_KEY_ENV).strip()

    raw_scopes = raw.get("scopes")
    if not isinstance(raw_scopes, dict) or not raw_scopes:
        raise ToolError("COS asset config must define a non-empty 'scopes' object.")

    scopes: dict[str, ScopeSpec] = {}
    for name, spec in raw_scopes.items():
        if not isinstance(spec, dict):
            raise ToolError(f"Scope '{name}' must be a JSON object.")
        local_rel = Path(str(spec.get("local_dir") or "").strip())
        if not str(local_rel) or local_rel.is_absolute() or ".." in local_rel.parts:
            raise ToolError(f"Scope '{name}' has invalid local_dir: {spec.get('local_dir')!r}")
        scope_remote = _normalize_prefix(str(spec.get("remote_prefix") or local_rel.as_posix()))
        full_remote = f"{prefix}/{scope_remote}" if prefix else scope_remote
        scopes[name] = ScopeSpec(
            name=name,
            local_dir=(repo_root / local_rel).resolve(),
            remote_prefix=full_remote,
            default_sync=bool(spec.get("default_sync", True)),
            description=str(spec.get("description") or "").strip(),
        )

    return CosAssetsConfig(
        bucket=bucket,
        region=region,
        prefix=prefix,
        secret_id_env=secret_id_env,
        secret_key_env=secret_key_env,
        scopes=scopes,
    )


def select_scopes(
    config: CosAssetsConfig,
    *,
    requested: Sequence[str] | None = None,
    include_all: bool = False,
) -> list[ScopeSpec]:
    if requested and include_all:
        raise ToolError("Cannot combine --scope with --all.")
    if include_all:
        return list(config.scopes.values())
    if requested:
        selected: list[ScopeSpec] = []
        unknown = [name for name in requested if name not in config.scopes]
        if unknown:
            valid = ", ".join(config.scopes)
            raise ToolError(f"Unknown scope(s): {', '.join(unknown)}. Valid scopes: {valid}")
        seen: set[str] = set()
        for name in requested:
            if name not in seen:
                selected.append(config.scopes[name])
                seen.add(name)
        return selected
    return [scope for scope in config.scopes.values() if scope.default_sync]


def create_cos_client(
    config: CosAssetsConfig,
    *,
    secret_id: str,
    secret_key: str,
    workers: int = DEFAULT_WORKERS,
    timeout: int = DEFAULT_TIMEOUT,
) -> Any:
    try:
        from qcloud_cos import CosConfig, CosS3Client
    except ImportError:
        raise ToolError(
            "Missing 'cos-python-sdk-v5'. Install it in the EU5 Python environment with:\n"
            f"  {sys.executable} -m pip install cos-python-sdk-v5"
        ) from None

    try:
        cos_config = CosConfig(
            Region=config.region,
            SecretId=secret_id,
            SecretKey=secret_key,
            Scheme="https",
            Timeout=timeout,
            PoolMaxSize=max(10, workers * 4),
        )
        return CosS3Client(cos_config)
    except Exception as exc:
        raise ToolError(
            f"Failed to initialize COS client: {redact_secrets(exc, (secret_id, secret_key))}"
        ) from None


def file_md5(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def clean_etag(raw_etag: Any) -> str:
    return str(raw_etag or "").strip().strip('"').lower()


def is_single_part_md5(etag: str) -> bool:
    return bool(_MD5_HEX_RE.match(etag))


def scan_local_scope(scope: ScopeSpec) -> dict[str, tuple[Path, int]]:
    files: dict[str, tuple[Path, int]] = {}
    if not scope.local_dir.exists():
        return files
    for path in sorted(scope.local_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(scope.local_dir).as_posix()
        files[rel] = (path, path.stat().st_size)
    return files


def list_remote_scope(
    client: Any,
    bucket: str,
    scope: ScopeSpec,
    *,
    secrets: Sequence[str | None] = (),
) -> dict[str, RemoteObject]:
    prefix = f"{scope.remote_prefix}/" if scope.remote_prefix else ""
    marker = ""
    objects: dict[str, RemoteObject] = {}

    while True:
        try:
            response = client.list_objects(
                Bucket=bucket,
                Prefix=prefix,
                Marker=marker,
                MaxKeys=1000,
            )
        except Exception as exc:
            raise ToolError(
                f"Failed to list COS objects under '{prefix}': {redact_secrets(exc, secrets)}"
            ) from None

        contents = response.get("Contents") or []
        if isinstance(contents, dict):
            contents = [contents]
        for entry in contents:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("Key") or "")
            if not key or key.endswith("/"):
                continue
            if prefix and not key.startswith(prefix):
                continue
            rel = key[len(prefix):] if prefix else key
            if not rel or rel.startswith("/") or ".." in Path(rel).parts:
                continue
            objects[rel] = RemoteObject(
                key=key,
                rel_path=rel,
                size=int(entry.get("Size") or 0),
                etag=clean_etag(entry.get("ETag")),
            )

        is_truncated = str(response.get("IsTruncated", "")).lower() == "true"
        if not is_truncated:
            break
        next_marker = str(response.get("NextMarker") or "")
        if not next_marker and contents:
            next_marker = str(contents[-1].get("Key") or "")
        if not next_marker or next_marker == marker:
            break
        marker = next_marker

    return objects


def files_match(local_path: Path, local_size: int, remote: RemoteObject) -> bool:
    if local_size != remote.size:
        return False
    if is_single_part_md5(remote.etag):
        return file_md5(local_path) == remote.etag
    # Multipart uploads have ETag "<md5>-<parts>"; size equality is used as the fast check.
    return True


def compare_scope(
    client: Any,
    bucket: str,
    scope: ScopeSpec,
    *,
    secrets: Sequence[str | None] = (),
) -> ScopeDiff:
    local_files = scan_local_scope(scope)
    remote_files = list_remote_scope(client, bucket, scope, secrets=secrets)
    prefix = f"{scope.remote_prefix}/" if scope.remote_prefix else ""

    to_upload: list[tuple[str, Path, str, int]] = []
    to_download: list[tuple[str, Path, RemoteObject]] = []
    modified: list[tuple[str, Path, RemoteObject, int]] = []
    synced_count = 0
    synced_bytes = 0

    for rel in sorted(set(local_files) | set(remote_files)):
        local_entry = local_files.get(rel)
        remote_entry = remote_files.get(rel)
        if local_entry is not None and remote_entry is None:
            local_path, local_size = local_entry
            to_upload.append((rel, local_path, f"{prefix}{rel}", local_size))
        elif local_entry is None and remote_entry is not None:
            dest_path = scope.local_dir / Path(rel)
            to_download.append((rel, dest_path, remote_entry))
        elif local_entry is not None and remote_entry is not None:
            local_path, local_size = local_entry
            if files_match(local_path, local_size, remote_entry):
                synced_count += 1
                synced_bytes += local_size
            else:
                modified.append((rel, local_path, remote_entry, local_size))

    return ScopeDiff(
        scope=scope,
        to_upload=to_upload,
        to_download=to_download,
        modified=modified,
        synced_count=synced_count,
        synced_bytes=synced_bytes,
    )


def check_auth(
    config: CosAssetsConfig,
    *,
    env: Mapping[str, str] | None = None,
    registry_reader: Callable[[str], str | None] | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> dict[str, bool]:
    """Return boolean-only credential and bucket connectivity status."""
    secret_id, secret_key = read_cos_credentials(
        secret_id_env=config.secret_id_env,
        secret_key_env=config.secret_key_env,
        env=env,
        registry_reader=registry_reader,
    )
    has_id = bool(secret_id)
    has_key = bool(secret_key)
    reachable = False
    if has_id and has_key:
        factory = create_cos_client if client_factory is None else client_factory
        client = factory(config, secret_id=secret_id, secret_key=secret_key)
        try:
            client.head_bucket(Bucket=config.bucket)
            reachable = True
        except Exception as exc:
            raise ToolError(
                f"COS head_bucket failed for '{config.bucket}' ({config.region}): "
                f"{redact_secrets(exc, (secret_id, secret_key))}"
            ) from None
    return {
        "secret_id_configured": has_id,
        "secret_key_configured": has_key,
        "bucket_reachable": reachable,
    }


def _require_client(
    config: CosAssetsConfig,
    *,
    workers: int,
    env: Mapping[str, str] | None = None,
    registry_reader: Callable[[str], str | None] | None = None,
    client_factory: Callable[..., Any] | None = None,
) -> tuple[Any, tuple[str, str]]:
    secret_id, secret_key = read_cos_credentials(
        secret_id_env=config.secret_id_env,
        secret_key_env=config.secret_key_env,
        env=env,
        registry_reader=registry_reader,
    )
    missing = [
        name
        for name, val in (
            (config.secret_id_env, secret_id),
            (config.secret_key_env, secret_key),
        )
        if not val
    ]
    if missing:
        raise ToolError(
            f"Missing COS environment variable(s): {', '.join(missing)}. "
            "Configure them in your OS user environment (HKCU\\Environment on Windows)."
        )
    assert secret_id is not None and secret_key is not None
    factory = create_cos_client if client_factory is None else client_factory
    client = factory(config, secret_id=secret_id, secret_key=secret_key, workers=workers)
    return client, (secret_id, secret_key)


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def push_scopes(
    client: Any,
    config: CosAssetsConfig,
    scopes: Sequence[ScopeSpec],
    *,
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
    secrets: Sequence[str | None] = (),
) -> dict[str, int]:
    uploaded_files = 0
    uploaded_bytes = 0
    skipped_files = 0

    for scope in scopes:
        diff = compare_scope(client, config.bucket, scope, secrets=secrets)
        jobs: list[tuple[Path, str, int]] = [
            (local_path, remote_key, size)
            for _, local_path, remote_key, size in diff.to_upload
        ] + [
            (local_path, remote_obj.key, local_size)
            for _, local_path, remote_obj, local_size in diff.modified
        ]
        skipped_files += diff.synced_count
        total_job_bytes = sum(size for _, _, size in jobs)
        print(
            f"[{scope.name}] upload={len(jobs)} ({_format_mb(total_job_bytes)}), "
            f"synced={diff.synced_count} ({_format_mb(diff.synced_bytes)}), "
            f"remote_only={len(diff.to_download)}",
            flush=True,
        )
        if dry_run or not jobs:
            continue

        def _upload_one(item: tuple[Path, str, int]) -> int:
            local_path, remote_key, size = item
            try:
                client.upload_file(
                    Bucket=config.bucket,
                    Key=remote_key,
                    LocalFilePath=str(local_path),
                    PartSize=UPLOAD_PART_SIZE_MB,
                    MAXThread=max(1, min(4, workers)),
                    EnableMD5=True,
                )
            except Exception as exc:
                raise ToolError(
                    f"Failed uploading '{remote_key}': {redact_secrets(exc, secrets)}"
                ) from None
            return size

        if workers <= 1 or len(jobs) == 1:
            for index, item in enumerate(jobs, start=1):
                uploaded_bytes += _upload_one(item)
                uploaded_files += 1
                if index % 50 == 0 or index == len(jobs):
                    print(f"  [{scope.name}] uploaded {index}/{len(jobs)}", flush=True)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_upload_one, item) for item in jobs]
                done_count = 0
                for fut in concurrent.futures.as_completed(futures):
                    uploaded_bytes += fut.result()
                    uploaded_files += 1
                    done_count += 1
                    if done_count % 50 == 0 or done_count == len(jobs):
                        print(f"  [{scope.name}] uploaded {done_count}/{len(jobs)}", flush=True)

    return {
        "uploaded_files": uploaded_files,
        "uploaded_bytes": uploaded_bytes,
        "skipped_files": skipped_files,
    }


def pull_scopes(
    client: Any,
    config: CosAssetsConfig,
    scopes: Sequence[ScopeSpec],
    *,
    dry_run: bool = False,
    workers: int = DEFAULT_WORKERS,
    secrets: Sequence[str | None] = (),
) -> dict[str, int]:
    downloaded_files = 0
    downloaded_bytes = 0
    skipped_files = 0

    for scope in scopes:
        diff = compare_scope(client, config.bucket, scope, secrets=secrets)
        jobs: list[tuple[Path, RemoteObject]] = [
            (dest_path, remote_obj)
            for _, dest_path, remote_obj in diff.to_download
        ] + [
            (local_path, remote_obj)
            for _, local_path, remote_obj, _ in diff.modified
        ]
        skipped_files += diff.synced_count
        total_job_bytes = sum(obj.size for _, obj in jobs)
        print(
            f"[{scope.name}] download={len(jobs)} ({_format_mb(total_job_bytes)}), "
            f"synced={diff.synced_count} ({_format_mb(diff.synced_bytes)}), "
            f"local_only={len(diff.to_upload)}",
            flush=True,
        )
        if dry_run or not jobs:
            continue

        def _download_one(item: tuple[Path, RemoteObject]) -> int:
            dest_path, remote_obj = item
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                client.download_file(
                    Bucket=config.bucket,
                    Key=remote_obj.key,
                    DestFilePath=str(dest_path),
                    PartSize=DOWNLOAD_PART_SIZE_MB,
                    MAXThread=max(1, min(4, workers)),
                    EnableCRC=True,
                )
            except Exception as exc:
                raise ToolError(
                    f"Failed downloading '{remote_obj.key}': {redact_secrets(exc, secrets)}"
                ) from None
            return remote_obj.size

        if workers <= 1 or len(jobs) == 1:
            for index, item in enumerate(jobs, start=1):
                downloaded_bytes += _download_one(item)
                downloaded_files += 1
                if index % 50 == 0 or index == len(jobs):
                    print(f"  [{scope.name}] downloaded {index}/{len(jobs)}", flush=True)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_download_one, item) for item in jobs]
                done_count = 0
                for fut in concurrent.futures.as_completed(futures):
                    downloaded_bytes += fut.result()
                    downloaded_files += 1
                    done_count += 1
                    if done_count % 50 == 0 or done_count == len(jobs):
                        print(f"  [{scope.name}] downloaded {done_count}/{len(jobs)}", flush=True)

    return {
        "downloaded_files": downloaded_files,
        "downloaded_bytes": downloaded_bytes,
        "skipped_files": skipped_files,
    }


def _add_scope_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scope",
        action="append",
        dest="scopes",
        help="Target scope name (repeatable). Defaults to all default_sync scopes.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="include_all",
        help="Include non-default scopes (such as cold archives).",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Synchronize maintainer-private binary assets with Tencent Cloud COS. "
            "Reads credentials strictly from env / Windows HKCU\\Environment."
        )
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to COS asset config JSON (default: {DEFAULT_CONFIG_PATH.relative_to(REPO_ROOT)}).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check-auth", help="Verify credential presence and bucket access (booleans only).")
    sub.add_parser("scopes", help="List configured scopes and local file counts/sizes.")

    status_p = sub.add_parser("status", help="Compare local scopes with COS without transferring.")
    _add_scope_args(status_p)

    push_p = sub.add_parser("push", help="Upload new or modified local files to COS.")
    _add_scope_args(push_p)
    push_p.add_argument("--dry-run", action="store_true", help="Show planned uploads without uploading.")
    push_p.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Concurrent upload workers.")

    pull_p = sub.add_parser("pull", help="Download missing or updated files from COS.")
    _add_scope_args(pull_p)
    pull_p.add_argument("--dry-run", action="store_true", help="Show planned downloads without downloading.")
    pull_p.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Concurrent download workers.")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "scopes":
            for scope in config.scopes.values():
                local_files = scan_local_scope(scope)
                total_bytes = sum(sz for _, sz in local_files.values())
                mode = "default" if scope.default_sync else "opt-in"
                print(
                    f"{scope.name:20s} [{mode:7s}] local={len(local_files):4d} files "
                    f"({_format_mb(total_bytes):>10s}) -> cos://{config.bucket}/{scope.remote_prefix}/"
                )
            return 0

        if args.command == "check-auth":
            status = check_auth(config)
            print(f"secret_id_configured: {status['secret_id_configured']}")
            print(f"secret_key_configured: {status['secret_key_configured']}")
            print(f"bucket_reachable: {status['bucket_reachable']}")
            return 0 if all(status.values()) else 2

        scopes = select_scopes(
            config,
            requested=getattr(args, "scopes", None),
            include_all=getattr(args, "include_all", False),
        )
        workers = max(1, int(getattr(args, "workers", DEFAULT_WORKERS)))
        client, secrets = _require_client(config, workers=workers)

        if args.command == "status":
            for scope in scopes:
                diff = compare_scope(client, config.bucket, scope, secrets=secrets)
                up_bytes = sum(sz for _, _, _, sz in diff.to_upload)
                down_bytes = sum(obj.size for _, _, obj in diff.to_download)
                mod_bytes = sum(sz for _, _, _, sz in diff.modified)
                print(
                    f"[{scope.name}] synced={diff.synced_count} ({_format_mb(diff.synced_bytes)}) | "
                    f"local_only={len(diff.to_upload)} ({_format_mb(up_bytes)}) | "
                    f"remote_only={len(diff.to_download)} ({_format_mb(down_bytes)}) | "
                    f"modified={len(diff.modified)} ({_format_mb(mod_bytes)})"
                )
            return 0

        if args.command == "push":
            summary = push_scopes(
                client,
                config,
                scopes,
                dry_run=bool(args.dry_run),
                workers=workers,
                secrets=secrets,
            )
            print(
                f"Done: uploaded={summary['uploaded_files']} "
                f"({_format_mb(summary['uploaded_bytes'])}), skipped={summary['skipped_files']}"
            )
            return 0

        if args.command == "pull":
            summary = pull_scopes(
                client,
                config,
                scopes,
                dry_run=bool(args.dry_run),
                workers=workers,
                secrets=secrets,
            )
            print(
                f"Done: downloaded={summary['downloaded_files']} "
                f"({_format_mb(summary['downloaded_bytes'])}), skipped={summary['skipped_files']}"
            )
            return 0

        raise ToolError(f"Unsupported command: {args.command}")
    except ToolError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
