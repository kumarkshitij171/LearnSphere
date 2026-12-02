-- AlterTable
ALTER TABLE "Video" ADD COLUMN     "readyAt" TIMESTAMP(3);

-- Backfill (SYSTEM_DESIGN.md Part VI §26.1): a lesson READY before this column existed gets its
-- last update as its content version, so ai-service's reconcile can ingest it.
UPDATE "Video" SET "readyAt" = "updatedAt" WHERE "status" = 'READY' AND "readyAt" IS NULL;
