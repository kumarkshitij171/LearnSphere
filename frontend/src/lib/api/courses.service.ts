import { apiClient } from './client';
import { endpoints } from './endpoints';

export type VideoStatus = 'UPLOADED' | 'TRANSCODING' | 'READY' | 'FAILED';

export interface CourseSummary {
  id: string;
  title: string;
  description: string;
  price: number;
  /** ISO 4217; the catalogue's single source for how a price is shown. */
  currency: string;
  thumbnail?: string | null;
  /** the first ready lesson, whose poster frame is the course's cover; null until one is ready */
  coverVideoId?: string | null;
  isPublished: boolean;
  instructorId: string;
  instructor?: { id: string; name: string; avatar?: string | null };
  _count?: { videos: number; enrollments?: number };
  createdAt: string;
}

/** Why a lesson failed, set by the transcoder (video-transcoder/SYSTEM_DESIGN.md §7.1). */
export type LessonErrorCode = 'CORRUPT_OR_UNSUPPORTED' | 'SOURCE_MISSING' | 'GAVE_UP' | 'UNKNOWN';

export interface CourseVideo {
  id: string;
  title: string;
  description?: string | null;
  status: VideoStatus;
  hlsMasterPath?: string | null;
  duration?: number | null;
  fileName?: string | null;
  fileSize?: number | null;
  createdAt?: string;
  metadata?: { error?: string; errorCode?: LessonErrorCode } | null;
  resolutions?: Array<{ label: string; width: number; height: number; bandwidth: number }> | null;
  /** S3 key of an uploaded thumbnail; null = the transcoder's poster frame */
  thumbnail?: string | null;
  /** free to watch for any logged-in user (paid courses, at most MAX_PREVIEWS) */
  isPreview?: boolean;
}

export const MAX_PREVIEWS = 2;

/** Where to PUT a thumbnail image, and the key to confirm afterwards. */
export interface ThumbnailPresign {
  uploadUrl: string;
  key: string;
}

export interface CurriculumEntry {
  /** 1-based over the course's ready lessons */
  position: number;
  title: string;
  duration: number | null;
  /** id-free backend path: `/api/v1/courses/:id/lessons/:position/thumbnail?v=…` */
  thumbnailUrl: string;
  isPreview: boolean;
  /** only on a preview, only for a logged-in viewer — what makes it playable */
  videoId?: string;
}

export interface CourseDetail extends CourseSummary {
  enrolled: boolean;
  canAccessVideos: boolean;
  videos: CourseVideo[];
  /** ready lessons for every viewer, logged out included — never a lesson id (it is a stream key) */
  curriculum?: CurriculumEntry[];
}

export interface CreateCoursePayload {
  title: string;
  description: string;
  price?: number;
}

export const coursesApi = {
  async list(): Promise<CourseSummary[]> {
    const { data } = await apiClient.get(endpoints.courses.list);
    return data?.courses ?? [];
  },
  async enrolled(): Promise<CourseSummary[]> {
    const { data } = await apiClient.get(endpoints.courses.enrolled);
    return data?.courses ?? [];
  },
  async mine(): Promise<CourseSummary[]> {
    const { data } = await apiClient.get(endpoints.courses.mine);
    return data?.courses ?? [];
  },
  async getById(id: string): Promise<CourseDetail> {
    const { data } = await apiClient.get(endpoints.courses.byId(id));
    return data.course;
  },
  async create(payload: CreateCoursePayload): Promise<CourseSummary> {
    const { data } = await apiClient.post(endpoints.courses.create, payload);
    return data.course;
  },
  update(id: string, payload: Partial<CreateCoursePayload> & { isPublished?: boolean }) {
    return apiClient.patch(endpoints.courses.byId(id), payload);
  },
  remove(id: string) {
    return apiClient.delete(endpoints.courses.byId(id));
  },
  async presignThumbnail(id: string, contentType: string): Promise<ThumbnailPresign> {
    const { data } = await apiClient.post(endpoints.courses.thumbnailPresign(id), { contentType });
    return { uploadUrl: data.uploadUrl, key: data.key };
  },
  async setThumbnail(id: string, key: string): Promise<string> {
    const { data } = await apiClient.put(endpoints.courses.thumbnail(id), { key });
    return data.thumbnail;
  },
  removeThumbnail(id: string) {
    return apiClient.delete(endpoints.courses.thumbnail(id));
  },
  /** Instructor/admin grant. Students get 402 { requiresOrder } and must buy through ordersApi. */
  grant(id: string, userId: string) {
    return apiClient.post(endpoints.courses.enroll(id), { userId });
  },
};
