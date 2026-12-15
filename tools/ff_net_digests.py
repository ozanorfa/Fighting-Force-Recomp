#!/usr/bin/env python3
"""Compare the peers' state digests after a local netplay test.

Each peer of a rollback match logs "rb live dig local sim=N core=X ... mod=Y"
every 32 simulated frames: a digest of the whole emulated machine (core) and of
the plugin's state (mod) at frame N. A frame that every peer logged must have
the same digests everywhere; this lists any that differ. Rollback episodes
("rb begin" / "rb follow") are counted too.

    python3 tools/ff_net_digests.py OUTDIR [OUTDIR ...]     (OUTDIR holds peer0.log, peer1.log, ...)
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

DIG = re.compile(r"rb live dig local sim=(\d+) core=([0-9a-f]+).*?mod=([0-9a-f]+)")
SECTIONS = re.compile(r"\b(cpu|clk|tim|ram|dirty|mod|av|cd|spu|mdec|aux)=([0-9a-f]+)")
RB = re.compile(r"rb (?:begin|follow) .*?load=(\d+)")


def digests(log: Path, sections: dict | None = None) -> dict[int, tuple[str, str]]:
    """Digests of frames that stayed final: a frame simulated on predicted
    input and then replayed by a rollback (load <= frame) is dropped, unless
    the replay logged it again. With `sections`, also fills
    {frame: {section: hash}} for the same frames."""
    res: dict[int, tuple[str, str]] = {}
    for line in log.read_text(errors="replace").splitlines():
        m = DIG.search(line)
        if m:
            res[int(m.group(1))] = (m.group(2), m.group(3))
            if sections is not None:
                sections[int(m.group(1))] = dict(SECTIONS.findall(line))
            continue
        r = RB.search(line)
        if r:
            load = int(r.group(1))
            for n in [n for n in res if n >= load]:
                del res[n]
                if sections is not None:
                    sections.pop(n, None)
    return res


# A run counts only with digests compared up to its end: if one peer stops
# (crash, a match that ended, a frozen PC), its digests stop and the common
# frames end early, while the others go on. A normal quit leaves the same
# "The match ended" line in the logs, so that line tells nothing.
END_GAP = 256   # sim frames (8 digest points)
# If every peer stops at once (the match ended on every PC while the games run
# on), the digests end together and the rule above passes. So the run tools
# also write each peer's own netplay tick (netplay_status "tick", the same time
# base as sim=) at the end, and the digests must reach it (rule from the BBT
# session, 2026-12-15).
TICKS_FILE = "netplay_ticks.json"   # {"fight_start_tick": int, "end_ticks": [peer0, peer1, ...]}


def problems(per: list[dict], after: int = 0, end_ticks: list | None = None) -> list[str]:
    """What fails a run, from the peers' digests: none compared, none after
    frame `after` (e.g. the level load), the comparison ending well before
    the newest digest a peer logged, or well before a peer's own netplay
    tick at the end (`end_ticks`, read before the quit)."""
    if len(per) < 2:
        return ["fewer than two peer logs"]
    if not all(per):
        return ["a peer logged no digests"]
    common = sorted(set.intersection(*(set(x) for x in per)))
    if not common:
        return ["no digest point is common to every peer"]
    out = []
    if common[-1] <= after + 100:
        out.append(f"the last common digest point is frame {common[-1]}, not after frame {after + 100}")
    newest = max(max(x) for x in per)
    if newest - common[-1] > END_GAP:
        out.append(f"the comparison ends at frame {common[-1]}, a peer went on to {newest}: "
                   "a peer stopped early")
    for i, t in enumerate(end_ticks or []):
        if t is None:
            out.append(f"peer{i}: no netplay tick read at the end")
        elif t - common[-1] > END_GAP:
            out.append(f"the comparison ends at frame {common[-1]}, peer{i}'s netplay tick was {t}: "
                       "the digests stopped while the match ran on")
    return out


def read_ticks(out: Path) -> dict:
    """The run tool's netplay ticks (TICKS_FILE), or {} if it wrote none."""
    p = out / TICKS_FILE
    return json.loads(p.read_text()) if p.exists() else {}


def main(argv: list[str]) -> int:
    bad_total = 0
    for d in argv:
        out = Path(d)
        logs = sorted(out.glob("peer*.log"))
        if len(logs) < 2:
            print(f"{out}: fewer than two peer logs")
            print("   problem: fewer than two peer logs")
            bad_total += 1
            continue
        secs = [dict() for _ in logs]
        per = [digests(p, secs[i]) for i, p in enumerate(logs)]
        common = sorted(set.intersection(*(set(x) for x in per)))
        bad = [n for n in common if len({x[n] for x in per}) > 1]
        rb = [sum(1 for l in p.read_text(errors="replace").splitlines() if "rb begin" in l or "rb follow" in l)
              for p in logs]
        span = f"frames {common[0]}..{common[-1]}" if common else "no common frames"
        print(f"{out}: {len(common)} digest points compared ({span}), {len(bad)} differ; rollback lines {rb}")
        for n in bad[:5]:
            print(f"   frame {n}: " + " | ".join(f"core {x[n][0]} mod {x[n][1]}" for x in per))
        if bad:
            # which sections differ, and which peer is the odd one out
            tally: dict[str, int] = {}
            odd: dict[int, int] = {}
            for n in bad:
                rows = [secs[i].get(n, {}) for i in range(len(logs))]
                for sec in sorted(set().union(*rows)):
                    vals = [r.get(sec) for r in rows]
                    if len(set(vals)) > 1:
                        tally[sec] = tally.get(sec, 0) + 1
                        for i, v in enumerate(vals):
                            if vals.count(v) == 1:
                                odd[i] = odd.get(i, 0) + 1
            print(f"   sections that differ (frames): {tally}; odd peer out (section-frames): {odd}")
        bad_total += len(bad)
        ticks = read_ticks(out)
        if not ticks:
            print(f"   (no {TICKS_FILE}: the digests are not checked against the peers' netplay ticks)")
        for pr in problems(per, after=ticks.get("fight_start_tick", 0), end_ticks=ticks.get("end_ticks")):
            print(f"   problem: {pr}")
            bad_total += 1
    return 1 if bad_total else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
