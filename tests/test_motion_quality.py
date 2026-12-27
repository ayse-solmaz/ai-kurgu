"""Animasyon kalite kapısı: yarım, uydurma veya görünüşü bozuk kartlar videoya girmez."""
from types import SimpleNamespace as NS

import pytest

from kurgu.agent.animator import _has_numbers, content_reason, number_word, shortened, spoken_forms, spoken_share
from kurgu.generate import motion_gfx as mg

T = mg.list_templates()


def talk(*texts):
    return [NS(id=i, text=t) for i, t in enumerate(texts)]


COFFEE = talk("Taze kahve gerçekten fark eder.", "Çekirdeği demlemeden hemen önce öğütün.", "Dört dakika bekleyin.")


@pytest.mark.parametrize("words", [["Mesele", "şuydu"], ["Kahve", "bu", "kadar", "iyiyse neden"], ["Taze", "kahve", "ve"]])
def test_half_finished_emphasis_is_rejected(words):
    assert "yarım" in content_reason(T["word_slam"], {"words": words}, COFFEE, 0)


def test_complete_emphasis_passes():
    assert content_reason(T["word_slam"], {"words": ["Taze", "kahve", "fark eder"]}, COFFEE, 0) is None


def test_text_nobody_said_is_rejected():
    p = {"title": "Bilim onaylıyor", "text": "Uzmanlar günde sekiz bardak öneriyor", "variant": "info"}
    assert "söyleniyor" in content_reason(T["callout"], p, COFFEE, 0)


def test_spoken_share_ignores_suffixes():
    assert spoken_share(["Çekirdek öğütme"], COFFEE, 0) == 1.0


def test_spoken_share_knows_vowel_drop():
    assert spoken_share(["Şehir"], talk("Şehrimiz çok kalabalık."), 0) == 1.0


def test_bare_question_is_rejected():
    assert "soru" in content_reason(T["word_slam"], {"words": ["Kahve", "mi"]}, COFFEE, 0)
    assert content_reason(T["word_slam"], {"words": ["Taze", "kahve", "mi?"]}, COFFEE, 0) is None


def test_timeline_needs_a_time():
    pts = lambda *w: {"title": "Kahve", "points": [{"when": x, "text": "Taze kahve"} for x in w]}
    assert "zaman yok" in content_reason(T["timeline"], pts("Çekirdek", "Fincan"), COFFEE, 0)
    assert content_reason(T["timeline"], pts("1550", "Bugün"), COFFEE, 0) is None


def test_silently_shortened_text_is_noticed():
    raw = {"icon": "coffee", "label": "Taze öğütülmüş kahvenin inanılmaz derecede güzel kokusu"}
    assert "sığmıyor" in shortened(raw, mg.validate_params(T["icon_pop"], raw))
    ok = {"icon": "coffee", "label": "Taze kahve"}
    assert shortened(ok, mg.validate_params(T["icon_pop"], ok)) is None


def test_list_without_all_icons_is_drawn_without_icons(monkeypatch):
    monkeypatch.setattr(mg.icons, "resolve", lambda k, mono=False: ("<svg/>", "ph:x") if k == "coffee" else ("<svg/>", None))
    p, used = mg._attach_icons(T["bullet_list"], {"title": "a", "items": [{"text": "b", "icon": "coffee"}, {"text": "c", "icon": "zzz"}]})
    assert not any(it.get("icon_svg") for it in p["items"])


def test_look_problems_are_read_back(tmp_path):
    mov = tmp_path / "mg_x.mov"
    assert mg.look_problems(mov) == []
    mov.with_suffix(".json").write_text('{"problems": ["ikon yok"]}', encoding="utf-8")
    assert mg.look_problems(mov) == ["ikon yok"]


def test_spoken_thousands_match_the_written_number():
    assert _has_numbers("Yılda 300 binden fazla fincan", [300000])
    assert not _has_numbers("Yılda 300 fincan", [300000])


def test_number_card_starts_at_the_number():
    tr = NS(words=[NS(text=t) for t in "Yılda tam 300 binden fazla fincan".split()])
    assert number_word(tr, list(range(6)), 300000) == 2
    assert number_word(tr, list(range(6)), 7) is None


def test_emphasis_keeps_spoken_suffixes():
    s = talk("Kahvenin sırrı tazeliğinde saklı.")
    assert spoken_forms(["Kahve", "sırrı", "tazelik"], s, 0) == ["Kahvenin", "sırrı", "tazelik"]


def test_generic_icon_label_is_rejected():
    assert content_reason(T["icon_pop"], {"icon": "coffee", "label": "Kahve Özellikleri"}, COFFEE, 0)
