"""A lesson's audio: playlist parsing, real MPEG-TS decoding, and the S3 download (D4)."""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from fractions import Fraction
from pathlib import Path
from typing import Self

import av
import numpy as np
import pytest
from botocore.exceptions import ClientError

from ai_service.ingest import audio
from ai_service.ingest.audio import (
    SAMPLE_RATE,
    AudioSource,
    CorruptMedia,
    NoAudio,
    SourceMissing,
    decode_pcm,
    lowest_variant,
    resolve,
    segment_uris,
)
from ai_service.ingest.storage import s3_client
from tests.factories import make_settings

BUCKET = "processed-video"
MASTER_KEY = "vid-1/master.m3u8"
SECONDS = 2.0

# What video-transcoder's buildMasterPlaylist writes: the 720p variant first, then tallest first.
MASTER = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-STREAM-INF:BANDWIDTH=2928000,RESOLUTION=1280x720,FRAME-RATE=30.000,CODECS="avc1.64001f,mp4a.40.2"
720p/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5192000,RESOLUTION=1920x1080,FRAME-RATE=30.000,CODECS="avc1.640028,mp4a.40.2"
1080p/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1412000,RESOLUTION=854x480,FRAME-RATE=30.000,CODECS="avc1.64001e,mp4a.40.2"
480p/playlist.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=556000,RESOLUTION=426x240,FRAME-RATE=30.000,CODECS="avc1.640015,mp4a.40.2"
240p/playlist.m3u8
"""


def media_playlist(*segments: str) -> str:
    """A rendition playlist as ffmpeg's hls muxer writes it for VOD."""
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:6", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for segment in segments:
        lines += ["#EXTINF:6.000000,", segment]
    return "\n".join([*lines, "#EXT-X-ENDLIST", ""])


def write_rendition(path: Path, *, with_audio: bool = True) -> None:
    """An MPEG-TS like a rendition's: a video stream and, unless left out, an AAC 440 Hz tone."""
    rate = 48_000
    with av.open(str(path), "w", format="mpegts") as container:
        # Every stream must exist before the first mux writes the header.
        video = container.add_stream("mpeg4", rate=25)
        video.width = 64
        video.height = 64
        video.pix_fmt = "yuv420p"
        sound = container.add_stream("aac", rate=rate) if with_audio else None
        if sound is not None:
            sound.layout = "stereo"
            wave = (0.5 * np.sin(2 * np.pi * 440 * np.arange(round(SECONDS * rate)) / rate)).astype(
                np.float32
            )
            for start in range(0, wave.size, 1024):
                chunk = wave[start : start + 1024]
                frame = av.AudioFrame.from_ndarray(np.vstack([chunk, chunk]), format="fltp", layout="stereo")
                frame.sample_rate = rate
                frame.pts = start
                frame.time_base = Fraction(1, rate)
                container.mux(sound.encode(frame))
            container.mux(sound.encode(None))
        for index in range(round(SECONDS * 25)):
            picture = av.VideoFrame.from_ndarray(np.full((64, 64, 3), 128, dtype=np.uint8), format="rgb24")
            picture.pts = index
            container.mux(video.encode(picture))
        container.mux(video.encode(None))


@pytest.fixture(scope="module")
def rendition(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    path = tmp_path_factory.mktemp("media") / "rendition.ts"
    write_rendition(path)
    return path.read_bytes()


def assert_is_the_tone(samples: audio.Audio) -> None:
    assert samples.dtype == np.float32
    assert samples.ndim == 1
    assert abs(samples.size - SECONDS * SAMPLE_RATE) < SAMPLE_RATE / 10
    assert float(np.abs(samples).max()) <= 1.0
    assert float(np.sqrt(np.mean(samples**2))) > 0.1


class FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def read(self) -> bytes:
        return self._data


class FakeS3:
    """get_object over an in-memory bucket; a missing key answers NoSuchKey, as S3 does."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.delays: dict[str, float] = {}
        self.errors: dict[str, str] = {}
        self.reads: list[str] = []
        self.served: list[str] = []

    async def get_object(self, *, Bucket: str, Key: str) -> dict[str, FakeBody]:
        self.reads.append(Key)
        await asyncio.sleep(self.delays.get(Key, 0))
        code = self.errors.get(Key)
        if code is None and (Bucket != BUCKET or Key not in self.objects):
            code = "NoSuchKey"
        if code is not None:
            raise ClientError({"Error": {"Code": code, "Message": code}}, "GetObject")
        self.served.append(Key)
        return {"Body": FakeBody(self.objects[Key])}


def lesson_objects(segments: list[bytes]) -> dict[str, bytes]:
    """The processed bucket for vid-1: its master, two renditions, and the 240p segments given."""
    names = [f"segment_{index:03d}.ts" for index in range(len(segments))]
    return {
        MASTER_KEY: MASTER.encode(),
        "vid-1/720p/playlist.m3u8": media_playlist("segment_000.ts").encode(),
        "vid-1/720p/segment_000.ts": b"720p",
        "vid-1/240p/playlist.m3u8": media_playlist(*names).encode(),
        **{f"vid-1/240p/{name}": data for name, data in zip(names, segments, strict=True)},
    }


Connect = Callable[[FakeS3], AudioSource]


@pytest.fixture
async def source(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Connect]:
    """AudioSource over a real S3 client whose get_object reads a FakeS3, so it never connects."""
    # The shell's AWS profile and config files stay out of the client.
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    for name in ("AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"):
        monkeypatch.setenv(name, os.devnull)
    async with s3_client(make_settings(local_stack_data_source=True)) as client:

        def connect(s3: FakeS3) -> AudioSource:
            monkeypatch.setattr(client, "get_object", s3.get_object)
            return AudioSource(client, BUCKET)

        yield connect


def test_lowest_variant_picks_the_lowest_bandwidth() -> None:
    assert lowest_variant(MASTER) == "240p/playlist.m3u8"


def test_lowest_variant_does_not_read_average_bandwidth_as_bandwidth() -> None:
    master = "\n".join(
        [
            "#EXTM3U",
            "#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=100,BANDWIDTH=5000000",
            "1080p/playlist.m3u8",
            "#EXT-X-STREAM-INF:BANDWIDTH=800000,AVERAGE-BANDWIDTH=700000",
            "360p/playlist.m3u8",
        ]
    )
    assert lowest_variant(master) == "360p/playlist.m3u8"


def test_lowest_variant_tolerates_crlf_blank_lines_and_padding() -> None:
    master = (
        "#EXTM3U\r\n#EXT-X-STREAM-INF:BANDWIDTH=900000\r\n\r\n480p/playlist.m3u8\r\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=500000\r\n  240p/playlist.m3u8  \r\n"
    )
    assert lowest_variant(master) == "240p/playlist.m3u8"


@pytest.mark.parametrize(
    "master",
    [
        "",
        "#EXTM3U\n",
        media_playlist("segment_000.ts"),
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000\n",
        "#EXTM3U\n#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=500000\n240p/playlist.m3u8\n",
    ],
    ids=["empty", "header-only", "a-media-playlist", "no-uri", "no-bandwidth"],
)
def test_a_master_without_a_usable_variant_is_corrupt(master: str) -> None:
    with pytest.raises(CorruptMedia):
        lowest_variant(master)


def test_segment_uris_lists_the_segments_in_order() -> None:
    playlist = media_playlist("segment_000.ts", "segment_001.ts", "segment_002.ts")
    assert segment_uris(playlist) == ["segment_000.ts", "segment_001.ts", "segment_002.ts"]


def test_segment_uris_ignores_tags_blank_lines_and_padding() -> None:
    assert segment_uris("#EXTM3U\r\n\r\n#EXTINF:6.0,\r\n  segment_000.ts \r\n#EXT-X-ENDLIST\r\n") == [
        "segment_000.ts"
    ]


@pytest.mark.parametrize(
    ("playlist_key", "uri", "key"),
    [
        (MASTER_KEY, "240p/playlist.m3u8", "vid-1/240p/playlist.m3u8"),
        ("vid-1/240p/playlist.m3u8", "segment_000.ts", "vid-1/240p/segment_000.ts"),
        ("vid-1/240p/playlist.m3u8", "./segment_000.ts", "vid-1/240p/segment_000.ts"),
        ("vid-1/240p/playlist.m3u8", "../audio/segment_000.ts", "vid-1/audio/segment_000.ts"),
    ],
)
def test_resolve_reads_a_uri_relative_to_its_playlist(playlist_key: str, uri: str, key: str) -> None:
    assert resolve(playlist_key, uri, "vid-1/") == key


@pytest.mark.parametrize(
    ("playlist_key", "uri"),
    [
        ("vid-1/240p/playlist.m3u8", "../../vid-2/240p/segment_000.ts"),
        (MASTER_KEY, "../vid-2/master.m3u8"),
        (MASTER_KEY, "../vid-10/240p/playlist.m3u8"),
        (MASTER_KEY, "../../../etc/passwd"),
    ],
    ids=["another-lesson", "another-master", "a-folder-sharing-the-prefix", "outside-the-bucket"],
)
def test_resolve_refuses_a_uri_that_leaves_the_lesson_folder(playlist_key: str, uri: str) -> None:
    with pytest.raises(CorruptMedia):
        resolve(playlist_key, uri, "vid-1/")


@pytest.mark.parametrize(
    "uri",
    [
        "/vid-1/240p/segment_000.ts",
        "https://cdn.example.com/vid-1/240p/segment_000.ts",
        "s3://processed-video/vid-1/240p/segment_000.ts",
    ],
)
def test_resolve_refuses_absolute_paths_and_urls(uri: str) -> None:
    with pytest.raises(CorruptMedia):
        resolve("vid-1/240p/playlist.m3u8", uri, "vid-1/")


def test_decode_pcm_reads_the_audio_as_16_khz_mono_float32(tmp_path: Path, rendition: bytes) -> None:
    path = tmp_path / "joined.ts"
    path.write_bytes(rendition)
    assert_is_the_tone(decode_pcm(path))


def test_decode_pcm_reports_a_video_only_stream_as_no_audio(tmp_path: Path) -> None:
    path = tmp_path / "joined.ts"
    write_rendition(path, with_audio=False)
    with pytest.raises(NoAudio):
        decode_pcm(path)


@pytest.mark.parametrize(
    "data",
    [b"not a transport stream " * 100, b"", bytes(range(256)) * 50],
    ids=["text", "empty", "noise"],
)
def test_decode_pcm_reports_unreadable_bytes_as_corrupt(tmp_path: Path, data: bytes) -> None:
    path = tmp_path / "joined.ts"
    path.write_bytes(data)
    with pytest.raises(CorruptMedia):
        decode_pcm(path)


async def test_download_joins_the_lowest_renditions_segments_in_playlist_order(
    source: Connect, tmp_path: Path
) -> None:
    parts = [b"first-" * 100, b"second-" * 100, b"third-" * 100]
    s3 = FakeS3(lesson_objects(parts))
    # The first segment arrives last, the last first.
    s3.delays = {f"vid-1/240p/segment_{index:03d}.ts": 0.03 - 0.01 * index for index in range(3)}

    joined = await source(s3).download(MASTER_KEY, tmp_path / "work" / "vid-1-0a1b2c3d")

    assert await asyncio.to_thread(joined.read_bytes) == b"".join(parts)
    assert not [key for key in s3.reads if not key.startswith("vid-1/240p/") and key != MASTER_KEY]


async def test_load_decodes_the_joined_segments(source: Connect, tmp_path: Path, rendition: bytes) -> None:
    # MPEG-TS joins by bytes, so any split of one stream rejoins into it.
    third = len(rendition) // 3
    parts = [rendition[:third], rendition[third : 2 * third], rendition[2 * third :]]
    assert_is_the_tone(await source(FakeS3(lesson_objects(parts))).load(MASTER_KEY, tmp_path))


@pytest.mark.parametrize("missing", [MASTER_KEY, "vid-1/240p/playlist.m3u8", "vid-1/240p/segment_001.ts"])
async def test_a_missing_object_is_source_missing(source: Connect, tmp_path: Path, missing: str) -> None:
    objects = lesson_objects([b"a", b"b", b"c"])
    del objects[missing]
    with pytest.raises(SourceMissing):
        await source(FakeS3(objects)).download(MASTER_KEY, tmp_path)


@pytest.mark.parametrize("code", ["NoSuchKey", "404", "NoSuchBucket", "NotFound"])
async def test_every_s3_not_found_code_is_source_missing(source: Connect, tmp_path: Path, code: str) -> None:
    s3 = FakeS3(lesson_objects([b"a"]))
    s3.errors["vid-1/240p/segment_000.ts"] = code
    with pytest.raises(SourceMissing):
        await source(s3).download(MASTER_KEY, tmp_path)


@pytest.mark.parametrize("key", [MASTER_KEY, "vid-1/240p/segment_000.ts"], ids=["playlist", "segment"])
@pytest.mark.parametrize("code", ["AccessDenied", "SlowDown", "InternalError"])
async def test_other_s3_errors_are_not_source_missing(
    source: Connect, tmp_path: Path, code: str, key: str
) -> None:
    s3 = FakeS3(lesson_objects([b"a"]))
    s3.errors[key] = code
    with pytest.raises(ClientError) as raised:
        await source(s3).download(MASTER_KEY, tmp_path)
    assert raised.value.response["Error"]["Code"] == code


async def test_the_first_failed_segment_cancels_the_other_downloads(source: Connect, tmp_path: Path) -> None:
    s3 = FakeS3(lesson_objects([b"a", b"b", b"c"]))
    s3.delays = {"vid-1/240p/segment_000.ts": 30, "vid-1/240p/segment_002.ts": 30}
    del s3.objects["vid-1/240p/segment_001.ts"]

    async with asyncio.timeout(5):
        with pytest.raises(SourceMissing, match="segment_001"):
            await source(s3).download(MASTER_KEY, tmp_path)

    # Both slow segments had started; neither was served, so neither ran to the end.
    assert {"vid-1/240p/segment_000.ts", "vid-1/240p/segment_002.ts"} <= set(s3.reads)
    assert not [key for key in s3.served if key.endswith(".ts")]


async def test_a_playlist_that_is_not_text_is_corrupt(source: Connect, tmp_path: Path) -> None:
    objects = lesson_objects([b"a"])
    objects["vid-1/240p/playlist.m3u8"] = b"\xff\xfe\x00\x81"
    with pytest.raises(CorruptMedia):
        await source(FakeS3(objects)).download(MASTER_KEY, tmp_path)


async def test_a_rendition_without_segments_is_corrupt(source: Connect, tmp_path: Path) -> None:
    objects = lesson_objects([b"a"])
    objects["vid-1/240p/playlist.m3u8"] = media_playlist().encode()
    with pytest.raises(CorruptMedia):
        await source(FakeS3(objects)).download(MASTER_KEY, tmp_path)


async def test_a_segment_outside_the_lesson_folder_is_never_fetched(source: Connect, tmp_path: Path) -> None:
    objects = lesson_objects([b"a"])
    objects["vid-1/240p/playlist.m3u8"] = media_playlist("../../vid-2/240p/segment_000.ts").encode()
    objects["vid-2/240p/segment_000.ts"] = b"another lesson"
    s3 = FakeS3(objects)
    with pytest.raises(CorruptMedia):
        await source(s3).download(MASTER_KEY, tmp_path)
    assert "vid-2/240p/segment_000.ts" not in s3.reads


async def test_a_rendition_with_too_many_segments_is_corrupt_before_any_download(
    source: Connect, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audio, "MAX_SEGMENTS", 2)
    s3 = FakeS3(lesson_objects([b"a", b"b", b"c"]))
    with pytest.raises(CorruptMedia):
        await source(s3).download(MASTER_KEY, tmp_path)
    assert not [key for key in s3.reads if key.endswith(".ts")]
