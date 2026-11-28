'use client';

import Link from 'next/link';
import { Lock, Play } from 'lucide-react';
import { LessonThumbnail } from '@/components/lesson-thumbnail';
import { Badge } from '@/components/ui/badge';
import type { CurriculumEntry } from '@/lib/api';
import { lessonLength } from '@/lib/format';
import { apiAssetUrl } from '@/lib/playback';
import { cn } from '@/lib/utils';

/**
 * The lessons a viewer without access can see: every image, title and length. Previews play for a
 * logged-in viewer (`onPlayPreview`); a logged-out one is sent to log in (`loginHref`).
 */
export function CurriculumList({
  courseId,
  curriculum,
  playingPosition,
  onPlayPreview,
  loginHref,
}: {
  courseId: string;
  curriculum: CurriculumEntry[];
  playingPosition?: number | null;
  onPlayPreview?: (entry: CurriculumEntry) => void;
  loginHref?: string;
}) {
  return (
    <section className="overflow-hidden rounded-[14px] border border-border bg-background">
      <h2 className="border-b border-border px-5 py-3.5 font-semibold">What you&apos;ll watch</h2>
      <ol className="divide-y divide-border">
        {curriculum.map((c) => {
          const playable = c.isPreview && Boolean(c.videoId) && Boolean(onPlayPreview);
          const playing = playingPosition === c.position;
          const row = (
            <>
              <span className="w-5 shrink-0 text-xs tabular-nums text-muted-foreground">{c.position}</span>
              <LessonThumbnail
                video={{ id: `${courseId}:${c.position}`, title: c.title, status: 'READY', thumbnail: null }}
                src={apiAssetUrl(c.thumbnailUrl)}
                className="aspect-video w-24 shrink-0 rounded-md sm:w-28"
              >
                <span className="absolute bottom-1 right-1 grid h-5 w-5 place-items-center rounded-full bg-black/60">
                  {c.isPreview ? <Play className="ml-px h-2.5 w-2.5 fill-white text-white" /> : <Lock className="h-3 w-3 text-white" />}
                </span>
              </LessonThumbnail>
              <span className="min-w-0 flex-1 space-y-1">
                <span className="block truncate">{c.title}</span>
                {c.isPreview ? (
                  <span className="flex flex-wrap items-center gap-1.5">
                    <Badge tone="primary">Free preview</Badge>
                    {playing ? <span className="text-xs text-muted-foreground">Playing</span> : null}
                    {!c.videoId && loginHref ? <span className="text-xs text-muted-foreground">Log in to watch</span> : null}
                  </span>
                ) : null}
              </span>
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{lessonLength(c.duration)}</span>
            </>
          );
          const rowClass = cn('flex w-full items-center gap-3 px-5 py-3 text-left text-sm', playing && 'bg-foreground/[0.04]');

          return (
            <li key={c.position}>
              {playable ? (
                <button
                  type="button"
                  onClick={() => onPlayPreview?.(c)}
                  className={cn(rowClass, 'transition-colors hover:bg-foreground/[0.04]')}
                  aria-label={`Play free preview: ${c.title}`}
                >
                  {row}
                </button>
              ) : c.isPreview && loginHref ? (
                <Link href={loginHref} className={cn(rowClass, 'transition-colors hover:bg-foreground/[0.04]')}>
                  {row}
                </Link>
              ) : (
                <div className={rowClass}>{row}</div>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
