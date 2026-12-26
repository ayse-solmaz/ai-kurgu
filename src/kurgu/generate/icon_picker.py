"""Kartlar için anlama uygun ikon seçimi (her video için aynı yöntem, elle yazılmış eşleme yok).

1. Her ikon alanı için Iconify'da adaylar toplanır (anahtar kelime + tek tek kelimeleri).
2. Adayı olmayanlar için LLM, ikon setlerinde bulunabilecek basit İngilizce adlar önerir; onlarla yeniden aranır.
3. LLM her kart için, kartın metnine bakarak adaylardan en uygununu seçer ya da "none" der.
   "none" ise ikon alanı boşaltılır (ikon zorunlu şablonlarda kart QA'da işaretlenir).

4. Aynı çizim videoda ikinci kez kullanılmaz: tekrar eden kart için kullanılmamış adaylardan yeniden seçilir.

Kartlar toplu işlenir (kart başına ayrı LLM çağrısı yok); seçilen ikon `set:ad` olarak parametreye yazılır,
böylece render ve önbellek kararlıdır.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from . import icons

_VARIANT = re.compile(r"-(bold|fill|duotone|light|thin|outline|sharp|rounded|solid|filled|off|slash|circle|square)$")


class _Alt(BaseModel):
    card: int
    keywords: list[str] = Field(description="İkon setlerinde aranabilecek 2-3 basit İngilizce isim (tek kelime tercih)")


class _Alts(BaseModel):
    items: list[_Alt] = Field(default_factory=list)


class _Pick(BaseModel):
    card: int
    icon: str = Field(description="Adaylardan biri (set:ad) ya da uygun olan yoksa 'none'")


class _Picks(BaseModel):
    items: list[_Pick] = Field(default_factory=list)


def _candidates(keyword: str, mono: bool, limit: int = 10) -> list[str]:
    kw = keyword.replace("-", " ").strip().lower()
    found: list[str] = []
    for q in [kw] + [w for w in sorted(kw.split(), key=len, reverse=True) if len(w) >= 3 and w != kw]:
        for c in icons.search(q, limit=24, mono=mono):
            base = c.split(":")[0] + ":" + _VARIANT.sub("", c.split(":", 1)[1])
            if base not in found:
                found.append(base)
        if len(found) >= limit:
            break
    return found[:limit]


def _glyph(icon_id: str) -> str:
    """Setten ve çizgi kalınlığından bağımsız çizim adı: 'ph:brain-bold' ve 'lucide:brain' aynı ikon sayılır."""
    return _VARIANT.sub("", icon_id.split(":", 1)[-1])


def _fields(m) -> list[tuple[object, str, str, bool]]:
    """(sahip sözlük, alan adı, kartın o öğe için metni, zorunlu mu) — üst düzey ve liste öğesi ikon alanları."""
    from .motion_gfx import list_templates

    tpl = list_templates().get(m.template)
    if not tpl:
        return []
    out = []
    params_spec = tpl.spec.get("params") or {}
    label = " ".join(str(m.params.get(k, "")) for k in ("label", "title", "text", "words") if m.params.get(k))
    for name, spec in params_spec.items():
        if spec.get("type") == "icon" and isinstance(m.params.get(name), str):
            out.append((m.params, name, label, bool(spec.get("required"))))
        if spec.get("type") == "list" and "item" in spec:
            for it in m.params.get(name) or []:
                if not isinstance(it, dict):
                    continue
                for fname, fspec in spec["item"].items():
                    if fspec.get("type") == "icon" and isinstance(it.get(fname), str):
                        txt = " ".join(str(v) for k, v in it.items() if k != fname and isinstance(v, str))
                        out.append((it, fname, f"{txt} ({label})", False))
    return out


def pick_icons(tl, theme: str = "apple", report: dict | None = None, motions: list | None = None) -> list[str]:
    """Kartların ikonlarını seçer (varsayılan: timeline'daki tüm kartlar). Değişen kartların kimliklerini
    döndürür (yeniden render için). İkonu zorunlu bir kart için uygun ikon yoksa kart çıkarılır."""
    from ..agent.llm import chat_json

    mono = theme == "apple"
    entries = []  # (motion, owner, field, text, keyword, candidates)
    for m in (motions if motions is not None else tl.motions):
        if m.template.startswith("gs:"):
            continue
        for owner, field, text, required in _fields(m):
            kw = owner[field]
            if ":" in kw and not icons._is_brand(kw):  # zaten seçilmiş
                continue
            entries.append([m, owner, field, text, kw, _candidates(kw, mono), required, []])  # son: LLM önerili adaylar
    if not entries:
        return []

    def add_alternatives(idx: list[int]):
        """Adayı olmayan ya da uygun aday bulunamayan kartlar için LLM'den başka arama adları ister."""
        if not idx:
            return
        try:
            alts = chat_json([{"role": "user", "content": (
                "Aşağıdaki animasyon kartları için uygun ikon bulunamadı. Her kart için ikon kütüphanelerinde "
                "(Phosphor, Lucide, Tabler, Material Design) bulunabilecek, kavramı temsil eden 2-3 basit İngilizce "
                "isim öner; tek kelime ve somut nesne tercih et.\n\n"
                + "\n".join(f"[{i}] metin: {entries[i][3][:80]} | denenen: {entries[i][4]}" for i in idx))}],
                _Alts, max_tokens=400)
            for a in alts.items:
                if a.card in idx:
                    for k in a.keywords[:3]:
                        new = [c for c in _candidates(k, mono, 6) if c not in entries[a.card][5]]
                        entries[a.card][5] += new
                        entries[a.card][7] += new
        except Exception as e:
            report is not None and report.setdefault("icon_errors", []).append(str(e)[:160])

    def ask_picks(idx: list[int], note: str = "") -> dict[int, str]:
        idx = [i for i in idx if entries[i][5]]
        if not idx:
            return {}
        try:
            picks = chat_json([{"role": "user", "content": (
                "Her animasyon kartı için, kartın METNİNİN ANLAMINI en iyi temsil eden ikonu adaylardan seç. "
                "İsim benzerliğine değil anlama bak: adayın adı kelimeyi içeriyor diye seçme, kavramı "
                "temsil ediyor mu ona bak. Marka logosu seçme. Hiçbiri uygun değilse 'none' yaz. "
                f"Farklı kartlara farklı ikon seç.{note}\n\n"
                + "\n".join(f"[{i}] metin: {entries[i][3][:80]} | kastedilen: {entries[i][4]} | "
                            f"adaylar: {', '.join(entries[i][5][:14])}" for i in idx))}],
                _Picks, max_tokens=500)
            out: dict[int, str] = {}
            for p in picks.items:  # model aynı karta birden çok yanıt verebilir: ilki geçerli
                if p.card in idx and p.card not in out:
                    out[p.card] = p.icon.strip()
            return out
        except Exception as e:
            report is not None and report.setdefault("icon_errors", []).append(str(e)[:160])
            return {}

    # 1) adayı hiç olmayanlara başka adlar  2) seçim  3) "none" denenlere başka adlar ve yeniden seçim
    add_alternatives([i for i, e in enumerate(entries) if not e[5]])
    chosen = ask_picks(list(range(len(entries))))
    retry = [i for i in range(len(entries)) if chosen.get(i) == "none" or not entries[i][5]]
    if retry:
        before = {i: len(entries[i][5]) for i in retry}
        add_alternatives(retry)
        chosen.update(ask_picks([i for i in retry if len(entries[i][5]) > before[i]]))

    def final(i: int) -> str | None:
        """Kart için geçerli seçim; seçim adımı reddettiyse modelin kavram için önerdiği adla bulunan ilk ikon
        (ör. microbe -> bacteria) kullanılır: kartı atmaktan iyidir."""
        c = chosen.get(i)
        return entries[i][7][0] if c in (None, "none") and entries[i][7] else c

    # 4) aynı çizim ikinci kez kullanılmaz (videodaki diğer kartlar dahil)
    entry_owners = {(id(e[1]), e[2]) for e in entries}
    used = {_glyph(o[f]) for m in tl.motions for o, f, _, _ in _fields(m)
            if ":" in o[f] and (id(o), f) not in entry_owners}
    dup = []
    for i in range(len(entries)):
        c = final(i)
        if c and c in entries[i][5]:
            if _glyph(c) in used:
                dup.append(i)
            else:
                used.add(_glyph(c))
    if dup:
        original = {i: (final(i), list(entries[i][5]), list(entries[i][7])) for i in dup}
        add_alternatives(dup)
        for i in dup:
            entries[i][5] = [c for c in entries[i][5] if _glyph(c) not in used]
        again = ask_picks(dup, f" Şu ikonlar videoda zaten kullanıldı, seçme: {', '.join(sorted(used))}.")
        for i in dup:
            c = again.get(i)
            if c in entries[i][5] and _glyph(c) not in used:
                chosen[i] = c
                used.add(_glyph(c))
            else:  # anlamlı başka ikon yok: anlamsız ikon koymaktansa tekrar kabul edilir
                chosen[i], entries[i][5], entries[i][7] = original[i]

    changed: set[str] = set()
    log = []
    drop: set[str] = set()
    for i, (m, owner, field, text, kw, cands, required, _) in enumerate(entries):
        c = final(i)
        if c and c in cands:
            owner[field] = c
            log.append(f"{m.id}: '{kw}' -> {c}")
        elif c == "none" or not cands:
            if required:  # ikon kartın kendisi (ör. ikon vurgusu): anlamsız ikonla göstermek yerine çıkar
                drop.add(m.id)
                log.append(f"{m.id}: '{kw}' için uygun ikon yok, kart çıkarıldı")
                continue
            owner.pop(field, None)  # boş daire yerine ikonsuz
            log.append(f"{m.id}: '{kw}' için uygun ikon yok, ikon kaldırıldı")
        else:
            continue  # model yanıt vermediyse eski davranış (ilk arama sonucu)
        changed.add(m.id)
    if drop:
        tl.motions = [m for m in tl.motions if m.id not in drop]
        changed -= drop
    for m in tl.motions:
        if m.id in changed:
            m.asset = None
    if report is not None:
        report["icons"] = log
    return sorted(changed)
