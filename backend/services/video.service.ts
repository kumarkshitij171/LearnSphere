
import { prisma } from '../utils/prisma';
import { publishVideoUploaded } from './kafka.service';
import { deleteS3Prefix, deleteVideoS3Artifacts } from './s3.service';
import { removeThumbnail } from './asset.service';
import type { RenditionReport, TranscodeErrorCode } from '../utils/validation';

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
  await prisma.video.update({
    where: { id: input.videoId },
    data: {
      status: input.status,
      hlsMasterPath: input.hlsMasterPath ?? null,
      ...(input.duration !== undefined && { duration: input.duration }),
      ...(input.resolutions && { resolutions: input.resolutions }),
      ...(Object.keys(failure).length > 0 && { metadata: failure }),
    },
  });

  return prisma.video.findUnique({ where: { id: input.videoId } });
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
        orderBy: [{ createdAt: 'asc' }, { id: 'asc' }],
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
  await publishVideoUploaded({
    videoId: video.id,
    userId: video.userId,
    bucket,
    key: video.originalKey,
    inputS3Path: `s3://${bucket}/${video.originalKey}`,
  });
  return updated;
};

