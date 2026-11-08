"""Add GP's public controls to the current PP location window."""
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts_engineering_department"))
sys.path.insert(0, str(REPO_ROOT / "scripts_engineering_department/in_game/gui"))

import gen_location_window as tv_location_window
from wonder_mechanics.render import render_header

DATA_REL = (
    "../prosper-or-perish-upstream/mod/Prosper or Perish (Population Growth & Food Rework)/"
    "in_game/gui/location_window.gui"
)
BASE_FILE = (REPO_ROOT / DATA_REL).resolve()
OUT_FILE = REPO_ROOT / "submods/tv_prosper_or_perish_compat/in_game/gui/location_window.gui"
SCRIPT_REL = "scripts/compat/gen_tv_prosper_or_perish_location_window.py"


def generate() -> str:
    base_gui = BASE_FILE.read_text(encoding="utf-8-sig")
    gui = tv_location_window.inject_overlay(tv_location_window.inject_sol_button(base_gui))
    lines = render_header(SCRIPT_REL, DATA_REL)
    lines.append(gui)
    return "\n".join(line.rstrip() for line in "\n".join(lines).splitlines()).rstrip() + "\n"


def main() -> None:
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(generate(), encoding="utf-8-sig", newline="\n")
    print(f"Wrote {OUT_FILE.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
