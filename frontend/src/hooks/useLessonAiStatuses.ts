'use client';

import { useEffect, useState } from 'react';
import { aiApi, type AiLessonState } from '@/lib/api';
import { isAiWorking } from '@/lib/ai-status';

const POLL_MS = 15_000;
const POLL_BUDGET_MS = 60 * 60_000;
const NONE: ReadonlyMap<string, AiLessonState> = new Map();

/**
 * Studio's AI status per lesson, by video id. `readyIds` (comma-separated) are the course's READY
 * lessons; it asks again while any of them is still being worked on, or not picked up yet (the
 * `video.ready` event can land after Studio first asks). If ai-service cannot be reached the map is
 * empty and Studio simply shows no chips.
 */
export function useLessonAiStatuses(courseId: string | null, readyIds: string): ReadonlyMap<string, AiLessonState> {
  const [states, setStates] = useState<ReadonlyMap<string, AiLessonState>>(NONE);

  useEffect(() => {
    if (!courseId) return;
    const expected = readyIds ? readyIds.split(',') : [];
    const controller = new AbortController();
    const deadline = Date.now() + POLL_BUDGET_MS;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const load = async (): Promise<void> => {
      let lessons: AiLessonState[];
      try {
        lessons = await aiApi.lessonStatuses(courseId, controller.signal);
      } catch {
        // ai-service down or no access: no chips, no error
        if (!controller.signal.aborted) setStates(NONE);
        return;
      }
      if (controller.signal.aborted) return;
      const byId = new Map(lessons.map((l) => [l.videoId, l]));
      setStates(byId);
      const waiting = lessons.some((l) => isAiWorking(l.status)) || expected.some((id) => !byId.has(id));
      if (waiting && Date.now() + POLL_MS < deadline) timer = setTimeout(tick, POLL_MS);
    };
    const tick = () => {
      if (document.visibilityState === 'hidden') timer = setTimeout(tick, POLL_MS);
      else void load();
    };

    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [courseId, readyIds]);

  return states;
}
