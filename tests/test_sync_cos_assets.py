"""Offline unit tests for scripts/sync_cos_assets.py."""

from __future__ import annotations

import hashlib
import json
import urllib.parse
from pathlib import Path

import pytest

from scripts import sync_cos_assets as cos_sync


class FakeCosClient:
    """In-memory fake matching the CosS3Client methods used by sync_cos_assets."""

    def __init__(self, *, page_size: int = 2, fail_head: Exception | None = None, fail_upload: Exception | None = None):
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.page_size = page_size
        self.fail_head = fail_head
        self.fail_upload = fail_upload
        self.upload_calls: list[str] = []
        self.download_calls: list[str] = []

    def seed(self, key: str, data: bytes, *, etag: str | None = None) -> None:
        resolved_etag = etag if etag is not None else hashlib.md5(data).hexdigest()
        self.objects[key] = (data, f'"{resolved_etag}"')

    def head_bucket(self, *, Bucket: str) -> dict:
        if self.fail_head is not None:
            raise self.fail_head
        return {"Bucket": Bucket}

    def list_objects(self, *, Bucket: str, Prefix: str = "", Marker: str = "", MaxKeys: int = 1000) -> dict:
        matched = sorted(k for k in self.objects if k.startswith(Prefix) and k > Marker)
        page = matched[: min(self.page_size, MaxKeys)]
        truncated = len(matched) > len(page)
        contents = [
            {"Key": key, "Size": str(len(self.objects[key][0])), "ETag": self.objects[key][1]}
            for key in page
        ]
        result: dict[str, object] = {
            "Contents": contents,
            "IsTruncated": "true" if truncated else "false",
        }
        if truncated and page:
            result["NextMarker"] = page[-1]
        return result

    def upload_file(self, *, Bucket: str, Key: str, LocalFilePath: str, **kwargs) -> dict:
        if self.fail_upload is not None:
            raise self.fail_upload
        data = Path(LocalFilePath).read_bytes()
        etag = hashlib.md5(data).hexdigest()
        self.objects[Key] = (data, f'"{etag}"')
        self.upload_calls.append(Key)
        return {"ETag": f'"{etag}"'}

    def download_file(self, *, Bucket: str, Key: str, DestFilePath: str, **kwargs) -> None:
        data, _ = self.objects[Key]
        dest = Path(DestFilePath)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        self.download_calls.append(Key)


def _sample_config(tmp_path: Path) -> cos_sync.CosAssetsConfig:
    config_file = tmp_path / "cos_assets.json"
    config_file.write_text(
        json.dumps(
            {
                "version": 1,
                "provider": "tencent-cos",
                "bucket": "demo-bucket-123",
                "region": "ap-guangzhou",
                "prefix": "eu5-great-projects",
                "credential_env_vars": {
                    "secret_id": "TENCENT_COS_SECRET_ID",
                    "secret_key": "TENCENT_COS_SECRET_KEY",
                },
                "scopes": {
                    "generated_wonders": {
                        "local_dir": "assets/generated_wonders",
                        "remote_prefix": "assets/generated_wonders",
                        "default_sync": True,
                    },
                    "archives": {
                        "local_dir": "assets/archives",
                        "remote_prefix": "archives",
                        "default_sync": False,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    return cos_sync.load_config(config_file, repo_root=tmp_path)


def test_read_user_env_prefers_process_env_over_registry():
    reg_calls: list[str] = []

    def fake_registry(var_name: str) -> str | None:
        reg_calls.append(var_name)
        return "REG_DUMMY_VALUE"

    assert (
        cos_sync.read_user_env(
            "TENCENT_COS_SECRET_ID",
            env={"TENCENT_COS_SECRET_ID": "ENV_DUMMY_ID"},
            registry_reader=fake_registry,
        )
        == "ENV_DUMMY_ID"
    )
    assert reg_calls == []

    assert (
        cos_sync.read_user_env(
            "TENCENT_COS_SECRET_KEY",
            env={},
            registry_reader=fake_registry,
        )
        == "REG_DUMMY_VALUE"
    )
    assert reg_calls == ["TENCENT_COS_SECRET_KEY"]


def test_redact_secrets_scrubs_literal_encoded_and_auth_params():
    dummy_id = "DUMMY_ID+123"
    dummy_key = "DUMMY_SECRET/KEY=456"
    raw = (
        f"GET https://bucket.cos.ap-guangzhou.myqcloud.com/?q-ak={urllib.parse.quote_plus(dummy_id)}"
        f"&q-signature=abcdef123456 literal={dummy_key} enc={urllib.parse.quote(dummy_key, safe='')}"
    )
    scrubbed = cos_sync.redact_secrets(raw, (dummy_id, dummy_key))
    assert dummy_id not in scrubbed
    assert dummy_key not in scrubbed
    assert urllib.parse.quote(dummy_key, safe="") not in scrubbed
    assert "abcdef123456" not in scrubbed
    assert "<REDACTED>" in scrubbed


def test_check_auth_returns_booleans_and_redacts_errors_without_cause(tmp_path):
    config = _sample_config(tmp_path)
    dummy_id = "DUMMY_AK_789"
    dummy_key = "DUMMY_SK_XYZ+999"

    ok_client = FakeCosClient()
    result = cos_sync.check_auth(
        config,
        env={"TENCENT_COS_SECRET_ID": dummy_id, "TENCENT_COS_SECRET_KEY": dummy_key},
        registry_reader=lambda _: None,
        client_factory=lambda *a, **kw: ok_client,
    )
    assert result == {
        "secret_id_configured": True,
        "secret_key_configured": True,
        "bucket_reachable": True,
    }

    bad_client = FakeCosClient(
        fail_head=RuntimeError(f"Auth failed q-ak={dummy_id} key={dummy_key}")
    )
    with pytest.raises(cos_sync.ToolError) as exc_info:
        cos_sync.check_auth(
            config,
            env={"TENCENT_COS_SECRET_ID": dummy_id, "TENCENT_COS_SECRET_KEY": dummy_key},
            registry_reader=lambda _: None,
            client_factory=lambda *a, **kw: bad_client,
        )
    assert exc_info.value.__cause__ is None
    assert dummy_id not in str(exc_info.value)
    assert dummy_key not in str(exc_info.value)


def test_select_scopes_excludes_opt_in_archives_by_default(tmp_path):
    config = _sample_config(tmp_path)
    assert [s.name for s in cos_sync.select_scopes(config)] == ["generated_wonders"]
    assert [s.name for s in cos_sync.select_scopes(config, requested=["archives"])] == ["archives"]
    assert [s.name for s in cos_sync.select_scopes(config, include_all=True)] == [
        "generated_wonders",
        "archives",
    ]
    with pytest.raises(cos_sync.ToolError):
        cos_sync.select_scopes(config, requested=["does_not_exist"])


def test_push_pull_and_pagination_incremental_sync(tmp_path):
    config = _sample_config(tmp_path)
    scope = config.scopes["generated_wonders"]
    scope.local_dir.mkdir(parents=True)

    (scope.local_dir / "a.png").write_bytes(b"same-content")
    (scope.local_dir / "b.png").write_bytes(b"new-local-v2")
    (scope.local_dir / "sub").mkdir()
    (scope.local_dir / "sub" / "c.png").write_bytes(b"only-local")

    client = FakeCosClient(page_size=1)
    client.seed("eu5-great-projects/assets/generated_wonders/a.png", b"same-content")
    client.seed("eu5-great-projects/assets/generated_wonders/b.png", b"old-remote-v1")
    client.seed("eu5-great-projects/assets/generated_wonders/d.png", b"only-remote")

    diff = cos_sync.compare_scope(client, config.bucket, scope)
    assert diff.synced_count == 1
    assert [rel for rel, *_ in diff.to_upload] == ["sub/c.png"]
    assert [rel for rel, *_ in diff.modified] == ["b.png"]
    assert [rel for rel, *_ in diff.to_download] == ["d.png"]

    # Dry-run must not upload anything.
    dry = cos_sync.push_scopes(client, config, [scope], dry_run=True, workers=1)
    assert dry["uploaded_files"] == 0
    assert client.upload_calls == []

    # Real push uploads only new + modified.
    pushed = cos_sync.push_scopes(client, config, [scope], dry_run=False, workers=2)
    assert pushed["uploaded_files"] == 2
    assert pushed["skipped_files"] == 1
    assert sorted(client.upload_calls) == [
        "eu5-great-projects/assets/generated_wonders/b.png",
        "eu5-great-projects/assets/generated_wonders/sub/c.png",
    ]

    # Pull downloads only remote-only file.
    pulled = cos_sync.pull_scopes(client, config, [scope], dry_run=False, workers=1)
    assert pulled["downloaded_files"] == 1
    assert (scope.local_dir / "d.png").read_bytes() == b"only-remote"

    # Second diff should be completely synced.
    final_diff = cos_sync.compare_scope(client, config.bucket, scope)
    assert final_diff.synced_count == 4
    assert final_diff.to_upload == []
    assert final_diff.to_download == []
    assert final_diff.modified == []


def test_multipart_etag_matches_by_size(tmp_path):
    config = _sample_config(tmp_path)
    scope = config.scopes["archives"]
    scope.local_dir.mkdir(parents=True)
    payload = b"0123456789" * 5
    (scope.local_dir / "old.zip").write_bytes(payload)

    client = FakeCosClient()
    client.seed("eu5-great-projects/archives/old.zip", payload, etag="deadbeefdeadbeefdeadbeefdeadbeef-4")
    diff = cos_sync.compare_scope(client, config.bucket, scope)
    assert diff.synced_count == 1
    assert diff.modified == []


def test_real_repo_cos_config_loads_cleanly():
    config = cos_sync.load_config()
    assert config.bucket == "eu5-modding-assets-1300742092"
    assert config.region == "ap-guangzhou"
    assert "generated_wonders" in config.scopes
    assert config.scopes["archives"].default_sync is False
