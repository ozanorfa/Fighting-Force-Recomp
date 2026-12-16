#!/usr/bin/env python3
"""TEST ONLY: a match where every player picked a gamepad in the launcher.

Picking a gamepad as a seat's source in the launcher sets that seat to
Analog (`p1_mode = "analog"` in settings.toml), and in a match the seat
reaches the game as a DualShock in analog mode. Fighting Force then walks
that player by the stick only, and both ports share one stick register
(BUGS #61, NOTES "Analog pads in a match"). game.toml's
`[controller] lock_mode = true` keeps every seat a digital pad.

Three peers on this machine, each from a folder of its own with
`p1_device = "gamepad"`, `p1_mode = "analog"` in its settings.toml. Each
peer drives its own seat through the debug host layer (a virtual physical
gamepad: d-pad bits and stick axes, no injection folds). In the level, with
the waves paused (test-only write), each player walks right for 40 frames
by d-pad, then by stick, twice. Passes when the game cached a digital pad
(type 4) for ports 1 and 2 at every step, every walk moved the player's own
fighter, no walk moved another player's fighter, and the match is still
running without a desync.

    python3 tools/ff_net_padmode.py --build build-net --out DIR [--game game_3p.toml]
"""
from __future__ import annotations

import argparse
import math
import os
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ffdbg import Client, pad  # noqa: E402
import ff_lanroom  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EXE = "FightingForce_Recompiled"
R = 0x800B4318                  # fighter records, 0xF4 each
G_LEVEL = 0x80093D58
G_PAD_CACHE = 0x80093A10        # FUN_8005f558's cache: type << 16 | buttons, ports 1 and 2
G_WAVES_PAUSED = 0x80093DD9
G_SELECT_STATE, SELECT = 0x800927EC, 0x80050798
FIGHTER = {0: "P1", 1: "P2", 2: "P3"}   # fighter type -> player (Hawk, Mace, Smasher)
OWN_MIN = 60      # a walk of 40 frames covers ~130-210; drift on an idle fighter stays under ~55
OTHER_MAX = 90    # the shared-stick fault moved P1 by 107-184 when guest 1 walked


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", default="build-net")
    ap.add_argument("--out", required=True)
    ap.add_argument("--game", default="game_3p.toml")
    ap.add_argument("--disc", default="disc/FightingForce.cue")
    ap.add_argument("--port", type=int, default=7820, help="host's UDP port; guests bind the next ones")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    build = (ROOT / args.build).resolve()
    game = (ROOT / args.game).resolve()
    settings = (build / "settings.toml").read_text() if (build / "settings.toml").exists() else ""
    if "[controller]" not in settings:
        settings += "\n[controller]\n"
    settings = re.sub(r'(?m)^p1_device *=.*$\n?', "", settings)
    settings = re.sub(r'(?m)^p1_mode *=.*$\n?', "", settings)
    settings = settings.replace("[controller]\n", '[controller]\np1_device = "gamepad"\np1_mode   = "analog"\n', 1)

    env = dict(os.environ, PSX_OVERLAY_AUTOCOMPILE_OFF="1", PSX_DEBUG_SERVER="1", PSX_NET_SLOTS="3")
    procs = []
    for i in range(3):
        cwd = out / f"run{i}"
        ff_lanroom.make_peer(build, cwd)
        (cwd / "mods" / "state.toml").unlink()          # the shipped mod defaults
        (cwd / "settings.toml").write_text(settings)     # what the launcher writes after a gamepad is picked
        cmd = [str(cwd / EXE), "--headless", "--no-launcher", "--game", str(game),
               "--disc", str((ROOT / args.disc).resolve()), "--memcard-dir", str(cwd / "cards"),
               "--debug-port", str(4371 + i), "--net-slot", str(i),
               "--net-bind", f"127.0.0.1:{args.port + i}"]
        if i:
            cmd += ["--net-peer", f"127.0.0.1:{args.port}"]
        log = open(out / f"peer{i}.log", "w")
        procs.append((subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=cwd,
                                       start_new_session=True), log))
        time.sleep(1.0 if i == 0 else 0.3)

    problems: list[str] = []
    try:
        peers = [Client(port=4371 + i).connect(wait_s=90) for i in range(3)]
        host, g1, g2 = peers

        def tap(p, name, frames=6, gap=20):
            p.press(pad(name), frames=frames)
            p.wait_frames(frames + gap)

        f0 = host.frame()
        while host.frame() - f0 < 9000:
            if all(struct.unpack("<I", p.read(G_SELECT_STATE, 4))[0] == SELECT for p in peers):
                break
            host.wait_frames(30)
        host.wait_frames(60)
        tap(g2, "RIGHT", gap=30)          # P3's cursor Alana -> Smasher
        tap(host, "CROSS", gap=60)
        tap(g1, "CROSS", gap=60)
        tap(g2, "CROSS", gap=60)
        host.wait_frames(3300)
        levels = [struct.unpack("<i", p.read(G_LEVEL, 4))[0] for p in peers]
        print("level per peer:", levels, flush=True)
        for p in peers:                   # TEST ONLY: keep the wave script paused, every peer
            p.cmd("write_bulk", addr=f"0x{G_WAVES_PAUSED:08X}", hex="01")
        host.wait_frames(60)

        def positions():
            b = host.read(R, 3 * 0xF4)
            g = lambda i, o, f: struct.unpack_from(f, b, i * 0xF4 + o)[0]  # noqa: E731
            return {FIGHTER[g(i, 0x34, "<h")]: (g(i, 0x28, "<i") >> 16, g(i, 0x30, "<i") >> 16)
                    for i in range(3) if g(i, 0x34, "<h") in FIGHTER}

        def hold(p, buttons=0xFFFF, lx=128, ly=128):
            p.cmd("set_input", layer="host", buttons=f"{buttons:04X}", lx=lx, ly=ly)

        def walk(who: int, how: str):
            for p in peers:
                hold(p)
            host.wait_frames(30)
            a = positions()
            if how == "d-pad":
                hold(peers[who], buttons=pad("RIGHT"))
            else:
                hold(peers[who], lx=255)
            host.wait_frames(8)
            types = [struct.unpack("<I", host.read(G_PAD_CACHE + 4 * k, 4))[0] >> 16 for k in range(2)]
            host.wait_frames(32)
            b = positions()
            hold(peers[who])
            moved = {n: round(math.hypot(b[n][0] - a[n][0], b[n][1] - a[n][1]), 1) for n in a if n in b}
            me = FIGHTER[who]
            print(f"  {me} walks right by {how:5s}: moved {moved}; pad type cached for ports 1/2: "
                  f"{', '.join(f'0x{t:02X}' for t in types)}", flush=True)
            if types != [4, 4]:
                problems.append(f"{me} by {how}: the game cached pad types {types} for ports 1/2, not a digital pad (4)")
            if moved.get(me, 0) < OWN_MIN:
                problems.append(f"{me} by {how}: its own fighter moved {moved.get(me)} (< {OWN_MIN})")
            for n, d in moved.items():
                if n != me and d > OTHER_MAX:
                    problems.append(f"{me} by {how}: {n}'s fighter moved {d} too (> {OTHER_MAX})")

        if levels != [0, 0, 0]:
            problems.append(f"not in level 0 on every peer: {levels}")
        else:
            for _ in range(2):
                for who in range(3):
                    for how in ("d-pad", "stick"):
                        walk(who, how)
        sts = [p.cmd("netplay_status") for p in peers]
        print("netplay (active, desync) per peer:", [(s.get("active"), s.get("desync")) for s in sts], flush=True)
        for i, s in enumerate(sts):
            if s.get("active") != 1 or s.get("desync"):
                problems.append(f"peer{i}: match active {s.get('active')}, desync {s.get('desync')}")
        for i, p in enumerate(peers):
            p.shot(str(out / f"end_peer{i}.png"))
    except Exception as e:  # noqa: BLE001
        problems.append(f"{type(e).__name__}: {e}")
    finally:
        for proc, log in procs:
            try:
                os.killpg(proc.pid, 9)
            except (ProcessLookupError, PermissionError):
                pass
            log.close()
    if problems:
        print("FAIL")
        for p in problems:
            print("  " + p)
        return 1
    print("PASS: every seat a digital pad, each player's d-pad and stick move only their own fighter")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
