import pytest
from fastapi.testclient import TestClient

from kurgu.core.timeline import Sentence, Transcript, Word


def _tr(text):
    words = [Word(id=i, text=t, start=i, end=i + 0.9) for i, t in enumerate(text.split())]
    return Transcript(words=words, sentences=[Sentence(id=0, word_ids=[w.id for w in words], text=text,
                                                       start=0, end=len(words))])


def _text(tr):
    return " ".join(w.text for w in tr.words)


def test_fix_word_changes_every_occurrence_and_keeps_suffix_and_punctuation():
    tr = _tr("Zeytinova'ya gittik. Zeytinova, güzel; zeytinova'nın ekmeği.")
    assert tr.fix_word(0, "Zeytinli'ye") == [0, 2, 4]
    assert _text(tr) == "Zeytinli'ye gittik. Zeytinli, güzel; Zeytinli'nin ekmeği.".replace("'nin", "'nın")
    assert tr.sentences[0].text == _text(tr)


def test_fix_word_only_here():
    tr = _tr("elma ve elma")
    assert tr.fix_word(2, "armut", everywhere=False) == [2]
    assert _text(tr) == "elma ve armut"


def test_fix_word_does_not_touch_longer_words_and_keeps_sentence_case():
    tr = _tr("Irmak kenarı, ırmak suyu, ırmaklar")
    assert tr.fix_word(2, "dere") == [0, 2]
    assert _text(tr) == "Dere kenarı, dere suyu, ırmaklar"


def test_fix_word_rejects_empty():
    with pytest.raises(ValueError):
        _tr("elma").fix_word(0, "  ")


def test_word_text_endpoint(monkeypatch):
    from kurgu.api import server

    tr = _tr("Zeytinova güzel Zeytinova")

    class P:
        def transcript(self):
            return tr

        def save_transcript(self, t):
            self.saved = t

    p = P()
    monkeypatch.setattr(server, "_project", lambda pid: p)
    monkeypatch.setattr(server, "project_view", lambda p: {"text": _text(p.saved)})
    c = TestClient(server.app, base_url="http://127.0.0.1")
    r = c.put("/api/projects/x/words/0", json={"text": "Zeytinli"})
    assert r.status_code == 200 and r.json() == {"text": "Zeytinli güzel Zeytinli"}
    assert c.put("/api/projects/x/words/9", json={"text": "a"}).status_code == 404
    assert c.put("/api/projects/x/words/0", json={"text": " "}).status_code == 400
