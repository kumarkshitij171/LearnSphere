import tempfile
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# The width of ai.lesson_chunks.embedding; another embedder size needs a migration and a re-embed.
EMBEDDING_DIM = 384


class Settings(BaseSettings):
    """Process configuration from the environment and `.env`. A missing required key stops startup."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    host: str = "0.0.0.0"
    port: int = 8087
    log_level: str = "INFO"

    database_url: str
    kafka_brokers: str = "localhost:9092"
    kafka_group_id: str = "ai-service"
    kafka_topic_video_lifecycle: str = "video.lifecycle"

    access_token_secret: SecretStr
    access_token_cookie: str = "access_token"
    internal_api_key: SecretStr
    catalogue_base_url: str = "http://localhost:5000"
    catalogue_timeout_seconds: float = 3.0
    cors_allowed_origins: str = "http://localhost:3000"
    default_tenant: str = "learnsphere"

    local_stack_data_source: bool = False
    localstack_endpoint: str = "http://localhost:4566"
    aws_region: str = "us-east-1"
    s3_processed_video_bucket: str = "processed-video"

    ai_whisper_model: str = "small.en"
    ai_whisper_compute_type: str = "int8"
    ai_embed_model: str = "BAAI/bge-small-en-v1.5"
    ai_embed_dim: int = EMBEDDING_DIM
    ai_model_cache_dir: Path = Path.home() / ".cache" / "learnsphere-ai"
    ai_work_dir: Path = Path(tempfile.gettempdir()) / "learnsphere-ai"
    ai_worker_concurrency: int = Field(default=1, ge=1, le=8)
    ai_worker_lease_minutes: int = Field(default=30, ge=1)
    ai_reconcile_interval_minutes: int = Field(default=60, ge=1)

    @field_validator("access_token_secret", "internal_api_key")
    @classmethod
    def _not_blank(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("ai_model_cache_dir", "ai_work_dir")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        try:
            return value.expanduser()
        except RuntimeError as exc:  # "~someone" names a user this machine does not have
            raise ValueError(str(exc)) from exc

    @field_validator("ai_embed_dim")
    @classmethod
    def _matches_column(cls, value: int) -> int:
        if value != EMBEDDING_DIM:
            raise ValueError(f"must be {EMBEDDING_DIM}, the width of ai.lesson_chunks.embedding")
        return value

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    @property
    def kafka_bootstrap_servers(self) -> list[str]:
        return [broker.strip() for broker in self.kafka_brokers.split(",") if broker.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
