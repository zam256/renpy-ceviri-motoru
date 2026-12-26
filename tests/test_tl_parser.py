from renpy_tr.tl_parser import TlEntry, parse_tl_file, serialize_tl_file

SAMPLE_TL = """\ufeff# game/day_0.rpy:54
translate turkish start_4715545d:

    # "Hello \\"Alex\\"!\\nHow are you?"
    voice "audio/v1.ogg"
    "Merhaba \\"Alex\\"!\\nNasılsın?"

# game/day_0.rpy:60
translate turkish talk_112233:

    # es happy "Nice day!" with vpunch
    es happy "Güzel bir gün!" with vpunch

translate turkish strings:

    # game/screens.rpy:10
    old "Start"
    new "Başla"
"""


def test_tl_parser_roundtrip():
    entries = parse_tl_file(SAMPLE_TL, "day_0.rpy")
    assert len(entries) == 3

    d0, d1, s0 = entries
    assert d0.kind == "dialogue"
    assert d0.translate_id == "start_4715545d"
    assert d0.source_text == 'Hello "Alex"!\nHow are you?'
    assert d0.translated_text == 'Merhaba "Alex"!\nNasılsın?'
    assert d0.extra_lines == ['voice "audio/v1.ogg"']

    assert d1.speaker == "es"
    assert d1.prefix == "es happy "
    assert d1.suffix == " with vpunch"

    assert s0.kind == "string"
    assert s0.source_text == "Start"
    assert s0.translated_text == "Başla"

    serialized = serialize_tl_file(entries, language="turkish")
    reparsed = parse_tl_file(serialized, "day_0.rpy")
    assert len(reparsed) == 3
    assert reparsed[0].translated_text == d0.translated_text
    assert reparsed[1].prefix == "es happy "
    assert reparsed[1].suffix == " with vpunch"
    assert reparsed[2].translated_text == "Başla"
