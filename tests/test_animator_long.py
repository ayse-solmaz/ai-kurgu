from types import SimpleNamespace

from kurgu.agent import animator
from kurgu.agent.animator import MotionPlan, batches, limits


def test_batches_keep_every_slot_in_order():
    for n in (0, 1, 8, 9, 12, 17):
        parts = batches(list(range(n)))
        assert [x for p in parts for x in p] == list(range(n))
        assert all(0 < len(p) <= 8 for p in parts)


def test_limits_grow_with_duration():
    assert limits(40) == limits(100) == (2, 2)
    assert limits(211)[1] > 2


def test_long_video_is_asked_until_the_end(monkeypatch):
    """Uzun videonun son dakikaları da modele sorulur."""
    sents = [SimpleNamespace(id=i, text=f"cümle {i}", out_start=i * 5.0, out_end=i * 5.0 + 4.8, word_ids=[i]) for i in range(42)]
    asked = []

    def fake(messages, schema, **kw):
        asked.append(messages[-1]["content"])
        return MotionPlan()

    monkeypatch.setattr(animator, "kept_sentences", lambda tr, tm: sents)
    monkeypatch.setattr(animator, "chat_json", fake)
    monkeypatch.setattr(animator, "place_with_feedback", lambda *a, **k: [])
    tl = SimpleNamespace(time_map=lambda: None, texts=[], motions=[])
    animator.plan_motions(None, tl, None)
    assert any("cümle 41" in a for a in asked)
