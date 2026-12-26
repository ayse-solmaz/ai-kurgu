import json

import pytest

from kurgu.agent.planner import KeptSentence, locate_phrase
from kurgu.agent.tools import ToolContext, dispatch
from kurgu.core.config import load_preset
from kurgu.core.timeline import SourceInfo, Sentence, Timeline, Transcript, Word


class FakeProject:
    pass


def make():
    words = [Word(id=i, text=t, start=i * 1.0, end=i * 1.0 + 0.8) for i, t in enumerate(
        "Merhaba bugün uzay ve galaksiler hakkında konuşacağız sonra kara delikler".split())]
    tr = Transcript(language="tr", words=words, sentences=[
        Sentence(id=0, word_ids=list(range(0, 7)), text="", start=0, end=6.8),
        Sentence(id=1, word_ids=list(range(7, 10)), text="", start=7, end=9.8),
    ])
    src = SourceInfo(path="x.mp4", duration=10.0, width=1920, height=1080, fps=30)
    tl = Timeline.from_preset(load_preset("youtube"), src)
    return ToolContext(FakeProject(), tl, tr)


def test_cut_range_in_output_time_spanning_cuts():
    ctx = make()
    ctx.tl.add_cut(2.0, 4.0)  # çıktı: [0-2] + [4-10] -> 8 sn
    assert ctx.tl.output_duration() == pytest.approx(8)
    out = dispatch(ctx, "cut_range", {"start": 1.0, "end": 3.0})  # çıktıda 1-3 = kaynak 1-2 ve 4-5
    assert "Kesildi" in out
    assert ctx.tl.keep_ranges() == [(0, 1.0), (5.0, 10.0)]
    assert ctx.changed


def test_add_broll_anchors_to_words_and_survives_new_cuts():
    ctx = make()
    dispatch(ctx, "add_broll", {"at": 3.0, "duration": 2.0, "visual": "spiral galaxy"})
    br = ctx.tl.brolls[0]
    assert br.anchor.word_start == 3 and br.id == "b1"
    before = ctx.out_span(br.anchor)
    ctx.tl.add_cut(0.0, 1.0)  # öne kesim eklenince b-roll 1 sn erken gelmeli
    after = ctx.out_span(br.anchor)
    assert after[0] == pytest.approx(before[0] - 1.0)


def test_overview_find_and_remove():
    ctx = make()
    dispatch(ctx, "add_text", {"at": 1, "text": "Uzay!"})
    ov = json.loads(dispatch(ctx, "get_overview", {}))
    assert ov["texts"][0]["text"] == "Uzay!"
    found = json.loads(dispatch(ctx, "find_text", {"query": "kara delik"}))
    assert found and found[0]["sentence_id"] == 1
    assert "silindi" in dispatch(ctx, "remove_item", {"id": "t1"})
    assert dispatch(ctx, "unknown_tool", {}).startswith("Hata")
    assert dispatch(ctx, "add_zoom", {"at": "abc"}).startswith("Hata")


def test_locate_phrase_fuzzy():
    ctx = make()
    s = KeptSentence(0, list(range(0, 7)), "", 0, 7)
    assert locate_phrase(ctx.tr, s, "uzay ve galaksiler") == (2, 4)
    assert locate_phrase(ctx.tr, s, "galaksilerin hakkında") == (4, 5)


def test_hook_trimming():
    from kurgu.agent.director import _is_dangling, _trim_dangling

    assert _is_dangling("Ekmek, sadece bir yiyecek değil — bir")
    assert _trim_dangling("Ekmek, sadece bir yiyecek değil — bir") == "Ekmek, sadece bir yiyecek değil"
    assert not _is_dangling("Ekmek sadece bir yiyecek değil")
    assert not _is_dangling("Ekmek, sofranın neşesi!")


def test_phrase_places_item_where_it_is_said_and_reports_it():
    ctx = make()
    out = dispatch(ctx, "add_text", {"phrase": "kara delik", "text": "Kara delik"})  # ekli kelimeyle eşleşir
    assert ctx.tl.texts[0].anchor.word_start == 8
    assert "8.0" in out and "kara delikler" in out
    assert "söylenmiyor" in dispatch(ctx, "add_text", {"phrase": "beyaz cüce", "text": "x"})
    assert "dışında" in dispatch(ctx, "add_zoom", {"at": 99})
    assert "phrase" in dispatch(ctx, "add_zoom", {})
    assert len(ctx.tl.texts) == 1 and not ctx.tl.zooms


def test_cut_never_splits_a_word_and_reports_what_was_lost():
    ctx = make()
    dispatch(ctx, "add_text", {"phrase": "uzay", "duration": 0.8, "text": "Uzay"})
    out = dispatch(ctx, "cut_range", {"start": 1.7, "end": 3.1})  # 1.7 "bugün"ün, 3.1 "ve"nin içinde
    kept = [w.text for w in ctx.kept_words()]
    assert "bugün" in kept and "ve" in kept and "uzay" not in kept
    assert not any(w.start + 0.02 < e < w.end - 0.02 for r in ctx.tl.keep_ranges() for e in r for w in ctx.tr.words)
    assert '"uzay"' in out and "t1" in out  # kesilen söz ve görünmez kalan öğe modele söylenir


def test_cards_can_be_added_edited_moved_and_errors_teach():
    ctx = make()
    assert "bullet_list" in dispatch(ctx, "add_card", {"template": "yok", "params": {}, "at": 1})
    err = dispatch(ctx, "add_card", {"template": "icon_pop", "params": {"label": "Uzay"}, "phrase": "uzay"})
    assert err.startswith("Hata") and "örnek" in err and not ctx.tl.motions
    assert "Eklendi" in dispatch(ctx, "add_card", {"template": "icon_pop", "phrase": "uzay",
                                                  "params": {"icon": "planet", "label": "Uzay"}})
    m = ctx.tl.motions[0]
    assert m.anchor.word_start == 2 and ctx.motion_dirty == ["m1"]
    m.asset = "x.mov"
    dispatch(ctx, "edit_card", {"id": "m1", "params": {"label": "Galaksi"}})
    assert m.params["label"] == "Galaksi" and m.params["icon"] == "planet" and m.asset is None
    dispatch(ctx, "move_item", {"id": "m1", "phrase": "galaksiler"})
    assert m.anchor.word_start == 4
    assert "üst üste" in dispatch(ctx, "add_text", {"phrase": "hakkında", "text": "Çakışan"})
    assert json.loads(dispatch(ctx, "get_overview", {}))["cards"][0]["id"] == "m1"
    assert "m1" in dispatch(ctx, "remove_item", {"id": "m9"})  # hata var olan kimlikleri söyler


def test_list_cuts_shows_reason_and_restore_works():
    ctx = make()
    assert "Kesildi" in dispatch(ctx, "cut_sentence", {"sentence_id": 1})
    assert "zaten" in dispatch(ctx, "cut_sentence", {"sentence_id": 1})
    cuts = json.loads(dispatch(ctx, "list_cuts", {}))
    assert cuts[0]["sentence_id"] == 1 and cuts[0]["whole_sentence"] and cuts[0]["reason"] == "manual"
    dispatch(ctx, "restore_sentence", {"sentence_id": 1})
    assert "yok" in dispatch(ctx, "list_cuts", {})
    assert dispatch(ctx, "cut_sentence", {"sentence_id": -1}).startswith("Hata")


def test_rejected_animation_goes_back_to_model_with_reason(monkeypatch):
    from kurgu.agent import animator
    from kurgu.agent.animator import MotionPick, MotionPlan
    from kurgu.agent.planner import kept_sentences
    from kurgu.generate.motion_gfx import list_templates

    ctx = make()
    sents = kept_sentences(ctx.tr, ctx.tl.time_map())
    seen = []

    def fake(msgs, schema, **k):
        seen.append(msgs[-1]["content"])
        return MotionPlan(motions=[MotionPick(sentence_id=1, phrase="kara delikler", template="icon_pop",
                                              params={"icon": "planet", "label": "Kara delikler"})])

    monkeypatch.setattr(animator, "chat_json", fake)
    bad = MotionPick(sentence_id=1, phrase="kara", template="big_number", params={"value": 42, "label": "Kara delik"})
    added = animator.place_with_feedback(ctx.tl, ctx.tr, sents, [bad], list_templates(), 0.5, {})
    assert "konuşmada geçmiyor" in seen[0] and "42" in seen[0]
    assert [m.template for m in added] == ["icon_pop"]


def test_clash_names_items_and_suggests_a_free_slot():
    ctx = make()
    dispatch(ctx, "add_text", {"at": 2, "duration": 2, "text": "Eski"})
    out = dispatch(ctx, "add_text", {"at": 3, "duration": 2, "text": "Yeni"})
    assert 't2 ("Yeni")' in out and "üst üste" in out
    slot = float(out.split("at=")[1].split(" ")[0])
    assert "üst üste" not in dispatch(ctx, "move_item", {"id": "t2", "at": slot})


def test_card_duration_is_fitted_instead_of_failing():
    ctx = make()
    dispatch(ctx, "add_card", {"template": "icon_pop", "params": {"icon": "planet", "label": "Uzay"}, "at": 2})
    out = dispatch(ctx, "move_item", {"id": "m1", "at": 4, "duration": 9})
    assert out.startswith("Taşındı") and "3.5 sn yapıldı" in out
    assert ctx.tl.motions[0].duration == 3.5
