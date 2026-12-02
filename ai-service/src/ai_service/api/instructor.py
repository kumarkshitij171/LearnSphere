from fastapi import APIRouter

from ai_service.api.deps import CourseId, State
from ai_service.api.schemas import CourseLessonStatusesOut, LessonStatusOut
from ai_service.auth.deps import UserContext
from ai_service.captions import captions_status
from ai_service.db.repos import assets
from ai_service.errors import AppError, ErrorCode

router = APIRouter(prefix="/courses", tags=["instructor"])


@router.get("/{course_id}/lessons/status", response_model=CourseLessonStatusesOut)
async def lesson_statuses(course_id: CourseId, context: UserContext, state: State) -> CourseLessonStatusesOut:
    """Per-lesson AI status for Studio: the course's instructor and admins only."""
    course = await state.catalogue.get_course(course_id)
    if course is None:
        raise AppError(ErrorCode.NOT_FOUND, "Course not found")
    if not (context.user.is_admin or course.instructor_id == context.user.id):
        raise AppError(ErrorCode.FORBIDDEN, "Only this course's instructor can see its AI status.")

    async with state.sessions() as session:
        rows = await assets.for_course(session, context.tenant_id, course_id)
    lessons = []
    for row in rows:
        status = captions_status(row)
        lessons.append(
            LessonStatusOut(
                video_id=row.video_id,
                status=status,
                error_code=row.error_code if status == "FAILED" else None,
                updated_at=row.updated_at,
            )
        )
    return CourseLessonStatusesOut(lessons=lessons)
