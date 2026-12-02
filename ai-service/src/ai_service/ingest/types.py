from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Segment:
    """One stretch of speech, as Whisper heard it. Times in milliseconds."""

    start_ms: int
    end_ms: int
    text: str
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class Chunk:
    """A search passage: consecutive segments, about 45 to 60 seconds long."""

    seq: int
    start_ms: int
    end_ms: int
    text: str
