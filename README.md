# Great Projects

Independent Europa Universalis V mod workspace, extracted from Towards Victory.
The game mod id remains `hades.towards_victory.great_project`.

The tooling requires Python 3.11 or newer.

Place this repository beside `eu5-modding-base`, then use the direct EU5 Python:

```powershell
python scripts/bootstrap_base.py
python -m pip install -r requirements.txt
python scripts/runtime_assets.py fetch
python scripts/build.py --check
python -m great_projects_editor_web --check
python -m pytest -q
```

Set `EU5_MODDING_BASE` before bootstrap for another base location. The ignored
`.eu5-base` junction/symlink is the sole development dependency; TV is not needed.
Run `python -m great_projects_editor_web --no-browser` for the editor at port 8763.
`build.bat` builds and deploys `tv_engineering_department` and the three named
compatibility submods by default. The target matches the original Towards Victory build:
`C:\Program Files (x86)\Steam\steamapps\common\Europa Universalis V\game\mod`.
Deployment mirrors each package with `robocopy /MIR`, removing stale files in those
four package directories. The target mod directory must already exist.
Use `build.bat --package-only` to package into `build/` without deploying,
`build.bat --check` to check without packaging or deploying, or
`build.bat --deploy <game-mod-directory>` to override the deployment target.
The same options and defaults apply to `python scripts/build.py`.
For local image processing install `requirements-image.txt` as well. Browser/Node tests
require Node 22+ and Chrome; the test script accepts EU5_PYTHON and CHROME_PATH.
Runtime dependencies remain Community Mod Framework 2.x and Construction Manager.

## Directory layout

| Path | Purpose |
| --- | --- |
| `src/` | Deployable Great Projects mod |
| `submods/` | Three GUI compatibility packages |
| `data/` | Source catalogs, generated-file registry and indexes |
| `data/tool_config/` | Shared image-tool and error-log configuration |
| `scripts/` | Workspace commands, integration generators and image tools |
| `scripts_engineering_department/` | Wonder and Engineering Department generators |
| `great_projects_editor_web/` | Independent editor, port 8763 |
| `unique_wonders_site/` | Atlas source and checked-in site output |
| `ai_gui_assessment/` | Offline GUI previews, fixtures and mockups |
| `assets/` | Minimal tracked generator inputs (`assets/icons/`); heavy production artwork and cold archives are synced via private Tencent COS ([guide](docs/guides/Assets_and_COS_Sync.md)) |
| `promo_videos/` | Local-only promotional video inputs and render outputs (ignored by Git, not uploaded to COS) |
| `docs/` | Design, technical, knowledge and marketing documentation |
| `docs/archive/` | Pre-split editor documentation and repository extraction evidence |
| `tests/` | Python and Node regression tests |

Run `python scripts/error_log_filter.py` for the shared log filter, configured by
`data/tool_config/error_log_filter.json`. Image tools use
`data/tool_config/dds_icons.json`; paths inside that image configuration remain
relative to the repository root. Private `*.local.json` image settings remain at
the root and are ignored by Git.

`build/`, `tmp/`, `.tmp/`, Python caches and test caches are disposable local outputs.
Keep `.eu5-base`, `.editor_state/`, private settings and local `promo_videos/`.
Source artwork and historical archive zips (`assets/archives/`) are managed in private Tencent COS via `scripts/sync_cos_assets.py` and `data/cos_assets.json`; see [Assets & COS Sync](docs/guides/Assets_and_COS_Sync.md) for restore commands.
The checked-in `unique_wonders_site/dist/` is part of the atlas.

See [CLAUDE.md](CLAUDE.md) and the [archive index](docs/archive/README.md) for the
extraction handoff and final audit.

## Command-line Workshop publishing

Run `workshop.ps1` from this repository; no uploader source checkout or expanded
workspace is needed. The default target is the main Mod. `-List` shows all targets.

```powershell
.\workshop.ps1 -List
# One-time binding: replace the example number with YOUR existing Workshop item ID.
.\workshop.ps1 -Init -ItemId 1234567890
# Offline profile/file check; does not upload or rebuild.
.\workshop.ps1
# After running this project's build.bat successfully:
.\workshop.ps1 -Upload
```

Select a different target with the first argument, e.g. `-List` shows the aliases
to use with `-Init -ItemId ...` and later `-Upload`. Every target needs its own ID.
Do not use the old 1.3 item's ID for a separate 1.4 item. ID 0/new-item creation
is intentionally unsupported. To change a binding, edit `.workshop/<target>.json`.

The wrapper uploads the selected source Mod directory (including generated files),
not the whole repository or a potentially stale game installation. Run the existing
build first: Great Projects supports `build.bat --package-only`; SOL supports
`build.bat stable` or its other existing target names. The wrapper does not build,
validate gameplay, check Steam ownership, or verify that a build is current.

Install the **Windows CLI**, not GUI, distribution of
[pdx-workshop-manager](https://github.com/kaiser-chris/pdx-workshop-manager/releases)
by putting `pdx-workshop-manager.exe` and `steam_api64.dll` in `.workshop/bin/`.
Alternatively set `PDX_WORKSHOP_MANAGER` or pass `-Executable` with the CLI path.
No Go SDK or Steamworks SDK is needed. Keep Steam running and logged in for upload.
If local PowerShell policy blocks the script, invoke it using
`powershell -NoProfile -ExecutionPolicy Bypass -File .\workshop.ps1` plus the flags;
this affects that invocation only. It does not override organization policy.

Profiles, the binary and upload logs are ignored by Git. Paths in the profile are
resolved relative to this repository, even when called from a different directory.
Checks print the target, title, version, item ID and content path. Upload runs retain
their resolved configuration and logs under `.workshop/runs/`. The wrapper also
detects upstream's zero-exit-code error case by requiring its success log marker.

By default, upstream updates content, the English title from metadata, tags, and
thumbnail. Descriptions and change notes are opt-in: add `descriptions` and/or
`change-note-directories` maps to the single Mod entry in the local profile, with
language keys such as `english` and `schinese` and paths relative to this repository.
Change-note filenames must match `<metadata version>.bbcode`. Existing localized
titles can be set with a `names` map. Description files are uploaded verbatim;
the wrapper does not convert Markdown to BBCode. Review their contents first.
Great Projects publication drafts have a known conflicting SOL beta notice; review docs/marketing/README.md before enabling description uploads.
