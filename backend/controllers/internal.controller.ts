import { Request, Response, NextFunction } from 'express';
import { VideoStatus } from '@prisma/client';
import { catchAsyncError } from '../middleware/catchAsyncError';
import ErrorHandler from '../utils/ErrorHandler';
import { getCourseForCatalogue, getEnrollment } from '../services/course.service';
import {
  decodeLessonCursor,
  getLessonForCatalogue,
  listCourseLessonsForCatalogue,
  listReadyLessonsForCatalogue,
} from '../services/video.service';
import { toMinorUnits } from '../utils/money';
import { catalogueLessonsQuery, lessonIdParams, parseWith } from '../utils/validation';

// Catalogue lookup for order-service: everything an order snapshots at purchase time.
export const getCatalogueCourse = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const course = await getCourseForCatalogue(req.params.courseId);
    if (!course) return next(new ErrorHandler(404, 'Course not found'));

    return res.status(200).json({
      success: true,
      course: { ...course, amountMinor: toMinorUnits(course.price) },
    });
  }
);

// Entitlement check for order-service: stops a user buying a course they already own.
export const getCatalogueEnrollment = catchAsyncError(
  async (req: Request, res: Response) => {
    const { userId, courseId } = req.params;
    const enrollment = await getEnrollment(userId, courseId);

    return res.status(200).json({
      success: true,
      enrolled: Boolean(enrollment && !enrollment.revokedAt),
      enrollment: enrollment ?? null,
    });
  }
);

// Lesson lookup for ai-service: the lesson, its course, and who may watch it without buying.
export const getCatalogueLesson = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const { videoId } = parseWith(lessonIdParams, req.params);
    const lesson = await getLessonForCatalogue(videoId);
    if (!lesson) return next(new ErrorHandler(404, 'Lesson not found'));
    return res.status(200).json({ success: true, lesson });
  }
);

// One course's lessons whole, or every READY lesson a page at a time (ai-service's reconcile).
export const listCatalogueLessons = catchAsyncError(
  async (req: Request, res: Response, next: NextFunction) => {
    const query = parseWith(catalogueLessonsQuery, req.query);

    if (query.courseId !== undefined) {
      if (query.cursor !== undefined) {
        return next(new ErrorHandler(400, 'A course is listed whole; cursor pages the listing across courses'));
      }
      const lessons = await listCourseLessonsForCatalogue(query.courseId, query.status === VideoStatus.READY);
      return res.status(200).json({ success: true, lessons, nextCursor: null });
    }

    if (query.status !== VideoStatus.READY) {
      return next(new ErrorHandler(400, 'status=READY is required to list lessons across courses'));
    }
    const after = query.cursor === undefined ? null : decodeLessonCursor(query.cursor);
    if (query.cursor !== undefined && !after) return next(new ErrorHandler(400, 'cursor is not valid'));

    const page = await listReadyLessonsForCatalogue(query.limit, after);
    return res.status(200).json({ success: true, ...page });
  }
);
