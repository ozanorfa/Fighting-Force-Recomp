#!/usr/bin/env python3
"""TEST ONLY (macOS): three players on one Mac, each with a gamepad of their own.

Makes a fresh play folder with tools/ff_local_play.py and starts the game
from it as a player would (its own settings.toml and keybinds.ini, the
launcher, PLAY), but hidden, with three virtual SDL gamepads
(tools/testpads/vpads.c; pads 2 and 3 are the same model) and with the
network closed (sandbox: only this Mac's own loopback, no DNS). The pads are
read by the same SDL code as real controllers; nothing is injected through
the debug server, which only reads. Checks:

  seats    each of the three seats opened another controller
  join     P2 and P3 join on the fighter select with their own X, all confirm
  walk     each pad's d-pad and left stick walk its own fighter only
  attack   each pad's square makes its own fighter attack, nobody else
  pause    each pad's START pauses and the same pad resumes
  drop     pad 2 goes away in the level (a Bluetooth pad that fell asleep):
           P1 and P3 play on; pad 2 comes back as P2
  swap     pads 2 and 3 go and come back in the other order (reported, not
           judged: two pads of one model cannot be told apart)

--classic: pads 1 and 2 look like a PlayStation Classic's that macOS's
GameController framework did not take: SDL then needs controllers.txt. --no-mapping leaves that file out and expects that
the game does not open them (the counter-check). --stick-only: pads 1 and 2 as
macOS's GameController framework shows a PlayStation Classic pad: the d-pad is
the left stick and there is no Select.
--menus: P1's triangle on the fighter select, then "2 PLAYER GAME" in the
original main menu; ends after the walk check.

    python3 tools/ff_local_pads.py --out DIR [--build build-net] [--late] [--classic [--no-mapping]]
                                   [--stick-only] [--menus] [--no-launcher] [--online]
"""
from __future__ import annotations

import argparse
import math
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ffdbg import Client  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EXE = "FightingForce_Recompiled"
SDL = Path("/opt/homebrew/opt/sdl3")
R = 0x800B4318
G_MENU_STATE, FN_SELECT, FN_MAIN_MENU = 0x800927EC, 0x80050798, 0x80050270
G_SEL_PLAYERS, G_PLAYERS, G_LEVEL = 0x80092784, 0x800940B0, 0x80093D58
G_PAUSE, G_WAVES_PAUSED, G_LEVEL_FRAME = 0x80093DD8, 0x80093DD9, 0x80093DD0
# a PlayStation Classic pad's own button numbers; its d-pad is on axes 0 / 1
CLASSIC_BTN = dict(TRIANGLE=0, CIRCLE=1, CROSS=2, SQUARE=3, SELECT=8, START=9)
CLASSIC_DPAD = dict(LEFT=(0, -32768), RIGHT=(0, 32767), UP=(1, -32768), DOWN=(1, 32767))
CLASSIC_GUID = "030000004c050000da0c000000010000"          # the real one, in controllers.txt
CLASSIC_TEST_GUID = "ff0000004c050000da0c000000007600"     # SDL's for a virtual pad with these ids
FIGHTER = {0: "P1", 1: "P2", 2: "P3"}        # fighter type -> player (Hawk, Mace, Smasher)
BTN = dict(CROSS=0, CIRCLE=1, SQUARE=2, TRIANGLE=3, SELECT=4, START=6, UP=11, DOWN=12, LEFT=13, RIGHT=14)
OWN_MIN, OTHER_MAX = 60, 90                   # game units in about 30 frames; a friend in the way is pushed
# (deny network*) with a "local ip" exception does NOT close the network: a
# connection to 1.1.1.1 went through (PP / BBT, checked here with nc). This one
# blocks TCP, UDP and name lookups; main() checks it before every offline run.
NO_NET = ('(version 1)(allow default)(deny network-outbound)'
          '(allow network-outbound (remote ip "localhost:*"))(allow network-outbound (remote unix-socket))'
          '(deny network-outbound (literal "/private/var/run/mDNSResponder"))')
G_PAD_CACHE = 0x80093A10      # type << 16 | buttons (active-high), ports 1 and 2


class Pads:
    """button / stick / detach / attach take a player (0..2); `pad` is the
    virtual pad that player's seat opened."""
    def __init__(self, port: int, classic: bool, stick_only: bool):
        self.pad = [0, 1, 2]
        self.classic = {0, 1} if classic else set()
        self.stick_only = {0, 1} if stick_only else set()
        self.to = ("127.0.0.1", port)
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.settimeout(3)

    def cmd(self, text: str) -> str:
        self.s.sendto(text.encode(), self.to)
        r = self.s.recv(256).decode()
        if r.startswith("err"):
            raise RuntimeError(f"vpads: {text}: {r}")
        return r

    def button(self, p: int, name: str, down: bool) -> None:
        i = self.pad[p]
        if i not in self.classic | self.stick_only:
            self.cmd(f"b {i} {BTN[name]} {int(down)}")
        elif name in CLASSIC_DPAD:
            axis, val = CLASSIC_DPAD[name]
            self.cmd(f"a {i} {axis} {val if down else 0}")
        elif i in self.stick_only:
            assert name != "SELECT", "this pad has no Select"
            self.cmd(f"b {i} {BTN[name]} {int(down)}")
        else:
            self.cmd(f"b {i} {CLASSIC_BTN[name]} {int(down)}")

    def stick(self, p: int, x: int, y: int = 0) -> None:
        self.cmd(f"a {self.pad[p]} 0 {x}"); self.cmd(f"a {self.pad[p]} 1 {y}")

    def plug(self, p: int, on: bool) -> None:
        self.cmd(f"{'attach' if on else 'detach'} {self.pad[p]}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--build", default="build-net")
    ap.add_argument("--port", type=int, default=4391)
    ap.add_argument("--pads-port", type=int, default=4392)
    ap.add_argument("--pads", type=int, default=3)
    ap.add_argument("--late", action="store_true", help="pad 3 is switched on only at the fighter select")
    ap.add_argument("--classic", action="store_true", help="pads 1 and 2 look like a PlayStation Classic's")
    ap.add_argument("--no-mapping", action="store_true", help="with --classic: without controllers.txt")
    ap.add_argument("--stick-only", action="store_true", help="pads 1 and 2 have the left stick as their d-pad")
    ap.add_argument("--menus", action="store_true", help="go through the original main menu; ends after the walk")
    ap.add_argument("--no-launcher", action="store_true", help="start the game directly")
    ap.add_argument("--online", action="store_true", help="leave the network open")
    ap.add_argument("--launcher-script", default="", help="other LNG_SCRIPT steps (default: shots, then PLAY)")
    args = ap.parse_args()
    if sys.platform != "darwin":
        print("SKIP: macOS only")
        return 0
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    shim = out / "vpads.dylib"
    subprocess.run(["clang", "-O1", "-Wall", "-dynamiclib", "-o", str(shim), str(ROOT / "tools/testpads/vpads.c"),
                    f"-I{SDL}/include", f"-L{SDL}/lib", "-lSDL3"], check=True)
    subprocess.run([sys.executable, str(ROOT / "tools/ff_local_play.py"), "--build", args.build,
                    "--out", str(out / "play"), "--reset-settings"], check=True)
    game = out / "play" / "game"
    shots = out / "launcher"
    shots.mkdir(exist_ok=True)
    script = args.launcher_script or (
        f"size:1100x750;wait:60;shot:{shots}/1_first.png;click:971,689;wait:20000")
    env = dict(os.environ, PSX_DEBUG_SERVER="1", PSX_OVERLAY_AUTOCOMPILE_OFF="1", PSX_HIDDEN_WINDOW="1")
    env.pop("SDL_GAMECONTROLLERCONFIG_FILE", None)
    if not args.no_mapping:               # as the start file does, plus the virtual pad's GUID
        text = (out / "play" / "controllers.txt").read_text()
        line = next(x for x in text.splitlines() if x.startswith(CLASSIC_GUID))
        (out / "controllers_test.txt").write_text(text + line.replace(CLASSIC_GUID, CLASSIC_TEST_GUID) + "\n")
        env["SDL_GAMECONTROLLERCONFIG_FILE"] = str(out / "controllers_test.txt")
    if not args.no_launcher:
        env.update(LNG_SCRIPT=script.replace("{shots}", str(shots)), LNG_TEST_HIDDEN="1")
    if not args.online:
        rc = subprocess.run(["/usr/bin/sandbox-exec", "-p", NO_NET, "/usr/bin/nc", "-z", "-G", "4", "1.1.1.1", "443"],
                            capture_output=True).returncode
        open_rc = subprocess.run(["/usr/bin/nc", "-z", "-G", "4", "1.1.1.1", "443"], capture_output=True).returncode
        print(f"network: 1.1.1.1:443 {'reachable' if open_rc == 0 else 'not reachable'} outside the sandbox, "
              f"{'REACHABLE' if rc == 0 else 'blocked'} inside", flush=True)
        if rc == 0:
            print("FAIL: the sandbox does not close the network")
            return 1
    # env(1) sets the variables behind sandbox-exec: macOS strips DYLD_* from its own tools
    cmd = [] if args.online else ["/usr/bin/sandbox-exec", "-p", NO_NET]
    cmd += ["/usr/bin/env", f"DYLD_INSERT_LIBRARIES={shim}", f"VPADS_PORT={args.pads_port}",
            f"VPADS_COUNT={args.pads}", f"VPADS_FIRST={args.pads - 1 if args.late else args.pads}",
            *(["VPADS_CLASSIC=1"] if args.classic else []),
            *(["VPADS_STICK_ONLY=1"] if args.stick_only else []), str(game / EXE), "--game", "game_3p.toml",
            "--disc", str((ROOT / "disc/FightingForce.cue").resolve()), "--memcard-dir", str(out / "play" / "saves"),
            "--debug-port", str(args.port)] + (["--no-launcher"] if args.no_launcher else [])
    logp = out / "game.log"
    log = open(logp, "w")
    proc = subprocess.Popen(cmd, cwd=game, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    res: dict[str, bool] = {}
    notes: list[str] = []
    try:
        c = Client(port=args.port).connect(wait_s=120)
        pads = Pads(args.pads_port, args.classic, args.stick_only)

        def w(a):
            return struct.unpack("<I", c.read(a, 4))[0]

        def p3show(key):
            m = re.search(rf"(?<![a-z_]){key}=(-?\w+)", c.cmd("mod_cmd", name="ff.p3", args="show").get("reply") or "")
            return m[1] if m else ""

        def tap(p, name, frames=6, gap=20):
            pads.button(p, name, True); c.wait_frames(frames)
            pads.button(p, name, False); c.wait_frames(gap)

        def recs():
            b = c.read(R, 3 * 0xF4)
            g = lambda i, o, f: struct.unpack_from(f, b, i * 0xF4 + o)[0]  # noqa: E731
            return {FIGHTER[g(i, 0x34, "<h")]: dict(x=g(i, 0x28, "<i") >> 16, z=g(i, 0x30, "<i") >> 16,
                                                    st=g(i, 0x0C, "<I"), hp=g(i, 0x42, "<h"))
                    for i in range(3) if g(i, 0x34, "<h") in FIGHTER}

        def all_recs():
            for _ in range(30):
                r = recs()
                if len(r) == 3:
                    return r
                c.wait_frames(1)
            raise RuntimeError(f"not all three fighters found: {r}")

        def words(n=6):
            """The buttons that drive each player's fighter (active-high), over
            n reads: the game's own pad cache for ports 1 and 2, the plugin's
            word for P3. While P3 is updated, its word stands in P2's cache
            (third_player.c swaps it in), and a read can fall in between: so
            P2's value is the one that is not P3's, if there is one."""
            p1, p2, p3 = set(), set(), set()
            for _ in range(n):
                m = re.search(r"pad_word=0x([0-9A-Fa-f]+)",
                              c.cmd("mod_cmd", name="ff.p3", args="show").get("reply") or "")
                p3.add(int(m[1], 16) & 0xFFFF if m else -1)
                p1.add(w(G_PAD_CACHE) & 0xFFFF)
                p2.add(w(G_PAD_CACHE + 4) & 0xFFFF)
                c.wait_frames(1)
            p2 = p2 - p3 or p2
            return ["/".join(f"{x:04X}" for x in sorted(v)) for v in (p1, p2, p3)]

        def clear_enemies():
            """TEST ONLY: take the enemies out (records 3..7), so nobody is hit or pushed."""
            for i in range(3, 8):
                a = R + i * 0xF4
                if struct.unpack("<h", c.read(a + 0x34, 2))[0] not in (-1, 0x11):
                    c.cmd("write_bulk", addr=f"0x{a + 0x34:08X}", hex="ffff")

        def walk(p, how):
            """Right and left, then up and down if the fighter had no room yet
            (directions follow the camera; a wall or a friend may be in the
            way). In every direction the seat words must show it for this
            player alone; the fighter must have walked in one of them."""
            me, ok_words, best, others, got = FIGHTER[p], True, 0, 0, []
            for name, bit, axis, val in (("RIGHT", 1 << 5, 0, 32767), ("LEFT", 1 << 7, 0, -32767),
                                         ("UP", 1 << 4, 1, -32767), ("DOWN", 1 << 6, 1, 32767)):
                if name in ("UP", "DOWN") and best >= OWN_MIN:
                    break
                clear_enemies()
                a = all_recs()
                pads.button(p, name, True) if how == "d-pad" else pads.cmd(f"a {pads.pad[p]} {axis} {val}")
                c.wait_frames(4)
                wd = words()
                c.wait_frames(20)
                b = all_recs()
                pads.button(p, name, False) if how == "d-pad" else pads.stick(p, 0)
                c.wait_frames(12)
                moved = {n: round(math.hypot(b[n]["x"] - a[n]["x"], b[n]["z"] - a[n]["z"])) for n in a}
                ok_words &= wd == [f"{bit:04X}" if i == p else "0000" for i in range(3)]
                best, others = max(best, moved[me]), max([others] + [d for n, d in moved.items() if n != me])
                got.append(f"{name.lower()} {moved} seats {wd}")
            ok = ok_words and best >= OWN_MIN and others <= OTHER_MAX
            print(f"  pad {p + 1} {how:5s}: " + "; ".join(got) + ("" if ok else "   <-- FAIL"), flush=True)
            return ok

        def who(p):
            pads.button(p, "RIGHT", True); c.wait_frames(4); wd = words()
            pads.button(p, "RIGHT", False); c.wait_frames(10)
            return "+".join(FIGHTER[i] for i in range(3) if wd[i] == "0020") or "nobody"

        # --- seats
        f0 = c.frame()
        while c.frame() - f0 < 9000 and w(G_MENU_STATE) != FN_SELECT:
            c.wait_frames(15)
        c.wait_frames(60)
        if args.late:
            print("before pad 3 is switched on: P3's seat connected =", p3show("conn"), flush=True)
            pads.cmd("attach 2"); c.wait_frames(90)
        log.flush()
        opened = re.findall(r"opened controller for slot (\d+) \(instance (\d+)\): (.*)", logp.read_text(errors="replace"))
        last = {s: i for s, i, _ in opened}
        print("controllers:", opened, "| pads:", pads.cmd("list"), flush=True)
        c.shot(str(out / "1_select.png"))
        if args.classic and args.no_mapping:
            ok = len(last) == 1
            print(f"without controllers.txt the game opened {len(last)} of 3 pads: {'PASS' if ok else 'FAIL'}")
            return 0 if ok else 1
        res["seats"] = len(last) == 3 and len(set(last.values())) == 3
        if res["seats"]:
            inst = {i: int(p) for p, i in (x.split(":") for x in pads.cmd("list").split())}
            pads.pad = [inst[last[s]] for s in ("1", "2", "3")]
            print("player -> pad:", {f"P{k + 1}": v + 1 for k, v in enumerate(pads.pad)}, flush=True)

        # --- join
        if args.menus:
            tap(0, "TRIANGLE", gap=40)
            m = w(G_MENU_STATE) == FN_MAIN_MENU
            c.shot(str(out / "1b_main_menu.png"))
            tap(0, "DOWN"); tap(0, "CROSS", gap=40)          # 1 PLAYER -> 2 PLAYER GAME
            res["menus"] = m and w(G_MENU_STATE) == FN_SELECT and w(G_SEL_PLAYERS) == 2
            print(f"main menu reached {m}, 2 PLAYER GAME chosen {res['menus']}", flush=True)
        n0 = w(G_SEL_PLAYERS)
        if not args.menus:
            tap(1, "CROSS")
        n1, a1 = w(G_SEL_PLAYERS), p3show("sel_active")
        if not args.menus:
            tap(2, "CROSS")
        a2 = p3show("sel_active")
        tap(2, "RIGHT")                        # Alana -> Smasher
        c.shot(str(out / "2_joined.png"))
        for p in (0, 1, 2):
            tap(p, "CROSS")
        f0 = c.frame()
        while c.frame() - f0 < 6000 and not (p3show("active") == "1" and int(p3show("passes") or 0) > 0):
            c.wait_frames(30)
        c.wait_frames(200)
        c.cmd("write_bulk", addr=f"0x{G_WAVES_PAUSED:08X}", hex="01")     # TEST ONLY: no enemies
        r = all_recs()
        print(f"select players {n0} -> {n1} (P2's X), P3's cursor {a1} -> {a2} (P3's X); level {w(G_LEVEL)}, "
              f"fighters {sorted(r)}", flush=True)
        joined = (args.menus and n1 == 2 and a2 == "1") or (n0 == 1 and n1 == 2 and a1 == "0" and a2 == "1")
        res["join"] = joined and w(G_LEVEL) == 0 and len(r) == 3
        c.shot(str(out / "3_level.png"))

        # --- walk
        res["walk"] = all([walk(p, how) for p in range(3) for how in ("d-pad", "stick")
                           if how == "d-pad" or pads.pad[p] not in pads.classic])
        if args.menus:
            ok = all(res.values())
            print("checks:", res)
            print("PASS" if ok else "FAIL")
            return 0 if ok else 1

        # --- attack
        oks = []
        for p in range(3):
            c.wait_frames(40)
            idle = {n: v["st"] for n, v in all_recs().items()}
            seen = {n: set() for n in idle}
            pads.button(p, "SQUARE", True)
            c.wait_frames(2)
            wd = words(3)
            for k in range(20):
                if k == 6:
                    pads.button(p, "SQUARE", False)
                for n, v in recs().items():
                    seen[n].add(v["st"])
                c.wait_frames(1)
            changed = sorted(n for n in seen if seen[n] - {idle[n]})
            # friendly fire is on: a fighter in reach may react to the hit, so the seat words judge
            ok = FIGHTER[p] in changed and wd == ["8000" if i == p else "0000" for i in range(3)]
            print(f"  pad {p + 1} square: seats {wd}, fighters that changed state {changed}"
                  f"{'' if ok else '   <-- FAIL'}", flush=True)
            oks.append(ok)
        res["attack"] = all(oks)

        # --- pause
        oks = []
        for p in range(3):
            c.wait_frames(60)
            tap(p, "START", frames=6, gap=30)
            a = w(G_LEVEL_FRAME); c.wait_frames(30); b = w(G_LEVEL_FRAME)
            if p == 2:
                c.shot(str(out / "4_p3_paused.png"))
            tap(p, "START", frames=6, gap=40)
            d = w(G_LEVEL_FRAME)
            ok = a == b and d > b
            print(f"  pad {p + 1} START: paused {a == b}, resumed {d > b}{'' if ok else '   <-- FAIL'}", flush=True)
            oks.append(ok)
        res["pause"] = all(oks)

        # --- a controller goes away and comes back
        pads.plug(1, False)
        c.wait_frames(120)
        fr = w(G_LEVEL_FRAME); c.wait_frames(60)
        runs, pb = w(G_LEVEL_FRAME) > fr, c.read(G_PAUSE, 1)[0]
        c.shot(str(out / "5_pad2_gone.png"))
        print(f"  pad 2 gone: the level {'runs on' if runs else 'stopped'} (pause byte {pb})", flush=True)
        ok = True
        if runs:
            ok = walk(0, "d-pad") and walk(2, "d-pad")
        pads.plug(1, True)
        c.wait_frames(120)
        if not runs:
            tap(1, "START", frames=6, gap=40)
        ok = walk(1, "d-pad") and walk(0, "d-pad") and walk(2, "d-pad") and ok
        res["drop"] = ok
        pads.plug(1, False); pads.plug(2, False); c.wait_frames(120)
        pads.plug(2, True); c.wait_frames(60); pads.plug(1, True); c.wait_frames(120)
        notes.append(f"pads 2 and 3 went away, pad 3 came back first: pad 3 now drives "
                     f"{who(2)}, pad 2 drives {who(1)}")
        c.shot(str(out / "6_end.png"))
        log.flush()
        print("opened over the run:", re.findall(r"opened controller for slot (\d+) \(instance (\d+)\)",
                                                 logp.read_text(errors="replace")), flush=True)
    except Exception as e:  # noqa: BLE001
        res[f"stopped: {type(e).__name__}: {e}"] = False
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        log.close()
    for n in notes:
        print("note:", n)
    print("checks:", res)
    ok = all(res.values()) and {"seats", "join", "walk", "attack", "pause", "drop"} <= set(res)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
