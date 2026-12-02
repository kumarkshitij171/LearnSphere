'use client';

import { useEffect, useState } from 'react';
import { aiApi, type AiLessonStatus, type LessonTranscript, type TranscriptSegment } from '@/lib/api';
import { isAiWorking } from '@/lib/ai-status';
import { buildWebVtt } from '@/lib/captions';

const POLL_MS = 15_000;
// a lesson is usually transcribed in minutes; past this the page stops asking until the next visit
const POLL_BUDGET_MS = 60 * 60_000;
const NO_SEGMENTS: readonly TranscriptSegment[] = [];

interface Loaded {
  videoId: string;
  /** null: no transcript to show — no access, ai-service unreachable, or the lesson is not ready */
  transcript: LessonTranscript | null;
}

export interface LessonTranscriptState {
  /** null while loading, and when there is no transcript to show */
  status: AiLessonStatus | null;
  segments: readonly TranscriptSegment[];
  /** a WebVTT blob for the player's captions <track>, once the transcript is ready */
  captionsUrl: string | null;
  loading: boolean;
}

/**
 * A lesson's transcript, re-checked while it is still being made. One request serves the
 * captions and the Transcript tab (ai-service D5). Any error simply means no transcript.
 */
export function useLessonTranscript(videoId: string | null, enabled = true): LessonTranscriptState {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [captions, setCaptions] = useState<{ videoId: string; url: string } | null>(null);

  useEffect(() => {
    if (!enabled || !videoId) return;
    const controller = new AbortController();
    const deadline = Date.now() + POLL_BUDGET_MS;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const load = async (): Promise<void> => {
      let transcript: LessonTranscript | null = null;
      try {
        transcript = await aiApi.transcript(videoId, controller.signal);
      } catch {
        // no access, not ready, or ai-service down: the player simply has no captions
      }
      if (controller.signal.aborted) return;
      setLoaded({ videoId, transcript });
      if (transcript && isAiWorking(transcript.status) && Date.now() + POLL_MS < deadline) {
        timer = setTimeout(tick, POLL_MS);
      }
    };
    // a hidden tab waits its turn instead of asking
    const tick = () => {
      if (document.visibilityState === 'hidden') timer = setTimeout(tick, POLL_MS);
      else void load();
    };

    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [videoId, enabled]);

  const current = loaded && loaded.videoId === videoId ? loaded.transcript : null;
  const ready = current?.status === 'READY' ? current.segments : null;

  useEffect(() => {
    if (!videoId || !ready || ready.length === 0) return;
    const url = URL.createObjectURL(new Blob([buildWebVtt(ready)], { type: 'text/vtt' }));
    setCaptions({ videoId, url });
    return () => {
      URL.revokeObjectURL(url);
      setCaptions(null);
    };
  }, [videoId, ready]);

  return {
    status: current ? current.status : null,
    segments: ready ?? NO_SEGMENTS,
    captionsUrl: captions && captions.videoId === videoId ? captions.url : null,
    loading: Boolean(enabled && videoId) && loaded?.videoId !== videoId,
  };
}
