"""Dolgu sözcükleri, kekelemeler ve tekrar çekimlerin (retake) kurala dayalı tespiti.

LLM tabanlı daha akıllı retake tespiti Faz 2'de planlayıcıda yapılır; buradaki kurallar
hızlı ve deterministik ilk geçiştir.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..core.timeline import Transcript

# Her zaman dolgu sayılan sesler (düzenli ifadeyle tekrarlanan harfler de yakalanır).
FILLER_PATTERNS = [
    r"ı+",
    r"ı+m+",
    r"e+",
    r"e+h+",
    r"e+m+",
    r"a+h*",
    r"h+m+",
    r"m+h*m+",
    r"hı+m+",
    r"ö+h*",
    r"u+m+",
    r"u+h+",
    r"e+r+m+",
]
FILLER_RE = re.compile(rf"^(?:{'|'.join(FILLER_PATTERNS)})$")

# Bağlama göre dolgu olan kelimeler: "bir şey" gibi anlamlı kullanımları korumak için
# önceki kelimeye bakılır.
SOFT_FILLERS = {"şey"}
SOFT_KEEP_AFTER = {"bir", "her", "hiçbir", "o", "bu", "şu", "ne", "başka", "aynı", "hiç", "öyle", "böyle"}

# Bu söylem belirteçleri anlamı değiştirebileceği için varsayılan olarak kesilmez.
DISCOURSE_MARKERS = {"yani", "hani", "işte", "like", "basically"}
# anlam taşımayan sık kelimeler: içerik örtüşmesi hesaplanırken sayılmaz
FUNCTION_WORDS = DISCOURSE_MARKERS | {"aslında", "gibi", "için", "daha", "olan", "olarak", "kadar", "şekilde",
                                      "bile", "sonra", "önce", "ancak", "fakat", "çünkü", "zaten", "artık"}

_TR_LOWER = str.maketrans({"I": "ı", "İ": "i"})


def normalize(text: str) -> str:
    text = text.translate(_TR_LOWER).lower()
    return re.sub(r"[^\wçğıöşü]+", "", text)


def is_filler_token(norm: str, prev_norm: str | None) -> bool:
    if not norm:
        return False
    if FILLER_RE.match(norm):
        # "e" ve "a" Türkçede tek başına anlamlı olabilir ("e mi?", "a evet") ama transkriptte
        # tek başına durduklarında çoğunlukla dolgudur; 'o' ve 'u' zamir olduğu için kalıpta yok.
        return True
    if norm in SOFT_FILLERS and (prev_norm or "") not in SOFT_KEEP_AFTER:
        return True
    return False


def mark_fillers(tr: Transcript) -> int:
    count = 0
    prev = None
    for w, nxt in zip(tr.words, [*tr.words[1:], None]):
        n = normalize(w.text)
        # "e -ticaretini": tanıma kelimeyi bölmüş; "e" dolgu değil, kelimenin başı
        split = nxt is not None and re.match(r"[-'’]\w", nxt.text) and nxt.start - w.end < 0.3
        w.is_filler = is_filler_token(n, prev) and not split
        count += w.is_filler
        prev = n
    return count


# Kekeleme olarak tekrarlanması muhtemel kısa işlev sözcükleri. Türkçede "yavaş yavaş",
# "kelime kelime" gibi ikilemeler doğal olduğundan diğer kelimelerde duraklama şartı aranır.
FUNCTION_WORDS = {
    "ben", "sen", "o", "biz", "siz", "onlar", "bu", "şu", "ve", "ama", "fakat", "yani", "bir", "de", "da",
    "ki", "ne", "nasıl", "çünkü", "eğer", "şey", "ile", "için", "gibi", "the", "a", "i", "and", "to",
}


def mark_stutters(tr: Transcript, max_gap: float = 0.8, pause: float = 0.25) -> int:
    """Art arda tekrarlanan kelimelerde ilkini işaretler: "ben ben gittim" -> ilk "ben".

    İkilemeleri ("yavaş yavaş") korumak için: tekrar ya bir işlev sözcüğünde olmalı ya da
    iki kelime arasında duraklama / virgül / tire bulunmalı.
    """
    count = 0
    words = tr.words
    for k, (a, b) in enumerate(zip(words, words[1:])):
        na, nb = normalize(a.text), normalize(b.text)
        # Uzun duraklamadan sonra son kelimeden devam: "... ocağımızı" (sessizlik) "ocağımızı küçük bir".
        # Tanıma ikinciyi bölebilir ("O cağımızı"); bu yüzden bitişik iki kelimeye de bakılır.
        joined = nb + normalize(words[k + 2].text) if k + 2 < len(words) else nb
        if (len(na) >= 5 and na in (nb, joined) and max_gap < b.start - a.end <= 8.0
                and not re.search(r"[.!?…]\W*$", a.text)):
            a.is_stutter = True
            count += 1
            continue
        gap = b.start - a.end
        if not na or a.is_filler:
            continue
        broken = a.text.rstrip().endswith(("-", ",", "…", "..."))
        if na == nb and gap <= max_gap and (na in FUNCTION_WORDS or gap >= pause or broken):
            a.is_stutter = True
            count += 1
        # yarım kalan kelime: "gel- geliyorum", "video... videonuzu"
        elif len(na) >= 2 and len(nb) > len(na) and nb.startswith(na) and (broken or gap >= pause):
            a.is_stutter = True
            count += 1
    return count


def _norm_words(tr: Transcript, ids: list[int]) -> list[str]:
    out = []
    for i in ids:
        w = tr.words[i]
        n = normalize(w.text)
        if n and not w.is_filler:
            out.append(n)
    return out


# Konuşmacının kayıt sırasında kendine/kurgucuya söylediği "baştan al" işaretleri
STRONG_CUES = {"daha", "tekrar", "baştan", "yeniden", "pardon", "kes"}
CUE_WORDS = STRONG_CUES | {"bir", "bi", "alıyorum", "alalım", "alayım", "dur", "durun", "tamam", "hadi", "olmadı", "yine"}
# "Burayı bir daha yapayım" gibi kurgucuya söylenen cümlelerde işaret kelimelerine eşlik edenler. Tek başına
# yetmez ("Bunu tekrar yapalım" içerik de olabilir): ardından önceki cümleler gerçekten yeniden söylenmeli.
INSTRUCTION_WORDS = {"burayı", "burası", "buradan", "bunu", "şunu", "şurayı", "cümleyi", "yapayım", "yapalım", "yapıyorum",
                     "çekeyim", "çekelim", "söyleyeyim", "söylüyorum", "deneyeyim", "deneyelim", "başlayayım", "başlıyorum",
                     "okuyayım", "gireyim", "en"}
# tek başına bir "cümle" olarak kalınca anlamsız olan kelimeler ("İşte." / "Yani.")
ISOLATED_DROP = DISCOURSE_MARKERS | {"bir", "bi", "daha", "tekrar", "baştan", "pardon", "dur"}


def _strip_cue(words: list[str]) -> tuple[list[str], bool]:
    """Sondaki "..., bir daha" gibi işaret kelimelerini ayırır. (kalan kelimeler, işaret var mıydı)"""
    k = len(words)
    while k > 0 and words[k - 1] in CUE_WORDS:
        k -= 1
    tail = words[k:]
    if tail and any(w in STRONG_CUES for w in tail):
        return words[:k], True
    return words, False


def _is_cue_only(words: list[str]) -> bool:
    if not words:
        return False
    if len(words) == 1:
        return words[0] in ISOLATED_DROP
    return all(w in CUE_WORDS for w in words) and any(w in STRONG_CUES for w in words)


def _is_instruction(words: list[str]) -> bool:
    return (0 < len(words) <= 7 and any(w in STRONG_CUES for w in words)
            and all(w in CUE_WORDS or w in INSTRUCTION_WORDS for w in words))


def _close(x: str, y: str) -> bool:
    """Aynı kök ya da transkripsiyon farkı: 'malzeme' ~ 'mazleme', 'köprüleri' ~ 'köprüler'."""
    return _similar(x, y) or (len(x) >= 5 and len(y) >= 5 and SequenceMatcher(None, x, y).ratio() >= 0.8)


def _misheard(x: str, y: str) -> bool:
    """Kısa ya da yabancı kelimenin iki farklı yazılışı: 'trb' ~ 'trib'."""
    return len(x) >= 3 and len(y) >= 3 and x[0] == y[0] and SequenceMatcher(None, x, y).ratio() >= 0.72


_TERMINAL = re.compile(r"[.!?…]\W*$")


def _repeats(core: list[str], wb: list[str], min_ratio: float, complete: bool = False) -> bool:
    """core, wb'nin başında (yaklaşık) yeniden söyleniyor mu?

    complete: core noktalama ile biten tam bir cümle. Tam bir cümle (ör. açılış sorusu) yalnızca ortak konu
    kelimeleri yüzünden tekrar sayılmaz; başlangıç örtüşmesi kuralı ancak dizilim de benziyorsa geçerlidir."""
    if len(core) < 2 or len(wb) < 2:
        return False
    head = wb[: len(core) + 2]
    ratio = SequenceMatcher(None, core, head).ratio()
    prefix = 0
    for x, y in zip(core, wb):
        if not _close(x, y):
            break
        prefix += 1
    # aynı 4 kelimeyle başlamak uzun cümlelerde de güçlü işarettir (sonrası farklı ifade edilebilir)
    is_prefix = (prefix >= min(3, len(core)) and prefix / len(core) >= 0.5) or prefix >= 4
    # başlangıç örtüşmesi (sıra/ek farklarına dayanıklı): yalnızca içerik kelimeleri sayılır ve ilk içerik
    # kelimesi wb'nin ilk birkaç kelimesinde geçmelidir ("bu ... yapay zeka" gibi ortak kelimeler yetmez)
    cc = [x for x in core if len(x) >= 4][:6]
    head_overlap = (len(cc) >= 3 and any(_close(cc[0], y) for y in wb[:3])
                    and sum(1 for x in cc if any(_close(x, y) for y in wb[: len(cc) + 3])) / len(cc) >= 0.66)
    if complete and ratio < 0.5:
        head_overlap = False
    return (ratio >= min_ratio or is_prefix or head_overlap) and len(core) <= len(wb) + 2


def _rephrased(core: list[str], wb: list[str]) -> bool:
    """Aynı düşünce başka kelimelerle yeniden söylenmiş mi? İçerik kelimelerinin büyük kısmı ortak ve
    uzunluklar benzer ("sadece hamurunu yoğurmakla kalmıyor ... sabır sınavı" iki kez)."""
    cc = {x for x in core if len(x) >= 4 and x not in FUNCTION_WORDS}
    if len(cc) < 5 or not wb:
        return False
    shared = sum(1 for x in cc if any(_close(x, y) for y in wb))
    return shared / len(cc) >= 0.7 and 0.6 <= len(wb) / max(len(core), 1) <= 1.8


def _shared(core: list[str], wb: list[str]) -> int:
    return sum(1 for x in set(core) if len(x) >= 4 and any(_close(x, y) for y in wb))


def mark_retakes(tr: Transcript, min_ratio: float = 0.72, max_gap: float = 25.0, look: int = 3) -> int:
    """Konuşmacı bir cümleyi yarıda kesip baştan söylediyse önceki denemeleri işaretler; son deneme tutulur.

    - "Bir daha." / "Tekrar." gibi yalnızca işaret kelimelerinden oluşan cümleler ve tek başına kalan
      "İşte." / "Yani." kesilir.
    - Bir cümle, sonraki `look` asıl cümleden biri (aradaki işaret cümleleri atlanarak) onunla aynı
      başlıyorsa tekrar çekimdir (1., 2. deneme ... son deneme tutulur).
    - "..., bir daha." ile biten ve ardından içeriği tekrar edilen cümle de başarısız denemedir.
    """
    sents = tr.sentences
    W = [_norm_words(tr, s.word_ids) for s in sents]
    cue_only = [_is_cue_only(w) for w in W]

    def ext(j: int) -> list[str]:
        """Konuşma tanıma bir cümleyi duraklamada bölebilir ("Arka planda ekmek" | "yapan biri ...");
        karşılaştırma için noktalama ile bitene kadar sonraki parçalar eklenir (en fazla 3 parça)."""
        words, i = list(W[j]), j
        while (i + 1 < len(sents) and i - j < 2 and not _TERMINAL.search(sents[i].text.strip())
               and sents[i + 1].start - sents[i].end < 4.0):
            i += 1
            words += W[i]
        return words

    def continues(k: int, wb: list[str]) -> bool:
        """k, önceki yarım parçanın devamı mı ve wb'de ondan farklı bir sözün ardından mı geliyor?
        "tek | tepsiyle çalışan fırınlarda | birden fazla tepsiyle çalışan fırınlara göre": ikisi ayrı şey, tekrar değil."""
        if k == 0 or not W[k - 1] or _TERMINAL.search(sents[k - 1].text.strip()) or sents[k].start - sents[k - 1].end > 6.0:
            return False
        m = next((i for i, y in enumerate(wb) if _close(W[k][0], y)), 0)
        return m >= 1 and not _close(W[k - 1][-1], wb[m - 1])

    # Blok tekrar: konuşmacı "burayı bir daha yapayım" deyip birkaç cümle geriden başlar. İşaretten sonraki ilk cümle
    # hangi eski cümleyi tekrar ediyorsa oradan işarete kadar olan ve yeniden söylenen her şey eski denemedir.
    block: set[int] = set()
    for c in range(1, len(sents)):
        if not (cue_only[c] or _is_instruction(W[c])):
            continue
        after = [j for j in range(c + 1, min(len(sents), c + 9)) if len(W[j]) >= 2 and not cue_only[j]]
        if not after:
            continue
        redo = [ext(j) for j in after]
        for k in range(c - 1, max(-1, c - 7), -1):
            if sents[c].start - sents[k].end > 40.0 or len(W[k]) < 2 or cue_only[k]:
                continue
            if _repeats(W[k], redo[0], min_ratio):
                again = [i for i in range(k, c) if not W[i] or cue_only[i]
                         or any(_repeats(W[i], r, min_ratio) or _repeats(W[i], r[1:], min_ratio) for r in redo)]
                block.update(again)
                block.add(c)
                break

    cut: set[int] = set()
    for k, a in enumerate(sents):
        if not W[k]:
            continue
        hit = cue_only[k] or k in block
        if not hit:
            core, had_cue = _strip_cue(W[k])
            nxt = []
            for j in range(k + 1, len(sents)):
                if sents[j].start - a.end > max_gap:
                    break
                if cue_only[j] or len(W[j]) < 2:
                    continue
                nxt.append(j)
                if len(nxt) >= look:
                    break
            # hemen ardından "Bir daha." geliyorsa (konuşmacı denemeyi kendisi iptal etti) ve sonraki
            # asıl cümle içeriği tekrar ediyorsa bu cümle başarısız denemedir
            cue_next = (k + 1 < len(sents) and cue_only[k + 1] and any(w in STRONG_CUES for w in W[k + 1])
                        and sents[k + 1].start - a.end <= 4.0)
            if cue_next and nxt and _shared(core, W[nxt[0]]) >= 2:
                hit = True
            # Yarım cümlenin devamı hemen ardından aynı iki kelimeyle yeniden kuruluyor: "... dizip | toprağını
            # havalandırmak için kullanılıyordu. | Toprağını havalandırmaya yarıyordu."  (Cümle başındaki aynı başlangıç
            # bilinçli bir söz tekrarı olabilir; bu yüzden yalnızca devam parçalarında geçerli.)
            if (k and nxt[:1] == [k + 1] and len(core) >= 2 and len(core) <= len(W[k + 1]) + 2
                    and W[k - 1] and not _TERMINAL.search(sents[k - 1].text.strip()) and k - 1 not in cut
                    and sents[k + 1].start - a.end >= 0.8 and max(map(len, core[:2])) >= 5
                    and all(_close(x, y) for x, y in zip(core[:2], W[k + 1][:2]))):
                hit = True
            complete = bool(_TERMINAL.search(a.text.strip())) and not had_cue
            for n, j in enumerate(nxt):
                if hit:
                    break
                wb = ext(j)
                if not had_cue and continues(k, wb):
                    continue
                if _repeats(core, wb, min_ratio, complete) or (had_cue and _shared(core, wb) >= 2) or (
                        # "Bazı, bir daha.": işaretten önce yalnızca 1-2 kelimelik başlangıç, sonra yeniden söyleniyor
                        had_cue and 0 < len(core) <= 2 and all(any(_close(x, y) or _misheard(x, y) for y in wb) for x in core)):
                    hit = True
                # başka kelimelerle yeniden söyleme: yalnızca hemen sonraki iki asıl cümlede, yakın zamanda
                elif n < 2 and sents[j].start - a.end <= 20.0 and _rephrased(core, wb):
                    hit = True
        if hit:
            cut.add(k)
    # Kesilen yarım cümlenin kuyruğu: "... olarak devreye" kesildi, ardından gelen "giriyor." tek başına kaldı
    for k in range(1, len(sents)):
        if (k not in cut and k - 1 in cut and 0 < len(W[k]) <= 3 and not cue_only[k - 1]
                and not _strip_cue(W[k - 1])[1] and not _TERMINAL.search(sents[k - 1].text.strip())
                and sents[k].start - sents[k - 1].end < 4.0):
            later = [y for j in range(k + 1, min(len(sents), k + 5)) if j not in cut for y in W[j]]
            if all(any(_close(x, y) for y in later) for x in W[k]):
                cut.add(k)
    for k in cut:
        for i in sents[k].word_ids:
            tr.words[i].is_retake = True
    return len(cut)


def _same(x: str, y: str) -> bool:
    return x == y or (len(x) >= 3 and y.startswith(x))


def mark_restarts(tr: Transcript, min_match: int = 3, max_len: int = 14, max_gap: float = 3.0) -> int:
    """Cümle içi baştan başlamalar: "bu uygulama videonuzu izliyor ve, bu uygulama videonuzu izliyor ve gereksiz..."

    Bir kelime dizisi (en az `min_match` kelime) hemen ardından büyük ölçüde aynen tekrar
    ediliyorsa ilk deneme işaretlenir.
    """
    toks = [(w.id, normalize(w.text)) for w in tr.words
            if not (w.is_filler or w.is_stutter or w.is_retake) and normalize(w.text)]
    count = 0
    i, n = 0, len(toks)
    while i < n:
        hit = False
        for L in range(min(max_len, (n - i) // 2), min_match - 1, -1):
            a = [t for _, t in toks[i:i + L]]
            b = [t for _, t in toks[i + L:i + 2 * L]]
            if not all(_same(x, y) for x, y in zip(a[:min_match], b[:min_match])):
                continue
            gap = tr.words[toks[i + L][0]].start - tr.words[toks[i + L - 1][0]].end
            if gap > max_gap or SequenceMatcher(None, a, b).ratio() < 0.8:
                continue
            for wid, _ in toks[i:i + L]:
                tr.words[wid].is_retake = True
            count += 1
            i += L
            hit = True
            break
        # İki kelimelik tekrar, arada duraklama varsa: "bu küçük bahçenin" (es) "küçük bahçenin verdiği",
        # "kurumuş olduğunu, kurumuş olduğu düşüncesinden". İlk kelime aynı, ikincinin eki değişebilir.
        if not hit and i + 3 < n:
            (a0, x0), (a1, x1), (b0, y0), (_, y1) = toks[i:i + 4]
            gap = tr.words[b0].start - tr.words[a1].end
            if (x0 == y0 and _similar(x1, y1) and max(len(x0), len(x1)) >= 5 and 0.6 <= gap <= max_gap
                    and tr.words[a1].start - tr.words[a0].end <= 0.6 and not _TERMINAL.search(tr.words[a1].text)):
                tr.words[a0].is_retake = tr.words[a1].is_retake = True
                count += 1
                i += 2
                hit = True
        if not hit:
            i += 1
    return count


def _similar(a: str, b: str) -> bool:
    """Aynı kelime ya da aynı kökten (ilk 5 harf): 'bahçesini' ~ 'bahçesi'."""
    return a == b or (len(a) >= 5 and len(b) >= 5 and a[:5] == b[:5])


def restart_candidates(tr: Transcript, kept_ids: list[int], max_back: int = 10, max_span: float = 8.0) -> list[dict]:
    """Konuşmacının bir ifadeyi düzelterek yeniden başlattığı olası yerler.

    Kural: j konumundaki kelime, son `max_back` kelime içinde (bitişik olmayan) bir kelimeyle aynıysa
    ve ardından gelen kelimeler önceki parçayla en az 2 içerik kelimesi paylaşıyorsa (veya arada
    duraklama varsa) aday sayılır. Kesin karar LLM onayıyla verilir; bu yüzden aday listesi geniş tutulur.
    """
    toks = [(i, normalize(tr.words[i].text)) for i in kept_ids]
    toks = [(i, n) for i, n in toks if n]
    cands: list[dict] = []
    skip_until = -1
    for j in range(2, len(toks)):
        if j <= skip_until or len(toks[j][1]) < 3:
            continue
        for i in range(max(0, j - max_back), j - 1):
            if not _similar(toks[i][1], toks[j][1]):
                continue
            first, restart = tr.words[toks[i][0]], tr.words[toks[j][0]]
            if restart.start - first.start > max_span:
                continue
            a = [t for _, t in toks[i:j]]
            b = [t for _, t in toks[j:j + len(a) + 2]]
            matches = sum(1 for x in a if len(x) >= 3 and any(_similar(x, y) for y in b))
            pause = restart.start - tr.words[toks[j - 1][0]].end
            if not (matches >= 2 or (matches >= 1 and pause >= 0.35)):
                continue
            # Kesilecek parça hizalamayla seçilir: ilk deneme (toks[s:j]) yeniden başlayan kısmın
            # başıyla örtüşmeli. "mayasını kabartarak ‖ mayasını içeriden kabartarak" -> yüksek puan,
            # "üretirler ancak bu ‖ üretim mahalle" -> düşük puan (anlamlı içerik, kesilmez).
            best_s, best_score = None, 0.0
            for s in range(max(0, i - 2), i + 1):
                first_try = [t for _, t in toks[s:j]]
                if len(first_try) > 6:
                    continue
                again = [t for _, t in toks[j:j + len(first_try) + 1]]
                same_cnt = sum(1 for x in first_try if any(_similar(x, y) for y in again))
                score = 2 * same_cnt / (len(first_try) + len(again))
                if score > best_score:
                    best_s, best_score = s, score
            if best_s is None or best_score < 0.55:
                continue
            cands.append({
                "cut": [toks[k][0] for k in range(best_s, j)],
                "before": [toks[k][0] for k in range(max(0, best_s - 6), best_s)],
                "after": [toks[k][0] for k in range(j, min(len(toks), j + 7))],
                "score": round(best_score, 2),
            })
            skip_until = j + 2
            break
    return cands


def analyze_disfluencies(tr: Transcript, fillers=True, stutters=True, retakes=True) -> dict:
    for w in tr.words:
        w.is_filler = w.is_stutter = w.is_retake = False
    stats = {"fillers": 0, "stutters": 0, "retakes": 0}
    if fillers:
        stats["fillers"] = mark_fillers(tr)
    if stutters:
        stats["stutters"] = mark_stutters(tr)
    if retakes:
        stats["retakes"] = mark_retakes(tr) + mark_restarts(tr)
    return stats
