from collections.abc import Sequence

from ai_service.ingest.types import Chunk, Segment

# Bump when chunking or embedding input changes: reconcile then re-indexes every READY lesson.
INDEX_VERSION = 1

TARGET_MS = 45_000
MAX_MS = 60_000
TARGET_WORDS = 150
MAX_WORDS = 250
# The backend reports duration in whole seconds; speech in its last part second must not be cut.
DURATION_TOLERANCE_MS = 1_000


def _words(segment: Segment) -> int:
    return len(segment.text.split())


def clamp_to_duration(segments: Sequence[Segment], duration_ms: int | None) -> list[Segment]:
    """Whisper can time a segment past the end of the audio; nothing outlives the lesson."""
    if duration_ms is None:
        return list(segments)
    limit = duration_ms + DURATION_TOLERANCE_MS
    return [
        Segment(segment.start_ms, min(segment.end_ms, limit), segment.text, segment.confidence)
        for segment in segments
        if segment.start_ms < limit
    ]


def _grows(segments: Sequence[Segment], start: int, end: int, words: int) -> bool:
    """Whether the passage segments[start..end], holding `words` words, takes in the next segment."""
    if end + 1 >= len(segments):
        return False
    if segments[end].end_ms - segments[start].start_ms >= TARGET_MS or words >= TARGET_WORDS:
        return False
    candidate = segments[end + 1]
    return candidate.end_ms - segments[start].start_ms <= MAX_MS and words + _words(candidate) <= MAX_WORDS


def chunk_segments(segments: Sequence[Segment]) -> list[Chunk]:
    """Consecutive segments grouped into passages of about 45 to 60 s (150 to 250 words), each sharing
    its first segment with the previous passage's last, so an answer that spans the seam is still found."""
    chunks: list[Chunk] = []
    start = 0
    while start < len(segments):
        end = start
        words = _words(segments[start])
        while _grows(segments, start, end, words):
            end += 1
            words += _words(segments[end])
        part = segments[start : end + 1]
        chunks.append(
            Chunk(
                seq=len(chunks) + 1,
                start_ms=part[0].start_ms,
                end_ms=part[-1].end_ms,
                text=" ".join(segment.text for segment in part),
            )
        )
        if end + 1 >= len(segments):
            break
        # Share the last segment only if the next passage grows past it; alone it would index it twice.
        shared = end > start and _grows(segments, end, end, _words(segments[end]))
        start = end if shared else end + 1
    return chunks
