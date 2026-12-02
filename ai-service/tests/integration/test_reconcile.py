"""Reconcile (SYSTEM_DESIGN.md §7.1): repairs what lost events left behind; never trusts a partial walk."""

import math

import pytest

from ai_service.catalogue.client import CatalogueUnavailable
from ai_service.db.engine import SessionFactory
from ai_service.db.models import AssetStatus
from ai_service.ingest.chunk import INDEX_VERSION
from ai_service.ingest.reconcile import ReconcileResult, reconcile
from tests.integration.fakes import FakeCatalogue
from tests.integration.support import (
    DURATION_MS,
    EMBED_MODEL,
    TENANT,
    V1,
    V2,
    catalogue_lesson,
    derived_counts,
    fetch,
    ready,
    tombstone,
)

pytestmark = pytest.mark.integration


async def run(
    sessions: SessionFactory, catalogue: FakeCatalogue, result: ReconcileResult | None = None
) -> ReconcileResult:
    return await reconcile(
        sessions=sessions, catalogue=catalogue, tenant_id=TENANT, embedding_model=EMBED_MODEL, result=result
    )


async def test_ready_lessons_without_an_asset_are_queued(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    catalogue.add(
        catalogue_lesson("lesson-a"),
        catalogue_lesson("lesson-b", ready_at=V2),
        catalogue_lesson("lesson-transcoding", status="TRANSCODING", ready_at=None),
    )

    assert await run(sessions, catalogue) == ReconcileResult(scanned=2, queued=2)

    first, second = await fetch(sessions, "lesson-a"), await fetch(sessions, "lesson-b")
    assert (first.status, first.source_version) == (AssetStatus.PENDING, V1)
    assert (second.status, second.source_version) == (AssetStatus.PENDING, V2)


async def test_a_newer_catalogue_version_is_queued_again(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    lesson = await ready(sessions, "lesson-a")
    catalogue.add(catalogue_lesson("lesson-a", ready_at=V2))

    assert await run(sessions, catalogue) == ReconcileResult(scanned=1, queued=1)

    row = await fetch(sessions, "lesson-a")
    assert (row.status, row.source_version) == (AssetStatus.PENDING, V2)
    assert await derived_counts(sessions, lesson.key) == (0, 0)


async def test_an_asset_at_the_catalogue_version_is_left_alone(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    lesson = await ready(sessions, "lesson-a")
    catalogue.add(catalogue_lesson("lesson-a"))

    assert await run(sessions, catalogue) == ReconcileResult(scanned=1)

    assert (await fetch(sessions, "lesson-a")).status == AssetStatus.READY
    assert await derived_counts(sessions, lesson.key) == (3, 1)
    assert catalogue.lookups == []


async def test_a_tombstone_of_a_version_the_catalogue_lists_ready_is_queued_again(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    await tombstone(sessions, "lesson-a")
    catalogue.add(catalogue_lesson("lesson-a"))

    assert await run(sessions, catalogue) == ReconcileResult(scanned=1, queued=1)

    row = await fetch(sessions, "lesson-a")
    assert (row.status, row.source_version) == (AssetStatus.PENDING, V1)
    assert catalogue.lookups == []


async def test_a_duration_the_column_cannot_hold_does_not_fail_the_page(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    catalogue.add(
        catalogue_lesson("lesson-a"),
        catalogue_lesson("lesson-b", duration=3_000_000.0),
        catalogue_lesson("lesson-c", duration=math.nan),
    )

    assert await run(sessions, catalogue) == ReconcileResult(scanned=3, queued=3)

    rows = [await fetch(sessions, video_id) for video_id in ("lesson-a", "lesson-b", "lesson-c")]
    assert [(row.status, row.duration_ms) for row in rows] == [
        (AssetStatus.PENDING, DURATION_MS),
        (AssetStatus.PENDING, None),
        (AssetStatus.PENDING, None),
    ]


@pytest.mark.parametrize(
    ("index_version", "embedding_model"),
    [(INDEX_VERSION - 1, EMBED_MODEL), (INDEX_VERSION, "old-embedder")],
    ids=["older-code", "other-embedder"],
)
async def test_an_index_built_by_other_code_is_rebuilt(
    sessions: SessionFactory, catalogue: FakeCatalogue, index_version: int, embedding_model: str
) -> None:
    lesson = await ready(sessions, "lesson-a", index_version=index_version, embedding_model=embedding_model)
    catalogue.add(catalogue_lesson("lesson-a"))

    assert await run(sessions, catalogue) == ReconcileResult(scanned=1, reindexed=1)

    row = await fetch(sessions, "lesson-a")
    assert (row.status, row.indexed_at) == (AssetStatus.PENDING, None)
    assert row.transcript_at is not None
    assert await derived_counts(sessions, lesson.key) == (3, 1)


async def test_assets_the_catalogue_no_longer_lists_as_ready_are_removed(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    deleted = await ready(sessions, "lesson-deleted")
    replacing = await ready(sessions, "lesson-replacing")
    await ready(sessions, "lesson-ready-meanwhile")
    catalogue.add(
        catalogue_lesson("lesson-replacing", status="TRANSCODING", ready_at=None),
        catalogue_lesson("lesson-ready-meanwhile"),
    )
    catalogue.unlisted.add("lesson-ready-meanwhile")

    assert await run(sessions, catalogue) == ReconcileResult(removed=2)

    for lesson in (deleted, replacing):
        assert (await fetch(sessions, lesson.key.video_id)).status == AssetStatus.REMOVED
        assert await derived_counts(sessions, lesson.key) == (0, 0)
    assert (await fetch(sessions, "lesson-ready-meanwhile")).status == AssetStatus.READY
    assert sorted(catalogue.lookups) == ["lesson-deleted", "lesson-ready-meanwhile", "lesson-replacing"]


async def test_another_tenant_s_assets_are_not_touched(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    await ready(sessions, "lesson-elsewhere", tenant="acme")

    assert await run(sessions, catalogue) == ReconcileResult()

    assert (await fetch(sessions, "lesson-elsewhere", "acme")).status == AssetStatus.READY


async def test_the_walk_follows_every_page(sessions: SessionFactory, catalogue: FakeCatalogue) -> None:
    catalogue.add(*(catalogue_lesson(f"lesson-{n}") for n in range(5)))
    catalogue.page_size = 2

    assert await run(sessions, catalogue) == ReconcileResult(scanned=5, queued=5)

    assert catalogue.cursors == [None, "2", "4"]
    for n in range(5):
        assert (await fetch(sessions, f"lesson-{n}")).status == AssetStatus.PENDING


async def test_a_catalogue_failure_mid_walk_removes_nothing_and_keeps_the_counts_so_far(
    sessions: SessionFactory, catalogue: FakeCatalogue
) -> None:
    absent = await ready(sessions, "lesson-absent")
    catalogue.add(*(catalogue_lesson(f"lesson-{n}") for n in range(4)))
    catalogue.page_size = 2
    catalogue.down_at_cursor = "2"
    result = ReconcileResult()

    with pytest.raises(CatalogueUnavailable):
        await run(sessions, catalogue, result)

    assert result == ReconcileResult(scanned=2, queued=2)
    assert (await fetch(sessions, "lesson-1")).status == AssetStatus.PENDING
    assert (await fetch(sessions, "lesson-absent")).status == AssetStatus.READY
    assert await derived_counts(sessions, absent.key) == (3, 1)
    assert catalogue.lookups == []
