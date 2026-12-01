#!/usr/bin/env python3
"""Share the host's built game with friends (run by windows/Share_Game.bat).

From framework psxrecomp 6cf17f85 on, a match starts only when every PC runs
the very same game file: the framework compares the executables' SHA-256
before tick 0, and no two builds are byte-identical (the runtime embeds its
build date and time). So one PC builds the game (Setup.bat, from that
player's own disc) and this script packs that build into one ZIP for the
others. They extract it, start Play.bat and choose their own disc once;
nothing is built or installed on their PCs.

    python tools/ff_share_game.py [--build build-net] [--out dist]

The ZIP holds the compiled game program (built from the host's disc) and the
runtime files beside it, and no disc data: no disc image, no saves or memory
cards, no settings of the host, no generated C, no overlay captures. Share it
privately with friends who own the disc. It is never committed (dist/ is
ignored).

What a runnable folder needs on this framework (the framework packager's
stage list, psxrecomp/tools/package_title_release.py stage_payload):
the executable, its *.execution.json, any DLLs beside it, psx_game_version.txt,
assets/, bios/openbios.bin and its licence, mods/bundled/, game_3p.toml and
game_options.toml. Runtime overlay compiling stays off (Play.bat), so the
overlay toolchain is not needed. Standard library only.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP = "FightingForce3P"
EXE = "FightingForce_Recompiled"
# The framework packager's own refusal lists (package_title_release.py).
DISC_SUFFIXES = {".cue", ".iso", ".img", ".chd", ".ccd", ".sub", ".mds", ".mdf",
                 ".pbp", ".ecm", ".mcd", ".mcr", ".pst", ".pack", ".srm", ".gme"}
PERSONAL_NAMES = {"settings.toml", "disc.cfg", "bios.cfg", "rom.cfg", "state.toml",
                  "state.toml.tmp", "keybinds.ini", "input.ini", "overlay_captures.json",
                  "diagnostics-location.txt", "psx_last_run_report.json",
                  "psx_crash.txt", "psx_freeze_heartbeat.json", "launcher-window.ini"}
PAYLOAD = [("packaging/release/windows/Play.bat", "Play.bat"),
           ("packaging/release/windows/Play_with_log.bat", "Play_with_log.bat"),
           ("packaging/release/windows/Report.bat", "Report.bat")]
# Licence texts that ride along with the compiled code.
LICENSES = [("LICENSE", "FightingForceRecomp-LICENSE"), ("NOTICE.md", "FightingForceRecomp-NOTICE.md"),
            ("psxrecomp/LICENSE", "psxrecomp-LICENSE"),
            ("psxrecomp/PERMISSIONS.md", "psxrecomp-PERMISSIONS.md"),
            ("psxrecomp/THIRD_PARTY_ATTRIBUTION.md", "psxrecomp-THIRD_PARTY_ATTRIBUTION.md"),
            ("recomp-ui/LICENSE", "recomp-ui-LICENSE"),
            ("psxrecomp/lib/recomp-net/LICENSE", "recomp-net-LICENSE"),
            ("psxrecomp/lib/retcomm-rbengine/LICENSE", "rbengine-LICENSE")]


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def git_head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        p = ROOT / "SOURCE_VERSION"           # the players' ZIP (no .git)
        return p.read_text(encoding="utf-8").strip() if p.is_file() else "unknown"


def copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", default="build-net", help="the build folder (default build-net)")
    ap.add_argument("--out", default=str(ROOT / "dist"))
    args = ap.parse_args()
    build = (ROOT / args.build).resolve()
    exe = build / (EXE + (".exe" if os.name == "nt" else ""))
    if not exe.is_file():
        sys.exit(f"no built game at {exe}: run Setup.bat first")
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    head = git_head()
    stage = Path(tempfile.mkdtemp(prefix="ffshare-"))
    top = stage / TOP
    try:
        copy(exe, top / exe.name)
        for p in sorted(build.glob("*.execution.json")) + sorted(build.glob("*.dll")):
            copy(p, top / p.name)
        for name in ("psx_game_version.txt", "game_3p.toml", "game_options.toml"):
            if not (build / name).is_file():
                sys.exit(f"{name} missing beside the game in {build}: build again (Setup.bat)")
            copy(build / name, top / name)
        for name in ("openbios.bin", "OpenBIOS.LICENSE"):
            if not (build / "bios" / name).is_file():
                sys.exit(f"bios/{name} missing in {build}: build again (Setup.bat)")
            copy(build / "bios" / name, top / "bios" / name)
        for tree in ("assets", "mods/bundled"):
            if not (build / tree).is_dir():
                sys.exit(f"{tree} missing in {build}: build again (Setup.bat)")
            shutil.copytree(build / tree, top / tree, symlinks=False)
        for src, dst in PAYLOAD:
            copy(ROOT / src, top / dst)
        start = (ROOT / "packaging/release/START_HERE.txt").read_text(encoding="utf-8")
        (top / "START_HERE.txt").write_bytes(
            start.replace("@VERSION@", version).replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
        lic = top / "licenses"
        for src, dst in LICENSES:
            if (ROOT / src).is_file():
                copy(ROOT / src, lic / dst)
        for p in sorted((ROOT / "psxrecomp/runtime/licenses").glob("*")):
            if p.is_file():
                copy(p, lic / p.name)
        for core in sorted((ROOT / "psxrecomp/external/shared-cores").glob("*")):
            for name in ("LICENSE", "LICENSE-SCOPE.md"):
                if (core / name).is_file():
                    copy(core / name, lic / f"{core.name}-{name}")
            for sub in ("licenses", "LICENSES"):     # the core's third-party notices
                if (core / sub).is_dir():
                    shutil.copytree(core / sub, lic / core.name, dirs_exist_ok=True)
        exe_sha = sha256(top / exe.name)
        (top / "SHARED_BUILD.txt").write_bytes((
            f"Fighting Force Recompiled {version}, source {head}\r\n"
            f"{exe.name} SHA-256: {exe_sha}\r\n"
            "Every PC in a match must run this very file (the host's own build is it).\r\n"
            "A PC that built the game itself has a different file and cannot join.\r\n").encode("ascii"))

        files = sorted(p.relative_to(top).as_posix() for p in top.rglob("*") if p.is_file())
        bad = [f for f in files
               if (Path(f).suffix.lower() in DISC_SUFFIXES or Path(f).name in PERSONAL_NAMES
                   or Path(f).suffix.lower() in (".c", ".cpp", ".cc")
                   or (Path(f).suffix.lower() == ".bin" and f != "bios/openbios.bin")
                   or f.startswith(("saves/", "cards/", "disc/")))]
        if bad:
            sys.exit(f"refused: {len(bad)} files look like disc data or the host's own files: {bad[:10]}")
        for bat in top.glob("*.bat"):
            if bat.read_bytes().replace(b"\r\n", b"").count(b"\n"):
                sys.exit(f"{bat.name} has LF line endings: it would break in cmd.exe")

        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        zpath = out / f"{TOP}-v{version}-{head}-shared.zip"
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for f in files:
                z.write(top / f, f"{TOP}/{f}")
        print(f"wrote {zpath}")
        print(f"  {len(files)} files, {zpath.stat().st_size / 1e6:.1f} MB")
        print(f"  {exe.name} SHA-256 {exe_sha}")
        print("Send this ZIP to your friends. Each one extracts it, starts Play.bat and")
        print("chooses their own disc once. You keep playing from your own build, which")
        print("is this very file. Built again (Setup.bat)? Share again: the old ZIP")
        print("and your new build no longer match.")
        return 0
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
