#!/usr/bin/env python3
"""Small client for the PSXRecomp TCP debug server (JSON over newline).

Standard library only, so it runs the same on macOS and Windows.

Library use:
    from ffdbg import Client, pad
    c = Client()                      # 127.0.0.1:4370
    c.cmd("ping")
    c.press(pad("START"))             # pad 1, 2 frames
    c.hold(pad("CROSS"), port=2)      # pad 2 held until c.release(2)
    c.shot("/abs/path.png")

CLI:
    python3 tools/ffdbg.py ping
    python3 tools/ffdbg.py cmd <name> key=value ...
    python3 tools/ffdbg.py press START [frames] [port]
    python3 tools/ffdbg.py shot /abs/path.png
"""
from __future__ import annotations

import json
import socket
import sys
import time

# PS1 pad word bits (active low: a 0 bit means pressed).
BITS = {
    "SELECT": 0, "L3": 1, "R3": 2, "START": 3, "UP": 4, "RIGHT": 5,
    "DOWN": 6, "LEFT": 7, "L2": 8, "R2": 9, "L1": 10, "R1": 11,
    "TRIANGLE": 12, "CIRCLE": 13, "CROSS": 14, "SQUARE": 15,
}


def pad(*names: str) -> int:
    """Active-low pad word with the named buttons pressed."""
    word = 0xFFFF
    for n in names:
        for part in n.upper().split("+"):
            if part:
                word &= ~(1 << BITS[part])
    return word


class Stalled(RuntimeError):
    """The guest stopped running (frame counter frozen)."""


class Client:
    def __init__(self, host: str = "127.0.0.1", port: int = 4370,
                 timeout: float = 20.0):
        self.addr = (host, port)
        self.timeout = timeout
        self.next_id = 1

    def connect(self, wait_s: float = 60.0) -> "Client":
        """Wait until the server accepts connections."""
        deadline = time.time() + wait_s
        while True:
            try:
                socket.create_connection(self.addr, timeout=2.0).close()
                return self
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.5)

    def cmd(self, name: str, /, **params) -> dict:
        """One request per connection: the server closes after each reply."""
        rid = self.next_id
        self.next_id += 1
        req = {"id": rid, "cmd": name}
        req.update(params)
        with socket.create_connection(self.addr, timeout=self.timeout) as s:
            s.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode())
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(1 << 20)
                if not chunk:
                    raise ConnectionError("debug server closed the connection")
                buf += chunk
        return json.loads(buf.split(b"\n", 1)[0])

    # --- helpers -----------------------------------------------------------
    def frame(self) -> int:
        # `ping` is answered by the I/O thread without a frame number.
        r = self.cmd("frame")
        return int(r.get("frame", -1))

    def wait_frames(self, n: int, poll: float = 0.05, stall_s: float = 60.0) -> int:
        """Wait until n frames have run. Raises Stalled when the frame
        counter stops for stall_s seconds (the emulation halted, e.g. on a
        FAIL-FAST; the debug server stays up)."""
        start = last = self.frame()
        t_last = time.monotonic()  # does not run while the host sleeps (macOS)
        while True:
            f = self.frame()
            if f - start >= n:
                return f
            if f != last:
                last, t_last = f, time.monotonic()
            elif time.monotonic() - t_last > stall_s:
                raise Stalled(f"emulation stopped at frame {f}")
            time.sleep(poll)

    def enter_select(self, timeout: int = 4000) -> str:
        """Get to the 2-player fighter select with P3's cursor up, either way:
        Quick Start's straight-to-select (the select comes by itself in
        1-player drop-in mode: P2 and P3 join with X) or the classic menus
        (START, 2 PLAYER GAME). Expects port 2 connected and P3's test seat
        set ("ff.p3 seat FFFF") beforehand. Returns "drop-in" or "classic"."""
        f0 = self.frame()
        while self.frame() - f0 < timeout:
            if int.from_bytes(self.read(0x800927EC, 4), "little") == 0x80050798:
                break
            self.wait_frames(15)
        else:
            self.tap("START", frames=6, gap=450)
            self.tap("DOWN", frames=6, gap=40)
            self.tap("CROSS", frames=6, gap=400)
            return "classic"
        self.wait_frames(30)
        if int.from_bytes(self.read(0x80092784, 4), "little") == 1:
            self.cmd("set_input", buttons=pad("CROSS"), port=2, connected=1)
            self.wait_frames(4)
            self.cmd("set_input", buttons=0xFFFF, port=2, connected=1)
            self.wait_frames(12)
            self.cmd("mod_cmd", name="ff.p3", args=f"seat {pad('CROSS'):04X}")
            self.wait_frames(4)
            self.cmd("mod_cmd", name="ff.p3", args="seat FFFF")
            self.wait_frames(12)
        return "drop-in"

    def press(self, buttons: int, frames: int = 4, port: int = 1) -> dict:
        params = {"buttons": buttons, "frames": frames}
        if port == 2:
            params.update(port=2, connected=1)
        return self.cmd("press", **params)

    def tap(self, name: str, frames: int = 4, gap: int = 20,
            port: int = 1) -> None:
        """Press a button, then wait until it is released plus a gap.

        Port 2 uses set_input hold + neutral hold: a timed `press` on port 2
        unplugs the virtual pad when it expires (docs/TCP_COMMANDS.md), and
        the game then reports pad 2 as disconnected."""
        if port == 2:
            self.hold(pad(name), port=2)
            self.wait_frames(frames)
            self.hold(0xFFFF, port=2)
            self.wait_frames(gap)
            return
        self.press(pad(name), frames=frames, port=port)
        self.wait_frames(frames + gap)

    def hold(self, buttons: int, port: int = 1) -> dict:
        params = {"buttons": buttons}
        if port == 2:
            params.update(port=2, connected=1)
        return self.cmd("set_input", **params)

    def release(self, port: int | None = None) -> dict:
        return self.cmd("clear_input", **({"port": port} if port else {}))

    def shot(self, path: str) -> dict:
        return self.cmd("screenshot", path=path)

    def read(self, addr: int, length: int) -> bytes:
        r = self.cmd("read_ram", addr=f"0x{addr:08X}", len=length)
        return bytes.fromhex(r.get("hex", r.get("data", "")))


def _parse_value(v: str):
    try:
        return int(v, 0)
    except ValueError:
        return v


STALL_MS = 1000       # a frame this long fails a soak (BUGS #54: a 1 s stall ends a 3-peer match)
RING_NODES = 0x40000  # the framework's GPU list walk stops here: a list this long loops onto itself


def frame_times(c: Client, since: int = 0) -> dict:
    """Wall time of every frame from `since` on (frame_wall_ring, the newest
    131072 frames), and the largest GPU list so far (dma_state gpu_ot
    nodes_max). A GPU list that loops onto itself freezes one frame for
    seconds (found by the Metal Slug X session on psxrecomp 6cf17f85).
    nodes_max is one maximum for the whole process, never reset: read it
    once per process (one level, one match), or blame only a window where
    it rose."""
    meta = c.cmd("frame_wall_ring", n=1)
    total = int(meta.get("total", 0))
    seq = max(int(meta.get("oldest", 0)), 0)
    rows: list[list[int]] = []
    while seq < total:
        r = c.cmd("frame_wall_ring", **{"from": seq, "n": 4000})
        f = r.get("f", [])
        stride = int(r.get("stride", 6))
        got = [f[i:i + stride] for i in range(0, len(f), stride)]
        if not got:
            break
        rows.extend(g for g in got if g[0] >= since)
        seq += len(got)
    ms = []
    long = []
    spans = []   # (last frame, k, wall ms) of intervals over k > 1 frame numbers
    for a, b in zip(rows, rows[1:]):
        k = b[0] - a[0]
        if k <= 0:
            continue
        # The ring may drop a contended sample, so frame numbers can skip.
        # Then the longest of those k frames took at least the average: count
        # that, so a skipped stamp never hides a stall (and never inflates one).
        # Every gap counts as frame time: there is no "pause" class.
        wall = (b[1] - a[1]) / 1000.0
        d = wall / k
        if k > 1:
            spans.append((b[0], k, wall))
        ms.append(d)
        if d >= 100:
            long.append((b[0], round(d)))
    ms.sort()

    def pct(q: float) -> float:
        return ms[min(len(ms) - 1, int(q * len(ms)))] if ms else 0.0

    # The average alone hides stalls of 1-2 s, the ones that end a 3-peer
    # match (BUGS #54): 1.5 s with one dropped stamp averages 0.77 s. So an
    # interval also counts as its wall time minus k - 1 typical (p50) frames
    # (rule from the BBT session, 2026-12-15).
    p50 = pct(0.5)
    span_ms = max((wall - (k - 1) * p50 for _, k, wall in spans), default=0.0)

    ot = c.cmd("dma_state").get("gpu_ot") or {}
    return {"frames": len(ms), "p50_ms": round(pct(0.5), 1), "p99_ms": round(pct(0.99), 1),
            "max_ms": round(ms[-1], 1) if ms else 0.0, "long": long[:10], "skipped_stamps": len(spans),
            "skipped_span_ms": round(span_ms, 1),
            "gpu_nodes_max": ot.get("nodes_max")}


def frame_problems(ft: dict, where: str) -> list[str]:
    """What in a frame_times() entry fails a soak."""
    out = []
    if not ft.get("frames"):
        out.append(f"{where}: no frame times read")
    if ft.get("max_ms", 0) >= STALL_MS:
        out.append(f"{where}: a frame of {ft['max_ms'] / 1000:.1f} s")
    elif ft.get("skipped_span_ms", 0) >= STALL_MS:
        out.append(f"{where}: a frame of about {ft['skipped_span_ms'] / 1000:.1f} s (its stamp was dropped)")
    if (ft.get("gpu_nodes_max") or 0) >= RING_NODES:
        out.append(f"{where}: a GPU list of {ft['gpu_nodes_max']} nodes (loops onto itself)")
    return out


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    c = Client().connect(wait_s=5)
    op = argv[0]
    if op == "ping":
        print(json.dumps(c.cmd("ping")))
    elif op == "cmd":
        params = dict(a.split("=", 1) for a in argv[2:])
        print(json.dumps(c.cmd(argv[1], **{k: _parse_value(v) for k, v in params.items()})))
    elif op == "press":
        frames = int(argv[2]) if len(argv) > 2 else 4
        port = int(argv[3]) if len(argv) > 3 else 1
        print(json.dumps(c.press(pad(argv[1]), frames=frames, port=port)))
    elif op == "shot":
        print(json.dumps(c.shot(argv[1])))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
