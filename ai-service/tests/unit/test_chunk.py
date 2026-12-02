"""Chunking a transcript into search passages, and clamping it to the lesson's length."""

import random
from collections.abc import Sequence
from itertools import pairwise

import pytest

from ai_service.ingest.chunk import (
    DURATION_TOLERANCE_MS,
    MAX_MS,
    MAX_WORDS,
    chunk_segments,
    clamp_to_duration,
)
from ai_service.ingest.types import Chunk, Segment


def timeline(*spans: tuple[float, float, int]) -> list[Segment]:
    """Segments from (start s, end s, words); every word of segment i reads `s{i}`."""
    return [
        Segment(round(start * 1000), round(end * 1000), " ".join([f"s{index}"] * words))
        for index, (start, end, words) in enumerate(spans)
    ]


def text_of(segments: Sequence[Segment]) -> str:
    return " ".join(segment.text for segment in segments)


def spans(chunks: Sequence[Chunk]) -> list[tuple[int, int]]:
    return [(chunk.start_ms, chunk.end_ms) for chunk in chunks]


def word_counts(chunks: Sequence[Chunk]) -> list[int]:
    return [len(chunk.text.split()) for chunk in chunks]


def test_no_segments_make_no_passages() -> None:
    assert chunk_segments([]) == []


def test_a_single_segment_is_one_passage() -> None:
    segments = timeline((0, 5, 12))
    assert chunk_segments(segments) == [Chunk(seq=1, start_ms=0, end_ms=5_000, text=segments[0].text)]


def test_short_segments_gather_into_passages_of_45_seconds_or_more() -> None:
    chunks = chunk_segments(timeline(*((10 * i, 10 * (i + 1), 5) for i in range(10))))
    assert spans(chunks) == [(0, 50_000), (40_000, 90_000), (80_000, 100_000)]
    assert [chunk.seq for chunk in chunks] == [1, 2, 3]


def test_each_passage_starts_with_the_previous_ones_last_segment() -> None:
    segments = timeline(*((10 * i, 10 * (i + 1), 5) for i in range(10)))
    assert [chunk.text for chunk in chunk_segments(segments)] == [
        text_of(segments[0:5]),
        text_of(segments[4:9]),
        text_of(segments[8:10]),
    ]


def test_a_passage_never_grows_past_60_seconds() -> None:
    assert spans(chunk_segments(timeline((0, 40, 5), (40, 70, 5)))) == [(0, 40_000), (40_000, 70_000)]


def test_a_passage_of_exactly_60_seconds_is_allowed() -> None:
    assert spans(chunk_segments(timeline((0, 30, 5), (30, 60, 5)))) == [(0, 60_000)]


def test_a_passage_stops_growing_at_150_words() -> None:
    assert word_counts(chunk_segments(timeline(*((i, i + 1, 50) for i in range(6))))) == [150, 150, 100]


def test_a_passage_never_grows_past_250_words() -> None:
    assert word_counts(chunk_segments(timeline((0, 1, 140), (1, 2, 111)))) == [140, 111]
    assert word_counts(chunk_segments(timeline((0, 1, 140), (1, 2, 110)))) == [250]


def test_a_very_long_segment_is_kept_whole_in_a_passage_of_its_own() -> None:
    segments = timeline((0, 5, 10), (5, 125, 400), (125, 130, 10))
    chunks = chunk_segments(segments)
    assert [chunk.text for chunk in chunks] == [segment.text for segment in segments]
    assert spans(chunks) == [(0, 5_000), (5_000, 125_000), (125_000, 130_000)]


def test_a_realistic_transcript_is_covered_within_the_bounds() -> None:
    rng = random.Random(7)
    start, raw = 0.0, []
    for _ in range(300):
        length = rng.uniform(1.5, 14.0)
        raw.append((start, start + length, rng.randint(3, 45)))
        start += length + rng.uniform(0.0, 2.0)
    segments = timeline(*raw)
    chunks = chunk_segments(segments)

    assert [chunk.seq for chunk in chunks] == list(range(1, len(chunks) + 1))
    assert {word for chunk in chunks for word in chunk.text.split()} == {f"s{i}" for i in range(len(raw))}
    assert all(chunk.end_ms - chunk.start_ms <= MAX_MS for chunk in chunks)
    assert all(count <= MAX_WORDS for count in word_counts(chunks))
    for earlier, later in pairwise(chunks):
        assert len(set(earlier.text.split()) & set(later.text.split())) == 1


@pytest.mark.parametrize(
    ("segments", "expected"),
    [
        (timeline((0, 20, 5), (20, 50, 5), (50, 85, 5)), [(0, 50_000), (50_000, 85_000)]),
        (timeline((0, 10, 5), (10, 58, 5), (58, 70, 5)), [(0, 58_000), (58_000, 70_000)]),
    ],
    ids=["shared-segment-cannot-join-the-next", "shared-segment-alone-reaches-45s"],
)
def test_a_last_segment_that_could_not_grow_is_not_shared(
    segments: list[Segment], expected: list[tuple[int, int]]
) -> None:
    chunks = chunk_segments(segments)
    assert spans(chunks) == expected
    assert [chunk.text for chunk in chunks] == [text_of(segments[:2]), segments[2].text]


LENGTHS = [(1, 14), (15, 45), (46, 130)]
WORDS = [(1, 45), (46, 160), (161, 400)]


def random_timeline(rng: random.Random) -> list[Segment]:
    """Whole-second segments, short to very long and sparse to dense, so passages meet every bound."""
    start, raw = 0, []
    for _ in range(rng.randint(1, 40)):
        shortest, longest = rng.choices(LENGTHS, [6, 3, 1])[0]
        fewest, most = rng.choices(WORDS, [6, 3, 1])[0]
        length = rng.randint(shortest, longest)
        raw.append((start, start + length, rng.randint(fewest, most)))
        start += length + rng.choice([0, 0, 1, 2])
    return timeline(*raw)


def test_no_passage_holds_only_what_the_previous_one_holds() -> None:
    seams = {"shared": 0, "disjoint": 0}
    for seed in range(500):
        segments = random_timeline(random.Random(seed))
        chunks = chunk_segments(segments)
        held = [{int(word[1:]) for word in chunk.text.split()} for chunk in chunks]

        assert {index for indexes in held for index in indexes} == set(range(len(segments))), f"seed {seed}"
        for earlier, later in pairwise(held):
            assert not later <= earlier, f"seed {seed}"
            assert min(later) in (max(earlier), max(earlier) + 1), f"seed {seed}"
            seams["shared" if min(later) == max(earlier) else "disjoint"] += 1
        for chunk, indexes in zip(chunks, held, strict=True):
            assert indexes == set(range(min(indexes), max(indexes) + 1)), f"seed {seed}"
            if len(indexes) > 1:
                assert chunk.end_ms - chunk.start_ms <= MAX_MS, f"seed {seed}"
                assert len(chunk.text.split()) <= MAX_WORDS, f"seed {seed}"
    # Both kinds of seam occur often, so the checks above are not vacuous.
    assert min(seams.values()) > 1_000


def test_clamping_without_a_duration_changes_nothing() -> None:
    segments = timeline((0, 5, 3), (90, 95, 3))
    assert clamp_to_duration(segments, None) == segments


def test_clamping_keeps_speech_in_the_last_part_second() -> None:
    segments = [Segment(59_000, 60_900, "goodbye", 0.9)]
    assert clamp_to_duration(segments, 60_000) == segments


def test_clamping_cuts_a_segment_that_runs_past_the_end() -> None:
    clamped = clamp_to_duration([Segment(59_000, 64_000, "goodbye", 0.9)], 60_000)
    assert clamped == [Segment(59_000, 60_000 + DURATION_TOLERANCE_MS, "goodbye", 0.9)]


def test_clamping_drops_segments_that_start_after_the_end() -> None:
    segments = [Segment(0, 1_000, "a"), Segment(60_999, 62_000, "b"), Segment(61_000, 62_000, "c")]
    assert clamp_to_duration(segments, 60_000) == [Segment(0, 1_000, "a"), Segment(60_999, 61_000, "b")]
