import { aiClient } from './client';
import { endpoints } from './endpoints';

export interface AiFailedLesson {
  videoId: string;
  courseId: string;
  /** null when the catalogue could not be asked */
  title: string | null;
  errorCode: string | null;
  errorMessage: string | null;
  attempts: number;
  updatedAt: string;
}

export interface AiLessonsOverview {
  counts: { pending: number; processing: number; ready: number; noAudio: number; failed: number };
  /** when the oldest lesson still waiting or in progress was queued */
  oldestWaitingSince: string | null;
  /** newest first, at most 50 */
  failedLessons: AiFailedLesson[];
}

export interface AiOverview {
  lessons: AiLessonsOverview;
}

export interface AiReprocessResult {
  videoId: string;
  status: 'PENDING';
}

export interface AiReconcileResult {
  scanned: number;
  queued: number;
  reindexed: number;
  removed: number;
}

/** Admin only — ai-service answers 403 to anyone else. */
export const aiAdminApi = {
  async overview(): Promise<AiOverview> {
    const { data } = await aiClient.get<AiOverview>(endpoints.aiAdmin.overview);
    return data;
  },
  async reprocess(videoId: string): Promise<AiReprocessResult> {
    const { data } = await aiClient.post<AiReprocessResult>(endpoints.aiAdmin.reprocess(videoId));
    return data;
  },
  async reconcile(): Promise<AiReconcileResult> {
    const { data } = await aiClient.post<AiReconcileResult>(endpoints.aiAdmin.reconcile);
    return data;
  },
};
