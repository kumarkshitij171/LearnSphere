'use client';

import { useCallback, useEffect, useState } from 'react';
import Link from 'next/link';
import { AlertTriangle, CheckCircle2, Clock, Loader2, MicOff, RefreshCw, RotateCcw } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { EmptyState } from '@/components/ui/empty-state';
import { Skeleton } from '@/components/ui/skeleton';
import { StatCard } from '@/components/ui/stat-card';
import { toast } from '@/components/ui/toaster';
import { aiAdminApi, getApiErrorMessage, type AiFailedLesson, type AiOverview, type AiReconcileResult } from '@/lib/api';
import { aiFailureReason } from '@/lib/ai-status';
import { pluralize, relativeTime } from '@/lib/format';

function FailedRow({ lesson, busy, onReprocess }: { lesson: AiFailedLesson; busy: boolean; onReprocess: (videoId: string) => void }) {
  return (
    <li className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
      <div className="min-w-0 flex-1 space-y-0.5">
        <p className="truncate font-medium">{lesson.title ?? `Lesson ${lesson.videoId.slice(0, 8)}`}</p>
        <p className="text-sm text-danger">{aiFailureReason(lesson.errorCode)}</p>
        {lesson.errorMessage ? <p className="line-clamp-2 break-all font-mono text-xs text-muted-foreground">{lesson.errorMessage}</p> : null}
      </div>
      <div className="flex shrink-0 items-center gap-4 text-xs text-muted-foreground">
        <Link href={`/courses/${lesson.courseId}`} className="underline decoration-foreground/30 underline-offset-4 hover:text-foreground">
          Course
        </Link>
        <span>{pluralize(lesson.attempts, 'attempt')}</span>
        <span>{relativeTime(lesson.updatedAt)}</span>
        <Button size="sm" variant="outline" className="gap-1.5" disabled={busy} onClick={() => onReprocess(lesson.videoId)}>
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCcw className="h-3.5 w-3.5" />} Reprocess
        </Button>
      </div>
    </li>
  );
}

/** /admin/ai Overview, lessons only (ai-service Phase 1): is ingestion keeping up, and what failed. */
export function AiOverviewPanel() {
  const [overview, setOverview] = useState<AiOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reprocessing, setReprocessing] = useState<string | null>(null);
  const [reconciling, setReconciling] = useState(false);
  const [lastReconcile, setLastReconcile] = useState<AiReconcileResult | null>(null);

  const load = useCallback(async () => {
    try {
      setOverview(await aiAdminApi.overview());
      setError(null);
    } catch (e) {
      setError(getApiErrorMessage(e, 'ai-service could not be reached.'));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const reprocess = async (videoId: string) => {
    setReprocessing(videoId);
    try {
      await aiAdminApi.reprocess(videoId);
      toast.success('Queued again — it will be transcribed from scratch');
      await load();
    } catch (e) {
      toast.error(getApiErrorMessage(e, 'Could not reprocess this lesson.'));
    } finally {
      setReprocessing(null);
    }
  };

  const reconcile = async () => {
    setReconciling(true);
    try {
      setLastReconcile(await aiAdminApi.reconcile());
      await load();
    } catch (e) {
      toast.error(getApiErrorMessage(e, 'Reconcile failed.'));
    } finally {
      setReconciling(false);
    }
  };

  const lessons = overview?.lessons;
  const waiting = lessons ? lessons.counts.pending + lessons.counts.processing : null;

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-semibold">Lessons</h2>
          <p className="text-sm text-muted-foreground">Transcripts and captions for every ready lesson.</p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="ghost" size="sm" className="gap-1.5" onClick={() => void load()}>
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </Button>
          <Button variant="outline" size="sm" className="gap-1.5" disabled={reconciling} onClick={reconcile}>
            {reconciling ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCcw className="h-3.5 w-3.5" />} Run reconcile
          </Button>
        </div>
      </div>

      {lastReconcile ? (
        <p className="rounded-[14px] bg-surface px-4 py-2.5 text-sm text-body">
          Reconcile checked {pluralize(lastReconcile.scanned, 'ready lesson')}: {lastReconcile.queued} queued, {lastReconcile.reindexed} to re-index,{' '}
          {lastReconcile.removed} removed.
        </p>
      ) : null}

      {/* a failed refresh keeps the last numbers, so say they may be stale */}
      {error && overview ? (
        <p role="alert" className="text-sm text-danger">
          Could not refresh: {error}
        </p>
      ) : null}

      {error && !overview ? (
        <EmptyState icon={<AlertTriangle />} title="The AI service is not answering" description={error} action={<Button variant="outline" onClick={() => void load()}>Try again</Button>} />
      ) : !lessons || waiting === null ? (
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-[104px] rounded-[14px]" />
          ))}
        </div>
      ) : (
        <>
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <StatCard label="Ready" value={lessons.counts.ready} hint="captions on" icon={<CheckCircle2 />} />
            <StatCard
              label="Processing"
              value={waiting}
              hint={lessons.oldestWaitingSince ? `oldest queued ${relativeTime(lessons.oldestWaitingSince)}` : 'nothing waiting'}
              icon={<Clock />}
            />
            <StatCard label="Failed" value={lessons.counts.failed} hint={lessons.counts.failed ? 'see below' : 'none'} icon={<AlertTriangle />} />
            <StatCard label="No speech" value={lessons.counts.noAudio} hint="no captions needed" icon={<MicOff />} />
          </div>

          {lessons.failedLessons.length ? (
            <div className="overflow-hidden rounded-[14px] border border-border">
              <h3 className="border-b border-border px-4 py-3 text-sm font-semibold">Failed lessons</h3>
              <ul className="divide-y divide-border">
                {lessons.failedLessons.map((lesson) => (
                  <FailedRow key={lesson.videoId} lesson={lesson} busy={reprocessing === lesson.videoId} onReprocess={reprocess} />
                ))}
              </ul>
            </div>
          ) : null}
        </>
      )}
    </section>
  );
}
