"""Yeniden dinleme: konuşma tanımanın sıkıştırdığı bölümleri parça parça tekrar yazıya döker.

Whisper, art arda gelen benzer denemeleri ("Önce hamuru ..." / "Bir daha." / "Önce hamuru ...") tek geçişte
çoğu zaman atlar ve aradaki süreyi komşu bir kelimeye yazar: bir kelime 10 saniyeden uzun sürüyor görünür.
Metne bakan hiçbir kural ya da model bunu göremez; başarısız denemeler videoda kalır.

Belirti ölçülebilir: kelime olamayacak kadar uzun süre, ya da ses varken yazıya dökülmemiş bölüm.
Çözüm: o bölge duraklamalardan bölünür ve her parça tek başına yazıya dökülür.
"""

from __future__ import annotations

from typing import Callable

from ..core.timeline import Transcript, Word

Ranges = list[tuple[float, float]]
# parçalar -> her parçanın kelimeleri (kaynak zamanıyla)
Listener = Callable[[Ranges], list[list[Word]]]

MAX_WORD = 1.6  # sn; bundan uzun "kelime" büyük olasılıkla başka sözleri de yutmuştur
MIN_VOICED = 0.4  # sn; sessizlik payı atılmış (voiced) bölgelerde aynı ölçü: tek bir kelime bile kaçmasın
MIN_UNHEARD = 0.8  # sn; ses olduğu halde yazıya dökülmemiş en kısa bölüm


def _speech_in(vad: Ranges, a: float, b: float) -> float:
    return sum(max(0.0, min(b, y) - max(a, x)) for x, y in vad)


def suspicious(tr: Transcript, vad: Ranges, voiced: Ranges | None = None) -> Ranges:
    """Metnin sese uymadığı aralıklar: aşırı uzun kelimeler ve yazıya dökülmemiş konuşma.

    voiced: cutter.voiced_ranges. Verilirse "[Fidanları] yalnızca ..." gibi hiç yazılmamış tek kelimeler de bulunur."""
    out: Ranges = []
    for w in tr.words:
        if w.end - w.start > MAX_WORD:
            out.append((w.start, w.end))
    prev = 0.0
    for w in [*tr.words, None]:
        a, b = prev, (w.start if w else tr.duration)
        if b - a > MIN_UNHEARD and _speech_in(vad, a, b) > MIN_UNHEARD:
            out.append((a, b))
        for x, y in voiced or []:
            if min(b, y) - max(a, x) >= MIN_VOICED:
                out.append((max(a, x), min(b, y)))
        prev = max(prev, w.end) if w else prev
    out.sort()
    merged: list[list[float]] = []
    for a, b in out:
        if merged and a - merged[-1][1] < 1.0:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def chunks(vad: Ranges, a: float, b: float, pause: float = 0.45, pad: float = 0.15) -> Ranges:
    """[a, b] ile kesişen konuşma bölgelerini duraklamalardan ayrılmış parçalara toplar."""
    regs = [r for r in vad if r[1] > a and r[0] < b]
    out: list[list[float]] = []
    for x, y in regs:
        if out and x - out[-1][1] < pause:
            out[-1][1] = y
        else:
            out.append([x, y])
    res = []
    for i, (x, y) in enumerate(out):  # pay, komşu parçanın sesine taşmaz
        lo = out[i - 1][1] if i else 0.0
        hi = out[i + 1][0] if i + 1 < len(out) else y + pad
        res.append((max(x - pad, lo), min(y + pad, hi)))
    return res


GAP = 1.2  # sn; parçalar arasına konan sessizlik


def pack(parts: Ranges, limit: float = 27.0) -> list[list[int]]:
    """Parçaları Whisper'ın 30 sn'lik penceresine sığan kayıtlara dağıtır (tek tek çalıştırmaktan kat kat hızlı).
    Komşu parçalar farklı kayıtlara düşer: art arda gelen benzer denemeler yan yana gelirse yine sıkıştırılır."""
    cost = [b - a + GAP for a, b in parts]
    k = max(1, min(len(parts), 2), int(-(-sum(cost) // limit)))
    while True:
        groups = [[i for i in range(len(parts)) if i % k == g] for g in range(k)]
        if k >= len(parts) or all(sum(cost[i] for i in g) <= limit for g in groups):
            return [g for g in groups if g]
        k += 1


def whisper_listener(audio) -> Listener:
    from ..core.config import get_config
    from ..core.models import manager
    from .asr import _load_model, join_suffixes
    from .audio_io import SR, load_wav16k

    cfg = get_config()
    data = load_wav16k(audio)

    def listen(parts: Ranges) -> list[list[Word]]:
        import numpy as np

        model = manager().get(f"asr:{cfg.models.asr}", _load_model, cfg.models.asr)
        out: list[list[Word]] = [[] for _ in parts]
        quiet = np.zeros(int(GAP * SR), np.float32)
        for group in pack(parts):
            buf, spans, t = [quiet], [], GAP
            for i in group:
                a, b = parts[i]
                x = data[int(a * SR):int(b * SR)]
                spans.append((t, t + len(x) / SR, i))
                buf += [x, quiet]
                t += len(x) / SR + GAP
            segs, _ = model.transcribe(np.concatenate(buf), language=cfg.language, word_timestamps=True,
                                       condition_on_previous_text=False, beam_size=5, vad_filter=False,
                                       temperature=[0.0, 0.2])
            for w in (w for s in segs for w in s.words or [] if w.word.strip()):
                mid = (float(w.start) + float(w.end)) / 2
                lo, hi, i = min(spans, key=lambda s: max(s[0] - mid, mid - s[1], 0.0))
                a, b = parts[i]
                x = min(max(a + float(w.start) - lo, a), b - 0.02)
                y = min(max(a + float(w.end) - lo, x + 0.02), b)
                out[i].append(Word(id=0, text=w.word.strip(), start=round(x, 3), end=round(y, 3),
                                   prob=round(float(w.probability), 3)))
        return [join_suffixes(ws) for ws in out]

    return listen


def _home(w: Word, regions: Ranges) -> int:
    """Kelimenin sesinin çoğunun bulunduğu bölge; hiç ses yoksa en yakın bölge (Whisper sınırları kayabilir)."""
    ov = [min(w.end, y) - max(w.start, x) for x, y in regions]
    return max(range(len(regions)), key=lambda i: ov[i])


def _strays(was: list[Word], new: list[Word]) -> tuple[list[Word], list[Word]]:
    """Yeni sonuçta duyulmayan baş ve son kelimeler. Whisper komşu bölgenin kelimesini bu bölgeye yazmış olabilir:
    "tadına bayılmıştı. Elma" (sessizlik) "ile armut ..." -> "Elma" sonraki bölgenindir."""
    from .fillers import _close, normalize

    a, b = [normalize(w.text) for w in was], [normalize(w.text) for w in new]
    if not a or not b:
        return [], []
    first = next((i for i, x in enumerate(a) if _close(x, b[0])), 0)
    last = next((i for i in range(len(a) - 1, -1, -1) if _close(a[i], b[-1])), len(a) - 1)
    lone = lambda ws: ws if len(ws) <= 3 and not any(_close(normalize(w.text), y) for w in ws for y in b) else []
    return lone(was[:first]), lone(was[last + 1:])


def repair(tr: Transcript, vad: Ranges, listen: Listener, max_chunks: int = 40,
           voiced: Ranges | None = None) -> list[dict]:
    """Şüpheli aralıkları yeniden dinleyip transkripti yerinde düzeltir. Yapılan değişiklikleri döndürür.

    Bir parça ancak sesi eskisinden iyi açıklıyorsa değiştirilir (boş ya da daha az kelimeli sonuç alınmaz)."""
    from .asr import build_sentences

    if not vad or not tr.words:
        return []
    every = chunks(vad, 0.0, max(tr.duration, vad[-1][1]) + 1.0)
    bad = suspicious(tr, vad, voiced)
    todo = [i for i, (x, y) in enumerate(every)
            if any(min(y, b) - max(x, a) > 0.2 or a < b and x <= b <= y for a, b in bad)][:max_chunks]
    if not todo:
        return []
    old: dict[int, list[Word]] = {}
    stretched = [w for w in tr.words if w.end - w.start > MAX_WORD]
    for w in tr.words:
        if w not in stretched:
            old.setdefault(_home(w, every), []).append(w)
    log: list[dict] = []
    taken: dict[int, list[Word]] = {}
    for i, new in zip(todo, listen([every[i] for i in todo])):
        was = old.get(i, [])
        if new and len(new) >= 0.85 * len(was):  # bölünmüş bir özel ad birleşebilir: az kelime daha doğru olabilir
            taken[i] = new
            log.append({"start": round(every[i][0], 2), "end": round(every[i][1], 2),
                        "before": " ".join(w.text for w in was), "after": " ".join(w.text for w in new)})
    if not taken:
        return []
    # Bölgeye yanlışlıkla yazılmış komşu kelimeler: komşu bölge biraz erken başlatılıp dinlenir. Orada da
    # duyulmazsa kelime olduğu yerde kalır; doğrulanmayan hiçbir söz sessizce silinmez.
    from .fillers import _close, normalize

    rescued: list[Word] = []
    moved: dict[int, list[Word]] = {}
    for i, new in taken.items():
        head, tail = _strays(old.get(i, []), new)
        for ws, j in ((head, i - 1), (tail, i + 1)):
            if ws and 0 <= j < len(every) and j not in taken:
                moved.setdefault(j, []).extend(ws)
            else:
                rescued += ws
    wide = {j: (max(every[j - 1][1] if j else 0.0, every[j][0] - 0.4), every[j][1]) for j in moved}
    for j, new in zip(moved, listen(list(wide.values())) if wide else []):
        was, heard = old.get(j, []), [normalize(w.text) for w in new]
        if len(new) >= 0.85 * len(was) and all(any(_close(normalize(w.text), y) for y in heard) for w in moved[j]):
            taken[j] = new
            rescued += [w for ws in _strays(was, new) for w in ws]  # uçta duyulmayan söz kalır
            log.append({"start": round(wide[j][0], 2), "end": round(wide[j][1], 2),
                        "before": " ".join(w.text for w in was), "after": " ".join(w.text for w in new)})
        else:
            rescued += moved[j]

    for i, new in taken.items():  # kısa kaydın sonunda Whisper noktalama uydurur ("yalnızca..."); eskisi geçerlidir
        was = old.get(i, [])
        if was and normalize(was[-1].text) == normalize(new[-1].text):
            new[-1].text = was[-1].text

    drop = {id(w) for i in taken for w in old.get(i, [])}
    for w in stretched:  # uzun kelimenin sesi yeniden dinlendiyse sonuç onu zaten içerir
        heard = sum(max(0.0, min(w.end, every[i][1]) - max(w.start, every[i][0])) for i in taken)
        if heard > 0.5 * _speech_in(vad, w.start, w.end):
            drop.add(id(w))
    drop -= {id(w) for w in rescued}
    words = [w for w in tr.words if id(w) not in drop] + [w for new in taken.values() for w in new]
    tr.words = sorted(words, key=lambda w: (w.start, w.end))
    for i, w in enumerate(tr.words):
        w.id = i
    tr.sentences = build_sentences(tr.words)
    return log
