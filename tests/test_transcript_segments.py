from app.services import segment_transcript, transcript_cues


def test_segment_transcript_merges_short_fragments_and_keeps_timestamps():
    transcript = segment_transcript([
        {"start": 0.0, "end": 2.0, "text": "Hello"},
        {"start": 2.1, "end": 5.0, "text": "world."},
        {"start": 5.2, "end": 9.0, "text": "This is a test."},
        {"start": 12.0, "end": 15.0, "text": "New section."},
    ])

    assert transcript.splitlines() == [
        "[00:00] Hello world. This is a test.",
        "[00:12] New section.",
    ]


def test_segment_transcript_marks_speaker_only_when_it_changes():
    transcript = segment_transcript([
        {"start": 0, "end": 4, "text": "Welcome.", "speaker": "host0"},
        {"start": 4, "end": 9, "text": "First question.", "speaker": "host0"},
        {"start": 9, "end": 14, "text": "My answer.", "speaker": "host1"},
        {"start": 14, "end": 20, "text": "More detail.", "speaker": "host1"},
    ])

    assert transcript.splitlines() == [
        "[00:00] {host0} Welcome. First question.",
        "[00:09] {host1} My answer. More detail.",
    ]


def test_segment_transcript_does_not_break_an_unfinished_sentence():
    transcript = segment_transcript([
        {"start": 0, "end": 7, "text": "A long sentence that is"},
        {"start": 7, "end": 14, "text": "still not finished"},
        {"start": 14, "end": 18, "text": "until this point."},
        {"start": 18, "end": 27, "text": "The next sentence ends here."},
    ])

    assert transcript.splitlines() == [
        "[00:00] A long sentence that is still not finished until this point.",
        "[00:18] The next sentence ends here.",
    ]


def test_transcript_cues_carry_speaker_and_end_time():
    cues = transcript_cues(
        "[00:01] {host0} Welcome.\n"
        "[00:04] Same speaker.\n"
        "[00:08.5] {host1} A response."
    )

    assert cues == [
        {"start": 1, "end": 4, "text": "Welcome.", "speaker": "host0"},
        {"start": 4, "end": 8.5, "text": "Same speaker.", "speaker": "host0"},
        {"start": 8.5, "text": "A response.", "speaker": "host1"},
    ]
