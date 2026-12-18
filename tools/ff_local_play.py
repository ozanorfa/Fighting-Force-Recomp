#!/usr/bin/env python3
"""macOS: make a folder for playing on one Mac with three controllers.

    python3 tools/ff_local_play.py [--build build-net] [--out ../local_test]

Copies the built game (the same files tools/ff_share_game.py packs, real
copies: a later build or test does not touch them) into <out>/game and writes
what three players on one Mac need:
- settings.toml: each of the three players has a controller of their own
  ("auto" takes the next gamepad no other player holds; the framework has no
  default for player 3, BUGS #33),
- keybinds.ini: the keyboard belongs to player 1 (and I J K L to player 2);
  player 3 has no keys (by default player 3 gets player 1's, BUGS #14),
- controllers.txt: button maps for controllers SDL has none for on macOS
  (tools/local_controllers.txt),
- "Fighting Force.command": double-click to play; keeps a log per run.
Saves and logs live in <out>/saves and <out>/logs and survive a re-run.
Settings a player changed in the launcher are kept too, unless
--reset-settings is given. The disc stays where it is (disc/).
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = "FightingForce_Recompiled"
FILES = [EXE, f"{EXE}.execution.json", "psx_game_version.txt", "game_3p.toml", "game_options.toml",
         "bios/openbios.bin", "bios/OpenBIOS.LICENSE"]
TREES = ["assets", "mods/bundled"]

SETTINGS = """# One Mac, three controllers (written by tools/ff_local_play.py; the launcher
# rewrites this file). "auto" = the next controller no other player holds.
[disc]
path = "{disc}"

[controller]
p1_device = "auto"
p2_device = "auto"
p3_device = "auto"
multitap  = true
"""

P1_KEYS = dict(up="Up", down="Down", left="Left", right="Right", cross="X", circle="S", square="Z", triangle="A",
               l1="Q", r1="W", l2="E", r2="R", l3="T", r3="Y", start="Return", select="Right Shift")
P2_KEYS = dict(up="I", down="K", left="J", right="L", cross="V", circle="F", square="C", triangle="D",
               l1="U", r1="O", l2="G", r2="H", start="P", select="B")
P3_KEYS = dict(l3="0")      # one harmless key: a section without any key gets player 1's back
BUTTONS = ["up", "down", "left", "right", "cross", "circle", "square", "triangle", "l1", "r1", "l2", "r2",
           "l3", "r3", "start", "select", "ls_up", "ls_down", "ls_left", "ls_right",
           "rs_up", "rs_down", "rs_left", "rs_right"]

COMMAND = """#!/bin/bash
# Fighting Force on this Mac, up to three players. Double-click to play.
# No internet needed. This window shows the game's messages; they are also
# kept in the logs folder.
cd "$(dirname "$0")" || exit 1
mkdir -p logs saves
DISC="{disc}"
if [ ! -f "$DISC" ]; then
    echo "The game disc was not found: $DISC"; read -r -p "Press Return to close."; exit 1
fi
LOG="$PWD/logs/ff_$(date +%Y%m%d_%H%M%S).log"
SAVES="$PWD/saves"
export PSX_OVERLAY_AUTOCOMPILE_OFF=1
export SDL_GAMECONTROLLERCONFIG_FILE="$PWD/controllers.txt"
cd game || exit 1
echo "Log: $LOG"
{{
    echo "Controllers macOS sees (VendorID, ProductID); the game shows its own list after the start:"
    for USAGE in 4 5; do hidutil list --matching "{{\\"PrimaryUsagePage\\":1,\\"PrimaryUsage\\":$USAGE}}"; done
}} > "$LOG" 2>&1
caffeinate -d -i "./{exe}" --game game_3p.toml --disc "$DISC" --memcard-dir "$SAVES" 2>&1 | tee -a "$LOG"
RC=${{PIPESTATUS[0]}}
[ -f psx_last_run_report.json ] && cp psx_last_run_report.json "${{LOG%.log}}_report.json"
echo "The game ended (code $RC). Log: $LOG" | tee -a "$LOG"
"""


def keybinds() -> str:
    out = ["# Keyboard keys per player (tools/ff_local_play.py). Change them in the launcher: Configure.", ""]
    for n, keys in ((1, P1_KEYS), (2, P2_KEYS), (3, P3_KEYS)):
        out.append(f"[player{n}]")
        out += [f"{b:9s} = {keys.get(b, 'None')}" for b in BUTTONS]
        out.append("")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", default="build-net")
    ap.add_argument("--out", default=str(ROOT.parent / "local_test"))
    ap.add_argument("--disc", default="disc/FightingForce.cue")
    ap.add_argument("--reset-settings", action="store_true", help="write settings.toml and keybinds.ini again")
    args = ap.parse_args()
    if sys.platform != "darwin":
        sys.exit("macOS only; on Windows use Play.bat")
    build, out = (ROOT / args.build).resolve(), Path(args.out).resolve()
    disc = (ROOT / args.disc).resolve()
    if not disc.is_file():
        sys.exit(f"no disc at {disc}")
    missing = [f for f in FILES + TREES if not (build / f).exists()]
    if missing:
        sys.exit(f"not a complete build ({', '.join(missing)} missing in {build}): run tools/ff_build.py")
    for name in ("game_3p.toml", "game_options.toml"):
        if (build / name).read_bytes() != (ROOT / name).read_bytes():
            sys.exit(f"{build / name} differs from the repo's {name}: run tools/ff_build.py")
    game = out / "game"
    game.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        (game / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build / f, game / f)
    for t in TREES:
        shutil.rmtree(game / t, ignore_errors=True)
        shutil.copytree(build / t, game / t, symlinks=False)
    for name, text in (("settings.toml", SETTINGS.format(disc=disc)), ("keybinds.ini", keybinds())):
        if args.reset_settings or not (game / name).exists():
            (game / name).write_text(text)
    shutil.copy2(ROOT / "tools/local_controllers.txt", out / "controllers.txt")
    cmd = out / "Fighting Force.command"
    cmd.write_text(COMMAND.format(disc=disc, exe=EXE))
    cmd.chmod(0o755)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    version = (ROOT / "VERSION").read_text().strip()
    print(f"{out}: Fighting Force {version}, source {head.stdout.strip()}; start with \"{cmd.name}\"")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
