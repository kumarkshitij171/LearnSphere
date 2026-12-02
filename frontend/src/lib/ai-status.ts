import type { AiLessonStatus } from '@/lib/api';

/** Still being worked on: worth asking again. */
export const isAiWorking = (status: AiLessonStatus) => status === 'PENDING' || status === 'PROCESSING';

/** A failed lesson's reason in a few words (ai-service SYSTEM_DESIGN.md §16). */
export function aiFailureReason(code: string | null): string {
  switch (code) {
    case 'SOURCE_MISSING':
      return 'processed video missing';
    case 'CORRUPT_MEDIA':
      return 'audio unreadable';
    case 'GAVE_UP':
      return 'kept failing';
    case null:
      return 'unknown error';
    default:
      return code;
  }
}
