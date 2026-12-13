import json

from framescribe.worker.fetch.subtitles import choose_track, parse_json3, parse_srt, parse_vtt

AUTO_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:02.000 align:start position:0%
 
hello<00:00:00.500><c> world</c>

00:00:02.000 --> 00:00:02.010 align:start position:0%
hello world
 

00:00:02.010 --> 00:00:04.000 align:start position:0%
hello world
this<00:00:02.500><c> is</c><00:00:03.000><c> a test</c>

00:00:04.000 --> 00:00:04.010 align:start position:0%
this is a test
 

00:00:04.010 --> 00:00:06.000 align:start position:0%
this is a test
of rolling captions
"""


def test_vtt_rolling_captions_deduplicated():
    segs = parse_vtt(AUTO_VTT)
    assert [s.text for s in segs] == ["hello world", "this is a test", "of rolling captions"]
    assert segs[0].start == 0.0 and segs[1].start == 2.01
    assert all(a.end <= b.start for a, b in zip(segs, segs[1:]))


def test_vtt_manual_with_hours_and_entities():
    data = "WEBVTT\n\n1\n01:00:01.250 --> 01:00:03.000\n<i>Tom &amp; Jerry</i>\nsecond line\n"
    segs = parse_vtt(data)
    assert len(segs) == 1
    assert segs[0].start == 3601.25
    assert segs[0].text == "Tom & Jerry second line"


def test_srt():
    data = "1\r\n00:00:01,000 --> 00:00:02,500\r\nErste Zeile\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nZweite\r\n"
    segs = parse_srt(data)
    assert [(s.start, s.end, s.text) for s in segs] == [
        (1.0, 2.5, "Erste Zeile"),
        (3.0, 4.0, "Zweite"),
    ]


def test_json3():
    doc = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "hallo"}, {"utf8": " welt"}]},
            {"tStartMs": 1500, "dDurationMs": 10, "aAppend": 1, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 1800, "dDurationMs": 2000, "segs": [{"utf8": "zweiter"}]},
            {"tStartMs": 5000, "dDurationMs": 1000},
        ]
    }
    segs = parse_json3(json.dumps(doc))
    assert [s.text for s in segs] == ["hallo welt", "zweiter"]
    assert segs[0].end == 1.8  # clipped to next start


def _fmt(url):
    return [{"ext": "vtt", "url": url + ".vtt"}, {"ext": "json3", "url": url + ".json3"}]


def test_choose_manual_preferred_language():
    t = choose_track({"en": _fmt("en"), "de": _fmt("de")}, {}, "en", "de")
    assert (t.lang, t.ext, t.automatic) == ("de", "json3", False)


def test_choose_manual_original_language():
    t = choose_track({"en-US": _fmt("en"), "fr": _fmt("fr")}, {}, "en", None)
    assert t.lang == "en-US"


def test_choose_auto_original_never_translation():
    auto = {"de": _fmt("de-tr"), "en-orig": _fmt("en-orig"), "en": _fmt("en")}
    t = choose_track({}, auto, "en", "de")
    assert t.automatic and t.lang == "en" and t.url.startswith("en-orig")


def test_choose_none():
    assert choose_track({"live_chat": _fmt("x")}, {"de": _fmt("de")}, "en", "de") is None


def test_choose_auto_recognized_language_mismatch_is_not_trusted():
    # Music-only video declared English, YouTube's recognizer guessed Arabic.
    auto = {"ar-orig": _fmt("ar-orig"), "ar": _fmt("ar"), "en": _fmt("en-tr")}
    assert choose_track({}, auto, "en", None) is None


def test_choose_auto_orig_without_declared_language():
    auto = {"de": _fmt("de-tr"), "fr-orig": _fmt("fr-orig"), "fr": _fmt("fr")}
    t = choose_track({}, auto, None, None)
    assert t.lang == "fr" and t.url.startswith("fr-orig")


def test_choose_manual_unknown_language_prefers_english_over_first():
    manual = {"ar": _fmt("ar"), "my": _fmt("my"), "en": _fmt("en"), "fr": _fmt("fr")}
    assert choose_track(manual, {}, None, None).lang == "en"
    assert choose_track(manual, {}, None, "fr").lang == "fr"
