"""Altyazı bölünmesini ölçer: aynı videolar, `--old` ile eski (sırayla dolduran) bölücü. Model yüklemez.

  uv run python scripts/eval_captions.py [--old] [--show]

Videolar scripts/cut_refs.json dosyasından gelir (kişisel olduğu için depoda yok; biçimi eval_cuts.py başında).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_cuts import ROOT, heard  # noqa: E402

from kurgu.analyze.cutter import build_cleanup_cuts, voiced_ranges  # noqa: E402
from kurgu.analyze.fillers import analyze_disfluencies  # noqa: E402
from kurgu.core.config import load_preset  # noqa: E402
from kurgu.core.project_store import Project  # noqa: E402
from kurgu.core.timeline import TimeMap, complement  # noqa: E402
from kurgu.render.captions_ass import _LEADS, _SENT_END, _TRAILS, _bare, group_words, map_words  # noqa: E402

NAMES = ["tek kısa kelime", "0,4 sn'den kısa", "okunamayacak kadar hızlı", "bağlacı sonda", "eki/edatı başta"]


def greedy(words, max_words, max_chars, max_gap=0.6):
    groups = []
    for w in words:
        g = groups[-1] if groups else None
        if (g and len(g) < max_words and sum(len(x.text) + 1 for x in g) + len(w.text) <= max_chars
                and w.start - g[-1].end <= max_gap and not g[-1].text.endswith(_SENT_END)):
            g.append(w)
        else:
            groups.append([w])
    return groups


def faults(groups) -> list[list[str]]:
    out: list[list[str]] = [[] for _ in NAMES]
    for i, g in enumerate(groups):
        nxt = groups[i + 1][0] if i + 1 < len(groups) else None
        joined = nxt and nxt.start - g[-1].end <= 0.6 and not re.search(r"[.!?…,;:]\W*$", g[-1].text)
        text = " ".join(w.text for w in g)
        seen = (nxt.start if nxt and nxt.start - g[-1].end < 0.5 else g[-1].end) - g[0].start
        whole = (i == 0 or groups[i - 1][-1].text.endswith(_SENT_END)) and not joined
        tests = [len(g) == 1 and len(text) < 9 and not whole, seen < 0.4, len(text) / max(seen, 0.01) > 25,
                 joined and _bare(g[-1].text) in _LEADS, joined and _bare(nxt.text) in _TRAILS]
        for bucket, bad in zip(out, tests):
            if bad:
                bucket.append(f"{text} | {nxt.text if nxt else ''}")
    return out


def main() -> None:
    refs = ROOT / "scripts" / "cut_refs.json"
    if not refs.exists():
        return print("ölçülmedi: scripts/cut_refs.json yok")
    split = greedy if "--old" in sys.argv else group_words
    for name in ("shorts", "youtube"):
        total, count = [0] * len(NAMES), 0
        preset = load_preset(name)
        for n, pid in enumerate(json.loads(refs.read_text(encoding="utf-8")), 1):
            p = Project.open(pid)
            tr, vad = heard(p, cached_only=True), [tuple(r) for r in p.load_analysis("vad")]
            analyze_disfluencies(tr)
            dur = p.timeline().source.duration
            cuts = build_cleanup_cuts(tr, dur, preset.cleanup, vad, voiced=voiced_ranges(p.audio, vad))
            words = map_words(tr, TimeMap(complement([(c.start, c.end) for c in cuts], 0.0, dur)))
            groups = split(words, preset.captions.max_words, preset.captions.max_chars)
            found = faults(groups)
            count += len(groups)
            total = [a + len(b) for a, b in zip(total, found)]
            if "--show" in sys.argv:
                for label, xs in zip(NAMES, found):
                    print(f"  Video {n} {label}: {xs}")
        print(f"{name}: {count} altyazı, {sum(total)} kusur  " + ", ".join(f"{k}: {v}" for k, v in zip(NAMES, total)))


if __name__ == "__main__":
    main()
