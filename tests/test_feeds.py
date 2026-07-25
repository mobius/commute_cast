from app.feeds import clean_text, normalize_transcript, parse_duration


def test_parse_duration_common_formats():
    assert parse_duration("27:05") == 1625
    assert parse_duration("1:02:03") == 3723
    assert parse_duration(900) == 900
    assert parse_duration("unknown") is None


def test_clean_text_strips_html_and_decodes_entities():
    assert clean_text("<p>AI &amp; science</p>") == "AI & science"


def test_normalize_vtt_keeps_timestamps():
    source = """WEBVTT

00:01.200 --> 00:04.000
Hello world

01:02.000 --> 01:05.000
Second thought
"""
    assert normalize_transcript(source) == "[00:01] Hello world\n[01:02] Second thought"

