from types import SimpleNamespace as NS

import kurgu.generate.icon_picker as ip
from kurgu.agent import llm


def _motion(mid, template, params):
    return NS(id=mid, template=template, params=params, asset="x.mov")


def _fake_search(table):
    return lambda q, limit=8, mono=False: list(table.get(q.lower(), []))


def test_model_picks_by_meaning_and_alternatives_rescue_missing(monkeypatch):
    monkeypatch.setattr(ip.icons, "search", _fake_search({
        "ai": ["ph:first-aid", "ph:robot"], "microbe": [], "bacteria": ["mdi:bacteria"]}))
    tl = NS(motions=[_motion("m1", "icon_pop", {"icon": "ai", "label": "Yapay Zeka"}),
                     _motion("m2", "icon_pop", {"icon": "microbe", "label": "Minik düşmanlar"})])

    def fake_chat(msgs, schema, **k):
        if schema is ip._Alts:
            return ip._Alts(items=[ip._Alt(card=1, keywords=["bacteria"])])
        return ip._Picks(items=[ip._Pick(card=0, icon="ph:robot"), ip._Pick(card=1, icon="none")])

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    changed = ip.pick_icons(tl, "apple")
    assert tl.motions[0].params["icon"] == "ph:robot"  # isim benzerliği (first-aid) değil anlam
    assert tl.motions[1].params["icon"] == "mdi:bacteria"  # 'none' dense de modelin önerdiği ad kullanılır
    assert set(changed) == {"m1", "m2"} and all(m.asset is None for m in tl.motions)


def test_required_icon_without_any_candidate_drops_card(monkeypatch):
    monkeypatch.setattr(ip.icons, "search", _fake_search({}))
    tl = NS(motions=[_motion("m1", "icon_pop", {"icon": "zzz", "label": "Bilinmeyen"})])
    monkeypatch.setattr(llm, "chat_json", lambda msgs, schema, **k: schema())
    ip.pick_icons(tl, "apple")
    assert tl.motions == []  # boş daireyle göstermek yerine kart çıkarılır


def test_same_glyph_is_not_used_twice(monkeypatch):
    monkeypatch.setattr(ip.icons, "search", _fake_search({
        "brain": ["ph:brain", "lucide:brain", "ph:head-circuit"], "mask": ["ph:mask-happy"]}))
    tl = NS(motions=[_motion("m1", "icon_pop", {"icon": "ph:brain-bold", "label": "Beyin"}),  # önceden seçilmiş
                     _motion("m2", "icon_pop", {"icon": "brain", "label": "Rol yapmak"})])

    def fake_chat(msgs, schema, **k):
        if schema is ip._Alts:
            return ip._Alts(items=[ip._Alt(card=0, keywords=["mask"])])
        retry = "zaten kullanıldı" in msgs[0]["content"]
        return ip._Picks(items=[ip._Pick(card=0, icon="ph:mask-happy" if retry else "lucide:brain")])

    monkeypatch.setattr(llm, "chat_json", fake_chat)
    ip.pick_icons(tl, "apple")
    assert [m.params["icon"] for m in tl.motions] == ["ph:brain-bold", "ph:mask-happy"]


def test_repeat_is_kept_when_nothing_else_fits(monkeypatch):
    monkeypatch.setattr(ip.icons, "search", _fake_search({"brain": ["ph:brain"]}))
    tl = NS(motions=[_motion("m1", "icon_pop", {"icon": "brain", "label": "Beyin"}),
                     _motion("m2", "icon_pop", {"icon": "brain", "label": "Zihin"})])
    monkeypatch.setattr(llm, "chat_json", lambda msgs, schema, **k: schema() if schema is ip._Alts else ip._Picks(
        items=[ip._Pick(card=i, icon="ph:brain") for i in (0, 1)]))
    ip.pick_icons(tl, "apple")
    assert [m.params["icon"] for m in tl.motions] == ["ph:brain", "ph:brain"]
