"""Offline unit tests for scripts/runtime_assets.py."""

from __future__ import annotations

import io
import json
import urllib.error
import zipfile
from pathlib import Path

import pytest

from scripts import runtime_assets as ra


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


def test_pack_verify_and_fetch_roundtrip_offline(tmp_path):
    repo_root = tmp_path / "repo"
    art_dir = repo_root / "src/main_menu/gfx/interface/icons/towards_victory/wonders"
    art_dir.mkdir(parents=True)
    (art_dir / "tv_wonder_alpha.dds").write_bytes(b"DDS-ALPHA-DATA")
    (art_dir / "tv_wonder_beta.dds").write_bytes(b"DDS-BETA-DATA")

    out_dir = tmp_path / "dist_zips"
    record, zip_path = ra.build_pack_archive(
        name="wonder_art",
        target_dir="src/main_menu/gfx/interface/icons/towards_victory/wonders",
        release_tag="runtime-assets-20261130",
        repo="HLJSXK/eu5-great-projects",
        out_dir=out_dir,
        repo_root=repo_root,
    )
    assert zip_path.is_file()
    assert record.file_count == 2
    assert record.archive_bytes == zip_path.stat().st_size

    # Deterministic re-packing produces identical SHA256.
    record2, _ = ra.build_pack_archive(
        name="wonder_art",
        target_dir="src/main_menu/gfx/interface/icons/towards_victory/wonders",
        release_tag="runtime-assets-20261130",
        repo="HLJSXK/eu5-great-projects",
        out_dir=out_dir,
        repo_root=repo_root,
    )
    assert record2.sha256 == record.sha256
    assert record2.content_sha256 == record.content_sha256

    manifest_path = repo_root / "data/runtime_assets_manifest.json"
    ra.save_manifest(
        ra.RuntimeAssetsManifest(version=1, repo="HLJSXK/eu5-great-projects", packs={"wonder_art": record}),
        manifest_path,
    )
    loaded = ra.load_manifest(manifest_path)
    assert ra.inspect_pack_status(loaded.packs["wonder_art"], repo_root=repo_root).state == "synced"

    # Simulate a fresh clone with missing assets + a stale stray file.
    for p in art_dir.iterdir():
        p.unlink()
    assert ra.inspect_pack_status(loaded.packs["wonder_art"], repo_root=repo_root).state == "missing"
    (art_dir / "stale.dds").write_bytes(b"STALE")
    assert ra.inspect_pack_status(loaded.packs["wonder_art"], repo_root=repo_root).state == "outdated"

    zip_bytes = zip_path.read_bytes()
    requested_urls: list[str] = []

    def fake_opener(req, timeout=0):
        requested_urls.append(req.full_url)
        return _FakeResponse(zip_bytes)

    fetched = ra.fetch_pack(
        loaded.packs["wonder_art"],
        repo_root=repo_root,
        opener=fake_opener,
    )
    assert fetched.state == "synced"
    assert requested_urls == [record.url]
    assert not (art_dir / "stale.dds").exists()
    assert (art_dir / "tv_wonder_alpha.dds").read_bytes() == b"DDS-ALPHA-DATA"


def test_fetch_rejects_corrupted_sha256_and_zip_slip(tmp_path):
    repo_root = tmp_path / "repo"
    bad_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.dds", b"EVIL")

    bad_sha = ra.sha256_file(bad_zip)
    pack = ra.PackRecord(
        name="wonder_art",
        target_dir="src/main_menu/gfx/interface/icons/towards_victory/wonders",
        release_tag="runtime-assets-test",
        asset_name="evil.zip",
        url="https://example.invalid/evil.zip",
        sha256=bad_sha,
        archive_bytes=bad_zip.stat().st_size,
        file_count=1,
        unpacked_bytes=4,
        content_sha256="0" * 64,
    )

    with pytest.raises(ra.ToolError, match="Unsafe archive entry path"):
        ra.fetch_pack(pack, repo_root=repo_root, opener=lambda req, timeout=0: _FakeResponse(bad_zip.read_bytes()))

    with pytest.raises(ra.ToolError, match="SHA256 mismatch"):
        ra.fetch_pack(pack, repo_root=repo_root, opener=lambda req, timeout=0: _FakeResponse(b"corrupted"))


def test_fetch_from_local_workshop_or_mod_folder(tmp_path):
    repo_root = tmp_path / "repo"
    workshop_mod = tmp_path / "workshop_mod"
    src_dir = workshop_mod / "main_menu/gfx/interface/icons/buildings"
    src_dir.mkdir(parents=True)
    (src_dir / "b1.dds").write_bytes(b"BUILDING-ICON-1")

    count, size, digest = ra.compute_directory_digest(src_dir)
    pack = ra.PackRecord(
        name="building_icons",
        target_dir="src/main_menu/gfx/interface/icons/buildings",
        release_tag="runtime-assets-test",
        asset_name="great-projects-building-icons-test.zip",
        url="https://example.invalid/unused.zip",
        sha256="a" * 64,
        archive_bytes=123,
        file_count=count,
        unpacked_bytes=size,
        content_sha256=digest,
    )

    status = ra.fetch_pack(pack, repo_root=repo_root, from_local=workshop_mod)
    assert status.state == "synced"
    assert (repo_root / pack.target_dir / "b1.dds").read_bytes() == b"BUILDING-ICON-1"


def test_publish_redacts_github_token_on_error(tmp_path):
    zip_path = tmp_path / "great-projects-building-icons-v1.zip"
    zip_path.write_bytes(b"ZIPDATA")
    pack = ra.PackRecord(
        name="building_icons",
        target_dir="src/main_menu/gfx/interface/icons/buildings",
        release_tag="v1",
        asset_name=zip_path.name,
        url="https://github.com/HLJSXK/eu5-great-projects/releases/download/v1/" + zip_path.name,
        sha256=ra.sha256_file(zip_path),
        archive_bytes=zip_path.stat().st_size,
        file_count=1,
        unpacked_bytes=7,
        content_sha256="b" * 64,
    )
    manifest = ra.RuntimeAssetsManifest(version=1, repo="HLJSXK/eu5-great-projects", packs={"building_icons": pack})
    dummy_token = "ghp_DUMMY_SECRET_TOKEN_999"

    def fail_opener(req, timeout=0):
        raise urllib.error.HTTPError(
            req.full_url,
            403,
            f"Forbidden Bearer {dummy_token}",
            hdrs=None,
            fp=io.BytesIO(f"bad token {dummy_token}".encode("utf-8")),
        )

    with pytest.raises(ra.ToolError) as exc_info:
        ra.publish_release_assets(manifest, [pack], out_dir=tmp_path, token=dummy_token, opener=fail_opener)
    assert exc_info.value.__cause__ is None
    assert dummy_token not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)


def test_read_github_token_env_and_registry_priority():
    calls: list[str] = []

    def fake_reg(name: str) -> str | None:
        calls.append(name)
        return "REG_GH_TOKEN"

    assert ra.read_github_token(env={"GITHUB_TOKEN": "ENV_GH_TOKEN"}, registry_reader=fake_reg) == "ENV_GH_TOKEN"
    assert calls == []
    assert ra.read_github_token(env={}, registry_reader=fake_reg) == "REG_GH_TOKEN"
    assert calls == ["GITHUB_TOKEN"]
