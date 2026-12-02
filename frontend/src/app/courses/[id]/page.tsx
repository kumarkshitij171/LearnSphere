'use client';

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { useParams, useRouter, useSearchParams } from 'next/navigation';
import { ChevronRight, Clock, Film, Layers, Loader2, Lock, Play, Share2, Sparkles } from 'lucide-react';
import { BuyCourse, LoginToBuy } from '@/components/buy-course';
import { CourseCover } from '@/components/course-cover';
import { CurriculumList } from '@/components/course/curriculum-list';
import { InstructorPreviewBar } from '@/components/course/instructor-preview-bar';
import { LessonPlaylist } from '@/components/course/lesson-playlist';
import { LessonRail } from '@/components/course/lesson-rail';
import { ProgressCard } from '@/components/course/progress-card';
import { LessonThumbnail } from '@/components/lesson-thumbnail';
import { VideoPlayer, type VideoPlayerHandle } from '@/components/player/video-player';
import { TranscriptPanel } from '@/components/transcript/transcript-panel';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { EmptyState } from '@/components/ui/empty-state';
import { Skeleton } from '@/components/ui/skeleton';
import { toast } from '@/components/ui/toaster';
import { ViewerShell } from '@/components/viewer-shell';
import { useLessonTranscript } from '@/hooks/useLessonTranscript';
import { useOptionalUser } from '@/hooks/useOptionalUser';
import { coursesApi, getApiErrorMessage, videosApi, type CourseDetail, type CourseVideo, type CurriculumEntry } from '@/lib/api';
import { courseLength, pluralize } from '@/lib/format';
import { formatPrice } from '@/lib/money';
import { masterPlaylistUrl } from '@/lib/playback';
import { loadProgress, recordProgress, resumePosition, type ProgressMap } from '@/lib/progress';
import { recordActivity } from '@/lib/activity';
import { createTimeChannel } from '@/lib/time-channel';
import { cn } from '@/lib/utils';

const THEATER_KEY = 'learnsphere.player.theater';

function readTheater(): boolean {
  try {
    return window.localStorage.getItem(THEATER_KEY) === '1';
  } catch {
    return false;
  }
}

function topQuality(lessons: CourseVideo[]): string | null {
  const heights = lessons.flatMap((l) => (l.resolutions ?? []).map((r) => Math.min(r.width, r.height)));
  if (!heights.length) return null;
  const max = Math.max(...heights);
  return max >= 2160 ? '4K' : `${max}p`;
}

function CoursePage() {
  // public page: anyone sees the course; watching needs a login
  const { user, checking } = useOptionalUser();
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const router = useRouter();
  const courseId = params.id;
  const [course, setCourse] = useState<CourseDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [progress, setProgress] = useState<ProgressMap>({});
  const [theater, setTheater] = useState(false);
  const [aboutOpen, setAboutOpen] = useState(false);
  // a free preview playing for a viewer who has not bought the course
  const [preview, setPreview] = useState<{ position: number; video: CourseVideo } | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const playerRef = useRef<VideoPlayerHandle>(null);
  // the playhead reaches the transcript without re-rendering this page
  const [time] = useState(createTimeChannel);

  useEffect(() => setTheater(readTheater()), []);
  useEffect(() => {
    if (user) setProgress(loadProgress(user.id));
  }, [user]);

  // returns the course too, so the buy flow can poll until enrolment shows up
  const reloadCourse = useCallback(async () => {
    const c = await coursesApi.getById(courseId);
    setCourse(c);
    return c;
  }, [courseId]);

  // After the session check, never alongside it: an expired access cookie is dropped by the browser,
  // so a parallel request would go out anonymous and miss what a logged-in viewer gets (preview ids).
  const viewerId = user?.id ?? null;
  useEffect(() => {
    if (checking) return;
    reloadCourse()
      .catch((e) => setError(getApiErrorMessage(e, 'Could not load the course.')))
      .finally(() => setLoading(false));
  }, [reloadCourse, checking, viewerId]);

  // students only ever see ready lessons; the instructor preview shows exactly the same
  const lessons = useMemo(() => course?.videos.filter((v) => v.status === 'READY') ?? [], [course]);
  const hiddenCount = (course?.videos.length ?? 0) - lessons.length;
  const canManage = Boolean(course && user && (course.instructorId === user.id || user.role === 'ADMIN'));

  // initial lesson: the one in ?lesson=, else the first unfinished one, else the first
  useEffect(() => {
    if (!lessons.length || activeId) return;
    const wanted = searchParams.get('lesson');
    const fromUrl = wanted ? lessons.find((l) => l.id === wanted) : undefined;
    const unfinished = lessons.find((l) => !progress[l.id]?.completed);
    setActiveId((fromUrl ?? unfinished ?? lessons[0])!.id);
  }, [lessons, activeId, searchParams, progress]);

  const active = lessons.find((l) => l.id === activeId) ?? null;
  const activeIndex = active ? lessons.indexOf(active) : -1;
  // whatever is on screen: an owned lesson, or a preview
  const playing = course?.canAccessVideos ? active : preview?.video ?? null;
  // captions for anyone who can watch it, the free first lesson logged out included (ai-service Q6)
  const playingId = playing?.id ?? null;
  const transcript = useLessonTranscript(playingId, !checking);
  const seekTo = useCallback((seconds: number) => playerRef.current?.seekTo(seconds, { play: true }), []);
  // a new lesson starts its transcript highlight from the top, not where the last one was
  useEffect(() => time.set(0), [playingId, time]);

  const playPreview = useCallback(
    async (entry: CurriculumEntry) => {
      if (!entry.videoId) return;
      setPreviewLoading(true);
      try {
        const video = await videosApi.getById(entry.videoId);
        setPreview({ position: entry.position, video });
        window.scrollTo({ top: 0, behavior: 'smooth' });
      } catch (e) {
        toast.error(getApiErrorMessage(e, 'Could not play this preview.'));
      } finally {
        setPreviewLoading(false);
      }
    },
    []
  );

  const select = useCallback(
    (lesson: CourseVideo) => {
      setActiveId(lesson.id);
      router.replace(`/courses/${courseId}?lesson=${lesson.id}`, { scroll: false });
      window.scrollTo({ top: 0, behavior: 'smooth' });
    },
    [courseId, router]
  );

  const neighbour = (i: number) => {
    const l = lessons[i];
    return l
      ? {
          title: l.title,
          onPlay: () => select(l),
          thumbnail: <LessonThumbnail video={l} className="h-full w-full" />,
        }
      : null;
  };

  const toggleTheater = (on: boolean) => {
    setTheater(on);
    try {
      window.localStorage.setItem(THEATER_KEY, on ? '1' : '0');
    } catch {
      // a preference, not state
    }
  };

  // the previous report per lesson, so only time actually played counts towards the week's total
  const lastReport = useRef<{ videoId: string; position: number } | null>(null);
  const onProgress = useCallback(
    (position: number, duration: number, ended: boolean) => {
      if (!user || !playing) return;
      const before = lastReport.current;
      const step = before?.videoId === playing.id ? position - before.position : 0;
      lastReport.current = { videoId: playing.id, position };
      const wasDone = Boolean(progress[playing.id]?.completed);
      const next = recordProgress(user.id, courseId, playing.id, position, duration, ended);
      recordActivity(user.id, ended ? 0 : step, !wasDone && Boolean(next[playing.id]?.completed));
      setProgress(next);
    },
    [user, playing, courseId, progress]
  );

  const share = async () => {
    const url = `${window.location.origin}/courses/${courseId}`;
    try {
      if (navigator.share) await navigator.share({ title: course?.title, url });
      else {
        await navigator.clipboard.writeText(url);
        toast.success('Link copied');
      }
    } catch {
      // the share sheet was dismissed
    }
  };

  const selfPath = `/courses/${courseId}`;

  if (checking || loading) {
    return (
      <main className="min-h-screen bg-background">
        <div className="mx-auto grid max-w-[1600px] gap-6 px-4 py-6 sm:px-6 lg:grid-cols-[minmax(0,1fr)_400px] lg:px-8">
          <div className="space-y-4">
            <Skeleton className="aspect-video w-full rounded-[14px]" />
            <Skeleton className="h-7 w-2/3" />
            <Skeleton className="h-4 w-1/3" />
          </div>
          <div className="space-y-4">
            <Skeleton className="h-32 w-full rounded-[14px]" />
            <Skeleton className="h-80 w-full rounded-[14px]" />
          </div>
        </div>
      </main>
    );
  }

  if (!course) {
    return (
      <ViewerShell user={user} next={selfPath}>
        <div className="mx-auto max-w-xl px-4 py-20">
          <EmptyState
            icon={<Film />}
            title="This course isn't available"
            description={error ?? 'It may have been unpublished or removed.'}
            action={
              <Button asChild variant="outline">
                <Link href={user ? '/dashboard' : '/'}>{user ? 'Browse courses' : 'Go home'}</Link>
              </Button>
            }
          />
        </div>
      </ViewerShell>
    );
  }

  const totalLength = lessons.reduce((s, l) => s + (l.duration ?? 0), 0);
  const curriculum = course.curriculum ?? [];
  // the first lesson is free for anyone (it carries its id even logged out); other previews need a login
  const firstPreview = curriculum.find((c) => c.videoId) ?? curriculum.find((c) => c.isPreview) ?? null;

  const previewPlayer =
    !course.canAccessVideos && preview ? (
      <div className="overflow-hidden rounded-[14px] border border-border">
        <div className="flex flex-wrap items-center justify-between gap-2 bg-highlight px-4 py-2 text-sm text-highlight-foreground">
          <span>
            <strong className="font-semibold">Free preview</strong> — {curriculum.length > 1 ? `buy to unlock all ${pluralize(curriculum.length, 'lesson')}` : 'buy the course to keep it'}
          </span>
          <button type="button" onClick={() => setPreview(null)} className="underline underline-offset-4">
            Close preview
          </button>
        </div>
        <VideoPlayer
          key={preview.video.id}
          src={masterPlaylistUrl(preview.video)}
          title={preview.video.title}
          shortcuts="global"
          autoPlay
          startAt={resumePosition(progress[preview.video.id])}
          onProgress={onProgress}
          captionsUrl={transcript.captionsUrl}
          maxHeightVh={72}
        />
      </div>
    ) : null;
  const quality = topQuality(lessons);
  const aboutLong = course.description.length > 280;

  const player = active ? (
    <VideoPlayer
      key={active.id}
      ref={playerRef}
      src={masterPlaylistUrl(active)}
      title={active.title}
      previous={neighbour(activeIndex - 1)}
      next={neighbour(activeIndex + 1)}
      theater={theater}
      onTheaterChange={toggleTheater}
      shortcuts="global"
      autoPlay={Boolean(searchParams.get('lesson'))}
      startAt={resumePosition(progress[active.id])}
      onProgress={onProgress}
      captionsUrl={transcript.captionsUrl}
      onTimeUpdate={time.set}
      maxHeightVh={theater ? 82 : 72}
    />
  ) : null;

  const lockedHero = (
    <CourseCover id={course.id} title={course.title} thumbnail={course.thumbnail} coverVideoId={course.coverVideoId ?? course.videos.find((v) => v.status === "READY")?.id ?? null} size="lg" className="aspect-video w-full rounded-[14px]">
      <div className="absolute inset-0 grid place-items-center bg-black/45">
        <div className="flex flex-col items-center gap-3 text-center">
          <span className="grid h-14 w-14 place-items-center rounded-full bg-black/60 ring-1 ring-foreground/20">
            <Lock className="h-6 w-6" />
          </span>
          <p className="text-sm font-medium text-white/90">
            {curriculum.length ? `${pluralize(curriculum.length, 'lesson')} waiting for you` : 'Lessons are on the way'}
          </p>
          {firstPreview ? (
            firstPreview.videoId ? (
              <Button size="sm" variant="secondary" className="gap-2" onClick={() => playPreview(firstPreview)} disabled={previewLoading}>
                {previewLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />} Watch a free preview
              </Button>
            ) : (
              <Button size="sm" variant="secondary" asChild>
                <Link href={`/login?next=${encodeURIComponent(selfPath)}`}>Log in to watch a free preview</Link>
              </Button>
            )
          ) : null}
        </div>
      </div>
    </CourseCover>
  );

  const purchase = (
    <Suspense fallback={null}>
      {user ? <BuyCourse course={course} reloadCourse={reloadCourse} /> : <LoginToBuy course={course} />}
    </Suspense>
  );

  const details = (
    <div className="space-y-6">
      <div className="space-y-3">
        <h1 className="text-2xl font-semibold tracking-tight sm:text-[1.75rem]">
          {active && course.canAccessVideos ? active.title : course.title}
        </h1>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <span className="grid h-10 w-10 place-items-center rounded-full bg-foreground/[0.08] text-sm font-semibold text-foreground">
              {(course.instructor?.name || 'In').slice(0, 2).toUpperCase()}
            </span>
            <div className="leading-tight">
              <p className="font-semibold">{course.instructor?.name || 'Instructor'}</p>
              <p className="text-xs text-muted-foreground">
                {active && course.canAccessVideos ? (
                  <>
                    {course.title} · Lesson {activeIndex + 1} of {lessons.length}
                  </>
                ) : (
                  'Instructor'
                )}
              </p>
            </div>
          </div>
          <Button variant="outline" size="sm" onClick={share} className="gap-2">
            <Share2 className="h-4 w-4" /> Share
          </Button>
        </div>
      </div>

      <section className="space-y-3 rounded-[14px] border border-border bg-background p-5">
        <div className="flex flex-wrap gap-2">
          <Badge tone={course.canAccessVideos ? 'success' : 'primary'}>
            {course.canAccessVideos ? (canManage ? 'Your course' : 'Owned') : formatPrice(course.price, course.currency)}
          </Badge>
          <Badge>
            <Layers className="h-3 w-3" /> {pluralize(course.canAccessVideos ? lessons.length : curriculum.length, 'lesson')}
          </Badge>
          {totalLength || curriculum.some((c) => c.duration) ? (
            <Badge>
              <Clock className="h-3 w-3" />
              {courseLength(totalLength || curriculum.reduce((s, c) => s + (c.duration ?? 0), 0))}
            </Badge>
          ) : null}
          {quality ? (
            <Badge>
              <Sparkles className="h-3 w-3" /> Up to {quality}
            </Badge>
          ) : null}
        </div>
        <h2 className="pt-1 font-semibold">About this course</h2>
        <p className={cn('whitespace-pre-line text-sm leading-relaxed text-muted-foreground', !aboutOpen && aboutLong && 'line-clamp-4')}>
          {course.description}
        </p>
        {aboutLong ? (
          <button type="button" onClick={() => setAboutOpen((o) => !o)} className="text-sm font-medium text-foreground underline decoration-foreground/30 underline-offset-4 hover:decoration-foreground">
            {aboutOpen ? 'Show less' : 'Show more'}
          </button>
        ) : null}
      </section>

      {!course.canAccessVideos && curriculum.length ? (
        <CurriculumList
          courseId={course.id}
          curriculum={curriculum}
          playingPosition={preview?.position ?? null}
          onPlayPreview={playPreview}
          loginHref={user ? undefined : `/login?next=${encodeURIComponent(selfPath)}`}
        />
      ) : null}
    </div>
  );

  const rail = course.canAccessVideos ? (
    <div className="space-y-4">
      <ProgressCard lessons={lessons} progress={progress} activeId={activeId} onPlay={select} />
      {lessons.length ? (
        <LessonRail
          lessons={
            <LessonPlaylist
              lessons={lessons}
              activeId={activeId}
              progress={progress}
              onSelect={select}
              hiddenCount={canManage ? hiddenCount : 0}
              className="rounded-none border-0"
            />
          }
          // keyed so a new lesson's transcript starts unfiltered and following the playhead
          transcript={<TranscriptPanel key={playingId} transcript={transcript} time={time} onSeek={seekTo} />}
        />
      ) : null}
    </div>
  ) : (
    purchase
  );

  const noLessons = course.canAccessVideos && lessons.length === 0 && (
    <EmptyState
      icon={<Film />}
      title="No lessons to watch yet"
      description={canManage ? 'Add a lesson in the studio — it appears here once it has finished processing.' : 'The instructor is still preparing this course. Check back soon.'}
      action={
        canManage ? (
          <Button asChild>
            <Link href={`/courses/${course.id}/manage`}>Open studio</Link>
          </Button>
        ) : undefined
      }
      className="aspect-video justify-center"
    />
  );

  return (
    <ViewerShell user={user} next={selfPath}>
      {canManage ? <InstructorPreviewBar courseId={course.id} published={course.isPublished} /> : null}
      <div className="mx-auto max-w-[1600px] px-4 py-5 sm:px-6 lg:px-8">
        <nav className="mb-4 flex items-center gap-1.5 text-sm text-muted-foreground" aria-label="Breadcrumb">
          <Link href={user ? '/dashboard' : '/'} className="transition-colors hover:text-foreground">
            Home
          </Link>
          <ChevronRight className="h-3.5 w-3.5" />
          <span className="truncate text-foreground/80">{course.title}</span>
        </nav>

        {theater && course.canAccessVideos ? (
          <div className="space-y-6">
            <div className="-mx-4 bg-black sm:-mx-6 lg:-mx-8">{player}</div>
            <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_400px]">
              {details}
              {rail}
            </div>
          </div>
        ) : (
          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_400px]">
            <div className="min-w-0 space-y-6">
              {course.canAccessVideos ? player ?? noLessons : previewPlayer ?? lockedHero}
              {details}
            </div>
            <aside className="space-y-4 lg:sticky lg:top-20">{rail}</aside>
          </div>
        )}
      </div>
    </ViewerShell>
  );
}

export default function CourseDetailPage() {
  // useSearchParams needs a Suspense boundary under the App Router
  return (
    <Suspense fallback={null}>
      <CoursePage />
    </Suspense>
  );
}
