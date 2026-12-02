import logging
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from fastembed import TextEmbedding

log = logging.getLogger(__name__)

BATCH_SIZE = 32


class Embedder(Protocol):
    @property
    def model_name(self) -> str: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...


class FastEmbedEmbedder:
    """fastembed (ONNX, no PyTorch) with bge-small-en-v1.5 (SYSTEM_DESIGN.md §5 #3). Loads on first use."""

    def __init__(self, model_name: str, dimensions: int, cache_dir: Path) -> None:
        self._model_name = model_name
        self._dimensions = dimensions
        self._cache_dir = cache_dir / "fastembed"
        self._model: Any = None
        self._lock = threading.Lock()

    @property
    def model_name(self) -> str:
        return self._model_name

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = [
            [float(x) for x in vector]
            for vector in self._load().passage_embed(list(texts), batch_size=BATCH_SIZE)
        ]
        for vector in vectors:
            if len(vector) != self._dimensions:
                raise RuntimeError(
                    f"{self._model_name} returned {len(vector)} dimensions, not {self._dimensions}"
                )
        return vectors

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                log.info("Loading %s; the first run downloads it", self._model_name)
                self._model = TextEmbedding(self._model_name, cache_dir=str(self._cache_dir))
            return self._model
