import re

from kurgu.core.config import CaptionCfg, load_preset
from kurgu.core.timeline import Cut, SourceInfo, Timeline, Transcript, Word
from kurgu.generate.greenscreen import _phrase_hits, auto_place
from kurgu.render.caption_themes import CAPTION_THEMES, apply_caption_theme, set_theme
from kurgu.render.captions_ass import OutWord, build_ass


def _tl(dur=40.0):
    return Timeline.from_preset(load_preset("shorts"), SourceInfo(path="x.mp4", duration=dur, width=1920, height=1080,
                                                                  fps=30, has_audio=True))


def _tr(text: str, step=0.4):
    words = [Word(id=i, text=t, start=i * step, end=i * step + step * 0.9) for i, t in enumerate(text.split())]
    return Transcript(words=words, duration=words[-1].end)


def test_theme_applies_fonts_and_sizes():
    c = apply_caption_theme(CaptionCfg(), "apple", 1080, 1920)
    assert c.font == "Inter" and c.highlight_mode == "pill" and c.theme == "apple"
    assert c.size == round(1080 * CAPTION_THEMES["apple"]["size_v"])
    h = apply_caption_theme(CaptionCfg(), "apple", 1920, 1080)
    assert h.max_words > c.max_words  # yatay videoda satır başına daha çok kelime


def test_pill_highlight_resets_with_blur(monkeypatch):
    monkeypatch.setattr("kurgu.render.captions_ass._font", lambda *a: None)  # yazı tipi dosyası yoksa yedek vurgu
    c = apply_caption_theme(CaptionCfg(style="karaoke"), "apple", 1080, 1920)
    ass = build_ass([OutWord("Merhaba", 0, 0.5), OutWord("dünya", 0.5, 1.0)], c, 1080, 1920)
    line = [l for l in ass.splitlines() if l.startswith("Dialogue")][0]
    assert "\\bord" in line and "\\3a&H00&" in line  # opak kapsül
    assert "{\\r\\blur3}" in line  # vurgudan sonra yumuşak gölgeye dönüş
    assert "Style: Caption,Inter,80," in ass and ",700,0,0,0," in ass  # sayısal kalınlık


def test_pill_is_drawn_under_the_spoken_word_and_text_stays_still(monkeypatch):
    class Mono:  # her harf yarım em
        def getlength(self, s):
            return 500 * len(s)

    monkeypatch.setattr("kurgu.render.captions_ass._font", lambda *a: (Mono(), 1000))
    c = apply_caption_theme(CaptionCfg(style="karaoke"), "apple", 1080, 1920)
    ass = build_ass([OutWord("Taze", 0, 0.5), OutWord("ekmek", 0.5, 1.0)], c, 1080, 1920)
    ev = [l for l in ass.splitlines() if l.startswith("Dialogue")]
    pills, lines = ev[::2], ev[1::2]
    # satır 10 harf = 400 px, sol kenar 340; "Taze" 340-500, "ekmek" 540-740
    assert "\\pos(420.0," in pills[0] and "\\pos(640.0," in pills[1] and all("\\p1}" in p for p in pills)
    plain = [re.sub(r"\{.*?\}", "", l.split(",,", 2)[-1]) for l in lines]
    assert plain[0] == plain[1] and plain[0].endswith("Taze ekmek")


def test_preset_default_theme_and_set_theme():
    tl = _tl()
    assert tl.theme == "apple" and tl.captions.font == "Inter"
    set_theme(tl, "bold")
    assert tl.theme == "bold" and tl.captions.font == "Montserrat" and tl.captions.uppercase


def test_phrase_hits_turkish_suffixes():
    words = _tr("Kanala ABONE olmayı ve videoyu beğenmeyi unutmayın").words
    assert _phrase_hits(words, "abone ol") == [1]
    assert _phrase_hits(words, "beğen") == [5]
    assert _phrase_hits(words, "takip et") == []


def test_auto_place_cta_skips_cut_words_and_duplicates():
    text = ("bugün ekmeği konuşacağız " * 10 + "beğenmeyi unutmayın " + "devam ediyoruz " * 30
            + "beğenmeyi unutmayın " + "ara " * 45 + "abone olun " + "son " * 20)
    tr = _tr(text)
    tl = _tl(tr.duration + 1)
    first_like = next(w for w in tr.words if w.text == "beğenmeyi")
    tl.cuts = [Cut(start=first_like.start - 0.01, end=first_like.end + 0.01, reason="manual")]  # ilk çağrı kesildi
    placed = auto_place(tl, tr)
    variants = [m.params.get("variant") for m in placed]
    assert variants.count("like") == 1 and "subscribe" in variants
    like = next(m for m in placed if m.params["variant"] == "like")
    assert like.anchor.word_start != first_like.id
    assert all(m.template == "cta" for m in placed)
    assert len(placed) == 2  # birbirine yakın veya çakışan çağrılar tek animasyon
