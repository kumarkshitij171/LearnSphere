"""Settings (SYSTEM_DESIGN.md §17). conftest clears the shell's keys; nothing here reads ai-service/.env."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ai_service.config import EMBEDDING_DIM, Settings
from tests.factories import INTERNAL_KEY, SECRET, make_settings

REQUIRED: dict[str, Any] = {
    "database_url": "postgresql+asyncpg://unused:unused@localhost:1/unused",
    "access_token_secret": SECRET,
    "internal_api_key": INTERNAL_KEY,
}


@pytest.mark.parametrize("missing", list(REQUIRED))
def test_the_database_and_both_secrets_are_required(missing: str) -> None:
    values = {key: value for key, value in REQUIRED.items() if key != missing}
    with pytest.raises(ValidationError, match=missing):
        Settings(_env_file=None, **values)


@pytest.mark.parametrize("field", ["access_token_secret", "internal_api_key"])
@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_a_blank_secret_is_refused(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match="must not be blank"):
        make_settings(**{field: value})


@pytest.mark.parametrize("dim", [0, 768, 1024])
def test_the_embedding_width_must_match_the_column(dim: int) -> None:
    with pytest.raises(ValidationError, match=f"must be {EMBEDDING_DIM}"):
        make_settings(ai_embed_dim=dim)


def test_the_embedding_width_is_checked_when_it_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AI_EMBED_DIM", "768")
    with pytest.raises(ValidationError, match="ai_embed_dim"):
        make_settings()


@pytest.mark.parametrize("concurrency", [0, 9])
def test_worker_concurrency_stays_between_1_and_8(concurrency: int) -> None:
    with pytest.raises(ValidationError, match="ai_worker_concurrency"):
        make_settings(ai_worker_concurrency=concurrency)


def test_comma_lists_are_split_and_trimmed() -> None:
    settings = make_settings(
        cors_allowed_origins="http://localhost:3000, https://app.example.com,,",
        kafka_brokers=" kafka-1:9092 ,kafka-2:9092, ",
    )
    assert settings.cors_origins == ["http://localhost:3000", "https://app.example.com"]
    assert settings.kafka_bootstrap_servers == ["kafka-1:9092", "kafka-2:9092"]


def test_a_blank_comma_list_is_empty() -> None:
    settings = make_settings(cors_allowed_origins="", kafka_brokers=" , ")
    assert settings.cors_origins == []
    assert settings.kafka_bootstrap_servers == []


def test_the_defaults_are_the_documented_ones() -> None:
    settings = make_settings()
    assert {
        "port": settings.port,
        "kafka_brokers": settings.kafka_brokers,
        "kafka_group_id": settings.kafka_group_id,
        "kafka_topic_video_lifecycle": settings.kafka_topic_video_lifecycle,
        "access_token_cookie": settings.access_token_cookie,
        "catalogue_base_url": settings.catalogue_base_url,
        "catalogue_timeout_seconds": settings.catalogue_timeout_seconds,
        "cors_allowed_origins": settings.cors_allowed_origins,
        "default_tenant": settings.default_tenant,
        "s3_processed_video_bucket": settings.s3_processed_video_bucket,
        "ai_whisper_model": settings.ai_whisper_model,
        "ai_whisper_compute_type": settings.ai_whisper_compute_type,
        "ai_embed_model": settings.ai_embed_model,
        "ai_embed_dim": settings.ai_embed_dim,
        "ai_worker_concurrency": settings.ai_worker_concurrency,
        "ai_worker_lease_minutes": settings.ai_worker_lease_minutes,
        "ai_reconcile_interval_minutes": settings.ai_reconcile_interval_minutes,
    } == {
        "port": 8087,
        "kafka_brokers": "localhost:9092",
        "kafka_group_id": "ai-service",
        "kafka_topic_video_lifecycle": "video.lifecycle",
        "access_token_cookie": "access_token",
        "catalogue_base_url": "http://localhost:5000",
        "catalogue_timeout_seconds": 3.0,
        "cors_allowed_origins": "http://localhost:3000",
        "default_tenant": "learnsphere",
        "s3_processed_video_bucket": "processed-video",
        "ai_whisper_model": "small.en",
        "ai_whisper_compute_type": "int8",
        "ai_embed_model": "BAAI/bge-small-en-v1.5",
        "ai_embed_dim": 384,
        "ai_worker_concurrency": 1,
        "ai_worker_lease_minutes": 30,
        "ai_reconcile_interval_minutes": 60,
    }


def test_secrets_never_show_in_its_repr() -> None:
    text = repr(make_settings())
    assert SECRET not in text
    assert INTERNAL_KEY not in text


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://env:env@db:5432/env")
    monkeypatch.setenv("ACCESS_TOKEN_SECRET", "secret-from-env")
    monkeypatch.setenv("INTERNAL_API_KEY", "key-from-env")
    monkeypatch.setenv("PORT", "9100")
    settings = Settings(_env_file=None)
    assert settings.database_url == "postgresql+asyncpg://env:env@db:5432/env"
    assert settings.access_token_secret.get_secret_value() == "secret-from-env"
    assert settings.internal_api_key.get_secret_value() == "key-from-env"
    assert settings.port == 9100


def test_values_come_from_dot_env_in_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        "DATABASE_URL=postgresql+asyncpg://file:file@db:5432/file\n"
        "ACCESS_TOKEN_SECRET=secret-from-file\n"
        "INTERNAL_API_KEY=key-from-file\n"
        "DEFAULT_TENANT=acme\n"
    )
    monkeypatch.chdir(tmp_path)
    settings = Settings()
    assert settings.internal_api_key.get_secret_value() == "key-from-file"
    assert settings.default_tenant == "acme"


def test_a_leading_tilde_in_a_directory_is_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = make_settings(ai_model_cache_dir="~/models", ai_work_dir="~/work")
    assert settings.ai_model_cache_dir == tmp_path / "models"
    assert settings.ai_work_dir == tmp_path / "work"


def test_a_leading_tilde_from_the_environment_is_expanded_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_MODEL_CACHE_DIR", "~/models")
    monkeypatch.setenv("AI_WORK_DIR", "~")
    settings = make_settings()
    assert settings.ai_model_cache_dir == tmp_path / "models"
    assert settings.ai_work_dir == tmp_path


def test_a_directory_without_a_leading_tilde_is_kept_as_written() -> None:
    settings = make_settings(ai_model_cache_dir="/srv/ai/~models", ai_work_dir="work/~")
    assert settings.ai_model_cache_dir == Path("/srv/ai/~models")
    assert settings.ai_work_dir == Path("work/~")


def test_an_unknown_users_home_is_a_validation_error_naming_the_key() -> None:
    with pytest.raises(ValidationError, match="ai_work_dir"):
        make_settings(ai_work_dir="~no-such-user-7f3a/ai")
