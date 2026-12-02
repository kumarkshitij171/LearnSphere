import request from 'supertest';
import { PrismaClient } from '@prisma/client';
import { buildTestApp } from '../helpers/testApp';

const app = buildTestApp();
const prisma: any = new PrismaClient();

const KEY = process.env.INTERNAL_API_KEY!;

const course = {
  id: 'c1',
  title: 'Kafka for Beginners',
  price: 499.99,
  currency: 'INR',
  isPublished: true,
  instructorId: 'i1',
};

describe('GET /internal/courses/:courseId', () => {
  it('rejects an unauthenticated caller with 401', async () => {
    const res = await request(app).get('/api/v1/internal/courses/c1');
    expect(res.status).toBe(401);
    expect(prisma.course.findUnique).not.toHaveBeenCalled();
  });

  it('rejects a user session cookie — this route is service-to-service only', async () => {
    const res = await request(app)
      .get('/api/v1/internal/courses/c1')
      .set('Cookie', 'access_token=whatever');
    expect(res.status).toBe(401);
  });

  it('returns the catalogue snapshot with amountMinor', async () => {
    prisma.course.findUnique.mockResolvedValue(course);
    const res = await request(app)
      .get('/api/v1/internal/courses/c1')
      .set('X-Internal-Api-Key', KEY);

    expect(res.status).toBe(200);
    expect(res.body.course).toEqual({ ...course, amountMinor: 49999 });
  });

  it('selects only the fields an order snapshots', async () => {
    prisma.course.findUnique.mockResolvedValue(course);
    await request(app).get('/api/v1/internal/courses/c1').set('X-Internal-Api-Key', KEY);

    const args = prisma.course.findUnique.mock.calls[0][0];
    expect(args.where).toEqual({ id: 'c1' });
    expect(Object.keys(args.select).sort()).toEqual(
      ['currency', 'id', 'instructorId', 'isPublished', 'price', 'title'].sort()
    );
  });

  it('reports a free course as amountMinor 0', async () => {
    prisma.course.findUnique.mockResolvedValue({ ...course, price: 0 });
    const res = await request(app)
      .get('/api/v1/internal/courses/c1')
      .set('X-Internal-Api-Key', KEY);
    expect(res.body.course.amountMinor).toBe(0);
  });

  it('surfaces an unpublished course rather than hiding it — the caller decides', async () => {
    prisma.course.findUnique.mockResolvedValue({ ...course, isPublished: false });
    const res = await request(app)
      .get('/api/v1/internal/courses/c1')
      .set('X-Internal-Api-Key', KEY);
    expect(res.status).toBe(200);
    expect(res.body.course.isPublished).toBe(false);
  });

  it('404s an unknown course', async () => {
    prisma.course.findUnique.mockResolvedValue(null);
    const res = await request(app)
      .get('/api/v1/internal/courses/nope')
      .set('X-Internal-Api-Key', KEY);
    expect(res.status).toBe(404);
  });
});

describe('GET /internal/enrollments/:userId/:courseId', () => {
  const enrollment = {
    id: 'e1',
    orderId: 'o1',
    source: 'PURCHASE',
    enrolledAt: new Date('2026-09-01T00:00:00.000Z'),
    revokedAt: null,
  };

  it('rejects an unauthenticated caller with 401', async () => {
    const res = await request(app).get('/api/v1/internal/enrollments/u1/c1');
    expect(res.status).toBe(401);
    expect(prisma.enrollment.findUnique).not.toHaveBeenCalled();
  });

  it('reports an active enrolment as enrolled', async () => {
    prisma.enrollment.findUnique.mockResolvedValue(enrollment);
    const res = await request(app)
      .get('/api/v1/internal/enrollments/u1/c1')
      .set('X-Internal-Api-Key', KEY);

    expect(res.status).toBe(200);
    expect(res.body.enrolled).toBe(true);
    expect(res.body.enrollment.orderId).toBe('o1');
  });

  it('reports a revoked enrolment as NOT enrolled so a refunded buyer can re-purchase', async () => {
    prisma.enrollment.findUnique.mockResolvedValue({
      ...enrollment,
      revokedAt: new Date('2026-09-10T00:00:00.000Z'),
    });
    const res = await request(app)
      .get('/api/v1/internal/enrollments/u1/c1')
      .set('X-Internal-Api-Key', KEY);

    expect(res.status).toBe(200);
    expect(res.body.enrolled).toBe(false);
    // still returned — the caller may want to say "you were refunded on ..."
    expect(res.body.enrollment).not.toBeNull();
  });

  it('reports no row as not enrolled, with a null enrollment', async () => {
    prisma.enrollment.findUnique.mockResolvedValue(null);
    const res = await request(app)
      .get('/api/v1/internal/enrollments/u1/c1')
      .set('X-Internal-Api-Key', KEY);

    expect(res.status).toBe(200);
    expect(res.body.enrolled).toBe(false);
    expect(res.body.enrollment).toBeNull();
  });

  it('looks up by the (userId, courseId) compound unique key', async () => {
    prisma.enrollment.findUnique.mockResolvedValue(null);
    await request(app)
      .get('/api/v1/internal/enrollments/u1/c1')
      .set('X-Internal-Api-Key', KEY);

    expect(prisma.enrollment.findUnique.mock.calls[0][0].where).toEqual({
      userId_courseId: { userId: 'u1', courseId: 'c1' },
    });
  });
});

describe('GET /internal/lessons/:videoId', () => {
  const createdAt = new Date('2026-11-01T08:00:00.000Z');
  const readyAt = new Date('2026-11-01T09:00:00.000Z');
  const course = { id: 'c1', title: 'Kafka for Beginners', isPublished: true, instructorId: 'i1' };
  const row = (over: object = {}) => ({
    id: 'v2',
    courseId: 'c1',
    title: 'Partitions',
    description: null,
    duration: 754,
    status: 'READY',
    hlsMasterPath: 'v2/master.m3u8',
    readyAt,
    createdAt,
    isPreview: false,
    Course: course,
    ...over,
  });
  const readyInCourse = [
    { id: 'v1', status: 'READY' },
    { id: 'v2', status: 'READY' },
    { id: 'v3', status: 'READY' },
  ];
  const get = (id = 'v2') => request(app).get(`/api/v1/internal/lessons/${id}`).set('X-Internal-Api-Key', KEY);

  it('rejects an unauthenticated caller with 401', async () => {
    const res = await request(app).get('/api/v1/internal/lessons/v2');
    expect(res.status).toBe(401);
    expect(prisma.video.findUnique).not.toHaveBeenCalled();
  });

  it('404s an unknown lesson', async () => {
    prisma.video.findUnique.mockResolvedValue(null);
    expect((await get('nope')).status).toBe(404);
  });

  it('returns the lesson with its course, position and free-preview fact, and nothing else', async () => {
    prisma.video.findUnique.mockResolvedValue(row());
    prisma.video.findMany.mockResolvedValue(readyInCourse);
    const res = await get();
    expect(res.status).toBe(200);
    expect(res.body.lesson).toEqual({
      videoId: 'v2',
      courseId: 'c1',
      title: 'Partitions',
      description: null,
      duration: 754,
      status: 'READY',
      hlsMasterPath: 'v2/master.m3u8',
      readyAt: readyAt.toISOString(),
      createdAt: createdAt.toISOString(),
      position: 2,
      course,
      freePreview: null,
    });
  });

  it('never selects the raw key or the uploader', async () => {
    prisma.video.findUnique.mockResolvedValue(row());
    prisma.video.findMany.mockResolvedValue(readyInCourse);
    await get();
    const { select } = prisma.video.findUnique.mock.calls[0][0];
    expect(select).not.toHaveProperty('originalKey');
    expect(select).not.toHaveProperty('userId');
    expect(select).not.toHaveProperty('user');
  });

  it('numbers positions over the course READY lessons in lesson order', async () => {
    prisma.video.findUnique.mockResolvedValue(row({ id: 'v3' }));
    prisma.video.findMany.mockResolvedValue(readyInCourse);
    const res = await get('v3');
    expect(res.body.lesson.position).toBe(3);
    const args = prisma.video.findMany.mock.calls[0][0];
    expect(args.where).toEqual({ courseId: 'c1', status: 'READY' });
    expect(args.orderBy).toEqual([{ createdAt: 'asc' }, { id: 'asc' }]);
  });

  it('gives a lesson that is not READY no position, without counting', async () => {
    prisma.video.findUnique.mockResolvedValue(row({ status: 'TRANSCODING', readyAt: null, hlsMasterPath: null }));
    const res = await get();
    expect(res.body.lesson).toMatchObject({ status: 'TRANSCODING', position: null, readyAt: null, freePreview: null });
    expect(prisma.video.findMany).not.toHaveBeenCalled();
  });

  it.each([
    ['the first READY lesson of a published course', { id: 'v1' }, true, 'ANYONE'],
    ['a preview of a published course', { id: 'v3', isPreview: true }, true, 'LOGGED_IN'],
    ['any other lesson', { id: 'v3' }, true, null],
    ['the first lesson of a draft', { id: 'v1' }, false, null],
    ['a preview in a draft', { id: 'v3', isPreview: true }, false, null],
  ])('reports freePreview for %s', async (_what, over, isPublished, expected) => {
    prisma.video.findUnique.mockResolvedValue(row({ ...over, Course: { ...course, isPublished } }));
    prisma.video.findMany.mockResolvedValue(readyInCourse);
    const res = await get(String(over.id));
    expect(res.body.lesson.freePreview).toBe(expected);
  });

  it('reports a lesson without a course as such', async () => {
    prisma.video.findUnique.mockResolvedValue(row({ courseId: null, Course: null }));
    const res = await get();
    expect(res.body.lesson).toMatchObject({ courseId: null, course: null, position: null, freePreview: null });
  });
});

describe('GET /internal/lessons', () => {
  const at = (minute: number) => new Date(Date.UTC(2026, 10, 1, 8, minute));
  const lesson = (id: string, status: string, minute: number) => ({
    id,
    courseId: 'c1',
    title: `Lesson ${id}`,
    description: null,
    duration: 60,
    status,
    hlsMasterPath: status === 'READY' ? `${id}/master.m3u8` : null,
    readyAt: status === 'READY' ? at(minute + 1) : null,
    createdAt: at(minute),
    isPreview: false,
  });
  const list = (query: string) => request(app).get(`/api/v1/internal/lessons${query}`).set('X-Internal-Api-Key', KEY);

  it('rejects an unauthenticated caller with 401', async () => {
    expect((await request(app).get('/api/v1/internal/lessons?status=READY')).status).toBe(401);
    expect(prisma.video.findMany).not.toHaveBeenCalled();
  });

  it('lists one course whole, in order, numbering only its READY lessons', async () => {
    prisma.video.findMany.mockResolvedValue([lesson('a', 'READY', 0), lesson('b', 'UPLOADED', 1), lesson('c', 'READY', 2)]);
    const res = await list('?courseId=c1');
    expect(res.status).toBe(200);
    expect(res.body.lessons.map((l: { videoId: string; position: number | null }) => [l.videoId, l.position])).toEqual([
      ['a', 1],
      ['b', null],
      ['c', 2],
    ]);
    expect(res.body.nextCursor).toBeNull();
    expect(res.body.lessons[0]).not.toHaveProperty('course');
    expect(res.body.lessons[0]).not.toHaveProperty('freePreview');
    const args = prisma.video.findMany.mock.calls[0][0];
    expect(args.where).toEqual({ courseId: 'c1' });
    expect(args.take).toBe(1000);
  });

  it('narrows a course to its READY lessons on status=READY', async () => {
    prisma.video.findMany.mockResolvedValue([lesson('a', 'READY', 0)]);
    await list('?courseId=c1&status=READY');
    expect(prisma.video.findMany.mock.calls[0][0].where).toEqual({ courseId: 'c1', status: 'READY' });
  });

  it('refuses a cursor on a single course: a course is listed whole', async () => {
    expect((await list('?courseId=c1&cursor=abc')).status).toBe(400);
  });

  it('requires status=READY to list across courses', async () => {
    expect((await list('')).status).toBe(400);
    expect((await list('?status=UPLOADED')).status).toBe(400);
    expect(prisma.video.findMany).not.toHaveBeenCalled();
  });

  it('pages every READY lesson by a keyset cursor, with no positions', async () => {
    prisma.video.findMany.mockResolvedValue([lesson('a', 'READY', 0), lesson('b', 'READY', 1), lesson('c', 'READY', 2)]);
    const first = await list('?status=READY&limit=2');
    expect(first.status).toBe(200);
    expect(first.body.lessons.map((l: { videoId: string }) => l.videoId)).toEqual(['a', 'b']);
    expect(first.body.lessons.every((l: { position: unknown }) => l.position === null)).toBe(true);
    expect(first.body.nextCursor).toEqual(expect.any(String));
    expect(prisma.video.findMany.mock.calls[0][0]).toMatchObject({ where: { status: 'READY' }, take: 3 });

    prisma.video.findMany.mockResolvedValue([lesson('c', 'READY', 2)]);
    const second = await list(`?status=READY&limit=2&cursor=${first.body.nextCursor}`);
    expect(second.body.lessons.map((l: { videoId: string }) => l.videoId)).toEqual(['c']);
    expect(second.body.nextCursor).toBeNull();
    expect(prisma.video.findMany.mock.calls[1][0].where).toEqual({
      status: 'READY',
      OR: [{ createdAt: { gt: at(1) } }, { createdAt: at(1), id: { gt: 'b' } }],
    });
  });

  it('defaults to 100 a page and caps the page at 500', async () => {
    prisma.video.findMany.mockResolvedValue([]);
    await list('?status=READY');
    expect(prisma.video.findMany.mock.calls[0][0].take).toBe(101);
    expect((await list('?status=READY&limit=501')).status).toBe(400);
    expect((await list('?status=READY&limit=0')).status).toBe(400);
  });

  it('refuses a cursor it did not issue', async () => {
    expect((await list('?status=READY&cursor=bm90LWEtY3Vyc29y')).status).toBe(400);
  });
});
