from kurgu.agent.animator import MotionPick, ground_quote, junk_reason
from kurgu.generate.motion_gfx import list_templates, validate_params

from .test_story_timing import _tr


def _compare(a, b):
    return {"sides": [{"label": a, "text": "yalnız avlanır"}, {"label": b, "text": "sürüyle avlanır"}]}


def test_compare_needs_contrast_and_both_sides_spoken():
    tpl = list_templates()["compare"]
    _, sents = _tr(["Kediler yalnız avlanır.", "Kurtlar ise sürüyle avlanır."])
    ok = lambda p, s=sents: junk_reason(tpl, validate_params(tpl, p), s, 1)
    assert ok(_compare("Kedi", "Kurt")) is None  # yalın etiket, ekli konuşma
    assert ok(_compare("Kediler", "Kurtlar")) is None
    assert "geçmiyor" in ok(_compare("Kediler", "Balinalar"))
    assert "geçmiyor" in ok(_compare("Kediler", "Kediler"))
    _, plain = _tr(["Kediler yalnız avlanır.", "Kurtlar sürüyle avlanır."])
    assert "karşılaştırma" in ok(_compare("Kediler", "Kurtlar"), plain)


def test_quote_shows_only_what_was_said():
    tr, sents = _tr(["Einstein bunu yıllar önce söyledi.", "Hayal gücü bilgiden daha önemlidir.",
                     "Bu cümle bitmeden kesilen bir"])
    q = lambda **p: ground_quote(MotionPick(sentence_id=0, phrase="x", template="quote", params=p), tr, sents)
    pick, _ = q(text="Hayal gücü, bilgiden daha önemli", author="Einstein")
    assert pick.sentence_id == 1 and pick.params["text"] == "Hayal gücü bilgiden daha önemlidir."
    assert pick.params["author"] == "Einstein"
    assert "author" not in q(text="Hayal gücü bilgiden daha önemlidir", author="Nikola Tesla")[0].params
    assert q(text="Başarı çalışmaktan geçer her zaman")[0] is None  # uydurma söz
    assert q(text="Bu cümle bitmeden kesilen bir")[0] is None  # yarım cümle


def test_quote_joins_sentence_split_by_transcript():
    tr, sents = _tr(["Hamur dinlenir.", "Ekmek yapmak sadece basit bir", "tarif değil, sabırlı bir uğraş."])
    pick, _ = ground_quote(MotionPick(sentence_id=2, phrase="x", template="quote", params={
        "text": "Ekmek yapmak sadece basit bir tarif değil, sabırlı bir uğraş"}), tr, sents)
    assert pick.sentence_id == 1
    assert pick.params["text"] == "Ekmek yapmak sadece basit bir tarif değil, sabırlı bir uğraş."
    # model cümlenin yalnızca başını yazsa da kartta cümlenin tamamı çıkar
    half, _ = ground_quote(MotionPick(sentence_id=1, phrase="x", template="quote", params={
        "text": "Ekmek yapmak sadece basit bir..."}), tr, sents)
    assert half.params["text"].endswith("sabırlı bir uğraş.")


def test_compare_text_must_be_spoken():
    tpl = list_templates()["compare"]
    _, sents = _tr(["Kediler yalnız avlanır.", "Kurtlar ise sürüyle avlanır."])
    p = _compare("Kediler", "Kurtlar")
    p["sides"][1]["text"] = "Geceleri uyur"
    assert "söylenmiyor" in junk_reason(tpl, validate_params(tpl, p), sents, 1)


def test_teams_see_speech_around_the_moment():
    from kurgu.agent.director import _around

    _, sents = _tr(["Hamur dinlenir.", "Ekmek yapmak sadece basit bir", "tarif değil, sabırlı bir uğraş."])
    assert _around(sents, 1) == "Hamur dinlenir. >>Ekmek yapmak sadece basit bir<< tarif değil, sabırlı bir uğraş."
