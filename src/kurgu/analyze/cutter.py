"""Transkript + VAD'dan otomatik temizleme kesimleri üretir."""

from __future__ import annotations

from ..core.config import CleanupCfg
from ..core.timeline import (
    Cut,
    CutReason,
    Transcript,
    complement,
    intersect,
    merge_ranges,
)


def _overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    return max(0.0, min(a[1], b[1]) - max(a[0], b[0]))


def voiced_ranges(audio, vad: list[tuple[float, float]], drop_db: float = 16.0,
                  beyond: float = 0.6) -> list[tuple[float, float]]:
    """VAD bölgelerini sesin gerçekten duyulduğu yere taşır: uçlardaki sessizlik payı atılır; ses bölgenin dışında
    kesintisiz sürüyorsa (VAD'in kaçırdığı kelime başı/sonu) en çok `beyond` sn dışarı uzanır."""
    import numpy as np

    from .audio_io import SR, load_wav16k

    x, hop, out = load_wav16k(audio), int(0.02 * SR), []

    def db(a: float, b: float):
        seg = x[int(a * SR):int(b * SR)]
        n = len(seg) // hop
        return 20 * np.log10(np.sqrt((seg[:n * hop].reshape(n, hop) ** 2).mean(axis=1)) + 1e-6)

    def run(levels, floor: float) -> int:
        """Baştan başlayarak sesin sürdüğü kare sayısı; 160 ms'ye kadar düşüş sesi bitirmez
        (patlamalı ünsüzde ağız kapanır: "kap bir" iki parça duyulur)."""
        last, quiet = 0, 0
        for k, v in enumerate(levels, 1):
            last, quiet = (k, 0) if v > floor else (last, quiet + 1)
            if quiet > 8:
                break
        return last

    for i, (a, b) in enumerate(vad):
        lv = db(a, b)
        if not len(lv):
            continue
        floor = np.percentile(lv, 75) - drop_db
        loud = np.flatnonzero(lv > floor)
        lo, hi = a + loud[0] * 0.02, min(b, a + (loud[-1] + 1) * 0.02)
        if lo - a < 0.04:
            before = max(vad[i - 1][1] if i else 0.0, a - beyond)
            lo = a - run(db(before, a)[::-1], floor) * 0.02
        if b - hi < 0.04:
            after = min(vad[i + 1][0] if i + 1 < len(vad) else len(x) / SR, b + beyond)
            hi = b + run(db(b, after), floor) * 0.02
        out.append((round(float(lo), 3), round(float(hi), 3)))
    return out


def bitten_words(audio, tr: Transcript, cuts: list[Cut], vad: list[tuple[float, float]], drop_db: float = 20.0,
                 edge: float = 0.1, least: float = 0.06) -> list[tuple[str, float, float]]:
    """Denetim: sessizlik diye kesilen ama içinde tutulan bir kelimenin sesi olan yerler (kelime, başlangıç, süre).

    VAD'e değil ses düzeyine bakar; VAD'in kaçırdığı kelimeyi VAD ile ölçen puan da göremez. Eşik, kaydın kendi
    konuşma düzeyine göredir. `edge` kelime zamanının payı, `least` sayılmaya değer en kısa sestir."""
    import numpy as np

    from .audio_io import SR, load_wav16k

    x, hop = load_wav16k(audio), int(0.02 * SR)
    n = len(x) // hop
    lv = 20 * np.log10(np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1)) + 1e-6)
    spoken = [lv[int(a / 0.02):int(b / 0.02)] for a, b in vad]
    if not spoken:
        return []
    loud = lv > np.percentile(np.concatenate(spoken), 75) - drop_db
    dropped = [(w.start, w.end) for w in tr.words if w.is_filler or w.is_stutter or w.is_retake]
    silent = [(c.start, c.end) for c in cuts if c.reason in (CutReason.silence, CutReason.trim)]
    out = []
    for w in tr.words:
        if (w.start, w.end) in dropped:
            continue
        span = intersect([(max(0.0, w.start - edge), w.end + edge)], silent)
        for a, b in intersect(span, complement(merge_ranges(dropped), 0.0, tr.duration or w.end + 1)):
            hits = np.flatnonzero(loud[int(round(a / 0.02)):int(round(b / 0.02))])
            if len(hits) * 0.02 >= least:
                out.append((w.text, round(a + float(hits[0]) * 0.02, 2), round(len(hits) * 0.02, 2)))
    return out


def _reach(keep: list[tuple[float, float]], voiced: list[tuple[float, float]],
           words: list[tuple[float, float]], far: float = 0.35) -> list[tuple[float, float]]:
    """Whisper kelimenin ucunu erken bitirebilir / geç başlatabilir. Aynı seste, araya başka kelime girmeden
    `far` saniye içinde bitiyorsa kenar sesin gerçek ucuna taşınır."""
    out = []
    for a, b in keep:
        for x, y in voiced:
            if x < b < y and y - b <= far and not any(b - 0.05 <= s < y and e > b + 0.05 for s, e in words):
                b = y
            if x < a < y and a - x <= far and not any(x < e <= a + 0.05 and s < a - 0.05 for s, e in words):
                a = x
        out.append((a, b))
    return merge_ranges(out)


def build_cleanup_cuts(
    tr: Transcript,
    duration: float,
    cfg: CleanupCfg,
    vad: list[tuple[float, float]] | None = None,
    onset_pad: float = 0.20,
    voiced: list[tuple[float, float]] | None = None,
) -> list[Cut]:
    """Tutulacak konuşmayı belirler, geri kalanı gerekçesiyle birlikte kesim olarak döndürür.

    1. Tutulacak kelimeler: dolgu/kekeleme/retake olmayanlar (ayarlara göre).
    2. Whisper kelime sınırları sessizliğe taşabilir; VAD varsa kelime aralıkları VAD konuşma
       bölgeleriyle (biraz genişletilmiş) kesiştirilir.
    3. Konuşmanın etrafına `padding` eklenir, `silence_min`'den kısa boşluklar kapatılır
       (doğal nefes payı korunur).
    4. Kalan her şey kesimdir; nedeni içeriğine göre etiketlenir.
    """
    def removable(w) -> bool:
        return (
            (cfg.remove_fillers and w.is_filler)
            or (cfg.remove_stutters and w.is_stutter)
            or (cfg.remove_retakes and w.is_retake)
        )

    keep_words = [(w.start, w.end) for w in tr.words if not removable(w)]
    keep = merge_ranges(keep_words)

    if vad:
        # VAD konuşmanın başlangıcını geç yakalayabiliyor (yumuşak ünsüzler: s, f, h, p): başlangıçta daha geniş pay,
        # yoksa sessizlik kesimi kelimenin ilk hecesini yer ("Peki" -> "eki"). Ölçülen ses VAD'den genişse o geçerlidir.
        vad_wide = merge_ranges([(a - onset_pad, b + 0.12) for a, b in vad] + list(voiced or []))
        clipped = intersect(keep, vad_wide)
        # VAD bir kelimeyi tamamen kaçırdıysa kelimeyi yine de koru
        lost = [r for r in keep if not any(_overlap(r, c) > 0 for c in clipped)]
        keep = merge_ranges(clipped + lost)
    if voiced:
        keep = _reach(keep, voiced, [(w.start, w.end) for w in tr.words])
    protected = list(keep)  # kesimlerin asla dokunmayacağı konuşma
    if vad and not cfg.remove_unworded_speech:
        keep = merge_ranges(keep + list(vad))

    pad = cfg.padding
    keep = merge_ranges([(max(0.0, a - pad), min(duration, b + pad)) for a, b in keep])
    keep = merge_ranges(keep, gap=cfg.silence_min)

    # Çıkarılan kelimeler kısa bir boşlukla tutulan kısma yapıştıysa yukarıdaki birleştirme onları
    # geri getirebilir; bu yüzden çıkarılacak kelimeleri açıkça tekrar kes.
    removed = [(w.start, w.end, w) for w in tr.words if removable(w)]
    cut_ranges = complement(keep, 0.0, duration)
    for s, e, _ in removed:
        cut_ranges.append((s, e))
    cut_ranges = merge_ranges(cut_ranges)

    # Kesimlerin tutulan konuşmayı ısırmadığından emin ol (komşu kelime çakışmaları)
    final: list[tuple[float, float]] = []
    for c in cut_ranges:
        pieces = complement(protected, c[0], c[1])
        final.extend(p for p in pieces if p[1] - p[0] >= 0.04)

    def word_reason(w) -> CutReason:
        return CutReason.retake if w.is_retake else CutReason.stutter if w.is_stutter else CutReason.filler

    cuts: list[Cut] = []
    for a, b in final:
        # aralığı: çıkarılan kelimelerin kapladığı parçalar + aradaki sessizlik olarak böl
        inside = sorted(((max(s, a), min(e, b), w) for s, e, w in removed if e > a and s < b), key=lambda x: (x[0], x[1]))
        pieces: list[tuple[float, float, CutReason]] = []
        t = a
        for s, e, w in inside:
            if s > t + 0.02:
                pieces.append((t, s, CutReason.silence))
            pieces.append((max(s, t), e, word_reason(w)))
            t = max(t, e)
        if b > t + 0.02:
            pieces.append((t, b, CutReason.silence))
        for s, e, reason in pieces:
            if e - s < 0.01:
                continue
            if reason == CutReason.silence:
                if vad and sum(_overlap((s, e), r) for r in vad) > 0.25:
                    reason = CutReason.unworded
                elif s <= 0.001 or e >= duration - 0.001:
                    reason = CutReason.trim
            cuts.append(Cut(start=round(s, 3), end=round(e, 3), reason=reason))
    return cuts


def summarize_cuts(cuts: list[Cut]) -> dict[str, float]:
    out: dict[str, float] = {}
    for c in cuts:
        out[c.reason.value] = round(out.get(c.reason.value, 0.0) + (c.end - c.start), 2)
    return out
