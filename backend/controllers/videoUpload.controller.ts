import { NextFunction, Request, Response } from 'express';
import { catchAsyncError } from '../middleware/catchAsyncError';
import ErrorHandler from '../utils/ErrorHandler';
import {
  deleteS3Object,
  generatePresignedUploadURL,
  generatePresignedUploadURLForVideo,
  rawVideoKey,
  s3ObjectExists,
  s3ObjectSize,
} from '../services/s3.service';

// One presigned PUT tops out at 5 GB; the Studio says the same (frontend/src/lib/upload.ts).
export const MAX_VIDEO_BYTES = 5 * 1024 ** 3;
const VIDEO_CONTENT_TYPE = /^video\/[a-z0-9.+-]{1,64}$/i;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
import {
  createVideoRecord,
  markVideoProcessed,
  getVideoById,
  updateVideoRecord,
  deleteVideoRecord,
  requeueVideo,
  findVideoThumbnail,
  updateLessonWithPreview,
  freePreviewFor,
  MAX_PREVIEWS_PER_COURSE,
} from '../services/video.service';
import { VideoStatus } from '@prisma/client';
import {
  THUMBNAIL_REDIRECT_HEADERS,
  isThumbnailKeyFor,
  presignThumbnailDownload,
  presignThumbnailUpload,
  removeThumbnail,
  verifyThumbnailUpload,
} from '../services/asset.service';
import { findFirstReadyLessonId, isEnrolled } from '../services/course.service';
import { transcodeReportExtras } from '../utils/validation';
import { randomUUID } from 'crypto';

/** Legacy: presigned URL with random key (uploads/userId/uuid-filename). */
export const generatePresignedURL = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const userId = req?.user?.id;
    if (!userId) {
      return next(new ErrorHandler(400, 'User not found'));
    }
    const { fileName, contentType } = req.body;
    if (!fileName || !contentType) {
      return next(new ErrorHandler(400, 'fileName and contentType are required'));
    }
    const { url, key } = await generatePresignedUploadURL(fileName, contentType, userId);
    return res.status(200).json({ url, key });
  }
);

/**
 * POST /videos/presign
 * Returns videoId + presigned URL for uploading original video. Key = videoId/original.mp4.
 * Frontend: 1) call this → 2) PUT to url → 3) POST /videos with metadata.
 */
export const presignVideoUpload = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const userId = req?.user?.id;
    if (!userId) {
      return next(new ErrorHandler(400, 'User not found'));
    }
    const contentType = req.body?.contentType || 'video/mp4';
    // the type is signed into the URL; only a video type may be stored in the raw bucket
    if (typeof contentType !== 'string' || !VIDEO_CONTENT_TYPE.test(contentType)) {
      return next(new ErrorHandler(400, 'Only video files can be uploaded'));
    }
    const videoId = randomUUID();
    const { url, key } = await generatePresignedUploadURLForVideo(videoId, contentType);
    return res.status(200).json({ uploadUrl: url, videoId, key });
  }
);

/**
 * POST /videos
 * Body: { videoId, originalS3Path or originalKey, title, description?, duration?, mimeType, fileName?, fileSize? }
 * Creates video record and publishes Kafka event for transcoder.
 */
export const confirmVideoUpload = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const userId = req?.user?.id;
    if (!userId) {
      return next(new ErrorHandler(400, 'User not found'));
    }
    // originalKey / originalS3Path from the client are ignored: a lesson's source is always the key
    // presign signed for it, so it can never point at (and later delete) another instructor's upload
    const {
      videoId,
      courseId,
      title,
      description,
      duration,
      mimeType,
      fileName,
      fileSize,
    } = req.body;

    if (!videoId || !courseId || !title || !mimeType) {
      return next(
        new ErrorHandler(400, 'videoId, courseId, title, and mimeType are required')
      );
    }

    const bucket = process.env.S3_RAW_VIDEO_BUCKET;
    if (!bucket) {
      return next(new ErrorHandler(500, 'S3_RAW_VIDEO_BUCKET is not configured'));
    }

    if (typeof videoId !== 'string' || !UUID.test(videoId)) {
      return next(new ErrorHandler(400, 'videoId is not one this service issued'));
    }
    const key = rawVideoKey(videoId);
    // a presigned PUT cannot cap size, so the upload is checked once it exists
    const size = await s3ObjectSize(bucket, key);
    if (size === null) return next(new ErrorHandler(400, 'The video has not finished uploading'));
    if (size > MAX_VIDEO_BYTES) {
      await deleteS3Object(bucket, key).catch((err) => console.error('[S3] Could not delete an oversized upload:', err));
      return next(new ErrorHandler(400, 'A video can be at most 5 GB'));
    }

    const video = await createVideoRecord({
      videoId,
      userId,
      courseId,
      originalKey: key,
      title,
      description,
      duration: duration != null ? Number(duration) : undefined,
      mimeType,
      fileName,
      fileSize: fileSize != null ? Number(fileSize) : undefined,
    });

    return res.status(201).json({
      success: true,
      video: {
        id: video.id,
        status: video.status,
        title: video.title,
        originalKey: video.originalKey,
      },
    });
  }
);

/**
 * POST /videos/:videoId/processed
 * Called by video-transcoder service. Requires X-Transcoder-Api-Key.
 * Body: { status: "TRANSCODING" | "READY" | "FAILED", hlsMasterPath?, error?, errorCode?,
 *         duration? (whole seconds), resolutions? ([{ label, width, height, bandwidth }]) }
 */
export const videoProcessed = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const { videoId } = req.params;
    const { status, hlsMasterPath, error } = req.body;
    const { duration, resolutions, errorCode, ignored } = transcodeReportExtras(req.body);

    if (!videoId) {
      return next(new ErrorHandler(400, 'videoId is required'));
    }
    if (!status || !['TRANSCODING', 'READY', 'FAILED'].includes(status)) {
      return next(new ErrorHandler(400, 'status must be TRANSCODING, READY, or FAILED'));
    }
    if (status === 'READY' && !hlsMasterPath) {
      return next(new ErrorHandler(400, 'hlsMasterPath is required when status is READY'));
    }

    if (ignored.length) {
      console.warn(`[video-upload] ${videoId}: ignoring malformed ${ignored.join(', ')} from the transcoder`);
    }

    const video = await markVideoProcessed({
      videoId,
      status,
      hlsMasterPath,
      error,
      errorCode,
      duration,
      resolutions,
    });
    // a 4xx tells the transcoder to stop reporting; a 500 would have Kafka redeliver the job forever
    if (!video) {
      return next(new ErrorHandler(404, 'Video not found'));
    }

    return res.status(200).json({
      success: true,
      video: {
        id: video.id,
        status: video.status,
        hlsMasterPath: video.hlsMasterPath,
      },
    });
  }
);

/**
 * GET /videos/:videoId
 * Returns video metadata including hlsMasterPath for playback (when status === READY).
 */
export const getVideo = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const { videoId } = req.params;
    if (!videoId) {
      return next(new ErrorHandler(400, 'videoId is required'));
    }
    const video = await getVideoById(videoId);
    if (!video) {
      return next(new ErrorHandler(404, 'Video not found'));
    }

    // The first lesson of a published course is free for anyone, logged out included (D7). Past
    // that: owner/admin always; a preview for any logged-in user; else enrolled.
    const published = video.Course?.isPublished === true;
    const isFirstReadyLesson =
      published && video.status === VideoStatus.READY && !!video.courseId &&
      (await findFirstReadyLessonId(video.courseId)) === video.id;
    const free = freePreviewFor({ published, isFirstReadyLesson, isPreview: video.isPreview });
    if (free !== 'ANYONE') {
      if (!req.user) return next(new ErrorHandler(401, 'Log in to watch this lesson'));
      const isOwner = video.userId === req.user.id;
      const isAdmin = req.user.role === 'ADMIN';
      if (!isOwner && !isAdmin && free !== 'LOGGED_IN') {
        const enrolled = video.courseId ? await isEnrolled(req.user.id, video.courseId) : false;
        if (!enrolled) {
          return next(new ErrorHandler(403, 'You must be enrolled to view this video'));
        }
      }
    }

    return res.status(200).json({
      success: true,
      video: {
        id: video.id,
        title: video.title,
        description: video.description,
        duration: video.duration,
        status: video.status,
        hlsMasterPath: video.hlsMasterPath,
        isPreview: video.isPreview,
        createdAt: video.createdAt,
      },
    });
  }
);

// The uploader is the course's instructor; admins always pass.
const canManageVideo = (video: { userId: string }, req: Request) =>
  req.user!.role === 'ADMIN' || video.userId === req.user!.id;

/** PATCH /videos/:videoId — update title/description (owner/admin). */
export const updateVideo = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const { videoId } = req.params;
    const video = await getVideoById(videoId);
    if (!video) return next(new ErrorHandler(404, 'Video not found'));
    if (!canManageVideo(video, req)) {
      return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
    }

    const { title, description, isPreview } = req.body;
    const fields = {
      ...(title !== undefined && { title }),
      ...(description !== undefined && { description }),
    };

    let updated;
    if (isPreview === undefined) {
      updated = await updateVideoRecord(videoId, fields);
    } else {
      if (!video.Course) return next(new ErrorHandler(400, 'This lesson is not part of a course'));
      if (isPreview && !(video.Course.price > 0)) {
        return next(new ErrorHandler(400, 'Every lesson of a free course is already free to watch'));
      }
      const result = await updateLessonWithPreview(videoId, video.Course.id, fields, isPreview);
      if (!result.ok) {
        return next(
          new ErrorHandler(409, `A course can have at most ${MAX_PREVIEWS_PER_COURSE} free preview lessons`, {
            code: 'PREVIEW_LIMIT',
          })
        );
      }
      updated = result.video;
    }

    return res.status(200).json({
      success: true,
      video: {
        id: updated.id,
        title: updated.title,
        description: updated.description,
        status: updated.status,
        isPreview: updated.isPreview,
      },
    });
  }
);

/** DELETE /videos/:videoId — remove the video + its S3 artifacts (owner/admin). */
export const deleteVideo = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const { videoId } = req.params;
    const video = await getVideoById(videoId);
    if (!video) return next(new ErrorHandler(404, 'Video not found'));
    if (!canManageVideo(video, req)) {
      return next(new ErrorHandler(403, 'You do not have permission to delete this video'));
    }

    await deleteVideoRecord(videoId);
    return res.status(200).json({ success: true, message: 'Video deleted' });
  }
);

const lessonView = (v: { id: string; title: string; description: string | null; status: string }) => ({
  id: v.id,
  title: v.title,
  description: v.description,
  status: v.status,
});

/** POST /video-upload/:videoId/replace/presign — an upload URL for a new file under the same lesson. */
export const presignReplacement = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await getVideoById(req.params.videoId);
  if (!video) return next(new ErrorHandler(404, 'Video not found'));
  if (!canManageVideo(video, req)) return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
  const contentType = req.body?.contentType ?? 'video/mp4';
  const { url, key } = await generatePresignedUploadURLForVideo(video.id, contentType);
  return res.status(200).json({ uploadUrl: url, videoId: video.id, key });
});

/** POST /video-upload/:videoId/replace — the new file is uploaded; transcode it in place of the old one. */
export const confirmReplacement = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await getVideoById(req.params.videoId);
  if (!video) return next(new ErrorHandler(404, 'Video not found'));
  if (!canManageVideo(video, req)) return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
  const { mimeType, fileName, fileSize } = req.body ?? {};
  if (typeof mimeType !== 'string' || !mimeType) return next(new ErrorHandler(400, 'mimeType is required'));
  const bucket = process.env.S3_RAW_VIDEO_BUCKET!;
  if (!(await s3ObjectExists(bucket, video.originalKey))) {
    return next(new ErrorHandler(409, 'The new file has not finished uploading'));
  }
  const updated = await requeueVideo(video, {
    mimeType,
    ...(typeof fileName === 'string' && { fileName }),
    ...(Number.isInteger(fileSize) && fileSize > 0 && { fileSize }),
  });
  return res.status(200).json({ success: true, video: lessonView(updated) });
});

/** POST /video-upload/:videoId/retry — transcode a failed lesson again from the original upload. */
export const retryVideo = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await getVideoById(req.params.videoId);
  if (!video) return next(new ErrorHandler(404, 'Video not found'));
  if (!canManageVideo(video, req)) return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
  if (video.status !== 'FAILED') return next(new ErrorHandler(409, 'Only a failed lesson can be retried'));
  const bucket = process.env.S3_RAW_VIDEO_BUCKET!;
  if (!(await s3ObjectExists(bucket, video.originalKey))) {
    return next(new ErrorHandler(409, 'The original file is no longer available — replace the video instead'));
  }
  const updated = await requeueVideo(video);
  return res.status(200).json({ success: true, video: lessonView(updated) });
});

// Public, so an <img> can load it without credentials. 404 means "use the transcoder's poster".
export const getLessonThumbnail = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await findVideoThumbnail(req.params.videoId);
  if (!video || !isThumbnailKeyFor('lesson', video.id, video.thumbnail)) {
    return next(new ErrorHandler(404, 'This lesson has no thumbnail'));
  }
  res.set(THUMBNAIL_REDIRECT_HEADERS);
  return res.redirect(302, await presignThumbnailDownload(video.thumbnail));
});

export const presignLessonThumbnail = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await getVideoById(req.params.videoId);
  if (!video) return next(new ErrorHandler(404, 'Video not found'));
  if (!canManageVideo(video, req)) return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
  const { uploadUrl, key } = await presignThumbnailUpload('lesson', video.id, req.body.contentType);
  return res.status(200).json({ success: true, uploadUrl, key });
});

export const confirmLessonThumbnail = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await getVideoById(req.params.videoId);
  if (!video) return next(new ErrorHandler(404, 'Video not found'));
  if (!canManageVideo(video, req)) return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
  const { key } = req.body;
  const problem = await verifyThumbnailUpload('lesson', video.id, key);
  if (problem) return next(new ErrorHandler(400, problem));

  await updateVideoRecord(video.id, { thumbnail: key });
  if (video.thumbnail !== key) await removeThumbnail('lesson', video.id, video.thumbnail);
  return res.status(200).json({ success: true, thumbnail: key });
});

export const deleteLessonThumbnail = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const video = await getVideoById(req.params.videoId);
  if (!video) return next(new ErrorHandler(404, 'Video not found'));
  if (!canManageVideo(video, req)) return next(new ErrorHandler(403, 'You do not have permission to modify this video'));
  if (video.thumbnail) {
    await updateVideoRecord(video.id, { thumbnail: null });
    await removeThumbnail('lesson', video.id, video.thumbnail);
  }
  return res.status(200).json({ success: true });
});
