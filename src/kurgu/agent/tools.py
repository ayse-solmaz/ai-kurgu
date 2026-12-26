"""Ajan araçları: timeline üzerinde güvenli, tipli düzenleme işlemleri.

Kullanıcı zamanları ÇIKTI videosuna göre söyler ("ilk 5 saniye", "0:20'de"). Araçlar bu
zamanları kaynak zamana ve kelime ID'lerine çevirir; böylece sonraki kesimlerde öğeler kaymaz.

Araç tasarım ilkeleri (model yalnızca aracın söylediğini bilir):
- Yer, saniye yerine konuşmadaki ifadeyle (`phrase`) verilebilir; hesabı kod yapar.
- Her araç GERÇEKTE ne olduğunu döndürür: öğe hangi saniyelerde, hangi sözlerin üstünde, neyle çakışıyor.
- Hata mesajı düzeltmeye yeter: neyin yanlış olduğu + geçerli seçenekler.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from ..core.project_store import Project
from ..core.timeline import (
    Anchor,
    BRoll,
    CutReason,
    Music,
    TextOverlay,
    Timeline,
    Transcript,
    Zoom,
)


class ToolError(Exception):
    """Modele gösterilecek, düzeltmeyi anlatan hata."""


@dataclass
class ToolContext:
    project: Project
    tl: Timeline
    tr: Transcript | None
    actions: list[str] = field(default_factory=list)
    changed: bool = False
    broll_dirty: list[str] = field(default_factory=list)
    motion_dirty: list[str] = field(default_factory=list)

    # ------------------------------------------------------------- zaman yardımcıları

    def out_to_anchor(self, a: float, b: float) -> Anchor:
        tm = self.tl.time_map()
        sa, sb = tm.to_src(max(a, 0.0)), tm.to_src(max(b, a + 0.1))
        if self.tr and self.tr.words:
            inside = [w for w in self.tr.words if w.end > sa and w.start < sb
                      and tm.to_out((w.start + w.end) / 2, "strict") is not None]
            if inside:
                return Anchor(word_start=inside[0].id, word_end=inside[-1].id, start=sa, end=sb)
        return Anchor(start=sa, end=sb)

    def out_span(self, anchor: Anchor) -> tuple[float, float] | None:
        words = self.tr.word_map() if self.tr else {}
        try:
            a, b = anchor.resolve(words)
        except ValueError:
            return None
        return self.tl.time_map().range_to_out(a, b)

    def kept_words(self) -> list:
        tm = self.tl.time_map()
        return [w for w in (self.tr.words if self.tr else [])
                if tm.to_out((w.start + w.end) / 2, "strict") is not None]

    def items(self) -> list[tuple[str, Any]]:
        return [(k, x) for k in ("brolls", "motions", "texts", "zooms", "voiceovers") for x in getattr(self.tl, k)]

    def get(self, item_id: str) -> tuple[str, Any]:
        for kind, x in self.items():
            if x.id == item_id:
                return kind, x
        ids = ", ".join(x.id for _, x in self.items()) or "hiç öğe yok"
        raise ToolError(f"{item_id} bulunamadı. Var olanlar: {ids}")

    def item_span(self, kind: str, x) -> tuple[float, float] | None:
        if kind == "motions":  # kartın süresi şablondan gelir
            from ..generate.motion_gfx import motion_span

            return motion_span(x, self.tl, self.tr.word_map() if self.tr else {}, self.tl.time_map())
        return self.out_span(x.anchor)

    def said(self, a: float, b: float) -> str:
        tm = self.tl.time_map()
        return " ".join(w.text for w in self.kept_words()
                        if a <= (tm.to_out((w.start + w.end) / 2, "strict") or 0.0) <= b)

    def problems(self) -> list[str]:
        """Ekranda çakışan ya da kesilen bölgede kaldığı için görünmeyen öğeler."""
        out, vis = [], []
        for kind, x in self.items():
            sp = self.item_span(kind, x)
            if sp is None:
                out.append(f"{x.id} kesilmiş bölgede kaldı, videoda görünmüyor")
            elif kind in ("brolls", "motions", "texts"):
                vis.append((x.id, sp))
        vis.sort(key=lambda v: v[1][0])
        for i, (ida, a) in enumerate(vis):
            for idb, b in vis[i + 1:]:
                if min(a[1], b[1]) - b[0] > 0.1:
                    out.append(f"{ida} ile {idb} {b[0]:.1f}-{min(a[1], b[1]):.1f} sn arasında üst üste")
        return out

    def label(self, kind: str, x) -> str:
        """Öğeyi içeriğiyle tanıtır ki model yanlış kimlikle çalıştığını fark etsin: m1 (callout "Önce ölç")."""
        if kind == "motions":
            p = x.params
            txt = next((str(p[k]) for k in ("title", "label", "text") if p.get(k)), "") or " ".join(
                str(i.get("label") or i.get("text") or "") if isinstance(i, dict) else str(i)
                for v in p.values() if isinstance(v, list) for i in v)
            return f'{x.id} ({x.template} "{txt[:40]}")'
        txt = getattr(x, "text", None) or getattr(x, "prompt", None)
        return f'{x.id} ("{txt[:40]}")' if txt else x.id

    def free_slot(self, item_id: str, near: float, dur: float) -> float | None:
        """Öğenin başka hiçbir görselle çakışmadan sığdığı, istenen ana en yakın başlangıç saniyesi."""
        busy = sorted(sp for k, x in self.items() if x.id != item_id and k in ("brolls", "motions", "texts")
                      and (sp := self.item_span(k, x)))
        total = self.tl.output_duration()
        starts = [near] + [round(b + 0.1, 1) for _, b in busy] + [round(a - dur - 0.1, 1) for a, _ in busy]
        ok = [t for t in starts if 0 <= t <= total - dur and all(t >= b or t + dur <= a for a, b in busy)]
        return min(ok, key=lambda t: abs(t - near), default=None)

    def report(self, item_id: str) -> str:
        """Öğenin gerçekte nereye oturduğu: modelin sonucu görmesini sağlar."""
        kind, x = self.get(item_id)
        sp = self.item_span(kind, x)
        if sp is None:
            return f"{self.label(kind, x)}: DİKKAT, kesilmiş bölgede; videoda görünmeyecek"
        msg = f'{self.label(kind, x)}: {sp[0]:.1f}-{sp[1]:.1f} sn, o sırada söylenen: "{self.said(*sp)[:120]}"'
        clash = [p for p in self.problems() if re.search(rf"(?<!\w){re.escape(item_id)}(?!\w)", p)]
        if clash:
            free = self.free_slot(item_id, sp[0], sp[1] - sp[0])
            msg += "; DİKKAT: " + "; ".join(clash) + ". Çözüm: " + (
                f"{item_id} için en yakın boş yer at={free:.1f} (move_item)" if free is not None else
                f"{item_id} süresini kısalt") + "; kullanıcının istemediği öğeyi silme"
        return msg

    def log(self, text: str):
        self.actions.append(text)
        self.changed = True


# --------------------------------------------------------------------------- argüman şemaları


class NoArgs(BaseModel):
    pass


class FindText(BaseModel):
    query: str = Field(description="Transkriptte aranacak kelime veya ifade")


class Range(BaseModel):
    start: float = Field(description="Çıktı videosunda başlangıç saniyesi")
    end: float = Field(description="Çıktı videosunda bitiş saniyesi")


class SentenceRef(BaseModel):
    sentence_id: int


class Where(BaseModel):
    phrase: str | None = Field(default=None, description=(
        "Konuşmada geçen 1-6 kelime; öğe tam o sözler söylenirken başlar. Saniye vermekten daha güvenilir"))
    at: float | None = Field(default=None, description=(
        "Çıktı videosunda başlangıç saniyesi. phrase de verilirse ona en yakın geçiş seçilir"))


class AddBRoll(Where):
    duration: float = Field(default=3.0, ge=1.0, le=8.0, description="Saniye")
    visual: str = Field(description="İngilizce, somut görsel sahne tarifi (görsel üretim prompt'u)")
    keywords: list[str] = Field(default_factory=list, description="İngilizce stok arama kelimeleri")
    mode: Literal["full", "pip"] = "full"


class ItemRef(BaseModel):
    id: str = Field(description="Öğe kimliği: b1 (b-roll), m1 (animasyon kartı), t2 (yazı), z3 (zoom), v1 (dış ses)")


class MoveItem(ItemRef, Where):
    duration: float | None = Field(default=None, ge=0.4, le=15.0, description="Yeni süre; boşsa değişmez")


class AddCard(Where):
    template: str = Field(description="Şablon kimliği (list_cards)")
    params: dict = Field(description="Şablonun parametreleri (list_cards'taki örneğe uygun)")
    duration: float | None = Field(default=None, description="Boşsa şablonun varsayılanı")


class EditCard(ItemRef):
    params: dict = Field(description="Yalnızca değişecek parametreler; diğerleri korunur")


class RegenBRoll(BaseModel):
    id: str
    visual: str | None = Field(default=None, description="Yeni İngilizce görsel tarifi (boşsa aynı)")


class AddText(Where):
    duration: float = Field(default=2.0, ge=0.6, le=10.0)
    text: str = Field(description="Ekranda görünecek kısa yazı")
    style: Literal["pop", "lower_third", "title", "hook"] = "pop"
    position: Literal["top", "center", "bottom"] = "top"


class EditText(ItemRef):
    text: str | None = None
    style: Literal["pop", "lower_third", "title", "hook"] | None = None
    position: Literal["top", "center", "bottom"] | None = None


class AddZoom(Where):
    duration: float = Field(default=1.5, ge=0.4, le=15.0)
    scale: float = Field(default=1.15, ge=1.02, le=1.5, description="Yakınlaştırma oranı")


class SetCaptions(BaseModel):
    enabled: bool | None = None
    style: Literal["karaoke", "classic", "pop"] | None = None
    position: Literal["bottom", "center", "top"] | None = None
    uppercase: bool | None = None
    size: int | None = Field(default=None, description="Piksel cinsinden yazı boyutu")
    highlight: str | None = Field(default=None, description="Vurgu rengi #RRGGBB")
    primary: str | None = Field(default=None, description="Yazı rengi #RRGGBB")
    font: str | None = None
    theme: Literal["apple", "bold", "neon", "minimal"] | None = Field(
        default=None, description="Hazır tema; font, renk ve vurgu biçimini birlikte değiştirir (önce uygulanır)")


class SetMeta(BaseModel):
    title: str | None = None
    hook: str | None = None
    description: str | None = None


class SetMusic(BaseModel):
    enabled: bool = True
    mood: Literal["calm", "upbeat", "inspiring", "dramatic", "corporate"] | None = None
    volume_db: float | None = Field(default=None, description="-35 ile -12 arası")


class AddVoiceover(Where):
    text: str = Field(description="Seslendirilecek Türkçe metin")


# --------------------------------------------------------------------------- araçlar


def t_overview(ctx: ToolContext, _: NoArgs) -> dict:
    tl = ctx.tl
    out = {
        "preset": tl.preset,
        "output_duration": round(tl.output_duration(), 2),
        "source_duration": round(tl.source.duration, 2),
        "cuts": len(tl.cuts),
        "captions": tl.captions.model_dump(include={"enabled", "theme", "style", "position", "uppercase", "size", "highlight"}),
        "meta": {"title": tl.meta.title, "hook": tl.meta.hook},
        "music": tl.music.model_dump() if tl.music else None,
        "brolls": [], "cards": [], "texts": [], "zooms": [], "voiceovers": [],
    }
    for b in tl.brolls:
        s = ctx.out_span(b.anchor)
        out["brolls"].append({"id": b.id, "at": s and round(s[0], 1), "end": s and round(s[1], 1),
                              "visual": b.prompt, "ready": bool(b.asset)})
    for t in tl.texts:
        s = ctx.out_span(t.anchor)
        out["texts"].append({"id": t.id, "at": s and round(s[0], 1), "end": s and round(s[1], 1), "text": t.text,
                             "style": t.style, "position": t.position})
    for m in tl.motions:
        s = ctx.item_span("motions", m)
        out["cards"].append({"id": m.id, "at": s and round(s[0], 1), "end": s and round(s[1], 1),
                             "template": m.template, "params": m.params})
    for z in tl.zooms:
        s = ctx.out_span(z.anchor)
        out["zooms"].append({"id": z.id, "at": s and round(s[0], 1), "end": s and round(s[1], 1), "scale": z.scale})
    for v in tl.voiceovers:
        s = ctx.out_span(v.anchor)
        out["voiceovers"].append({"id": v.id, "at": s and round(s[0], 1), "text": v.text})
    out["problems"] = ctx.problems()
    return out


def _occurrences(phrase: str, words: list, min_score: float = 0.6) -> list[tuple[float, int, int]]:
    """İfadenin kelime dizisindeki en iyi geçişleri: (benzerlik, ilk indeks, son indeks).
    Cümle sınırlarına takılmaz ve Türkçe ekleri tolere eder ("kara delik" ~ "kara delikler")."""
    from difflib import SequenceMatcher

    from .animator import _stem

    target = [_stem(t) for t in phrase.split() if _stem(t)]
    stems = [_stem(w.text) for w in words]
    n = len(target)
    if not n or not stems:
        return []

    def same(a: str, b: str) -> bool:
        return a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)))

    def score(win: list[str]) -> float:
        return max(sum(map(same, win, target)) / n, SequenceMatcher(None, win, target).ratio())

    hits = [(score(stems[i:i + n]), i, min(i + n, len(stems)) - 1) for i in range(max(1, len(stems) - n + 1))]
    top = max(h[0] for h in hits)
    return [h for h in hits if h[0] >= max(min_score, top - 1e-6)]


def _place(ctx: ToolContext, a: Where, duration: float) -> Anchor:
    tm = ctx.tl.time_map()
    at = a.at
    if a.phrase:
        words = ctx.kept_words()
        hits = _occurrences(a.phrase, words)
        if not hits:
            raise ToolError(f'"{a.phrase}" videoda söylenmiyor (kesilmiş olabilir). find_text ile ara ya da '
                            "transkriptten birebir kopyala")
        outs = [tm.to_out(words[i].start, "next") or 0.0 for _, i, _ in hits]
        at = min(outs, key=lambda t: abs(t - at)) if at is not None else outs[0]
        at += 0.01  # önceki kelimenin bitişine değil, ifadenin ilk kelimesine otursun
    if at is None:
        raise ToolError("yer belirtilmedi: phrase (konuşmadan bir ifade) ya da at (saniye) ver")
    if not 0 <= at < tm.duration:
        raise ToolError(f"{at:.1f}. saniye videonun dışında (süre {tm.duration:.1f} sn)")
    return ctx.out_to_anchor(at, min(at + duration, tm.duration))


def t_find(ctx: ToolContext, a: FindText) -> list[dict] | str:
    if not ctx.tr:
        return "Bu videonun transkripti yok"
    tm = ctx.tl.time_map()
    words = ctx.tr.words
    sent_of = {i: s for s in ctx.tr.sentences for i in s.word_ids}
    res = []
    for _, i, j in _occurrences(a.query, words)[:10]:
        w0, w1 = words[i], words[j]
        o, e = tm.to_out(w0.start, "next"), tm.to_out(w1.end, "prev")
        s = sent_of.get(w0.id)
        res.append({"sentence_id": s.id if s else None, "at": None if o is None else round(o, 2),
                    "end": None if e is None else round(e, 2),
                    "visible": tm.to_out((w0.start + w0.end) / 2, "strict") is not None,
                    "match": " ".join(w.text for w in words[i:j + 1]),
                    "text": " ".join(w.text for w in words[max(0, i - 6):j + 7])})
    return res or f'"{a.query}" konuşmada geçmiyor. Daha kısa ya da farklı bir ifade dene'


def _snap(words: list, t: float, opening: bool) -> float:
    """Kesim sınırı bir kelimenin içine düşüyorsa kelimenin yakın kenarına alır (yarım kelime kalmaz)."""
    for w in words:
        if w.start + 0.02 < t < w.end - 0.02:
            mid = (w.start + w.end) / 2
            first_half = t <= mid if opening else t < mid
            return w.start if first_half else w.end
    return t


def _orphans(ctx: ToolContext) -> set[str]:
    return {x.id for kind, x in ctx.items() if ctx.item_span(kind, x) is None}


def _cut_note(ctx: ToolContext, before: set[str]) -> str:
    lost = sorted(_orphans(ctx) - before)
    return (f" Yeni süre: {ctx.tl.output_duration():.1f} sn."
            + (f" DİKKAT: kesilen bölgedeki {', '.join(lost)} artık görünmüyor" if lost else ""))


def t_cut(ctx: ToolContext, a: Range) -> str:
    tm = ctx.tl.time_map()
    if a.end <= a.start:
        raise ToolError("bitiş başlangıçtan büyük olmalı")
    if a.start >= tm.duration:
        raise ToolError(f"{a.start:.1f}. saniye videonun dışında (süre {tm.duration:.1f} sn)")
    words, before = ctx.kept_words(), _orphans(ctx)
    # kesilecek aralık birden çok tutulan parçaya yayılıyorsa her parçayı ayrı kes
    for src_a, src_b, out_a in list(tm.spans):
        out_b = out_a + (src_b - src_a)
        lo, hi = max(a.start, out_a), min(a.end, out_b)
        if hi > lo:
            ctx.tl.add_cut(_snap(words, src_a + (lo - out_a), True), _snap(words, src_a + (hi - out_a), False),
                           CutReason.manual, "ajan")
    left = {w.id for w in ctx.kept_words()}
    gone = " ".join(w.text for w in words if w.id not in left)
    ctx.log(f"{a.start:.1f}-{a.end:.1f} sn kesildi")
    return (f'Kesildi (sınırlar kelimelere yaslandı). Çıkan sözler: "{gone[:300] or "yok, sessiz bölüm"}".'
            + _cut_note(ctx, before))


def _sentence(ctx: ToolContext, sid: int):
    s = next((x for x in ctx.tr.sentences if x.id == sid), None) if ctx.tr else None
    if s is None:
        raise ToolError(f"{sid} numaralı cümle yok; numaralar transkriptte köşeli parantez içinde")
    ids = set(s.word_ids)
    return s, " ".join(w.text for w in ctx.tr.words if w.id in ids)


def t_cut_sentence(ctx: ToolContext, a: SentenceRef) -> str:
    s, text = _sentence(ctx, a.sentence_id)
    if not {w.id for w in ctx.kept_words()} & set(s.word_ids):
        return f"Bu cümle zaten kesilmiş: {text}"
    before = _orphans(ctx)
    ctx.tl.add_cut(s.start - 0.05, s.end + 0.05, CutReason.manual, "ajan: cümle")
    ctx.log(f"cümle {a.sentence_id} kesildi: {text[:40]}")
    return f'Kesildi: "{text}".' + _cut_note(ctx, before)


def t_restore_sentence(ctx: ToolContext, a: SentenceRef) -> str:
    s, text = _sentence(ctx, a.sentence_id)
    ctx.tl.restore(s.start - 0.05, s.end + 0.05)
    ctx.log(f"cümle {a.sentence_id} geri getirildi")
    return f'Geri getirildi: "{text}". Yeni süre: {ctx.tl.output_duration():.1f} sn'


def t_list_cuts(ctx: ToolContext, _: NoArgs) -> list[dict] | str:
    if not ctx.tr:
        return "Bu videonun transkripti yok"
    left = {w.id for w in ctx.kept_words()}
    words = ctx.tr.word_map()
    out = []
    for s in ctx.tr.sentences:
        gone = [words[i] for i in s.word_ids if i in words and i not in left]
        if not gone:
            continue
        mid = (gone[0].start + gone[0].end) / 2
        c = next((c for c in ctx.tl.cuts if c.start <= mid <= c.end), None)
        out.append({"sentence_id": s.id, "cut_words": " ".join(w.text for w in gone)[:160],
                    "whole_sentence": len(gone) == len(s.word_ids),
                    "reason": c.reason.value if c else None, "note": c.note if c else None})
    return out[:60] or "Kesilmiş söz yok"


def t_add_broll(ctx: ToolContext, a: AddBRoll) -> str:
    br = BRoll(id=ctx.tl.next_id("b"), anchor=_place(ctx, a, a.duration), prompt=a.visual,
               keywords=a.keywords[:3], mode=a.mode)
    ctx.tl.brolls.append(br)
    ctx.broll_dirty.append(br.id)
    ctx.log(f"b-roll {br.id} eklendi: {a.visual[:40]}")
    return f"Eklendi, görsel sohbetin sonunda üretilecek. {ctx.report(br.id)}"


def t_remove_item(ctx: ToolContext, a: ItemRef) -> str:
    kind, x = ctx.get(a.id)
    name = ctx.label(kind, x)
    setattr(ctx.tl, kind, [y for y in getattr(ctx.tl, kind) if y.id != a.id])
    ctx.log(f"{name} silindi")
    return f"{name} silindi"


def _fit_duration(tpl, wanted: float) -> tuple[float, str]:
    """Kart süresini şablonun sınırlarına çeker; ufak bir süre farkı yüzünden işlem başarısız olmaz."""
    lo, hi = tpl.duration_bounds()[1:] if tpl else (0.4, 15.0)
    d = min(max(wanted, lo), hi)
    return d, "" if d == wanted else f"; not: kartın süresi {wanted:g} yerine {d:g} sn yapıldı (bu şablonun sınırı)"


def t_move_item(ctx: ToolContext, a: MoveItem) -> str:
    kind, x = ctx.get(a.id)
    sp = ctx.item_span(kind, x)
    if a.phrase is None and a.at is None:
        if a.duration is None:
            raise ToolError("ne değişecek? phrase/at (yeni yer) ya da duration (yeni süre) ver")
        if sp is None:
            raise ToolError(f"{a.id} kesilmiş bölgede; phrase ya da at ile yeni yer ver")
        a = a.model_copy(update={"at": sp[0]})
    dur, note = a.duration or (sp[1] - sp[0] if sp else 3.0), ""
    if kind == "motions" and a.duration is not None:
        from ..generate.motion_gfx import list_templates

        tpl = list_templates().get(x.template)
        dur, note = _fit_duration(tpl, a.duration)
    anchor = _place(ctx, a, dur)  # yer geçersizse öğe hiç değişmeden hata döner
    if kind == "motions":
        x.duration = dur if a.duration else x.duration
        x.asset = None
        ctx.motion_dirty.append(x.id)
    elif kind == "brolls" and sp and dur > sp[1] - sp[0] + 0.05:
        x.asset = None  # klip yeni süreye göre uzatılır
        ctx.broll_dirty.append(x.id)
    x.anchor = anchor
    ctx.log(f"{a.id} taşındı")
    return f"Taşındı. {ctx.report(a.id)}{note}"


# --------------------------------------------------------------------------- animasyon kartları


def _card_help(tid: str) -> str:
    from ..generate.motion_gfx import catalog_for_llm, list_templates

    tpls = {k: t for k, t in list_templates().items() if not t.spec.get("auto")}
    return catalog_for_llm({tid: tpls[tid]}) if tid in tpls else f"Şablonlar: {', '.join(tpls)}"


def t_list_cards(ctx: ToolContext, _: NoArgs) -> str:
    from ..generate.motion_gfx import catalog_for_llm

    return catalog_for_llm()


def _validated(template: str, params: dict) -> tuple[dict, list[str]]:
    from ..generate.motion_gfx import MotionError, list_templates, validate_params

    tpl = list_templates().get(template)
    if not tpl or tpl.spec.get("auto"):
        raise ToolError(f"'{template}' diye bir şablon yok. {_card_help(template)}")
    try:
        ok = validate_params(tpl, params)
    except MotionError as e:
        raise ToolError(f"{e}. Doğru kullanım:\n{_card_help(template)}")
    notes = []
    unknown = sorted(set(params) - set(tpl.spec.get("params", {})))
    if unknown:
        notes.append(f"bilinmeyen parametreler yok sayıldı: {', '.join(unknown)}")
    for k, v in ok.items():  # sessiz düzeltmeler modele bildirilir
        given = params.get(k)
        if isinstance(v, str) and isinstance(given, str) and v != given.strip():
            notes.append(f"{k} '{v}' oldu (sınıra ya da geçerli değerlere uydurma)")
        if isinstance(v, list) and isinstance(given, list) and len(v) < len(given):
            notes.append(f"{k}: {len(given)} öğeden {len(v)} tanesi kaldı")
    return ok, notes


def _card_warnings(ctx: ToolContext, m) -> list[str]:
    """Otomatik kurgudaki kalite kapıları burada yalnızca uyarıdır: kullanıcı isterse kart yine de kalır."""
    from ..generate.motion_gfx import list_templates
    from .animator import MotionPick, ground_pick, ground_quote, junk_reason
    from .planner import kept_sentences

    if not ctx.tr or m.anchor.word_start is None:
        return []
    sents = kept_sentences(ctx.tr, ctx.tl.time_map())
    s = next((s for s in sents if m.anchor.word_start in s.word_ids), None)
    if s is None:
        return []
    tpls = list_templates()
    pick = MotionPick(sentence_id=s.id, phrase="", template=m.template, params=dict(m.params))
    if m.template == "quote":
        ok, why = ground_quote(pick, ctx.tr, sents)
        return [why] if ok is None else []
    ok, why = ground_pick(pick, tpls[m.template], sents, tpls)
    junk = junk_reason(tpls[m.template], m.params, sents, s.id)
    return ([why] if ok is None else []) + ([junk] if junk else [])


def _card_result(ctx: ToolContext, m, verb: str, notes: list[str]) -> str:
    if m.id not in ctx.motion_dirty:
        ctx.motion_dirty.append(m.id)
    warn = _card_warnings(ctx, m)
    return (f"{verb}. {ctx.report(m.id)}" + (f"; not: {'; '.join(notes)}" if notes else "")
            + (f"; UYARI: {'; '.join(warn)}" if warn else ""))


def t_add_card(ctx: ToolContext, a: AddCard) -> str:
    from ..core.timeline import MotionItem
    from ..generate.motion_gfx import best_card_position, list_templates

    params, notes = _validated(a.template, a.params)
    tpl = list_templates()[a.template]
    dur, note = _fit_duration(tpl, a.duration or tpl.duration_bounds()[0])
    if not a.params.get("position"):  # yer istenmediyse yüzü kapatmayan yuva
        load = getattr(ctx.project, "load_analysis", None)
        spec = tpl.spec.get("params", {}).get("position") or {}
        pos = best_card_position(load("face_band") if load else None, list(spec.get("values") or []))
        if pos:
            params["position"] = pos
    m = MotionItem(id=ctx.tl.next_id("m"), anchor=_place(ctx, a, dur), template=a.template,
                   params=params, duration=dur if a.duration else None, layout=tpl.layout)
    ctx.tl.motions.append(m)
    ctx.log(f"kart {m.id} eklendi: {a.template}")
    return _card_result(ctx, m, "Eklendi", notes) + note


def t_edit_card(ctx: ToolContext, a: EditCard) -> str:
    kind, m = ctx.get(a.id)
    if kind != "motions" or m.template.startswith("gs:"):
        raise ToolError(f"{a.id} düzenlenebilir bir animasyon kartı değil")
    m.params, notes = _validated(m.template, {**m.params, **a.params})
    m.asset = None
    ctx.log(f"kart {m.id} değişti: {', '.join(a.params)}")
    return _card_result(ctx, m, "Güncellendi", notes)


def t_regen_broll(ctx: ToolContext, a: RegenBRoll) -> str:
    for b in ctx.tl.brolls:
        if b.id == a.id:
            if a.visual:
                b.prompt = a.visual
            b.asset = None
            b.provider = None
            ctx.broll_dirty.append(b.id)
            ctx.log(f"{b.id} yeniden üretilecek")
            return f"{b.id} yeniden üretilecek: {b.prompt}"
    return f"Hata: {a.id} bulunamadı"


def t_add_text(ctx: ToolContext, a: AddText) -> str:
    t = TextOverlay(id=ctx.tl.next_id("t"), anchor=_place(ctx, a, a.duration),
                    text=a.text, style=a.style, position=a.position)
    ctx.tl.texts.append(t)
    ctx.log(f"yazı {t.id} eklendi: {a.text}")
    return f"Eklendi. {ctx.report(t.id)}"


def t_edit_text(ctx: ToolContext, a: EditText) -> str:
    kind, t = ctx.get(a.id)
    if kind != "texts":
        raise ToolError(f"{a.id} bir ekran yazısı değil")
    upd = {k: v for k, v in a.model_dump(exclude={"id"}).items() if v is not None}
    if not upd:
        raise ToolError("ne değişecek? text, style ya da position ver")
    for k, v in upd.items():
        setattr(t, k, v)
    ctx.log(f"yazı {t.id} değişti")
    return f"Güncellendi. {ctx.report(t.id)}"


def t_add_zoom(ctx: ToolContext, a: AddZoom) -> str:
    z = Zoom(id=ctx.tl.next_id("z"), anchor=_place(ctx, a, a.duration), scale=a.scale)
    ctx.tl.zooms.append(z)
    ctx.log(f"zoom {z.id} eklendi")
    return f"Eklendi. {ctx.report(z.id)}"


def t_set_captions(ctx: ToolContext, a: SetCaptions) -> str:
    upd = {k: v for k, v in a.model_dump().items() if v is not None}
    theme = upd.pop("theme", None)
    if theme:
        from ..render.caption_themes import apply_caption_theme

        ctx.tl.captions = apply_caption_theme(ctx.tl.captions, theme, ctx.tl.output.width, ctx.tl.output.height)
        ctx.tl.theme = theme
    ctx.tl.captions = ctx.tl.captions.model_copy(update=upd)
    if theme:
        upd["theme"] = theme
    ctx.log(f"altyazı ayarı: {upd}")
    return f"Altyazı güncellendi: {upd}"


def t_set_meta(ctx: ToolContext, a: SetMeta) -> str:
    upd = {k: v for k, v in a.model_dump().items() if v is not None}
    ctx.tl.meta = ctx.tl.meta.model_copy(update=upd)
    if "hook" in upd:
        for t in ctx.tl.texts:
            if t.style == "hook":
                t.text = upd["hook"]
    ctx.log(f"meta: {list(upd)}")
    return "Güncellendi"


def t_set_music(ctx: ToolContext, a: SetMusic) -> str:
    if not a.enabled:
        ctx.tl.music = None
        ctx.log("müzik kapatıldı")
        return "Müzik kapatıldı"
    m = ctx.tl.music or Music()
    if a.mood:
        m.mood = a.mood
        m.asset = None
    if a.volume_db is not None:
        m.volume_db = min(max(a.volume_db, -40), -8)
    ctx.tl.music = m
    ctx.log(f"müzik: {m.mood} {m.volume_db} dB")
    return "Müzik güncellendi"


def t_add_voiceover(ctx: ToolContext, a: AddVoiceover) -> str:
    from ..core.timeline import Voiceover

    vo = Voiceover(id=ctx.tl.next_id("v"), anchor=_place(ctx, a, 1.0), text=a.text)
    ctx.tl.voiceovers.append(vo)
    ctx.log(f"dış ses {vo.id} eklendi")
    return f"Eklendi, render öncesi seslendirilecek. {ctx.report(vo.id)}"


@dataclass
class Tool:
    name: str
    description: str
    args: type[BaseModel]
    fn: Callable[[ToolContext, Any], Any]

    def schema(self) -> dict:
        params = self.args.model_json_schema()
        params.pop("title", None)
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": params}}


TOOLS: list[Tool] = [
    Tool("get_overview", "Kurgunun mevcut durumu: süre, b-roll, animasyon kartları, yazılar, zoom, altyazı ve "
         "çakışma gibi sorunlar.", NoArgs, t_overview),
    Tool("find_text", "Konuşmada ifade arar (kesilenler dahil); ifadenin tam başladığı ve bittiği çıktı saniyesini "
         "ve cümle numarasını döndürür.", FindText, t_find),
    Tool("cut_range", "Çıktı videosunda verilen saniye aralığını keser; kelimeleri ortadan bölmez, çıkan sözleri "
         "döndürür.", Range, t_cut),
    Tool("cut_sentence", "Bir cümleyi tamamen keser.", SentenceRef, t_cut_sentence),
    Tool("list_cuts", "Videodan kesilmiş sözleri ve kesilme nedenlerini listeler.", NoArgs, t_list_cuts),
    Tool("restore_sentence", "Kesilmiş bir cümleyi geri getirir.", SentenceRef, t_restore_sentence),
    Tool("list_cards", "Animasyon kartı şablonlarını, ne zaman kullanılacaklarını ve parametrelerini listeler. "
         "add_card'dan önce çağır.", NoArgs, t_list_cards),
    Tool("add_card", "Animasyon kartı ekler (büyük sayı, liste, karşılaştırma, alıntı, uyarı...).", AddCard, t_add_card),
    Tool("edit_card", "Var olan animasyon kartının metnini, ikonunu veya yerini değiştirir.", EditCard, t_edit_card),
    Tool("add_broll", "Üretilecek bir ara görüntü (b-roll) ekler.", AddBRoll, t_add_broll),
    Tool("regenerate_broll", "B-roll görselini (isteğe bağlı yeni tarifle) yeniden üretir.", RegenBRoll, t_regen_broll),
    Tool("add_text", "Ekrana animasyonlu yazı ekler.", AddText, t_add_text),
    Tool("edit_text", "Ekran yazısının metnini, stilini veya yerini değiştirir.", EditText, t_edit_text),
    Tool("add_zoom", "Zoom (yakınlaştırma) ekler.", AddZoom, t_add_zoom),
    Tool("move_item", "Herhangi bir öğeyi (b-roll, kart, yazı, zoom, dış ses) başka bir ana taşır ya da süresini "
         "değiştirir; silip yeniden eklemeye gerek yok.", MoveItem, t_move_item),
    Tool("remove_item", "Herhangi bir öğeyi siler.", ItemRef, t_remove_item),
    Tool("set_captions", "Altyazı stilini değiştirir.", SetCaptions, t_set_captions),
    Tool("set_meta", "Başlık, hook veya açıklamayı değiştirir.", SetMeta, t_set_meta),
    Tool("set_music", "Arka plan müziğini açar/kapatır, ruh halini veya sesini ayarlar.", SetMusic, t_set_music),
    Tool("add_voiceover", "Yapay sesle dış ses (anlatıcı) ekler.", AddVoiceover, t_add_voiceover),
]
TOOL_MAP = {t.name: t for t in TOOLS}


def dispatch(ctx: ToolContext, name: str, arguments: dict | str | None) -> str:
    tool = TOOL_MAP.get(name)
    if not tool:
        return f"Hata: {name} diye bir araç yok. Araçlar: {', '.join(TOOL_MAP)}"
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError as e:
            return f"Hata: argümanlar geçerli JSON değil ({e})"
    try:
        args = tool.args.model_validate(arguments or {})
    except ValidationError as e:
        bad = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        fields = ", ".join(k + ("*" if v.is_required() else "") for k, v in tool.args.model_fields.items())
        return f"Hata: {bad}. {name} parametreleri (* zorunlu): {fields}"
    try:
        res = tool.fn(ctx, args)
    except Exception as e:  # araç hatasını modele bildir, döngü devam etsin
        return f"Hata: {e}"
    return res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)
