"""FastEmbedEmbedder over a stand-in model: its width check and lazy load (no model is downloaded)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Self

import numpy as np
import pytest
from numpy.typing import NDArray

from ai_service.config import EMBEDDING_DIM
from ai_service.ingest import embed
from ai_service.ingest.embed import FastEmbedEmbedder

MODEL = "BAAI/bge-small-en-v1.5"


class FakeTextEmbedding:
    """Stands in for fastembed.TextEmbedding: text n embeds as a vector of n's, `width` wide."""

    def __init__(self, width: int = EMBEDDING_DIM) -> None:
        self.width = width
        self.built: list[dict[str, object]] = []

    def __call__(self, model_name: str, **options: object) -> Self:
        self.built.append({"model_name": model_name, **options})
        return self

    def passage_embed(self, texts: list[str], **options: object) -> Iterator[NDArray[np.float32]]:
        for index, _ in enumerate(texts):
            yield np.full(self.width, index, dtype=np.float32)


@pytest.fixture
def embedder(tmp_path: Path) -> FastEmbedEmbedder:
    return FastEmbedEmbedder(MODEL, EMBEDDING_DIM, tmp_path)


def use_model(monkeypatch: pytest.MonkeyPatch, embedder: FastEmbedEmbedder, model: FakeTextEmbedding) -> None:
    monkeypatch.setattr(embedder, "_load", lambda: model)


def test_each_text_gets_one_vector_of_plain_floats(
    monkeypatch: pytest.MonkeyPatch, embedder: FastEmbedEmbedder
) -> None:
    use_model(monkeypatch, embedder, FakeTextEmbedding())
    vectors = embedder.embed_documents(["first passage", "second passage"])
    assert vectors == [[0.0] * EMBEDDING_DIM, [1.0] * EMBEDDING_DIM]
    assert {type(value) for vector in vectors for value in vector} == {float}


def test_a_model_of_another_width_is_refused(
    monkeypatch: pytest.MonkeyPatch, embedder: FastEmbedEmbedder
) -> None:
    use_model(monkeypatch, embedder, FakeTextEmbedding(width=768))
    with pytest.raises(RuntimeError, match=f"768 dimensions, not {EMBEDDING_DIM}"):
        embedder.embed_documents(["a passage"])


def test_no_texts_need_no_model(monkeypatch: pytest.MonkeyPatch, embedder: FastEmbedEmbedder) -> None:
    def no_model() -> FakeTextEmbedding:
        pytest.fail("the model was loaded to embed nothing")

    monkeypatch.setattr(embedder, "_load", no_model)
    assert embedder.embed_documents([]) == []


def test_the_model_loads_once_on_first_use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    model = FakeTextEmbedding()
    monkeypatch.setattr(embed, "TextEmbedding", model)
    embedder = FastEmbedEmbedder(MODEL, EMBEDDING_DIM, tmp_path)
    assert embedder.model_name == MODEL
    assert model.built == []
    embedder.embed_documents(["one"])
    embedder.embed_documents(["two"])
    assert model.built == [{"model_name": MODEL, "cache_dir": str(tmp_path / "fastembed")}]
