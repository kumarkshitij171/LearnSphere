
import { VideoStatus, type Prisma } from '@prisma/client';
import { prisma } from '../utils/prisma';
import { publishVideoLifecycle, publishVideoUploaded } from './kafka.service';
import { deleteS3Prefix, deleteVideoS3Artifacts } from './s3.service';
import { removeThumbnail } from './asset.service';
import type { RenditionReport, TranscodeErrorCode } from '../utils/validation';

// The one definition of lesson order (SYSTEM_DESIGN.md Part VI D5): READY lessons by createdAt,
// then id. Curriculum positions, position thumbnails, the free first lesson and the internal
// lesson routes all use it.
export const LESSON_ORDER: Prisma.VideoOrderByWithRelationInput[] = [{ createdAt: 'asc' }, { id: 'asc' }];

// Numbers lessons already in LESSON_ORDER: 1-based over READY lessons, the rest dropped.
export const withPositions = <T extends { status: VideoStatus }>(lessons: readonly T[]) =>
  lessons.filter((l) => l.status === VideoStatus.READY).map((l, i) => ({ ...l, position: i + 1 }));

export type FreePreview = 'ANYONE' | 'LOGGED_IN';

// Who may watch a lesson without full access (owner, admin, enrolled). Playback and the internal
// lesson route both decide with this, so they cannot drift (Part V D7, Part VI D7).
export const freePreviewFor = (lesson: {
  published: boolean;
  isFirstReadyLesson: boolean;
  isPreview: boolean;
}): FreePreview | null => {
  if (!lesson.published) return null;
  if (lesson.isFirstReadyLesson) return 'ANYONE';
  return lesson.isPreview ? 'LOGGED_IN' : null;
};

export interface CreateVideoInput {
  videoId: string;
  userId: string;
  courseId: string;
  originalKey: string;
  title: string;
  description?: string;
  duration?: number;
  mimeType: string;
  fileName?: string;
  fileSize?: number;
}

export const createVideoRecord = async (input: CreateVideoInput) => {
  const bucket = process.env.S3_RAW_VIDEO_BUCKET;
  if (!bucket) {
    throw new Error('S3_RAW_VIDEO_BUCKET is not configured');
  }

  const video = await prisma.video.create({
    data: {
      id: input.videoId,
      userId: input.userId,
      courseId: input.courseId,
      originalKey: input.originalKey,
      title: input.title,
      description: input.description ?? null,
      duration: input.duration ?? null,
      mimeType: input.mimeType,
      fileName: input.fileName ?? null,
      fileSize: input.fileSize ?? null,
      status: 'UPLOADED',
      resolutions: [],
    },
  });

  const inputS3Path = `s3://${bucket}/${input.originalKey}`;
  await publishVideoUploaded({
    videoId: input.videoId,
    userId: input.userId,
    bucket,
    key: input.originalKey,
    inputS3Path,
  });

  return video;
};

export interface MarkProcessedInput {
  videoId: string;
  status: 'TRANSCODING' | 'READY' | 'FAILED';
  hlsMasterPath?: string;
  error?: string;
  errorCode?: TranscodeErrorCode;
  duration?: number;
  resolutions?: RenditionReport[];
}

// null when the video is gone (deleted mid-transcode), so the caller can answer 404
export const markVideoProcessed = async (input: MarkProcessedInput) => {
  const video = await prisma.video.findUnique({
    where: { id: input.videoId },
  });

  if (!video) return null;

  const failure = {
    ...(input.error && { error: input.error }),
    ...(input.errorCode && { errorCode: input.errorCode }),
  };
  const data = {
    status: input.status,
    hlsMasterPath: input.hlsMasterPath ?? null,
    ...(input.duration !== undefined && { duration: input.duration }),
    ...(input.resolutions && { resolutions: input.resolutions }),
    ...(Object.keys(failure).length > 0 && { metadata: failure }),
  };

  // Only a transition into READY is new content. The conditional update lets exactly one of two
  // racing READY reports win; a repeated report takes the plain update and announces nothing.
  const becameReady =
    input.status === VideoStatus.READY &&
    (
      await prisma.video.updateMany({
        where: { id: input.videoId, status: { not: VideoStatus.READY } },
        data: { ...data, readyAt: new Date() },
      })
    ).count === 1;
  if (!becameReady) {
    await prisma.video.update({ where: { id: input.videoId }, data });
  }

  const updated = await prisma.video.findUnique({ where: { id: input.videoId } });
  if (becameReady && updated?.readyAt && updated.hlsMasterPath) {
    await publishVideoLifecycle({
      eventType: 'video.ready',
      videoId: updated.id,
      courseId: updated.courseId,
      readyAt: updated.readyAt.toISOString(),
      hlsMasterPath: updated.hlsMasterPath,
      duration: updated.duration,
    });
  }
  return updated;
};

export const getVideoById = async (videoId: string) => {
  return prisma.video.findUnique({
    where: { id: videoId },
    include: {
      user: { select: { id: true, name: true, email: true } },
      Course: { select: { id: true, isPublished: true, price: true } },
    },
  });
};

// --- Lesson lookups for ai-service (SYSTEM_DESIGN.md Part VI §26.3). Facts only: no originalKey,
// no uploader, nothing about a user. A draft course's lessons are returned; the caller decides.

const catalogueLessonSelect = {
  id: true,
  courseId: true,
  title: true,
  description: true,
  duration: true,
  status: true,
  hlsMasterPath: true,
  readyAt: true,
  createdAt: true,
  isPreview: true,
} satisfies Prisma.VideoSelect;

const catalogueCourseSelect = {
  id: true,
  title: true,
  isPublished: true,
  instructorId: true,
} satisfies Prisma.CourseSelect;

type CatalogueLessonRow = Prisma.VideoGetPayload<{ select: typeof catalogueLessonSelect }>;

const toCatalogueLesson = (v: CatalogueLessonRow, position: number | null) => ({
  videoId: v.id,
  courseId: v.courseId,
  title: v.title,
  description: v.description,
  duration: v.duration,
  status: v.status,
  hlsMasterPath: v.hlsMasterPath,
  readyAt: v.readyAt,
  createdAt: v.createdAt,
  position,
});

// A course is read whole, never paged; this only bounds the query (REVIEW.md §5.1).
export const COURSE_LESSONS_MAX = 1000;

const readyLessonPosition = async (courseId: string, videoId: string) => {
  const ready = await prisma.video.findMany({
    where: { courseId, status: VideoStatus.READY },
    orderBy: LESSON_ORDER,
    take: COURSE_LESSONS_MAX,
    select: { id: true, status: true },
  });
  return withPositions(ready).find((l) => l.id === videoId)?.position ?? null;
};

// One lesson, with its course and who may watch it without full access.
export const getLessonForCatalogue = async (videoId: string) => {
  const video = await prisma.video.findUnique({
    where: { id: videoId },
    select: { ...catalogueLessonSelect, Course: { select: catalogueCourseSelect } },
  });
  if (!video) return null;

  const { Course: course, ...lesson } = video;
  const position =
    lesson.courseId && lesson.status === VideoStatus.READY
      ? await readyLessonPosition(lesson.courseId, lesson.id)
      : null;
  return {
    ...toCatalogueLesson(lesson, position),
    course,
    freePreview: freePreviewFor({
      published: course?.isPublished === true,
      isFirstReadyLesson: position === 1,
      isPreview: lesson.isPreview,
    }),
  };
};

// Every lesson of one course in LESSON_ORDER, numbered over its READY ones. Not paged: a course
// has tens of lessons.
export const listCourseLessonsForCatalogue = async (courseId: string, readyOnly: boolean) => {
  const rows = await prisma.video.findMany({
    where: { courseId, ...(readyOnly && { status: VideoStatus.READY }) },
    orderBy: LESSON_ORDER,
    take: COURSE_LESSONS_MAX,
    select: catalogueLessonSelect,
  });
  const positions = new Map(withPositions(rows).map((l) => [l.id, l.position]));
  return rows.map((v) => toCatalogueLesson(v, positions.get(v.id) ?? null));
};

export interface LessonCursor {
  createdAt: Date;
  id: string;
}

// Opaque to callers; a keyset (createdAt, id), so a lesson deleted between pages cannot end the walk.
export const encodeLessonCursor = (c: LessonCursor) =>
  Buffer.from(`${c.createdAt.getTime()}.${c.id}`).toString('base64url');

export const decodeLessonCursor = (cursor: string): LessonCursor | null => {
  const raw = Buffer.from(cursor, 'base64url').toString('utf8');
  const dot = raw.indexOf('.');
  const ms = Number(raw.slice(0, dot));
  const id = raw.slice(dot + 1);
  if (dot < 1 || !Number.isSafeInteger(ms) || ms < 0 || id.length === 0 || id.length > 64) return null;
  return { createdAt: new Date(ms), id };
};

// Every READY lesson of every course, a page at a time, for ai-service's reconcile sweep. Position
// is null here: it only means something within one course.
export const listReadyLessonsForCatalogue = async (limit: number, after: LessonCursor | null) => {
  const rows = await prisma.video.findMany({
    where: {
      status: VideoStatus.READY,
      ...(after && {
        OR: [{ createdAt: { gt: after.createdAt } }, { createdAt: after.createdAt, id: { gt: after.id } }],
      }),
    },
    orderBy: LESSON_ORDER,
    take: limit + 1,
    select: catalogueLessonSelect,
  });
  const page = rows.slice(0, limit);
  const last = page[page.length - 1];
  return {
    lessons: page.map((v) => toCatalogueLesson(v, null)),
    nextCursor: rows.length > limit && last ? encodeLessonCursor(last) : null,
  };
};

export const findVideoThumbnail = (videoId: string) =>
  prisma.video.findUnique({ where: { id: videoId }, select: { id: true, thumbnail: true } });

export interface UpdateVideoInput {
  title?: string;
  description?: string | null;
  thumbnail?: string | null;
}

export const updateVideoRecord = async (videoId: string, data: UpdateVideoInput) =>
  prisma.video.update({ where: { id: videoId }, data });

export const MAX_PREVIEWS_PER_COURSE = 2;

// Edit a lesson and its preview flag together. Turning a preview on locks the course row first, so
// two concurrent toggles cannot both pass the count. A failed lesson does not use up the cap, and
// neither does the first lesson, which is always free (SYSTEM_DESIGN.md D8).
export const updateLessonWithPreview = (
  videoId: string,
  courseId: string,
  data: UpdateVideoInput,
  isPreview: boolean
) =>
  prisma.$transaction(async (tx) => {
    if (isPreview) {
      await tx.$queryRaw`SELECT id FROM "Course" WHERE id = ${courseId} FOR UPDATE`;
      const first = await tx.video.findFirst({
        where: { courseId, status: 'READY' },
        orderBy: LESSON_ORDER,
        select: { id: true },
      });
      const others = await tx.video.count({
        where: {
          courseId,
          isPreview: true,
          status: { not: 'FAILED' },
          id: { notIn: [videoId, ...(first ? [first.id] : [])] },
        },
      });
      if (others >= MAX_PREVIEWS_PER_COURSE) return { ok: false as const, reason: 'PREVIEW_LIMIT' as const };
    }
    const video = await tx.video.update({ where: { id: videoId }, data: { ...data, isPreview } });
    return { ok: true as const, video };
  });

// Removes transcode jobs + the video row, then best-effort deletes its S3 artifacts and thumbnail.
export const deleteVideoRecord = async (videoId: string) => {
  const video = await prisma.video.findUnique({ where: { id: videoId } });
  if (!video) return null;

  await prisma.videoTranscodeJob.deleteMany({ where: { videoId } });
  await prisma.video.delete({ where: { id: videoId } });
  await publishVideoLifecycle({ eventType: 'video.removed', videoId, courseId: video.courseId, reason: 'DELETED' });
  await deleteVideoS3Artifacts(video.originalKey, video.id);
  await removeThumbnail('lesson', video.id, video.thumbnail);

  return video;
};

export interface ReplacementFile {
  mimeType: string;
  fileName?: string;
  fileSize?: number;
}

/**
 * Sends a lesson through transcoding again — after its file was replaced, or to retry a failure.
 * The lesson keeps its id, title and position; its old renditions are removed first so a smaller
 * new ladder cannot leave stale higher rungs behind.
 */
export const requeueVideo = async (
  video: { id: string; userId: string; originalKey: string },
  file?: ReplacementFile
) => {
  const bucket = process.env.S3_RAW_VIDEO_BUCKET;
  if (!bucket) throw new Error('S3_RAW_VIDEO_BUCKET is not configured');
  const processedBucket = process.env.S3_PROCESSED_VIDEO_BUCKET || 'processed-video';
  await deleteS3Prefix(processedBucket, `${video.id}/`).catch((error) =>
    console.error('[S3] Could not clear old renditions before re-transcoding:', error)
  );

  const updated = await prisma.video.update({
    where: { id: video.id },
    data: {
      status: 'UPLOADED',
      hlsMasterPath: null,
      readyAt: null,
      duration: null,
      resolutions: [],
      metadata: {},
      ...(file && {
        mimeType: file.mimeType,
        fileName: file.fileName ?? null,
        fileSize: file.fileSize ?? null,
      }),
    },
  });
  await publishVideoLifecycle({
    eventType: 'video.removed',
    videoId: video.id,
    courseId: updated.courseId,
    reason: file ? 'REPLACED' : 'RETRANSCODE',
  });
  await publishVideoUploaded({
    videoId: video.id,
    userId: video.userId,
    bucket,
    key: video.originalKey,
    inputS3Path: `s3://${bucket}/${video.originalKey}`,
  });
  return updated;
};

