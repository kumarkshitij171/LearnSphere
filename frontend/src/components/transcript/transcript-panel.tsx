'use client';

import { memo, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { ArrowDown, Search } from 'lucide-react';
import { formatTime } from '@/components/player/time';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import type { LessonTranscriptState } from '@/hooks/useLessonTranscript';
import type { TranscriptSegment } from '@/lib/api';
import { segmentAt } from '@/lib/captions';
import { pluralize } from '@/lib/format';
import type { TimeChannel } from '@/lib/time-channel';
import { cn } from '@/lib/utils';

// while a scroll we started is still settling, it is not the student scrolling away
const PROGRAMMATIC_SCROLL_MS = 900;

const Row = memo(function Row({
  index,
  segment,
  active,
  onSeek,
}: {
  index: number;
  segment: TranscriptSegment;
  active: boolean;
  onSeek: (ms: number) => void;
}) {
  return (
    <li data-index={index} className="[contain-intrinsic-size:auto_40px] [content-visibility:auto]">
      <button
        type="button"
        onClick={() => onSeek(segment.startMs)}
        aria-current={active ? 'true' : undefined}
        className={cn(
          'flex w-full gap-3 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring/35',
          active ? 'bg-foreground/[0.07] text-foreground' : 'text-body hover:bg-foreground/[0.04]'
        )}
      >
        <span className={cn('w-11 shrink-0 pt-px text-xs tabular-nums', active ? 'font-semibold text-primary' : 'text-muted-foreground')}>
          {formatTime(segment.startMs / 1000)}
        </span>
        <span className="min-w-0 flex-1 leading-relaxed">{segment.text}</span>
      </button>
    </li>
  );
});

function Message({ children }: { children: React.ReactNode }) {
  return <p className="px-4 py-6 text-sm text-muted-foreground">{children}</p>;
}

/** The Transcript tab: rows follow the playhead, a click seeks there (frontend SYSTEM_DESIGN.md §36.3). */
export function TranscriptPanel({
  transcript,
  time,
  onSeek,
}: {
  transcript: LessonTranscriptState;
  time: TimeChannel;
  onSeek: (seconds: number) => void;
}) {
  const seconds = useSyncExternalStore(time.subscribe, time.get, () => 0);
  const [query, setQuery] = useState('');
  const [following, setFollowing] = useState(true);
  const listRef = useRef<HTMLOListElement>(null);
  const programmaticUntil = useRef(0);
  const { segments } = transcript;

  const activeIndex = segmentAt(segments, seconds * 1000);
  const needle = query.trim().toLowerCase();
  const rows = useMemo(() => {
    const all = segments.map((segment, index) => ({ segment, index }));
    return needle ? all.filter((r) => r.segment.text.toLowerCase().includes(needle)) : all;
  }, [segments, needle]);

  const seek = useCallback(
    (ms: number) => {
      setFollowing(true);
      onSeek(ms / 1000);
    },
    [onSeek]
  );

  // keep the spoken row in view, unless the student has scrolled away or is filtering
  useEffect(() => {
    const list = listRef.current;
    if (!list || !following || needle || activeIndex < 0) return;
    const row = list.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`);
    if (!row) return;
    const top = row.offsetTop;
    const { scrollTop, clientHeight } = list;
    if (top >= scrollTop + clientHeight * 0.15 && top + row.offsetHeight <= scrollTop + clientHeight * 0.75) return;
    const target = Math.max(0, top - clientHeight * 0.3);
    programmaticUntil.current = Date.now() + PROGRAMMATIC_SCROLL_MS;
    list.scrollTo({ top: target, behavior: Math.abs(target - scrollTop) > clientHeight * 2 ? 'auto' : 'smooth' });
  }, [activeIndex, following, needle]);

  const onScroll = () => {
    if (Date.now() > programmaticUntil.current) setFollowing(false);
  };

  if (transcript.loading) {
    return (
      <div className="space-y-2 p-4" aria-busy="true">
        <Skeleton className="h-4 w-11/12" />
        <Skeleton className="h-4 w-4/5" />
        <Skeleton className="h-4 w-10/12" />
      </div>
    );
  }
  switch (transcript.status) {
    case 'PENDING':
    case 'PROCESSING':
      return <Message>Transcribing this lesson. This usually takes a few minutes.</Message>;
    case 'NO_AUDIO':
      return <Message>No speech was found in this lesson.</Message>;
    case 'FAILED':
    case null:
      return <Message>The transcript is unavailable.</Message>;
    case 'READY':
      if (!segments.length) return <Message>No speech was found in this lesson.</Message>;
  }

  return (
    <div className="relative">
      <div className="border-b border-border p-3">
        <label className="relative block">
          <span className="sr-only">Search the transcript</span>
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search the transcript" className="h-9 pl-9" />
        </label>
        {/* always mounted, so a screen reader announces the count as it changes */}
        <p role="status" className={cn('text-xs text-muted-foreground', needle && 'mt-2')}>
          {needle ? (rows.length ? pluralize(rows.length, 'match', 'matches') : 'No matches') : null}
        </p>
      </div>
      <ol ref={listRef} onScroll={onScroll} className="relative max-h-[min(60vh,560px)] overflow-y-auto p-1.5" aria-label="Transcript">
        {rows.map(({ segment, index }) => (
          <Row key={index} index={index} segment={segment} active={index === activeIndex} onSeek={seek} />
        ))}
      </ol>
      {!following && !needle && activeIndex >= 0 ? (
        <button
          type="button"
          onClick={() => setFollowing(true)}
          className="absolute bottom-3 left-1/2 inline-flex -translate-x-1/2 items-center gap-1.5 rounded-full bg-foreground px-3 py-1.5 text-xs font-semibold text-background shadow-md outline-none transition-opacity hover:opacity-90 focus-visible:ring-2 focus-visible:ring-ring/35"
        >
          <ArrowDown className="h-3.5 w-3.5" /> Jump to now
        </button>
      ) : null}
    </div>
  );
}
