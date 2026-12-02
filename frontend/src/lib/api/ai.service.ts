import { aiClient } from './client';
import { endpoints } from './endpoints';

/** A lesson's state in ai-service (its SYSTEM_DESIGN.md §14.1); a removed lesson never reaches the browser. */
export type AiLessonStatus = 'PENDING' | 'PROCESSING' | 'READY' | 'NO_AUDIO' | 'FAILED';

export interface TranscriptSegment {
  startMs: number;
  endMs: number;
  text: string;
}

export interface LessonTranscript {
  status: AiLessonStatus;
  /** empty unless READY */
  segments: TranscriptSegment[];
  /** the summary arrives with the tutor (Phase 2a) */
  summary: null;
}

/** One lesson's AI status, for Studio. */
export interface AiLessonState {
  videoId: string;
  status: AiLessonStatus;
  /** SOURCE_MISSING, CORRUPT_MEDIA, GAVE_UP — others may be added */
  errorCode: string | null;
  updatedAt: string;
}

export const aiApi = {
  /** Anyone who can watch the lesson — logged out too, for a course's free first lesson. */
  async transcript(videoId: string, signal: AbortSignal): Promise<LessonTranscript> {
    const { data } = await aiClient.get<LessonTranscript>(endpoints.ai.transcript(videoId), { signal });
    return data;
  },
  /** The course's instructor or an admin. A lesson missing from the list has not been picked up yet. */
  async lessonStatuses(courseId: string, signal: AbortSignal): Promise<AiLessonState[]> {
    const { data } = await aiClient.get<{ lessons: AiLessonState[] }>(endpoints.ai.lessonStatuses(courseId), { signal });
    return data.lessons;
  },
};
