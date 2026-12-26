from kurgu.agent import cut_agent as ca
from kurgu.analyze.fillers import mark_retakes

from .test_cleanup import _paused, _tr_from

TEXTS = ["Bugün gübrelerden bahsedeceğiz.", "Örneğin", "Örnek vermek istersek bunu bir daha.",
         "Örneğin bu gübre bazı bitkilerde yaprak yanığına yol açıyordu.", "Çözüm ise düzenli sulama."]


def _session():
    return ca.CutSession.from_marks(_tr_from(TEXTS))


def test_one_doubtful_sentence_does_not_block_the_others():
    s = _session()
    res = ca.dispatch(s, "cut", {"ids": [1, 2, 4], "reason": "parça"})
    assert s.cut == {1, 2} and "[4] KESİLMEDİ" in res


def test_force_cannot_remove_a_sound_sentence_but_can_remove_debris():
    s = _session()
    ca.dispatch(s, "cut", {"ids": [4], "reason": "anlamsız", "force": True})  # kapanış cümlesi: çevresi sağlam
    assert s.cut == set()
    ca.dispatch(s, "cut", {"ids": [0, 1, 2, 3, 4], "reason": "hepsi", "force": True})  # toplu zorlama da sağlamı kesemez
    assert not {0, 3, 4} & s.cut and 2 in s.cut


def test_keep_restores_a_wrong_rule_cut():
    s = _session()
    for w in s.tr.sentences[4].word_ids:
        s.tr.words[w].is_retake = True
    s.reset()
    assert any("yalnızca kesilen" in p for p in ca.problems(s))
    ca.dispatch(s, "keep", {"ids": [4]})
    assert s.cut == set() and not s.tr.words[s.tr.sentences[4].word_ids[0]].is_retake


def test_bad_arguments_return_a_message_the_model_can_act_on():
    s = _session()
    assert "0-4" in ca.dispatch(s, "cut", {"ids": [99], "reason": "x"})
    assert "ids" in ca.dispatch(s, "cut", {"reason": "x"})
    assert "compare" in ca.dispatch(s, "trim", {})


def test_loop_ends_when_tools_measure_no_problem_and_never_gets_worse():
    def model(*calls):
        it = iter(calls)
        return lambda payload: {"message": {"content": "", "tool_calls": [
            {"function": {"name": n, "arguments": a}} for n, a in next(it)]}}

    s = ca.run(_session(), "m", chat=model([("cut", {"ids": [1, 2], "reason": "parça"})]))
    assert s.cut == {1, 2} and s.done and not ca.problems(s)
    wreck = [("cut", {"ids": [0, 3, 4], "reason": "hepsi", "force": True})]
    s = ca.run(_session(), "m", chat=model(wreck, *[[("finish", {})]] * 3))
    assert len(ca.problems(s)) <= len(ca.problems(_session()))


def test_sentences_sharing_common_words_are_not_reported_as_takes():
    s = ca.CutSession.from_marks(_tr_from([
        "Aynı gün kaç farklı yemeği yapabilirsiniz?", "Birçok aşçı birden fazla yemeği aynı gün yapabildiğini söyler.",
        "Toplu pişirme, yani aynı gün birden fazla yemeği yapmak,", "Hem", "çorbayı karıştırıp hem de hamuru yoğurmak zor."]))
    assert ca.problems(s) == []


def test_cut_edge_moves_to_where_the_voice_really_ends():
    from kurgu.analyze.cutter import _reach

    voiced = [(1.0, 3.0)]
    assert _reach([(1.2, 2.8)], voiced, [(1.2, 2.8)]) == [(1.0, 3.0)]
    # arada kesilen bir kelime varsa o kelimenin sesine uzanmaz
    assert _reach([(1.2, 2.7)], voiced, [(1.2, 2.7), (2.72, 2.98)]) == [(1.0, 2.7)]
    assert _reach([(1.2, 2.0)], voiced, [(1.2, 2.0)]) == [(1.0, 2.0)]


def test_remarks_between_failed_takes_are_reported():
    s = ca.CutSession.from_marks(_tr_from([
        "Bu tarif mutfaktaki en kolay yollardan biri olabilir.", "Bu ve bir daha.", "Dilim dolandı.",
        "Bu ve benzeri tarifler için bizi izleyebilirsin.", "Unutma, lezzet sabırda."]))
    left = "\n".join(ca.problems(s))
    assert "[2]" in left and "[3]" not in left and "[4]" not in left
    ca.dispatch(s, "cut", {"ids": [1, 2], "reason": "deneme ve kendi kendine söz"})  # araç kendi uyarısıyla çelişmez
    assert s.cut == {1, 2} and ca.problems(s) == []


def test_retake_in_other_words_is_not_called_a_remark():
    tr = _tr_from(["Yani bu tarif sadece vakit kazanmak için değil, sofrayı yeniden kurmak için çok önemli bir daha.",
                   "Aslında bu yaptığımız sadece vakit kazandırmıyor.", "Adeta sofranın düzenini yeniden kuruyor."])
    assert not any("ilgisiz" in p for p in ca.problems(ca.CutSession.from_marks(tr)))


def test_cut_needs_evidence_and_agent_is_not_run_without_problems():
    texts = ["Kompost yani doğal gübreyi,", "doğal gübreyi ise birden fazla katman serip toprağı beslemek gibi düşünebiliriz.",
             "Yani sonuç olarak kompost faydalıdır."]
    s = ca.CutSession.from_marks(_tr_from(texts))
    res = ca.dispatch(s, "cut", {"ids": [0], "reason": "tekrar"})
    assert s.cut == set() and "KESİLMEDİ" in res

    def never(payload):
        raise AssertionError("sorun yokken model çağrılmamalı")
    assert ca.run(s, "m", chat=never).done


def test_every_automatic_edit_path_refines_cuts_first(monkeypatch):
    import kurgu.agent.director as director
    import kurgu.agent.planner as planner
    from kurgu import pipeline

    class P:
        def timeline(self):
            return type("T", (), {"reframe": type("R", (), {"keys": []}), "brolls": [], "texts": [], "zooms": []})()

        def set_status(self, _): ...
        def save_timeline(self, *a, **k): ...

    order = []

    def failing_agent(*a):  # ajanın hatası kurguyu durdurmaz
        order.append("cut")
        raise RuntimeError("model yok")

    monkeypatch.setattr(pipeline, "refine_cuts", failing_agent)
    monkeypatch.setattr(pipeline, "track_faces", lambda p, tl, *a: tl)
    monkeypatch.setattr(director, "run_director", lambda p, *a, **k: (order.append("auto"), (p.timeline(), {}))[1])
    monkeypatch.setattr(planner, "smart_plan", lambda p, *a: (order.append("smart"), p.timeline())[1])
    pipeline.auto(P(), render_final=False)
    pipeline.smart(P(), assets=False)
    assert order == ["cut", "auto", "cut", "smart"]


def test_paused_sentence_ending_in_dots_does_not_condemn_what_follows():
    s = ca.CutSession.from_marks(_tr_from([
        "Komşu ağaçları bir kenara bırakmadan,", "Fidanları yalnızca...", "büyüyebilecekleri yerlere dikerek",
        "bu rüzgardan ve", "aşırı sulamaktan kaçınalım."]))
    assert ca.problems(s) == []
    ca.dispatch(s, "cut", {"ids": [1, 2, 3, 4], "reason": "yarım", "force": True})
    assert s.cut == set()


def test_keep_refuses_an_attempt_whose_retake_is_already_kept():
    tr = _tr_from(["Bu alet tohumları sıra halinde dizip", "toprağını havalandırmak için kullanılıyordu.",
                   "Toprağını havalandırmaya yarıyordu."])
    s = ca.CutSession(tr, cut={1})
    assert "GERİ ALINMADI" in ca.dispatch(s, "keep", {"ids": [1]}) and s.cut == {1}


def test_checker_and_cut_agree_on_misheard_fragment():
    s = ca.CutSession.from_marks(_tr_from([
        "Bu ekilebildi.", "Örneğin krizantosen adlı bir çiçek bir daha.", "krizsen.",
        "Örneğin krizantasemin adlı bir çiçek bazı bahçelerde hızla yayılıyordu."]))
    flagged = [p for p in ca.problems(s) if p.startswith("[2]")]
    assert flagged
    ca.dispatch(s, "cut", {"ids": [1, 2], "reason": "kalıntı"})
    assert {1, 2} <= s.cut and ca.problems(s) == []


def test_shared_stem_in_next_phrase_is_not_a_fragment():
    s = ca.CutSession.from_marks(_paused([
        "koku bahçedeki böceklerin dikkatini çeker", "ve işçi karıncaların", "kayıp karıncayı yuvaya getirmesini sağlar."]))
    assert ca.problems(s) == []
    s = ca.CutSession.from_marks(_paused([
        "Basit malzemeleri birleştirerek", "Usta fırıncılık,", "Ninesinin fırıncılık yöntemini kullanan bir tarif geliştirdi."]))
    assert [p[:3] for p in ca.problems(s)] == ["[1]"]


def test_word_onset_missed_by_vad_is_not_cut(tmp_path):
    """VAD bir kelimenin başını 0,45 sn geç yakalarsa kelimenin ilk hecesi kesilmez."""
    import wave

    import numpy as np

    from kurgu.analyze.cutter import build_cleanup_cuts, voiced_ranges
    from kurgu.core.config import CleanupCfg
    from kurgu.core.timeline import Transcript, Word

    sr = 16000
    x = np.zeros(int(8 * sr), np.float32)
    for a, b, amp in ((1.0, 2.0, 0.1), (4.55, 5.0, 0.05), (5.0, 6.0, 0.1)):
        n = int(b * sr) - int(a * sr)
        x[int(a * sr):int(b * sr)] = amp * np.sin(2 * np.pi * 200 * np.arange(n) / sr)
    f = tmp_path / "a.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((x * 32767).astype(np.int16).tobytes())
    vad = [(1.0, 2.0), (5.0, 6.0)]
    voiced = voiced_ranges(f, vad)
    assert abs(voiced[1][0] - 4.55) < 0.05 and abs(voiced[0][1] - 2.0) < 0.05
    tr = Transcript(words=[Word(id=0, text="bitmişti.", start=1.0, end=2.0), Word(id=1, text="Elma", start=4.45, end=5.01),
                           Word(id=2, text="ile", start=5.02, end=6.0)], sentences=[], duration=8.0)
    cuts = build_cleanup_cuts(tr, 8.0, CleanupCfg(), vad, voiced=voiced)
    assert not any(c.start < 5.5 and c.end > 4.55 for c in cuts)


def test_word_starting_long_before_vad_is_kept_whole_and_audit_sees_bites(tmp_path):
    """Ses, hem yazılan zamandan hem VAD'den önce başlıyorsa kelime bütün kalır; denetim ısırığı görür."""
    import wave

    import numpy as np

    from kurgu.analyze.cutter import bitten_words, build_cleanup_cuts, voiced_ranges
    from kurgu.core.config import CleanupCfg
    from kurgu.core.timeline import Cut, CutReason, Transcript, Word

    sr = 16000
    x = np.zeros(8 * sr, np.float32)
    for a, b in ((1.0, 2.0), (4.42, 6.0)):
        x[int(a * sr):int(b * sr)] = 0.1 * np.sin(2 * np.pi * 200 * np.arange(int(b * sr) - int(a * sr)) / sr)
    f = tmp_path / "a.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((x * 32767).astype(np.int16).tobytes())
    vad = [(1.0, 2.0), (5.0, 6.0)]
    tr = Transcript(words=[Word(id=0, text="duruyordu.", start=1.0, end=2.0), Word(id=1, text="Ağacın", start=4.52, end=5.4),
                           Word(id=2, text="gölgesi", start=5.4, end=6.0)], sentences=[], duration=8.0)
    cuts = build_cleanup_cuts(tr, 8.0, CleanupCfg(), vad, voiced=voiced_ranges(f, vad))
    assert not any(c.start < 5.5 and c.end > 4.42 for c in cuts)
    assert bitten_words(f, tr, cuts, vad) == []
    bad = [Cut(start=2.1, end=4.8, reason=CutReason.silence)]
    assert [w for w, _, _ in bitten_words(f, tr, bad, vad)] == ["Ağacın"]


def test_short_dip_inside_speech_does_not_end_the_voice(tmp_path):
    """Patlamalı ünsüzde 0,14 sn düşen ses kelimeyi bitirmez ("kap" + "bir")."""
    import wave

    import numpy as np

    from kurgu.analyze.cutter import voiced_ranges

    sr = 16000
    x = np.zeros(4 * sr, np.float32)
    for a, b in ((0.5, 0.7), (1.40, 1.50), (1.64, 3.0)):  # uzaktaki ses (0.5) ayrı kalmalı
        x[int(a * sr):int(b * sr)] = 0.1 * np.sin(2 * np.pi * 200 * np.arange(int(b * sr) - int(a * sr)) / sr)
    f = tmp_path / "a.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(sr)
        w.writeframes((x * 32767).astype(np.int16).tobytes())
    assert abs(voiced_ranges(f, [(1.64, 3.0)])[0][0] - 1.40) < 0.05
