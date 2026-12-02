import { Readable } from 'stream';
import { Request, Response, NextFunction } from 'express';
import { catchAsyncError } from '../middleware/catchAsyncError';
import ErrorHandler from '../utils/ErrorHandler';
import {
  createCourse as createCourseService,
  listPublishedCourses,
  listMyCourses,
  getCourseById,
  updateCourse as updateCourseService,
  deleteCourse as deleteCourseService,
  enrollInCourse,
  isEnrolled,
  listEnrolledCourses,
  countReadyVideos,
  findCourseThumbnail,
  findPublishedLessonAt,
} from '../services/course.service';
import { withPositions } from '../services/video.service';
import type { VideoStatus } from '@prisma/client';
import {
  THUMBNAIL_REDIRECT_HEADERS,
  assetBucket,
  getImageObject,
  processedBucket,
  isThumbnailKeyFor,
  presignThumbnailDownload,
  presignThumbnailUpload,
  removeThumbnail,
  verifyThumbnailUpload,
} from '../services/asset.service';

export const createCourse = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const course = await createCourseService(req.user!.id, req.body);
  return res.status(201).json({ success: true, course });
});

export const listCourses = catchAsyncError(async (_req: Request, res: Response) => {
  const courses = await listPublishedCourses();
  return res.status(200).json({ success: true, courses });
});

export const listMine = catchAsyncError(async (req: Request, res: Response) => {
  const courses = await listMyCourses(req.user!.id);
  return res.status(200).json({ success: true, courses });
});

type LessonRow = {
  id: string;
  title: string;
  duration: number | null;
  status: VideoStatus;
  isPreview?: boolean;
  updatedAt: Date | string;
};

// The lesson list every viewer gets; `v` changes when a lesson moves or changes, so an immutable
// cache never shows the image of whatever used to sit at that position. The only ids in it are the
// first lesson's (free for anyone, D7) and an instructor-picked preview's for a logged-in viewer:
// sending an id is what makes a lesson playable.
const buildCurriculum = (courseId: string, videos: LessonRow[], loggedIn: boolean) =>
  withPositions(videos).map((v) => ({
    position: v.position,
    title: v.title,
    duration: v.duration ?? null,
    isPreview: v.position === 1 || !!v.isPreview,
    ...(v.position === 1 || (v.isPreview && loggedIn) ? { videoId: v.id } : {}),
    thumbnailUrl: `/api/v1/courses/${courseId}/lessons/${v.position}/thumbnail?v=${new Date(v.updatedAt).getTime()}`,
  }));

// Public (optionalAuth). A lesson id is a stream key, so only owner, admin and enrolled get videos[].
export const getCourse = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const { courseId } = req.params;
  const course = await getCourseById(courseId, { withVideos: true });
  if (!course) return next(new ErrorHandler(404, 'Course not found'));

  const userId = req.user?.id;
  const isOwner = !!userId && course.instructorId === userId;
  const isAdmin = req.user?.role === 'ADMIN';
  const enrolled = isOwner || isAdmin ? true : userId ? await isEnrolled(userId, courseId) : false;
  const canAccessVideos = isOwner || isAdmin || enrolled;
  // a draft does not exist for anyone but its instructor, admins and students who already have it
  if (!course.isPublished && !canAccessVideos) return next(new ErrorHandler(404, 'Course not found'));

  const { videos, ...meta } = course as any;
  const curriculum = buildCurriculum(courseId, videos as LessonRow[], !!userId);
  return res.status(200).json({
    success: true,
    course: { ...meta, enrolled, canAccessVideos, curriculum, videos: canAccessVideos ? videos : [] },
  });
});

const IMMUTABLE = 'public, max-age=31536000, immutable';

// Public and id-free: streamed rather than redirected, since a redirect's Location would carry the
// lesson id. The uploaded thumbnail wins; the transcoder's poster is the fallback.
export const getLessonThumbnailAt = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const position = Number(req.params.position);
  if (!Number.isInteger(position) || position < 1 || position > 10000) {
    return next(new ErrorHandler(404, 'No lesson at that position'));
  }
  const lesson = await findPublishedLessonAt(req.params.courseId, position);
  if (!lesson) return next(new ErrorHandler(404, 'No lesson at that position'));

  const object =
    (isThumbnailKeyFor('lesson', lesson.id, lesson.thumbnail)
      ? await getImageObject(assetBucket(), lesson.thumbnail)
      : null) ?? (await getImageObject(processedBucket(), `${lesson.id}/poster.jpg`));
  if (!object?.Body) return next(new ErrorHandler(404, 'This lesson has no thumbnail'));

  res.set({
    'Content-Type': object.ContentType || 'image/jpeg',
    'Cache-Control': req.query.v ? IMMUTABLE : 'public, max-age=300',
    'Cross-Origin-Resource-Policy': 'cross-origin',
    ...(object.ContentLength ? { 'Content-Length': String(object.ContentLength) } : {}),
  });
  const body = object.Body as Readable;
  body.on('error', () => res.destroy());
  body.pipe(res);
});

export const updateCourse = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  // req.course is set by requireCourseOwner
  if (req.body.isPublished === true && !req.course!.isPublished) {
    // a hidden Publish button is not a rule: a buyer must never be able to pay for an empty course
    const ready = await countReadyVideos(req.course!.id);
    if (ready === 0) {
      return next(new ErrorHandler(409, 'Add at least one ready lesson before publishing this course'));
    }
  }
  const course = await updateCourseService(req.course!.id, req.body);
  return res.status(200).json({ success: true, course });
});

export const deleteCourse = catchAsyncError(async (req: Request, res: Response) => {
  await deleteCourseService(req.course!.id);
  return res.status(200).json({ success: true, message: 'Course deleted' });
});

export const listEnrolled = catchAsyncError(async (req: Request, res: Response) => {
  const courses = await listEnrolledCourses(req.user!.id);
  return res.status(200).json({ success: true, courses });
});

// Students buy through order-service (free courses included), so they get a hint to redirect.
export const rejectStudentEnroll = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  if (req.user!.role === 'STUDENT') {
    return next(new ErrorHandler(402, 'Enrolment goes through checkout', {
      requiresOrder: true,
      courseId: req.params.courseId,
    }));
  }
  next();
});

// Grant: the course's instructor or an admin enrols a named user (requireCourseOwner runs first).
export const grantEnrollment = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const userId = req.body?.userId;
  if (!userId || typeof userId !== 'string') {
    return next(new ErrorHandler(400, 'userId is required'));
  }
  const source = req.user!.role === 'ADMIN' ? 'ADMIN_GRANT' : 'INSTRUCTOR';
  const result = await enrollInCourse(userId, req.params.courseId, { source });
  if (!result.ok) return next(new ErrorHandler(404, 'Course not found'));
  return res.status(200).json({ success: true, enrollment: result.enrollment });
});

// Public, so an <img> can load it without credentials: 302 to a short-lived signed URL.
export const getCourseThumbnail = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const course = await findCourseThumbnail(req.params.courseId);
  if (!course || !isThumbnailKeyFor('course', course.id, course.thumbnail)) {
    return next(new ErrorHandler(404, 'This course has no thumbnail'));
  }
  res.set(THUMBNAIL_REDIRECT_HEADERS);
  return res.redirect(302, await presignThumbnailDownload(course.thumbnail));
});

export const presignCourseThumbnail = catchAsyncError(async (req: Request, res: Response) => {
  const { uploadUrl, key } = await presignThumbnailUpload('course', req.course!.id, req.body.contentType);
  return res.status(200).json({ success: true, uploadUrl, key });
});

export const confirmCourseThumbnail = catchAsyncError(async (req: Request, res: Response, next: NextFunction) => {
  const course = req.course!;
  const { key } = req.body;
  const problem = await verifyThumbnailUpload('course', course.id, key);
  if (problem) return next(new ErrorHandler(400, problem));

  await updateCourseService(course.id, { thumbnail: key });
  if (course.thumbnail !== key) await removeThumbnail('course', course.id, course.thumbnail);
  return res.status(200).json({ success: true, thumbnail: key });
});

export const deleteCourseThumbnail = catchAsyncError(async (req: Request, res: Response) => {
  const course = req.course!;
  if (course.thumbnail) {
    await updateCourseService(course.id, { thumbnail: null });
    await removeThumbnail('course', course.id, course.thumbnail);
  }
  return res.status(200).json({ success: true });
});
