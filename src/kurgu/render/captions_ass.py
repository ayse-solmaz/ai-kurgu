"""Animasyonlu altyazı ve yazı katmanları (ASS / libass) + SRT dışa aktarım.

ASS efektleriyle ffmpeg içinde, ek render motoru olmadan şunlar yapılır:
- karaoke: konuşulan kelime renklenir ve "pop" yapar (Shorts tarzı)
- pop: kelime grubu büyüyerek belirir
- classic: alt yazı, yumuşak geçiş
- hook / title / lower_third / chapter / pop yazıları
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from ..core.config import CaptionCfg
from ..core.timeline import TimeMap, Transcript


@dataclass
class OutWord:
    text: str
    start: float  # çıktı zamanı
    end: float


@dataclass
class OutText:
    text: str
    start: float
    end: float
    style: str  # hook | title | lower_third | pop | chapter
    position: str = "top"


# --------------------------------------------------------------------------- yardımcılar


def tr_upper(text: str) -> str:
    return text.replace("i", "İ").replace("ı", "I").upper()


def ass_color(hex_color: str, alpha: int = 0) -> str:
    h = hex_color.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def ass_time(t: float) -> str:
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ass_escape(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", "\\N")


# --------------------------------------------------------------------------- kelimeleri eşleme


def map_words(tr: Transcript, tm: TimeMap) -> list[OutWord]:
    """Kesimlerden sonra görünür kalan kelimeleri çıktı zamanına çevirir."""
    out: list[OutWord] = []
    for w in tr.words:
        mid = (w.start + w.end) / 2
        if tm.to_out(mid, "strict") is None:
            continue
        r = tm.range_to_out(w.start, w.end)
        if r is None:
            continue
        if out and re.match(r"['’]\w", w.text) and not out[-1].text.endswith(_SENT_END):
            out[-1] = OutWord(out[-1].text + w.text, out[-1].start, round(r[1], 3))  # "Enstitüsü" + "'ndeki"
            continue
        out.append(OutWord(w.text, round(r[0], 3), round(r[1], 3)))
    # Zaman damgası düzeltme: çakışmaları gider
    for a, b in zip(out, out[1:]):
        if a.end > b.start:
            a.end = b.start
    return out


_SENT_END = (".", "?", "!", "…", ":")


# Kendinden sonraki kelimeye bağlı olanlar satır sonunda, öncekine bağlı olanlar satır başında kalmamalı
_LEADS = {"bir", "ve", "ya", "veya", "çok", "daha", "en", "her", "bu", "şu", "o", "ne", "hem", "ama", "ancak", "fakat",
          "tek", "hiç", "yeni", "iki", "üç"}
_TRAILS = {"da", "de", "mi", "mı", "mu", "mü", "ki", "ile", "için", "gibi", "kadar", "göre", "ise", "değil", "diye"}
_PAUSE_MARK = re.compile(r"[,;]\W*$")


def _bare(text: str) -> str:
    return re.sub(r"\W", "", text.replace("I", "ı").replace("İ", "i").lower())


def _group_cost(g: list[OutWord], nxt: OutWord | None, until: float, max_words: int) -> float:
    """Bir altyazının kusuru. nxt: aynı cümlede hemen ardından gelen kelime (yoksa None: sonda bölmek serbest)."""
    cost = 1.0  # gereksiz bölme de kusurdur
    chars = sum(len(w.text) for w in g) + len(g) - 1
    seen = max(until - g[0].start, 0.01)
    if len(g) == 1 and chars < 9 and max_words > 1:
        cost += 2.0  # tek kısa kelime yanıp söner
    cost += 4.0 * max(0.0, 0.5 - seen)
    cost += 0.15 * max(0.0, chars / seen - 22)  # okunamayacak kadar hızlı
    cost += sum(0.8 for w in g[:-1] if _PAUSE_MARK.search(w.text))
    if nxt is None:
        return cost
    last = g[-1].text
    if _PAUSE_MARK.search(last):
        return cost - 0.5
    if _bare(last) in _LEADS:
        cost += 2.5
    if _bare(nxt.text) in _TRAILS:
        cost += 2.5
    if last[:1].isupper() and nxt.text[:1].isupper():
        cost += 1.2  # özel ad ikiye bölünmesin
    return cost


def group_words(words: list[OutWord], max_words: int, max_chars: int, max_gap: float = 0.6) -> list[list[OutWord]]:
    """Kelimeleri altyazılara böler. Cümle sonu ve uzun duraklama kesin sınırdır; arada kalan parça için bütün
    bölünmeler karşılaştırılır, kusuru en az olan seçilir."""
    groups: list[list[OutWord]] = []
    start = 0
    for end in range(1, len(words) + 1):
        if end < len(words) and words[end].start - words[end - 1].end <= max_gap and not words[end - 1].text.endswith(_SENT_END):
            continue
        part = words[start:end]
        start = end
        best: list[tuple[float, int]] = [(0.0, 0)]  # ilk i kelimenin en düşük kusuru, son grubun başlangıcı
        for i in range(1, len(part) + 1):
            options = []
            for k in range(i - 1, max(-1, i - 1 - max_words), -1):
                g = part[k:i]
                if len(g) > 1 and sum(len(w.text) for w in g) + len(g) - 1 > max_chars:
                    break
                nxt = part[i] if i < len(part) else None
                options.append((best[k][0] + _group_cost(g, nxt, nxt.start if nxt else g[-1].end, max_words), k))
            best.append(min(options))
        cuts, i = [], len(part)
        while i:
            cuts.append(part[best[i][1]:i])
            i = best[i][1]
        groups += reversed(cuts)
    return groups


# --------------------------------------------------------------------------- ASS üretimi


def _anchor(cfg: CaptionCfg, h: int) -> tuple[int, int]:
    """Altyazının ASS hizası ve dikey boşluğu."""
    if cfg.position == "center":
        return 2, int(h * 0.27)
    if cfg.position == "top":
        return 8, max(cfg.margin_v, int(h * 0.08))
    return 2, cfg.margin_v


def _styles(cfg: CaptionCfg, w: int, h: int) -> list[str]:
    def style(name, font, size, primary, outline_c, back, bold, border_style, outline, shadow, align, ml, mr, mv):
        return (
            f"Style: {name},{font},{size},{primary},{primary},{outline_c},{back},"
            f"{bold if isinstance(bold, int) and not isinstance(bold, bool) else (-1 if bold else 0)},0,0,0,100,100,0,0,"
            f"{border_style},{outline},{shadow},{align},{ml},{mr},{mv},1"
        )

    align, mv = _anchor(cfg, h)
    base = min(w, h)
    side = int(w * 0.07)
    black = ass_color("#000000")
    white = ass_color("#FFFFFF")
    hl = ass_color(cfg.highlight)
    hx = cfg.highlight.lstrip("#")
    lum = (0.299 * int(hx[0:2], 16) + 0.587 * int(hx[2:4], 16) + 0.114 * int(hx[4:6], 16)) / 255 if len(hx) == 6 else 1
    on_hl = white if lum < 0.6 else black  # vurgu zemini üstündeki yazı (Apple mavisinde beyaz, sarıda siyah)
    return [
        style("Caption", cfg.font, cfg.size, ass_color(cfg.primary), ass_color(cfg.outline_color, cfg.outline_alpha),
              ass_color("#000000", 0x70), cfg.weight, 1, cfg.outline, cfg.shadow, align, side, side, mv),
        style("Hook", cfg.font, int(base * 0.075), on_hl, hl, hl, True, 3, int(base * 0.018), 0, 8,
              side, side, int(h * 0.12)),
        style("Title", cfg.font, int(base * 0.09), white, black, ass_color("#000000", 0x60), True, 1,
              int(base * 0.008), 2, 5, side, side, 0),
        style("Lower", "Arial", int(base * 0.045), white, ass_color("#111111", 0x30),
              ass_color("#111111", 0x30), True, 3, int(base * 0.014), 0, 1, int(w * 0.05), side, int(h * 0.12)),
        style("Chapter", "Arial", int(base * 0.035), on_hl, hl, hl, True, 3, int(base * 0.01), 0, 7,
              int(w * 0.04), side, int(h * 0.04)),
        style("Pop", cfg.font, int(base * 0.11), hl, black, black, True, 1, int(base * 0.01), 3, 5, side, side, 0),
    ]


def _reset(cfg: CaptionCfg) -> str:
    return rf"{{\r\blur{cfg.blur:g}}}" if cfg.blur else r"{\r}"


def _highlight(t: str, cfg: CaptionCfg, hl: str) -> str:
    """Konuşulan kelimenin vurgusu (temaya göre)."""
    end = _reset(cfg)
    pop = r"\fscx110\fscy110\t(0,100,\fscx100\fscy100)"
    if cfg.highlight_mode == "pill":
        # Yazı tipi dosyası bulunamazsa kullanılan yedek (asıl çizim: _pill_events). Kalın kenarlık (\bord) + bulanıklık
        # köşeleri yumuşatır; kenarlık rengi vurgu rengi olur.
        pad = max(6, int(cfg.size * 0.22))
        gap = rf"{{\fscx45}}\h{end}"  # kapsül komşu kelimelere değmesin
        return gap + rf"{{\3c{hl}\3a&H00&\bord{pad}\blur2\shad0\1c&HFFFFFF&{pop}}}{t}{end}" + gap
    if cfg.highlight_mode == "glow":  # neon hale
        return rf"{{\1c&HFFFFFF&\3c{hl}\3a&H00&\bord{max(3, cfg.outline + 2)}\blur7{pop}}}{t}{end}"
    if cfg.highlight_mode == "none":
        return t
    return rf"{{\1c{hl}\fscx118\fscy118\t(0,90,\fscx100\fscy100)}}{t}{end}"


def _fit(line: str, texts: list[str], cfg: CaptionCfg, width: int) -> str:
    """Satır kareye sığmıyorsa (uzun kelime/büyük font) yatayda sıkıştırır; vurgu ölçekleri de orantılanır."""
    chars = sum(len(t) for t in texts) + max(len(texts) - 1, 0)
    k = 0.66 if cfg.uppercase else 0.56
    est = chars * cfg.size * k * (cfg.weight / 700) ** 0.3
    limit = width * 0.86
    if est <= limit:
        return line
    fit = max(55, int(100 * limit / est))
    line = re.sub(r"\\fscx(\d+)", lambda m: f"\\fscx{int(int(m.group(1)) * fit / 100)}", line)
    line = line.replace("\\r", f"\\r\\fscx{fit}")
    return f"{{\\fscx{fit}}}" + line


@lru_cache(maxsize=16)
def _font(family: str, weight: int):
    """(yazı tipi, 1000 birimlik satır yüksekliği): ölçüm için; dosyası yoksa None.
    libass boyutu, OS/2 tablosundaki Windows çıkış + iniş değerine göre yorumlar."""
    from fontTools.ttLib import TTFont
    from PIL import ImageFont

    from ..core.config import get_config

    cfg = get_config()
    path = cfg.path(cfg.render.fonts_dir) / f"{family.lower().replace(' ', '-')}-{weight}.ttf"
    if not path.exists():
        return None
    with TTFont(str(path)) as f:
        line = (f["OS/2"].usWinAscent + f["OS/2"].usWinDescent) * 1000 / f["head"].unitsPerEm
    return ImageFont.truetype(str(path), 1000), line


def _pill_events(texts: list[str], active: int, s: float, e: float, cfg: CaptionCfg, width: int, height: int,
                 font) -> list[str]:
    """Konuşulan kelimenin altına düzgün kapsül çizer. Yazı satırı sabit kalır, yalnızca kapsül yer değiştirir."""
    font, line_height = font
    unit = cfg.size / line_height
    line = " ".join(texts)
    full = font.getlength(line) * unit
    fit = min(1.0, width * 0.84 / full)
    left = width / 2 - full * fit / 2
    before = " ".join(texts[:active]) + (" " if active else "")
    x0 = left + font.getlength(before) * unit * fit
    x1 = left + font.getlength(before + texts[active]) * unit * fit
    align, mv = _anchor(cfg, height)
    cy = mv + cfg.size / 2 if align == 8 else height - mv - cfg.size / 2
    pad = font.getlength(" ") * unit * fit * 0.62  # komşu kelimeye değmez
    w, h = round(x1 - x0 + 2 * pad), round(cfg.size * 0.98)
    r = min(round(h * 0.32), w // 2)
    c = round(r * 0.45)  # köşe eğrisinin denetim noktası
    shape = (f"m {r} 0 l {w - r} 0 b {w - c} 0 {w} {c} {w} {r} l {w} {h - r} b {w} {h - c} {w - c} {h} {w - r} {h} "
             f"l {r} {h} b {c} {h} 0 {h - c} 0 {h - r} l 0 {r} b 0 {c} {c} 0 {r} 0")
    span = f"{ass_time(s)},{ass_time(e)},Caption,,0,0,0,,"
    pill = (rf"{{\an5\pos({(x0 + x1) / 2:.1f},{cy:.1f})\bord0\shad0\blur0.6\1c{ass_color(cfg.highlight)}"
            rf"\fscy88\t(0,80,\fscy100)\p1}}{shape}")
    scale = rf"\fscx{round(fit * 100)}" if fit < 1 else ""
    normal = rf"\blur{cfg.blur:g}\3a&H{cfg.outline_alpha:02X}&"
    parts = [rf"{{\blur0\3a&HFF&}}{t}{{{normal}}}" if j == active else t for j, t in enumerate(texts)]
    return [f"Dialogue: 0,{span}{pill}", f"Dialogue: 1,{span}{{\\q2{scale}{normal}}}{' '.join(parts)}"]


def _caption_events(words: list[OutWord], cfg: CaptionCfg, width: int = 1080, height: int = 1920) -> list[str]:
    events: list[str] = []
    groups = group_words(words, cfg.max_words, cfg.max_chars)
    hl = ass_color(cfg.highlight)

    def fmt(text: str) -> str:
        text = tr_upper(text) if cfg.uppercase else text
        return ass_escape(text)

    soft = rf"{{\blur{cfg.blur:g}}}" if cfg.blur else ""
    pill_font = _font(cfg.font, cfg.weight) if cfg.highlight_mode == "pill" else None

    for gi, g in enumerate(groups):
        g_start = g[0].start
        g_end = g[-1].end
        if gi + 1 < len(groups):
            nxt = groups[gi + 1][0].start
            if nxt - g_end < 0.5:
                g_end = nxt  # titreşimi önle: bir sonraki gruba kadar ekranda kalsın
        else:
            g_end += 0.3
        texts = [fmt(w.text) for w in g]

        if cfg.style == "karaoke":
            for i, w in enumerate(g):
                s = g_start if i == 0 else w.start
                e = g[i + 1].start if i + 1 < len(g) else g_end
                if e - s < 0.02:
                    continue
                if pill_font:
                    events += _pill_events(texts, i, s, e, cfg, width, height, pill_font)
                    continue
                parts = []
                for j, t in enumerate(texts):
                    parts.append(_highlight(t, cfg, hl) if j == i else t)
                intro = "{\\fad(40,0)}" if i == 0 else ""
                body = _fit(f"{soft}{intro}{' '.join(parts)}", texts, cfg, width)
                events.append(f"Dialogue: 0,{ass_time(s)},{ass_time(e)},Caption,,0,0,0,,{body}")
        elif cfg.style == "pop":
            text = " ".join(texts)
            fx = "{\\fscx70\\fscy70\\t(0,110,\\fscx104\\fscy104)\\t(110,170,\\fscx100\\fscy100)}"
            events.append(f"Dialogue: 0,{ass_time(g_start)},{ass_time(g_end)},Caption,,0,0,0,,{soft}{fx}{text}")
        else:  # classic
            text = " ".join(texts)
            events.append(f"Dialogue: 0,{ass_time(g_start)},{ass_time(g_end)},Caption,,0,0,0,,{soft}{{\\fad(80,80)}}{text}")
    return events


def _text_events(texts: list[OutText], w: int, h: int, upper: bool) -> list[str]:
    events = []
    for t in texts:
        body = ass_escape(tr_upper(t.text) if upper and t.style in ("hook", "pop") else t.text)
        s, e = ass_time(t.start), ass_time(t.end)
        if t.style == "hook":
            fx = "{\\fad(100,200)\\fscx60\\fscy60\\t(0,160,\\fscx106\\fscy106)\\t(160,240,\\fscx100\\fscy100)}"
            if t.position == "center":  # yüz üstteyse hook ortaya iner (altyazı bölgesine değil)
                fx = f"{{\\an5\\pos({w // 2},{int(h * 0.46)})}}" + fx
            events.append(f"Dialogue: 2,{s},{e},Hook,,0,0,0,,{fx}{body}")
        elif t.style == "title":
            fx = "{\\fad(250,250)\\blur3\\t(0,250,\\blur0)}"
            events.append(f"Dialogue: 2,{s},{e},Title,,0,0,0,,{fx}{body}")
        elif t.style == "lower_third":
            y = int(h * 0.86)
            x_end = int(w * 0.05)
            fx = f"{{\\an1\\move({-int(w * 0.6)},{y},{x_end},{y},0,350)\\fad(0,250)}}"
            events.append(f"Dialogue: 2,{s},{e},Lower,,0,0,0,,{fx}{body}")
        elif t.style == "chapter":
            events.append(f"Dialogue: 2,{s},{e},Chapter,,0,0,0,,{{\\fad(200,300)}}{body}")
        else:  # pop
            pos = {"top": int(h * 0.22), "center": int(h * 0.45), "bottom": int(h * 0.72)}.get(t.position, int(h * 0.22))
            fx = (
                f"{{\\an5\\pos({w // 2},{pos})\\fscx0\\fscy0\\t(0,140,\\fscx115\\fscy115)"
                f"\\t(140,220,\\fscx100\\fscy100)\\fad(0,180)}}"
            )
            events.append(f"Dialogue: 2,{s},{e},Pop,,0,0,0,,{fx}{body}")
    return events


def build_ass(
    words: list[OutWord],
    cfg: CaptionCfg,
    width: int,
    height: int,
    texts: list[OutText] | None = None,
) -> str:
    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        *_styles(cfg, width, height),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    events = _caption_events(words, cfg, width, height) if cfg.enabled else []
    events += _text_events(texts or [], width, height, cfg.uppercase)
    return "\n".join(header + events) + "\n"


def build_srt(words: list[OutWord], max_words: int = 7, max_chars: int = 42) -> str:
    lines = []
    groups = group_words(words, max_words, max_chars)
    for i, g in enumerate(groups, 1):
        end = g[-1].end + 0.05
        if i < len(groups):
            end = min(end, groups[i][0].start)  # bir sonraki altyazıyla çakışmasın
        lines += [str(i), f"{srt_time(g[0].start)} --> {srt_time(end)}", " ".join(w.text for w in g), ""]
    return "\n".join(lines)
