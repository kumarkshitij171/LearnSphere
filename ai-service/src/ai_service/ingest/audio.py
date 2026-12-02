"""A lesson's audio, read from the processed bucket's lowest rendition (D4), as 16 kHz mono samples."""

import asyncio
import posixpath
import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import av
import numpy as np
from botocore.exceptions import ClientError
from numpy.typing import NDArray

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

SAMPLE_RATE = 16_000
DOWNLOAD_CONCURRENCY = 8
MAX_SEGMENTS = 10_000
_NOT_FOUND = frozenset({"404", "NoSuchKey", "NoSuchBucket", "NotFound"})
_BANDWIDTH = re.compile(r"[:,]BANDWIDTH=(\d+)")

Audio = NDArray[np.float32]


class SourceMissing(Exception):
    """The READY lesson's processed playlist or a segment is gone. Permanent until it is rebuilt."""


class CorruptMedia(Exception):
    """The playlists or segments cannot be read as media. Permanent."""


class NoAudio(Exception):
    """The lesson has no audio stream: it gets no captions. Not an error."""


class LessonAudio(Protocol):
    async def load(self, master_key: str, workdir: Path) -> Audio: ...


def lowest_variant(master: str) -> str:
    """The URI of the variant with the lowest BANDWIDTH: every rendition carries the same audio."""
    lines = [line.strip() for line in master.splitlines()]
    best: tuple[int, str] | None = None
    for index, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF:"):
            continue
        bandwidth = _BANDWIDTH.search(line)
        uri = next((later for later in lines[index + 1 :] if later and not later.startswith("#")), None)
        if bandwidth is None or uri is None:
            continue
        if best is None or int(bandwidth.group(1)) < best[0]:
            best = (int(bandwidth.group(1)), uri)
    if best is None:
        raise CorruptMedia("the master playlist lists no variant")
    return best[1]


def segment_uris(playlist: str) -> list[str]:
    return [
        line.strip() for line in playlist.splitlines() if line.strip() and not line.strip().startswith("#")
    ]


def resolve(playlist_key: str, uri: str, root: str) -> str:
    """The S3 key a playlist URI names, relative to that playlist, never outside the lesson's folder."""
    if "://" in uri or uri.startswith("/"):
        raise CorruptMedia(f"unexpected playlist entry {uri!r}")
    key = posixpath.normpath(posixpath.join(posixpath.dirname(playlist_key), uri))
    if not key.startswith(root):
        raise CorruptMedia(f"playlist entry {uri!r} points outside {root}")
    return key


def _pcm16(frames: list[av.AudioFrame]) -> list[NDArray[np.int16]]:
    return [frame.to_ndarray().astype(np.int16, copy=False).reshape(-1) for frame in frames]


def decode_pcm(path: Path) -> Audio:
    """The first audio stream as 16 kHz mono float32, what Whisper takes, via PyAV's bundled FFmpeg.

    Decoded here rather than with faster_whisper.decode_audio, which passes PyAV an argument it
    no longer accepts.
    """
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks: list[NDArray[np.int16]] = []
    try:
        with av.open(str(path)) as container:
            if not container.streams.audio:
                raise NoAudio
            for packet in container.demux(container.streams.audio[0]):
                try:
                    frames = packet.decode()
                except av.InvalidDataError:
                    continue  # a damaged packet costs milliseconds of audio, not the lesson
                for frame in frames:
                    chunks.extend(_pcm16(resampler.resample(frame)))
            chunks.extend(_pcm16(resampler.resample(None)))
    except av.FFmpegError as exc:
        raise CorruptMedia(f"cannot decode the segments: {exc}") from exc
    if not chunks:
        raise NoAudio
    pcm = np.concatenate(chunks)
    del chunks
    if pcm.size == 0:
        raise NoAudio
    samples: Audio = pcm.astype(np.float32)
    samples /= 32768.0
    return samples


def _concatenate(parts: list[Path], target: Path) -> None:
    with target.open("wb") as out:
        for part in parts:
            with part.open("rb") as source:
                shutil.copyfileobj(source, out)
            part.unlink()


class AudioSource:
    """Downloads the lowest rendition's segments concurrently and joins them; MPEG-TS joins by bytes."""

    def __init__(self, s3: "S3Client", bucket: str) -> None:
        self._s3 = s3
        self._bucket = bucket

    async def load(self, master_key: str, workdir: Path) -> Audio:
        joined = await self.download(master_key, workdir)
        return await asyncio.to_thread(decode_pcm, joined)

    async def download(self, master_key: str, workdir: Path) -> Path:
        root = master_key.split("/", 1)[0] + "/"
        variant_key = resolve(master_key, lowest_variant(await self._read_text(master_key)), root)
        keys = [resolve(variant_key, uri, root) for uri in segment_uris(await self._read_text(variant_key))]
        if not keys:
            raise CorruptMedia(f"{variant_key} lists no segments")
        if len(keys) > MAX_SEGMENTS:
            raise CorruptMedia(f"{variant_key} lists {len(keys)} segments, more than {MAX_SEGMENTS}")

        await asyncio.to_thread(workdir.mkdir, parents=True, exist_ok=True)
        parts = [workdir / f"segment_{index:05d}.ts" for index in range(len(keys))]
        gate = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)

        async def fetch(key: str, part: Path) -> None:
            async with gate:
                data = await self._read(key)
            await asyncio.to_thread(part.write_bytes, data)

        # A task group stops the other downloads at the first failure, such as a missing segment.
        try:
            async with asyncio.TaskGroup() as downloads:
                for key, part in zip(keys, parts, strict=True):
                    downloads.create_task(fetch(key, part))
        except ExceptionGroup as failures:
            first = failures.exceptions[0]
            raise first from first.__cause__  # keeps its own cause, such as the S3 error
        joined = workdir / "joined.ts"
        await asyncio.to_thread(_concatenate, parts, joined)
        return joined

    async def _read_text(self, key: str) -> str:
        try:
            return (await self._read(key)).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorruptMedia(f"{key} is not a text playlist") from exc

    async def _read(self, key: str) -> bytes:
        try:
            response = await self._s3.get_object(Bucket=self._bucket, Key=key)
            async with response["Body"] as body:
                return await body.read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _NOT_FOUND:
                raise SourceMissing(f"s3://{self._bucket}/{key} is missing") from exc
            raise
