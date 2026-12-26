"""Kırpma kalitesini elle yazılmış referansla ölçer (scripts/cut_refs.json). Projeleri DEĞİŞTİRMEZ.

Kullanım:
  uv run python scripts/eval_cuts.py --stage current      # projede kayıtlı kesimler
  uv run python scripts/eval_cuts.py --stage rules        # yeniden dinleme + kurallar
  uv run python scripts/eval_cuts.py --stage agent --model qwen3:8b --trace

  uv run python scripts/eval_cuts.py --check              # taban puandan kötüyse hata koduyla çıkar (model yüklemez)
  uv run python scripts/eval_cuts.py --stage agent --save # daha iyi sonuçları yeni taban yap

Referans, konuşmanın kalması gereken kaynak saniyeleridir. İki hata ölçülür:
  çöp   kalan ama kesilmesi gereken konuşma (sn)
  kayıp kesilen ama kalması gereken konuşma (sn)
Yeniden dinleme sonucu .cache/relisten altında saklanır.

Referans ve taban puan dosyaları kişisel videolardan geldiği için depoya girmez (.gitignore). Kendi videonla ölçmek
için scripts/cut_refs.json dosyasını oluştur; `either`, iki kararın da doğru olduğu yerlerdir:
  {"<proje kimliği>": {"keep": [[1.5, 8.8], [23.2, 44.5]], "either": [[30.0, 30.6]]}}
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kurgu.agent import cut_agent  # noqa: E402
from kurgu.analyze.cutter import bitten_words, build_cleanup_cuts, voiced_ranges  # noqa: E402
from kurgu.analyze.fillers import analyze_disfluencies  # noqa: E402
from kurgu.analyze.relisten import repair, whisper_listener  # noqa: E402
from kurgu.core.config import load_preset  # noqa: E402
from kurgu.core.project_store import Project  # noqa: E402
from kurgu.core.timeline import Transcript, Word, complement, intersect, merge_ranges  # noqa: E402


TOLERANCE = 0.3  # sn; bundan küçük fark kenar oynamasıdır


def total(r) -> float:
    return sum(b - a for a, b in r)


class NeedsListening(RuntimeError):
    pass


def heard(project, cached_only: bool = False) -> Transcript:
    """Yeniden dinlenmiş transkript. Ham sonuç parça başına saklanır: birleştirme kuralı değişince ses yeniden dinlenmez."""
    cache = ROOT / ".cache" / "relisten" / f"{project.id}.json"
    known = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    real = None

    def listen(parts):
        nonlocal real
        key = lambda r: f"{r[0]:.3f}-{r[1]:.3f}"
        miss = [r for r in parts if key(r) not in known]
        if miss and cached_only:
            raise NeedsListening(f"{len(miss)} parça yeniden dinlenmeli (--check olmadan bir kez çalıştır)")
        if miss:
            real = real or whisper_listener(project.audio)
            for r, ws in zip(miss, real(miss)):
                known[key(r)] = [w.model_dump() for w in ws]
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(known, ensure_ascii=False), encoding="utf-8")
        return [[Word.model_validate(w) for w in known[key(r)]] for r in parts]

    tr = project.transcript()
    vad = [tuple(r) for r in project.load_analysis("vad")]
    repair(tr, vad, listen, voiced=voiced_ranges(project.audio, vad))
    return tr


def timed(payload: dict) -> dict:
    """Her model çağrısının süresini ve seçtiği araçları anında yazar."""
    from kurgu.agent.llm import _post_chat

    t = time.time()
    d = _post_chat(payload)
    m = d.get("message", {})
    calls = [(c["function"]["name"], c["function"].get("arguments")) for c in m.get("tool_calls") or []]
    print(f"   {time.time() - t:5.0f} sn  okunan {d.get('prompt_eval_count')}  yazılan {d.get('eval_count')}  "
          f"{json.dumps(calls, ensure_ascii=False)} {m.get('content', '')[:200]}", flush=True)
    return d


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("projects", nargs="*")
    ap.add_argument("--stage", choices=["current", "rules", "agent"], default="rules")
    ap.add_argument("--model")
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--check", action="store_true", help="Taban puanla karşılaştır; ses ve dil modeli yüklemez")
    ap.add_argument("--save", action="store_true", help="İyileşen puanları taban olarak kaydet")
    ap.add_argument("--show", action="store_true", help="Kalan metni yaz")
    a = ap.parse_args()
    if a.check and a.stage == "agent":
        ap.error("--check yalnızca rules / current ile çalışır")
    base_file = ROOT / "scripts" / "cut_baseline.json"
    base = json.loads(base_file.read_text(encoding="utf-8")) if base_file.exists() else {}
    worse: list[str] = []
    ref_file = ROOT / "scripts" / "cut_refs.json"
    refs = json.loads(ref_file.read_text(encoding="utf-8")) if ref_file.exists() else {}
    if not refs and not a.projects:
        print("ölçülmedi: scripts/cut_refs.json yok (biçimi bu dosyanın başında)")
        return
    # referansı olmayan projeler de adıyla istenirse çalışır (puan yerine metne bakılır)
    ids = [p.id for p in Project.list_all() if any(x in p.id for x in a.projects)] if a.projects else list(refs)
    for pid in ids:
        ref = refs.get(pid)
        try:
            project = Project.open(pid)
        except Exception as e:
            print(f"{pid}: atlandı ({e})")
            continue
        t0 = time.time()
        vad = [tuple(r) for r in project.load_analysis("vad")]
        s = None
        if a.stage == "current":
            tr, cuts = project.transcript(), project.timeline().cuts
            dur = project.timeline().source.duration
        else:
            try:
                tr = heard(project, a.check)
            except NeedsListening as e:
                print(f"{pid[16:50]:34} ölçülemedi: {e}")
                worse.append(pid)
                continue
            dur = project.timeline().source.duration
            analyze_disfluencies(tr)
            if a.stage == "agent":
                s = cut_agent.run(cut_agent.CutSession.from_marks(tr), a.model, chat=timed if a.trace else None)
                cut_agent.apply(s)
            cuts = build_cleanup_cuts(tr, dur, load_preset(project.info.preset).cleanup, vad,
                                      voiced=voiced_ranges(project.audio, vad))
        keep = complement([(c.start, c.end) for c in cuts], 0.0, dur)
        want = merge_ranges([tuple(x) for x in ref["keep"]]) if ref else keep
        judged = complement([tuple(x) for x in (ref or {}).get("either", [])], 0.0, dur)  # iki karar da doğruysa sayılmaz
        junk = intersect(intersect(intersect(keep, vad), complement(want, 0.0, dur)), judged)
        lost = intersect(intersect(intersect(want, vad), complement(keep, 0.0, dur)), judged)
        big = lambda rs: [f"{x:.1f}-{y:.1f}" for x, y in rs if y - x > 0.4]
        print(f"{pid[16:50]:34} çöp {total(junk):5.1f} sn {big(junk)}  kayıp {total(lost):5.1f} sn {big(lost)}  "
              f"[{time.time() - t0:.0f} sn]")
        bitten = bitten_words(project.audio, tr, cuts, vad)
        if bitten:
            print("   KELİME ISIRILDI:", ", ".join(f'"{w}" {t:.2f} ({d:.2f} sn)' for w, t, d in bitten))
            if a.check:
                worse.append(pid)
        if ref:
            now, old = [round(total(junk), 1), round(total(lost), 1)], base.get(a.stage, {}).get(pid)
            if bitten and a.save:
                pass  # kelime yiyen sonuç taban olamaz
            elif old and (now[0] > old[0] + TOLERANCE or now[1] > old[1] + TOLERANCE):
                print(f"   KÖTÜLEŞTİ: çöp {old[0]} -> {now[0]}, kayıp {old[1]} -> {now[1]}")
                worse.append(pid)
            elif a.save and (now[1] <= 3.0 if not old else now[0] <= old[0] and now[1] <= old[1]):
                base.setdefault(a.stage, {})[pid] = now
        if s and a.trace:
            for t in s.trace:
                print(f"   {t['tool']} {json.dumps(t['args'], ensure_ascii=False)}\n      -> {t['result'][:400]}")
            print("  ", s.log, "\n   kalan sorunlar:", cut_agent.problems(s))
        if a.show and a.stage != "current":
            s = s or cut_agent.CutSession.from_marks(tr)
            print(cut_agent.script(s), "\n   sorunlar:", *cut_agent.problems(s), sep="\n   ")
    if a.save:
        base_file.write_text(json.dumps(base, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if a.check:
        print("SONUÇ:", f"{len(set(worse))} video kötüleşti ya da ölçülemedi" if worse else "hiçbir video kötüleşmedi")
        sys.exit(1 if worse else 0)


if __name__ == "__main__":
    main()
