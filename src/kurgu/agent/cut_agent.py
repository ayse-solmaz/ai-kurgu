"""Kırpma ajanı: hangi denemenin kalacağına, hangisinin kesileceğine araçlarla karar verir.

Kurallar (analyze/fillers.py) açık tekrarları işaretler; ajan bunları başlangıç önerisi olarak görür, kalan
sorunları araçlarla çözer. Araçların ilkesi: model tahmin etmez, ölçümü araç yapar ve sonucu söyler.

- `cut`      kesmeden önce sözün başka yerde kalıp kalmadığına bakar; kalmıyorsa kesmez, nedenini söyler
- `keep`     kesilmiş cümleyi geri alır
- `compare`  aynı sözün bütün denemelerini yan yana gösterir, hangisinin tam olduğunu ölçer
- `listen`   şüpheli bölümü yeniden yazıya döker
- `finish`   kalan sorun varsa bitirmez, listeler (ikinci çağrıda gerekçeyle kabul edilir)

Cümleler, transkriptteki numaralarıyla anılır; saniye hesabı modele bırakılmaz.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel, Field, ValidationError

from ..analyze.fillers import (FUNCTION_WORDS, _close, _is_cue_only, _is_instruction, _misheard, _strip_cue,
                                normalize)
from ..core.timeline import Transcript

MAX_STEPS = 14
_END = re.compile(r"[.!?…]\W*$")
_BROKEN = re.compile(r"(\.\.\.|…|-)\W*$")


@dataclass
class CutSession:
    tr: Transcript
    relisten: Callable[[float, float], list[dict]] | None = None
    cut: set[int] = field(default_factory=set)  # kesilen cümle kimlikleri
    settled: set[int] = field(default_factory=set)  # sözlerinin kaybolması bilerek kabul edilen kesimler
    log: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    warned: bool = False
    done: bool = False

    @classmethod
    def from_marks(cls, tr: Transcript, relisten=None) -> "CutSession":
        s = cls(tr, relisten)
        s.reset()
        return s

    def reset(self):
        """Başlangıç önerisi: kuralların tamamını işaretlediği cümleler."""
        self.cut = {x.id for x in self.tr.sentences
                    if x.word_ids and all(self.tr.words[i].is_retake for i in x.word_ids)}

    def text(self, sid: int) -> str:
        """Cümlenin izleyicinin duyacağı hali (kural tarafından kesilen kelimeler hariç)."""
        ws = [self.tr.words[i] for i in self.tr.sentences[sid].word_ids]
        kept = [w for w in ws if not (w.is_filler or w.is_stutter or w.is_retake)]
        return " ".join(w.text for w in (kept if kept and sid not in self.cut else ws))

    def norm(self, sid: int) -> list[str]:
        return [n for n in (normalize(t) for t in self.text(sid).split()) if n]

    def kept(self) -> list[int]:
        return [s.id for s in self.tr.sentences if s.id not in self.cut and s.word_ids]

    def check_ids(self, ids: list[int]) -> list[int]:
        n = len(self.tr.sentences)
        bad = [i for i in ids if not 0 <= i < n]
        if bad:
            raise ValueError(f"{bad} numaralı cümle yok; numaralar 0-{n - 1}")
        if not ids:
            raise ValueError("en az bir cümle numarası ver")
        return sorted(set(ids))


def _content(words: list[str]) -> list[str]:
    return [w for w in words if len(w) >= 4 and w not in FUNCTION_WORDS]


def _coverage(a: list[str], b: list[str]) -> float:
    """a'nın içerik kelimelerinin b'de bulunan oranı."""
    c = _content(a) or a
    return sum(any(_close(x, y) or _misheard(x, y) for y in b) for x in c) / max(len(c), 1)


def _later(s: CutSession, sid: int, n: int = 12) -> list[int]:
    return [i for i in s.kept() if sid < i <= sid + n]


def lost_words(s: CutSession, ids: set[int], also: set[int] = frozenset()) -> list[str]:
    """Bu cümleler kesilince yakındaki kalan hiçbir cümlede geçmeyecek içerik kelimeleri."""
    out = []
    for sid in sorted(ids):
        w = s.norm(sid)
        core, cancelled = _strip_cue(w)
        # "... bir daha" ile biten denemeyi konuşmacının kendisi iptal etmiştir; sözleri korunacak bilgi değildir
        if cancelled or _is_cue_only(w) or _is_instruction(w):
            continue
        # Sonraki cümle "bir daha" ise ya da aynı söz kalan bir cümlede yeniden kurulmuşsa bu eski bir denemedir
        after = s.norm(sid + 1) if sid + 1 < len(s.tr.sentences) else []
        if after and (_is_cue_only(after) or _is_instruction(after)):
            continue
        if any(i > sid and i not in ids and i not in also and i - sid <= 14 and len(_content(core)) >= 3
               and _coverage(core, s.norm(i)) >= 0.6 for i in s.kept()):
            continue
        near = [y for i in s.kept() if i not in ids and i not in also and abs(i - sid) <= 14 for y in s.norm(i)]
        out += [x for x in _content(core) if not any(_close(x, y) or _misheard(x, y) for y in near)]
    return list(dict.fromkeys(out))


def _cancelled_near(s: CutSession, sid: int, back: int = 4) -> bool:
    """Hemen öncesinde konuşmacının "bir daha" diyerek iptal ettiği bir deneme var mı?"""
    prev = [s.norm(i) for i in range(max(0, sid - back), sid)]
    return any(w and (_strip_cue(w)[1] or _is_cue_only(w) or _is_instruction(w)) for w in prev)


def problems(s: CutSession) -> list[str]:
    """İzleyicinin duyacağı metindeki kırpma hataları."""
    out = []
    kept = s.kept()
    failed: set[int] = set(s.cut)  # kesik ya da başarısız olduğu ölçülen cümleler
    for pos, sid in enumerate(kept):
        w = s.norm(sid)
        core, cue = _strip_cue(w)
        if _is_cue_only(w) or (_is_instruction(w) and len(w) > 1):
            out.append(f"[{sid}] \"{s.text(sid)}\" izleyiciye değil kurgucuya söylenmiş")
            continue
        if cue and len(core) <= 8 and not _END.search(" ".join(core)):
            out.append(f"[{sid}] \"{s.text(sid)}\" bir yeniden deneme işaretiyle bitiyor")
        for j in kept[pos + 1:pos + 7]:
            v = s.norm(j)
            # Ortak kelimeler yetmez ("birden fazla yemek" her cümlede geçer): deneme aynı yerden başlar
            # ya da uzun bir cümlenin neredeyse tamamını yineler
            n = len(_content(core))
            again = n >= 2 and any(_close(core[0], y) for y in v[:2]) or n >= 6
            if again and _coverage(core, v) >= 0.75 and s.tr.sentences[j].start - s.tr.sentences[sid].end < 40:
                out.append(f"[{sid}] ile [{j}] aynı şeyi söylüyor; genelde son deneme kalır")
                break
        else:
            nxt = kept[pos + 1] if pos + 1 < len(kept) else None
            # Yarım görünen söz ancak sonra yeniden söyleniyorsa ya da "bir daha"nın yanındaysa başarısız denemedir
            if _BROKEN.search(s.text(sid)) and (_cancelled_near(s, sid) or any(
                    any(_close(core[0], y) for y in s.norm(i)[:2]) for i in _later(s, sid, 4) if core)):
                out.append(f"[{sid}] \"{s.text(sid)[:60]}\" yarım kalmış")
            elif len(w) <= 3 and nxt is not None and not re.search(r"[?!]\W*$", s.text(sid)) and (
                    s.tr.sentences[nxt].start - s.tr.sentences[sid].end > 0.8):
                t = _twin(s, sid)
                if t is not None and not any(
                        _close(core[0], y) or _misheard(core[0], y)
                        # hemen sonraki cümlede kelimenin AYNISI aranır: "işçi karıncaların | kayıp karıncayı" tekrar değil
                        or (t == sid + 1 and y in _content(core)) for y in s.norm(t)[:2]):
                    t = None  # kelime orada başka bir sözün içinde geçiyor ("Hem | çorbayı karıştırıp hem de ...")
                # Duraklayarak konuşan kişide kısa parçalar olağandır; sorun, sözün ileride tam söylenmesi
                # ya da parçanın kesilmiş denemelerin arasında tek başına kalmasıdır
                if t is None and len(core) > 1:
                    continue  # benzeri yok ve tek kelime değil: duraklayarak kurulan cümlenin parçası
                if (t is None or t < sid) and (sid - 1 not in s.cut or _coverage(core, s.norm(sid - 1)) >= 0.5):
                    continue  # kesilen denemenin yenisiyse kalması gereken budur
                out.append(f"[{sid}] \"{s.text(sid)}\" kopuk bir parça"
                           + (f"; aynı söz [{t}] içinde tam söyleniyor, bunu kes" if t is not None else
                              "; başarısız denemelerden kalmış, bunu kes"))
    failed |= {int(m.group(1)) for p in out if (m := re.match(r"\[(\d+)\]", p))}
    for sid in kept:
        # Başarısız denemeden sonra söylenen kısa söz ya o denemenin yenisi olmalı ya da kurgucuya/kendine söylenmiştir
        w = s.norm(sid)
        if sid in failed or sid - 1 not in failed or len(w) > 7 or not _cancelled_near(s, sid):
            continue
        others = [y for i in kept if i != sid and i not in failed and abs(i - sid) <= 14 for y in s.norm(i)]
        # Öncekinin yeni denemesi mi? Aynı sözle ya da başka kelimelerle kurulmuş olabilir; o zaman kalması gereken budur
        take = any(_coverage(c, w) >= 0.5 or sum(any(_close(x, y) for y in c) for x in set(_content(w))) >= 2
                   for i in range(max(0, sid - 3), sid)
                   if i in failed and not _is_cue_only(s.norm(i)) and (c := _strip_cue(s.norm(i))[0]))
        if not take and _coverage(w, others) <= 0.5:
            failed.add(sid)
            out.append(f"[{sid}] \"{s.text(sid)}\" başarısız denemelerin arasında ve konuyla ilgisiz görünüyor; "
                       "anlatının parçası değilse kes")
    for sid in kept:
        for i in s.tr.sentences[sid].word_ids:
            x = s.tr.words[i]
            if x.end - x.start > 2.5:
                out.append(f"[{sid}] içinde \"{x.text}\" {x.end - x.start:.0f} sn sürüyor; içinde duyulmamış söz olabilir (listen)")
    missing = lost_words(s, s.cut - s.settled)
    if missing:
        out.append(f"şu sözler yalnızca kesilen cümlelerde kaldı: {', '.join(missing[:12])}")
    return out


# --------------------------------------------------------------------------- araçlar


class Ids(BaseModel):
    ids: list[int] = Field(description="Cümle numaraları, ör. [3, 4, 5]")


class CutArgs(Ids):
    reason: str = Field(description="Neden kesiliyor, kısa")
    force: bool = Field(default=False, description="Araç 'başka yerde kalmıyor' uyarısı verdiyse ve yine de eminsen true")


class One(BaseModel):
    id: int = Field(description="Cümle numarası")


class Finish(BaseModel):
    note: str = Field(default="", description="Bilerek bıraktığın sorun varsa nedeni")


def t_cut(s: CutSession, a: CutArgs) -> str:
    ids = {i for i in s.check_ids(a.ids) if i not in s.cut}
    if not ids:
        return "Bunlar zaten kesik." + _status(s)
    found = {int(m.group(1)): p for p in problems(s) if (m := re.match(r"\[(\d+)\]", p))}
    # Kontrolün "ilgisiz" ya da "kopuk" dediği parçada söz kaybı uyarısı verilmez: iki araç birbiriyle çelişmemeli
    stray = {i for i, p in found.items() if "ilgisiz" in p or ("kopuk" in p and len(lost_words(s, {i})) <= 1)}
    # force yalnızca söz kaybı uyarısını aşar, kanıtın yerine geçmez. Model onu her reddin ardından kaçış yolu olarak
    # kullanabiliyor (bir denemede videonun büyük bir bölümünü böyle sildi); sağlam cümle force ile de kesilemez.
    done, refused, sound = set(), [], []
    for i in sorted(ids):
        proof = i in found or _redone(s, i, ids)
        lost = [] if i in stray else lost_words(s, {i}, also=ids)
        if proof and (a.force or not lost):
            done.add(i)
        elif proof:
            t = _twin(s, i)
            refused.append(f"[{i}] KESİLMEDİ: \"{', '.join(lost[:8])}\" videoda başka yerde söylenmiyor, bilgi kaybolur. "
                           + (f"Benzer cümle: [{t}] {s.text(t)[:80]}. " if t is not None else "Benzer cümle yok. ")
                           + f"Tekrar ya da anlamsız parça olduğundan eminsen cut(ids=[{i}], force=true).")
        else:
            sound.append(i)
    if sound:
        refused.append(f"{sound} KESİLMEDİ: sonradan yeniden söylenmiyor ve kontrol sorun görmüyor; tekrar değil, "
                       "anlatının parçası. Kalmalı.")
    s.cut |= done
    s.settled |= done if a.force else done & stray
    out = []
    if done:
        s.log.append(f"kesildi {sorted(done)}: {a.reason}")
        out.append("Kesildi: " + ", ".join(f"[{i}]" for i in sorted(done)) + ". " + _around(s, min(done), max(done)))
    return "\n".join(out + refused) + (_status(s) if done else "")


def _redone(s: CutSession, sid: int, ids: set[int]) -> bool:
    """Cümle, kalan sonraki cümlelerden birinde aynı yerden başlayarak yeniden söyleniyor mu? İptal işaretleri de sayılır."""
    w = s.norm(sid)
    core, cancelled = _strip_cue(w)
    if cancelled or _is_cue_only(w) or _is_instruction(w):
        return True
    return any(_coverage(core, v) >= 0.6 and any(_close(core[0], y) for y in v[:3])
               for i in _later(s, sid) if i not in ids and (v := s.norm(i)))


def _status(s: CutSession) -> str:
    left = problems(s)
    return "\nKalan sorunlar:\n- " + "\n- ".join(left) if left else "\nKalan sorun yok."


def _twin(s: CutSession, sid: int) -> int | None:
    """Kalan cümleler içinde bu cümleyi en çok kapsayan, tercihen sonraki."""
    base = _strip_cue(s.norm(sid))[0]
    best = max(((_coverage(base, s.norm(i)), i > sid, -abs(i - sid), i)
                for i in s.kept() if i != sid and abs(i - sid) <= 14), default=None) if base else None
    return best[3] if best and best[0] >= 0.5 else None


def _around(s: CutSession, a: int, b: int) -> str:
    kept = s.kept()
    before, after = [i for i in kept if i < a], [i for i in kept if i > b]
    left = f"[{before[-1]}] {s.text(before[-1])[-70:]}" if before else "(videonun başı)"
    right = f"[{after[0]}] {s.text(after[0])[:70]}" if after else "(videonun sonu)"
    return f"Akış şimdi: {left} -> {right}"


def t_keep(s: CutSession, a: Ids) -> str:
    ids = [i for i in s.check_ids(a.ids) if i in s.cut]
    if not ids:
        return "Bunlar zaten kalıyor."
    # Yenisi zaten videoda kalan deneme geri alınırsa aynı söz iki kez duyulur
    double = [i for i in ids if _redone(s, i, set())]
    ids = [i for i in ids if i not in double]
    note = (f"\n{double} GERİ ALINMADI: aynı söz sonraki cümlelerde yeniden söyleniyor ya da konuşmacı iptal etmiş."
            if double else "")
    if not ids:
        return note.strip()
    s.cut -= set(ids)
    for i in ids:
        for w in s.tr.sentences[i].word_ids:
            s.tr.words[w].is_retake = False
    s.log.append(f"geri alındı {ids}")
    return "Geri alındı. " + _around(s, min(ids), max(ids)) + note + _status(s)


def t_compare(s: CutSession, a: One) -> str:
    sid = s.check_ids([a.id])[0]
    base = _strip_cue(s.norm(sid))[0] or s.norm(sid)
    rows = []
    for x in s.tr.sentences:
        w = s.norm(x.id)
        if abs(x.id - sid) > 14 or not w:
            continue
        sim = max(_coverage(base, w), _coverage(w, base) if len(w) >= 2 else 0.0)
        if x.id == sid or sim >= 0.5:
            whole = "tam cümle" if _END.search(s.text(x.id)) and not _BROKEN.search(s.text(x.id)) and not _strip_cue(w)[1] else "yarım"
            rows.append(f"[{x.id}] {'KESİK' if x.id in s.cut else 'KALIYOR'}, {whole}, {len(w)} kelime, "
                        f"benzerlik %{sim * 100:.0f}: {s.text(x.id)}")
    if len(rows) == 1:
        return "Bu cümlenin başka denemesi yok; tekrar değil.\n" + rows[0]
    return "Denemeler (zaman sırasıyla):\n" + "\n".join(rows)


def t_listen(s: CutSession, a: One) -> str:
    sid = s.check_ids([a.id])[0]
    if s.relisten is None:
        return "Bu videoda yeniden dinleme kullanılamıyor."
    x = s.tr.sentences[sid]
    words = s.relisten(x.start, x.end)
    return f"[{sid}] yeniden dinlendi: \"{' '.join(w['text'] for w in words)}\"" if words else "Bu bölümde anlaşılır söz yok."


def t_finish(s: CutSession, a: Finish) -> str:
    left = problems(s)
    if left and not s.warned:
        s.warned = True
        return ("Henüz bitmedi. Kalan sorunlar:\n- " + "\n- ".join(left)
                + "\nDüzeltilecek olanları düzelt; gerçekten sorun olmayanlar için finish'e nedenini yazıp yeniden çağır.")
    s.done = True
    s.log.append(f"bitti: {a.note}" if a.note else "bitti")
    return "Bitti."


TOOLS: dict[str, tuple[str, type[BaseModel], Callable[[CutSession, Any], str]]] = {
    "cut": ("Cümleleri videodan keser. Söz başka yerde kalmıyorsa uyarır ve kesmez.", CutArgs, t_cut),
    "keep": ("Kesilmiş cümleleri geri alır.", Ids, t_keep),
    "compare": ("Bir cümlenin bütün denemelerini yan yana gösterir: hangisi tam, hangisi yarım, hangisi kesik.", One, t_compare),
    "listen": ("Metni şüpheli bir cümlenin sesini yeniden yazıya döker.", One, t_listen),
    "finish": ("İşi bitirir. Kalan sorun varsa önce onları listeler.", Finish, t_finish),
}


def schemas() -> list[dict]:
    out = []
    for name, (desc, args, _) in TOOLS.items():
        p = args.model_json_schema()
        p.pop("title", None)
        out.append({"type": "function", "function": {"name": name, "description": desc, "parameters": p}})
    return out


def dispatch(s: CutSession, name: str, args: dict | str | None) -> str:
    if name not in TOOLS:
        return f"Hata: {name} diye bir araç yok. Araçlar: {', '.join(TOOLS)}"
    _, schema, fn = TOOLS[name]
    try:
        if isinstance(args, str):
            args = json.loads(args or "{}")
        res = fn(s, schema.model_validate(args or {}))
    except json.JSONDecodeError as e:
        res = f"Hata: argümanlar geçerli JSON değil ({e})"
    except ValidationError as e:
        res = "Hata: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
    except ValueError as e:
        res = f"Hata: {e}"
    s.trace.append({"tool": name, "args": args, "result": res})
    return res


# --------------------------------------------------------------------------- döngü

SYSTEM = """Sen bir video kurgucususun. İşin yalnızca kırpma: konuşmacının başarısız denemelerini ve kurgucuya söylediği \
sözleri çıkarıp geriye akıcı, eksiksiz bir konuşma bırakmak.

Nasıl karar verilir:
- Konuşmacı takılınca "bir daha" der ve cümleyi baştan söyler. Aynı cümlenin denemelerinden genelde SONUNCUSU ve TAM olanı kalır.
- "Bir daha", "burayı bir daha yapayım" gibi sözler her zaman kesilir.
- Anlatılan her bilgi videoda bir kez kalmalı: hiçbir bilgi kaybolmasın, hiçbiri iki kez söylenmesin.
- Konuşmacının takılınca kendine söylediği sözler ("diyemedim", "olmadı") ve denemelerin arasında yanlış duyulmuş \
anlamsız parçalar da kesilir.
- Yalnızca konusu benzeyen iki farklı cümle tekrar değildir; ikisi de kalır.

Nasıl çalışılır:
- Kurallar bir ön kesim yaptı (KESİK işaretli). Doğru olabilir de olmayabilir de; gerekiyorsa keep ile geri al.
- OTOMATİK KONTROL satırı nedenini zaten söylüyorsa compare gerekmez: metne bakıp karar ver ve hepsini tek cut çağrısında kes.
- Yalnızca emin değilsen compare ile denemeleri gör. Aynı anda birden çok cümleyi tek cut çağrısıyla kesebilirsin.
- Açıklama yazma; her adımda araç çağır. Araç sonucunu oku ve ona göre davran; aynı çağrıyı tekrarlama.
- "Kopuk parça" ile "yeniden deneme işareti" sorunlarını tek cut çağrısında birlikte kes.
- Her şey yolundaysa hemen finish çağır."""


def script(s: CutSession) -> str:
    rows, prev = [], None
    for x in s.tr.sentences:
        if not x.word_ids:
            continue
        gap = f"   ({x.start - prev:.0f} sn sessizlik)\n" if prev is not None and x.start - prev > 2.0 else ""
        rows.append(f"{gap}[{x.id}] {'KESİK  ' if x.id in s.cut else 'KALIYOR'} {s.text(x.id)}")
        prev = x.end
    return "\n".join(rows)


def run(s: CutSession, model: str | None = None, chat: Callable[[dict], dict] | None = None,
        progress: Callable[[str, float, str], None] | None = None) -> CutSession:
    """Ajanı çalıştırır. Hata ya da adım sınırında, sorun sayısı en az olan ara duruma dönülür."""
    from ..core.config import get_config
    from .llm import _post_chat

    cfg = get_config()
    chat = chat or _post_chat
    start = problems(s)
    msgs: list[dict] = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "KONUŞMA\n" + script(s) + "\n\nOTOMATİK KONTROL\n"
         + ("- " + "\n- ".join(start) if start else "Sorun bulunmadı.")}]
    if not start:  # iş yokken çağrılan model iş uydurup sağlam sözleri kesebiliyor
        s.done = True
        return s
    best = (len(start), set(s.cut))
    seen: dict[str, int] = {}
    for step in range(MAX_STEPS):
        if progress:
            progress("plan", 0.03, f"Kırpma ajanı çalışıyor ({step + 1})")
        data = chat({"model": model or cfg.models.llm, "messages": msgs, "tools": schemas(), "stream": False,
                     "think": False, "keep_alive": cfg.ollama.keep_alive,
                     "options": {"temperature": 0.1, "num_ctx": 16384, "num_predict": 350}})
        msg = data.get("message", {})
        calls = msg.get("tool_calls") or []
        msgs.append({"role": "assistant", "content": msg.get("content", ""), **({"tool_calls": calls} if calls else {})})
        if not calls:
            if s.warned or not problems(s):
                break
            msgs.append({"role": "user", "content": dispatch(s, "finish", {})})
            continue
        for c in calls:
            fn = c.get("function", {})
            key = json.dumps([fn.get("name"), fn.get("arguments"), sorted(s.cut)], ensure_ascii=False, sort_keys=True)
            seen[key] = seen.get(key, 0) + 1
            res = (dispatch(s, fn.get("name", ""), fn.get("arguments")) if seen[key] == 1 or fn.get("name") == "finish"
                   else "Bu çağrıyı aynı durumda zaten yaptın; sonuç değişmez. Başka bir adım at ya da finish çağır.")
            msgs.append({"role": "tool", "tool_name": fn.get("name", ""), "content": res})
        n = len(problems(s))
        if n <= best[0]:
            best = (n, set(s.cut))
        if n == 0 and any(c.get("function", {}).get("name") in ("cut", "keep") for c in calls):
            s.done = True  # araç kalan sorun olmadığını ölçtü; bir tur daha "bitir" dedirtmek yalnızca zaman harcar
        if s.done or max(seen.values()) > 3:
            break
    if len(problems(s)) > best[0]:
        s.log.append("ajan durumu kötüleştirdi; en iyi ara durum kullanıldı")
        s.cut = best[1]
    return s


def apply(s: CutSession) -> None:
    """Kararı transkript işaretlerine yazar; kesimleri cutter.build_cleanup_cuts üretir."""
    for x in s.tr.sentences:
        for i in x.word_ids:
            if x.id in s.cut:
                s.tr.words[i].is_retake = True
