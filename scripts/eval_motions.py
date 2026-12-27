"""Animasyon aracının kalitesini ölçer. Projeleri DEĞİŞTİRMEZ, render etmez.

Kullanım:
  uv run python scripts/eval_motions.py <proje> ...            # modele sorar, sonucu saklar ve ölçer
  uv run python scripts/eval_motions.py <proje> ... --rounds 2 # her videoda iki tur (model her seferinde farklı yanıtlar)
  uv run python scripts/eval_motions.py <proje> ... --replay   # saklanan yanıtlarla: yalnızca kural değişikliğini dener
  --wait http://127.0.0.1:8766  o adresteki uygulamada iş sürerken bekler (aynı modeli ve belleği paylaşmasınlar)
  KURGU_SRC=<klasör>            başka bir sürümün kodunu ölçer (önce/sonra karşılaştırması)
  --tag <ad>  sonuçları ayrı adla saklar;  --cards  her kartı o sırada söylenenle birlikte yazar

Ölçülenler:
  kart/dk   dakikaya düşen animasyon
  boşluk    animasyonsuz en uzun bölüm (sn)
  dayanak   kartta yazan kelimelerin, kart ekrandayken (±3 sn) gerçekten söylenen oranı
  uydurma   kelimelerinin yarısından azı o sırada söylenen kart sayısı
  gecikme   kartın yazdığı ilk kelimenin söylenmesiyle kartın çıkışı arasındaki fark (ortanca, sn)
  tekrar    aynı metni ikinci kez gösteren kart sayısı

Sonuçlar kişisel videolardan geldiği için .cache altında kalır (depoya girmez).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, os.environ.get("KURGU_SRC") or str(ROOT / "src"))

from kurgu.agent import animator  # noqa: E402
from kurgu.agent.animator import _stem  # noqa: E402
from kurgu.agent.planner import kept_sentences  # noqa: E402
from kurgu.core.project_store import Project  # noqa: E402
from kurgu.generate.motion_gfx import list_templates, motion_span  # noqa: E402

STOP = {_stem(w) for w in "ve bir bu şu o da de ile için çok en ne mi mı ki ama gibi daha her ya veya olan olarak".split()}


def texts_of(tpl, params: dict) -> list[str]:
    """Kartın ekranda gösterdiği bütün metinler (ikon ve konum gibi ayarlar hariç)."""
    out: list[str] = []
    for name, spec in tpl.spec.get("params", {}).items():
        v = params.get(name)
        if v is None or spec.get("type") in ("icon", "enum") or name in ("min", "max", "threshold"):
            continue
        for x in v if isinstance(v, list) else [v]:
            if isinstance(x, dict):
                out += [str(x[k]) for k in x if x[k] and (spec.get("item", {}).get(k) or {}).get("type") != "icon"]
            else:
                out.append(f"{x:g}" if isinstance(x, float) else str(x))
    return [t for t in out if t.strip()]


def stems(texts: list[str]) -> list[str]:
    return [s for t in texts for w in animator._words(t) if (s := _stem(w)) and s not in STOP and (len(s) > 2 or s.isdigit())]


def same(a: str, b: str) -> bool:
    return a == b or min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))


def measure(tl, tr) -> dict:
    tm, words, tpls = tl.time_map(), tr.word_map(), list_templates()
    said = [(tm.to_out(w.start, "next"), _stem(w.text), w.text) for w in tr.words if tm.to_out((w.start + w.end) / 2) is not None]
    cards, shown = [], Counter()
    for m in tl.motions:
        sp = motion_span(m, tl, words, tm)
        if not sp or m.template not in tpls:
            continue
        ks = stems(texts_of(tpls[m.template], m.params))
        near = [(t, s) for t, s, _ in said if sp[0] - 3 <= t <= sp[1] + 3]
        hits = [k for k in ks if any(same(k, s) for _, s in near)]
        first = [min(abs(t - sp[0]) for t, s in near if same(k, s)) for k in hits]
        key = " ".join(sorted(set(ks)))
        shown[key] += 1
        cards.append({"at": round(sp[0], 1), "to": round(sp[1], 1), "tpl": m.template,
                      "text": " / ".join(texts_of(tpls[m.template], m.params)), "support": len(hits) / len(ks) if ks else 0.0,
                      "lag": min(first) if first else None, "repeat": shown[key] > 1,
                      "speech": " ".join(x for t, _, x in said if sp[0] - 1.5 <= t <= sp[1] + 1)})
    cards.sort(key=lambda c: c["at"])
    dur = tl.output_duration()
    edges = [0.0] + [x for c in cards for x in (c["at"], c["to"])] + [dur]
    lags = [c["lag"] for c in cards if c["lag"] is not None]
    return {"dur": round(dur), "cards": cards, "per_min": len(cards) / dur * 60,
            "gap": max(b - a for a, b in zip(edges[::2], edges[1::2])),
            "support": sum(c["support"] for c in cards) / len(cards) if cards else 0.0,
            "made_up": sum(c["support"] < 0.5 for c in cards), "lag": median(lags) if lags else None,
            "repeat": sum(c["repeat"] for c in cards), "kinds": dict(Counter(c["tpl"] for c in cards))}


def wait_idle(url: str | None) -> None:
    """Uygulamada iş sürdükçe bekler; uygulama kapalıysa beklemez."""
    def get(path: str):
        with urllib.request.urlopen(url.rstrip("/") + path, timeout=20) as r:
            return json.load(r)

    told = False
    while url:
        try:
            busy = any(j["status"] in ("running", "queued") for p in get("/api/projects") for j in get(f"/api/projects/{p['id']}").get("jobs") or [])
        except TimeoutError:
            busy = True
        except OSError:
            busy = False
        if not busy:
            return
        if not told:
            print("   uygulama meşgul, bekleniyor", flush=True)
            told = True
        time.sleep(30)


def run(pid: str, cache: Path, replay: bool, wait: str | None = None) -> tuple[dict, dict]:
    project = Project.open(pid)
    tl = project.timeline().model_copy(deep=True)
    tl.motions, tr, report = [], project.transcript(), {}
    log = json.loads(cache.read_text("utf-8")) if replay else []
    real, asked = animator.chat_json, []

    def ask(messages, schema, **kw):
        if replay:
            if not log:
                raise RuntimeError("saklanan yanıt bitti")
            got = log.pop(0)
        else:
            wait_idle(wait)
            t = time.time()
            got = real(messages, schema, **kw).model_dump()
            print(f"   model {time.time() - t:4.0f} sn, {len(got.get('motions', []))} öneri", flush=True)
        asked.append(got)
        if not replay:  # yarıda kesilirse alınan yanıtlar kaybolmasın
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(asked, ensure_ascii=False), "utf-8")
        return schema.model_validate(got)

    animator.chat_json = ask
    try:
        animator.plan_motions(project, tl, tr, report=report)
    finally:
        animator.chat_json = real
    return measure(tl, tr), report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("projects", nargs="+")
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--tag", default="son")
    ap.add_argument("--replay", action="store_true")
    ap.add_argument("--wait")
    ap.add_argument("--cards", action="store_true")
    a = ap.parse_args()
    rows = []
    for pid in a.projects:
        for r in range(1, a.rounds + 1):
            cache = ROOT / ".cache" / "motions" / a.tag / f"{pid}-{r}.json"
            print(f"{pid[16:50]} tur {r}", flush=True)
            try:
                m, rep = run(pid, cache, a.replay, a.wait)
            except Exception as e:
                print("   atlandı:", str(e)[:200], flush=True)
                continue
            rows.append(m)
            print(f"   {m['dur']} sn, {len(m['cards'])} kart ({m['per_min']:.1f}/dk), boşluk {m['gap']:.0f} sn, dayanak %{m['support'] * 100:.0f}, "
                  f"uydurma {m['made_up']}, gecikme {m['lag'] if m['lag'] is None else round(m['lag'], 1)}, tekrar {m['repeat']}, {m['kinds']}")
            for x in rep.get("rejected", []):
                print("   red:", x)
            if a.cards:
                for c in m["cards"]:
                    print(f"   [{c['at']:.0f}-{c['to']:.0f}] {c['tpl']} %{c['support'] * 100:.0f}: {c['text']}\n        konuşma: {c['speech']}")
            sys.stdout.flush()
    if rows:
        n, cards = len(rows), sum(len(m["cards"]) for m in rows)
        lags = [m["lag"] for m in rows if m["lag"] is not None]
        print(f"\nTOPLAM {n} tur: {cards} kart, {cards / sum(m['dur'] for m in rows) * 60:.1f}/dk, "
              f"en uzun boşluk ort. {sum(m['gap'] for m in rows) / n:.0f} sn, "
              f"dayanak %{sum(c['support'] for m in rows for c in m['cards']) / max(cards, 1) * 100:.0f}, "
              f"uydurma {sum(m['made_up'] for m in rows)}, tekrar {sum(m['repeat'] for m in rows)}, "
              f"gecikme {sum(lags) / max(len(lags), 1):.1f} sn")


if __name__ == "__main__":
    main()
