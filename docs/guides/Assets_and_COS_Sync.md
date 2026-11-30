# Production Assets, COS Sync & Local Promo Videos

This repository keeps heavy binary production artwork and promotional videos outside Git so the codebase stays small, fast to clone, and safe for open-source distribution.

## Asset Storage Tiers

| Tier | Local Path | Tracked in Git? | Cloud Storage | Purpose |
| --- | --- | --- | --- | --- |
| Minimal generator inputs | `assets/icons/` | Yes | — | Tiny SVG/JSON inputs (`~0.11 MB`) required by `gen_project_size_icons.py` and offline tests |
| Active production art | `assets/generated_wonders/`, `assets/historical/`, `assets/generated_icons/`, `assets/workshop/`, `assets/cover/` | No (`.gitignore`) | Private Tencent COS (`default_sync: true`) | Source illustrations, historical review batches, icon previews, Workshop art |
| Cold historical archives | `assets/archives/` | No (`.gitignore`) | Private Tencent COS (`default_sync: false`) | Superseded historical style zips archived once in COS and deleted locally |
| Promotional videos | `promo_videos/` | No (`.gitignore`) | Local only | One-off promo video sources, intermediate renders, and final exports |

Configuration lives in [`data/cos_assets.json`](../../data/cos_assets.json):

- **Bucket**: `eu5-modding-assets-1300742092` (Private Read/Write)
- **Region**: `ap-guangzhou`
- **Prefix**: `eu5-great-projects`

## Archived Versions (`archives` Scope)

Local `assets/archives/` is intentionally removed from disk to save space (`~1.61 GB`) because current mod builds do not read it. The following historical style packs are retained in COS under `cos://eu5-modding-assets-1300742092/eu5-great-projects/archives/`:

- `historical_ai_cartoon_previous_20261021.zip` (`1086.35 MB`)
- `historical_landscape_3x2_previous_20261030.zip` (`462.80 MB`)
- `oil_cartoon_previous_20261021.zip` (`57.98 MB`)

Routine `push` and `pull` commands skip `archives` automatically. If you ever need to inspect or restore a previous art batch, pull it explicitly with `--scope archives` (see below).

## Credential Setup (Maintainers Only)

Following `.eu5-base/docs/knowledge/risk_cards/secrets_and_workshop_api.md`, COS credentials must **never** be placed in Git, `.env`, JSON files, chat messages, or CLI flags. Store them in Windows User environment variables (`HKCU\Environment`):

```powershell
[Environment]::SetEnvironmentVariable('TENCENT_COS_SECRET_ID', '<your-secret-id>', 'User')
[Environment]::SetEnvironmentVariable('TENCENT_COS_SECRET_KEY', '<your-secret-key>', 'User')
```

Install the optional SDK in the EU5 Python environment:

```powershell
C:\Users\Hades\anaconda3\envs\eu5\python.exe -m pip install cos-python-sdk-v5
```

Verify configuration and bucket access (prints booleans only):

```powershell
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py check-auth
```

## Common Sync Commands

```powershell
# List all scopes and local sizes
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py scopes

# Compare local working cache against COS (active scopes only)
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py status

# Incrementally upload new/changed local production assets to COS
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py push

# Pull all active production assets on a fresh machine
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py pull

# Pull only one scope (e.g. wonder source PNGs before rebuilding unique_wonders_site)
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py pull --scope generated_wonders

# Restore cold historical archives from COS on demand
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/sync_cos_assets.py pull --scope archives
```

## Local Promotional Videos

All promotional video inputs, render caches, and outputs live under the standalone gitignored directory `promo_videos/` (for example `promo_videos/2026-11_update/`), completely separated from `assets/` and `docs/`. Reusable rendering scripts remain in `scripts/video/`.

## Public Runtime DDS Assets (GitHub Releases)

Heavy runtime `.dds` graphics needed to run and package the mod (wonder art and building icons, ~348 MB unpacked) are distributed publicly via **GitHub Releases** instead of Git history, tracked by [`data/runtime_assets_manifest.json`](../../data/runtime_assets_manifest.json) and managed by [`scripts/runtime_assets.py`](../../scripts/runtime_assets.py) (Python standard library only, zero extra dependencies).

### For contributors (fetching runtime graphics)

```powershell
# Download and verify all packs from GitHub Releases
python scripts/runtime_assets.py fetch

# Or reuse an existing local mod / Steam Workshop checkout (offline)
python scripts/runtime_assets.py fetch --from-workshop "C:\Path\To\Workshop\Mod"

# Verify local files match the manifest
python scripts/runtime_assets.py verify
```

`scripts/build.py` automatically runs `runtime_assets.py verify` before packaging or deploying.

### For maintainers (packing and publishing updated `.dds` packs)

```powershell
# Pack updated runtime DDS directories and update data/runtime_assets_manifest.json
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/runtime_assets.py pack --tag runtime-assets-YYYYMMDD --write-manifest

# Optional: update only building icons without re-uploading wonder art
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/runtime_assets.py pack --tag runtime-assets-YYYYMMDD --pack building_icons --write-manifest

# Upload the generated zips from build/release_assets/ in GitHub Releases Web UI,
# or publish via GitHub REST API (reads GITHUB_TOKEN from OS user env / HKCU\Environment):
C:\Users\Hades\anaconda3\envs\eu5\python.exe scripts/runtime_assets.py publish
```
