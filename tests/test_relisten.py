from kurgu.analyze.asr import build_sentences
from kurgu.analyze.relisten import chunks, pack, repair, suspicious
from kurgu.core.timeline import Transcript, Word


def _tr(spec, duration):
    words = [Word(id=i, text=t, start=a, end=b) for i, (t, a, b) in enumerate(spec)]
    return Transcript(words=words, sentences=build_sentences(words), duration=duration)


VAD = [(0.0, 1.0), (2.0, 3.0), (4.0, 5.0), (6.0, 7.0)]


def test_hidden_takes_inside_a_stretched_word_are_recovered():
    # "uzun" 2.0-6.2: iki deneme tek kelimeye sıkışmış; "Bunun" sınırı komşu parçaya taşıyor
    tr = _tr([("Önce", 0.0, 1.0), ("uzun", 2.0, 5.6), ("Bunun", 5.7, 6.4), ("için.", 6.4, 7.0)], 7.5)
    assert suspicious(tr, VAD) == [(2.0, 5.6)]
    asked = []

    def listen(parts):
        asked.extend(parts)
        return [[Word(id=0, text=t, start=a + 0.1, end=b - 0.1)] for (a, b), t in zip(parts, ["Bir", "daha."])]

    assert len(repair(tr, VAD, listen)) == 2 == len(asked)
    assert [w.text for w in tr.words] == ["Önce", "Bir", "daha.", "Bunun", "için."]
    assert [w.id for w in tr.words] == list(range(5))


def test_silence_or_worse_result_changes_nothing():
    tr = _tr([("Önce", 0.0, 1.0), ("uzun", 2.0, 5.0), ("Son.", 6.0, 7.0)], 7.5)
    assert repair(tr, VAD, lambda parts: [[] for _ in parts]) == []
    assert [w.text for w in tr.words] == ["Önce", "uzun", "Son."]


def test_neighbouring_takes_go_to_different_clips():
    parts = chunks([(i * 6.0, i * 6.0 + 5.0) for i in range(8)], 0, 60)
    groups = pack(parts)
    assert sorted(i for g in groups for i in g) == list(range(8))
    assert all(b - a > 1 for g in groups for a, b in zip(g, g[1:]))


def test_word_written_into_the_wrong_region_is_not_lost():
    def spec():
        return _tr([("Önce", 0.0, 1.0), ("tadına", 2.0, 2.4), ("uzun", 2.4, 4.2), ("bayılmıştı.", 4.2, 4.8), ("Elma", 4.8, 5.0),
                    ("ile", 6.0, 6.3), ("armut", 6.3, 7.0)], 7.5)

    def listen(second):
        answers = iter([["tadına", "bayılmıştı."], ["çok", "bayılmıştı."], second])

        def run(parts):
            return [[Word(id=0, text=t, start=a + 0.1 + k * 0.2, end=a + 0.25 + k * 0.2)
                     for k, t in enumerate(next(answers))] for a, _ in parts]
        return run

    tr = spec()
    repair(tr, VAD, listen(["Elma", "ile", "armut"]))
    assert [w.text for w in tr.words][-3:] == ["Elma", "ile", "armut"]
    tr = spec()  # ikinci dinleme sondaki sözü duymazsa o da kaybolmaz
    repair(tr, VAD, listen(["Elma", "ile"]))
    assert [w.text for w in tr.words][-3:] == ["Elma", "ile", "armut"]
    tr = spec()  # komşu bölgede de duyulmazsa kelime yerinde kalır
    repair(tr, VAD, listen(["ile", "armut"]))
    assert [w.text for w in tr.words].count("Elma") == 1


def test_single_word_never_written_down_is_found_by_its_voice():
    # ses 2.0'da başlıyor ama ilk yazılan kelime 2.5'te: "[Fidanları] yalnızca"
    tr = _tr([("Önce", 0.0, 1.0), ("yalnızca", 2.5, 3.0), ("bunun", 4.0, 5.0), ("için.", 6.0, 7.0)], 7.5)
    assert suspicious(tr, VAD) == []
    assert suspicious(tr, VAD, VAD) == [(2.0, 2.5)]
    repair(tr, VAD, lambda parts: [[Word(id=0, text="Fidanları", start=2.0, end=2.5),
                                    Word(id=0, text="yalnızca", start=2.5, end=3.0)] for _ in parts], voiced=VAD)
    assert [w.text for w in tr.words] == ["Önce", "Fidanları", "yalnızca", "bunun", "için."]
