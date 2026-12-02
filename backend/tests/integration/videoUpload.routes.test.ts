jest.mock('../../services/kafka.service', () => ({
  publishVideoUploaded: jest.fn().mockResolvedValue(undefined),
  publishVideoLifecycle: jest.fn().mockResolvedValue(undefined),
}));
jest.mock('@aws-sdk/s3-request-presigner', () => ({
  getSignedUrl: jest.fn().mockResolvedValue('https://storage.example/signed-upload'),
}));

import request from 'supertest';
import { PrismaClient } from '@prisma/client';
import { buildTestApp } from '../helpers/testApp';
import { generateAccessToken } from '../../services/user.service';
import { publishVideoLifecycle } from '../../services/kafka.service';

const app = buildTestApp();
const prisma: any = new PrismaClient();

const cookie = (role: string, id = 'u1') =>
  `access_token=${generateAccessToken({ id, email: `${id}@x.com`, role } as any)}`;

const VID = '0b5e7a2c-1d2f-4c3b-9a8e-123456789abc';
const confirmBody = {
  videoId: VID,
  courseId: 'c1',
  title: 'Lesson 1',
  mimeType: 'video/mp4',
  originalKey: `${VID}/original.mp4`,
};

describe('POST /video-upload (confirm)', () => {
  it('rejects a student with 403', async () => {
    const res = await request(app).post('/api/v1/video-upload').set('Cookie', cookie('STUDENT')).send(confirmBody);
    expect(res.status).toBe(403);
  });

  it('rejects an instructor who does not own the course with 403', async () => {
    prisma.course.findUnique.mockResolvedValue({ id: 'c1', instructorId: 'someone-else' });
    const res = await request(app).post('/api/v1/video-upload').set('Cookie', cookie('INSTRUCTOR', 'u1')).send(confirmBody);
    expect(res.status).toBe(403);
  });

  describe('with S3', () => {
    const { mockClient } = require('aws-sdk-client-mock');
    const { S3Client, HeadObjectCommand, DeleteObjectCommand } = require('@aws-sdk/client-s3');
    const s3 = mockClient(S3Client);
    const notFound = Object.assign(new Error('NotFound'), { name: 'NotFound', $metadata: { httpStatusCode: 404 } });
    const confirm = (body: object) =>
      request(app).post('/api/v1/video-upload').set('Cookie', cookie('INSTRUCTOR', 'u1')).send(body);

    beforeEach(() => {
      s3.reset();
      prisma.course.findUnique.mockResolvedValue({ id: 'c1', instructorId: 'u1' });
      prisma.video.create.mockImplementation(({ data }: any) => Promise.resolve({ ...data, status: 'UPLOADED' }));
    });
    afterAll(() => s3.restore());

    it('creates the video for the owning instructor (201) with courseId persisted', async () => {
      s3.on(HeadObjectCommand).resolves({ ContentLength: 1024 });
      const res = await confirm(confirmBody);
      expect(res.status).toBe(201);
      expect(prisma.video.create.mock.calls[0][0].data.courseId).toBe('c1');
    });

    it("ignores a client-supplied key: the source is always the lesson's own upload", async () => {
      s3.on(HeadObjectCommand).resolves({ ContentLength: 1024 });
      const res = await confirm({ ...confirmBody, originalKey: 'someone-else/original.mp4', originalS3Path: 's3://raw-video/x/original.mp4' });
      expect(res.status).toBe(201);
      expect(res.body.video.originalKey).toBe(`${VID}/original.mp4`);
      expect(s3.commandCalls(HeadObjectCommand)[0].args[0].input.Key).toBe(`${VID}/original.mp4`);
    });

    it('refuses a confirm before the upload exists', async () => {
      s3.on(HeadObjectCommand).rejects(notFound);
      expect((await confirm(confirmBody)).status).toBe(400);
      expect(prisma.video.create).not.toHaveBeenCalled();
    });

    it('refuses and deletes an upload over 5 GB', async () => {
      s3.on(HeadObjectCommand).resolves({ ContentLength: 5 * 1024 ** 3 + 1 });
      s3.on(DeleteObjectCommand).resolves({});
      expect((await confirm(confirmBody)).status).toBe(400);
      expect(s3.commandCalls(DeleteObjectCommand)[0].args[0].input.Key).toBe(`${VID}/original.mp4`);
      expect(prisma.video.create).not.toHaveBeenCalled();
    });

    it.each(['vid-1', '../x', ''])('refuses a videoId presign never issued (%p)', async (videoId) => {
      expect((await confirm({ ...confirmBody, videoId })).status).toBe(400);
      expect(s3.commandCalls(HeadObjectCommand)).toHaveLength(0);
    });

    it('deleting a lesson never deletes a raw object other than its own upload', async () => {
      s3.on(DeleteObjectCommand).resolves({});
      const warn = jest.spyOn(console, 'warn').mockImplementation(() => undefined);
      prisma.video.findUnique.mockResolvedValue({ id: VID, userId: 'u1', originalKey: 'victim/original.mp4', thumbnail: null });
      const res = await request(app).delete(`/api/v1/video-upload/${VID}`).set('Cookie', cookie('INSTRUCTOR', 'u1'));
      expect(res.status).toBe(200);
      const deleted = s3.commandCalls(DeleteObjectCommand).map((c: any) => c.args[0].input.Key);
      expect(deleted).not.toContain('victim/original.mp4');
      warn.mockRestore();
    });

    it('announces the deleted lesson on video.lifecycle', async () => {
      s3.on(DeleteObjectCommand).resolves({});
      prisma.video.findUnique.mockResolvedValue({ id: VID, userId: 'u1', courseId: 'c1', originalKey: `${VID}/original.mp4`, thumbnail: null });
      await request(app).delete(`/api/v1/video-upload/${VID}`).set('Cookie', cookie('INSTRUCTOR', 'u1')).expect(200);
      expect(publishVideoLifecycle).toHaveBeenCalledWith({ eventType: 'video.removed', videoId: VID, courseId: 'c1', reason: 'DELETED' });
      expect(prisma.video.delete.mock.invocationCallOrder[0]).toBeLessThan(
        (publishVideoLifecycle as jest.Mock).mock.invocationCallOrder[0]
      );
    });
  });
});

describe('POST /video-upload/presign content type', () => {
  it.each(['text/html', 'application/x-sh', 'image/svg+xml'])('refuses %p', async (contentType) => {
    prisma.course.findUnique.mockResolvedValue({ id: 'c1', instructorId: 'u1' });
    const res = await request(app).post('/api/v1/video-upload/presign').set('Cookie', cookie('INSTRUCTOR', 'u1')).send({ courseId: 'c1', contentType });
    expect(res.status).toBe(400);
  });

  it.each(['video/mp4', 'video/quicktime', 'video/x-matroska', undefined])('accepts %p', async (contentType) => {
    prisma.course.findUnique.mockResolvedValue({ id: 'c1', instructorId: 'u1' });
    const res = await request(app).post('/api/v1/video-upload/presign').set('Cookie', cookie('INSTRUCTOR', 'u1')).send({ courseId: 'c1', contentType });
    expect(res.status).toBe(200);
  });
});

describe('GET /video-upload/:videoId (enrollment gating)', () => {
  const video = { id: 'vid-1', userId: 'owner', courseId: 'c1', title: 'L', status: 'READY' };

  it('403s a non-enrolled, non-owner viewer', async () => {
    prisma.video.findUnique.mockResolvedValue(video);
    prisma.enrollment.findUnique.mockResolvedValue(null);
    const res = await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('STUDENT', 'viewer'));
    expect(res.status).toBe(403);
  });

  it('returns the video to an enrolled viewer', async () => {
    prisma.video.findUnique.mockResolvedValue(video);
    prisma.enrollment.findUnique.mockResolvedValue({ id: 'e1' });
    const res = await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('STUDENT', 'viewer'));
    expect(res.status).toBe(200);
    expect(res.body.video.id).toBe('vid-1');
  });

  it('returns the video to its owner', async () => {
    prisma.video.findUnique.mockResolvedValue(video);
    const res = await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('INSTRUCTOR', 'owner'));
    expect(res.status).toBe(200);
  });
});

describe('POST /video-upload/:videoId/processed (transcoder callback)', () => {
  const url = '/api/v1/video-upload/vid-1/processed';
  const key = { 'X-Transcoder-Api-Key': 'test_transcoder_key' };
  const renditions = [
    { label: '1080p', width: 1920, height: 1080, bandwidth: 5_478_000 },
    { label: '720p', width: 1280, height: 720, bandwidth: 3_124_000 },
  ];

  // The lesson is already READY here, so a READY report is a repeat: the plain update, no event.
  beforeEach(() => {
    prisma.video.findUnique.mockResolvedValue({ id: 'vid-1', status: 'READY', hlsMasterPath: 'vid-1/master.m3u8' });
    prisma.video.updateMany.mockResolvedValue({ count: 0 });
    prisma.video.update.mockResolvedValue({});
  });
  const written = () => prisma.video.update.mock.calls[0][0].data;

  it('announces video.ready once, with the new readyAt, when the lesson becomes READY', async () => {
    const readyAt = new Date('2026-12-02T10:00:00.000Z');
    prisma.video.findUnique
      .mockResolvedValueOnce({ id: 'vid-1', status: 'TRANSCODING' })
      .mockResolvedValueOnce({ id: 'vid-1', courseId: 'c1', status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62, readyAt });
    prisma.video.updateMany.mockResolvedValue({ count: 1 });

    const res = await request(app).post(url).set(key).send({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62 });

    expect(res.status).toBe(200);
    expect(prisma.video.updateMany.mock.calls[0][0].where).toEqual({ id: 'vid-1', status: { not: 'READY' } });
    expect(publishVideoLifecycle).toHaveBeenCalledTimes(1);
    expect(publishVideoLifecycle).toHaveBeenCalledWith(expect.objectContaining({
      eventType: 'video.ready', videoId: 'vid-1', courseId: 'c1', readyAt: '2026-12-02T10:00:00.000Z', duration: 62,
    }));
  });

  it('announces nothing for a repeated READY, TRANSCODING or FAILED report', async () => {
    await request(app).post(url).set(key).send({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8' }).expect(200);
    await request(app).post(url).set(key).send({ status: 'TRANSCODING' }).expect(200);
    await request(app).post(url).set(key).send({ status: 'FAILED', error: 'x' }).expect(200);
    expect(publishVideoLifecycle).not.toHaveBeenCalled();
  });

  it('rejects a call without the transcoder API key', async () => {
    const res = await request(app).post(url).send({ status: 'TRANSCODING' });
    expect(res.status).toBe(401);
    expect(prisma.video.update).not.toHaveBeenCalled();
  });

  it('stores the duration and renditions sent with READY', async () => {
    const res = await request(app).post(url).set(key)
      .send({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62, resolutions: renditions });
    expect(res.status).toBe(200);
    expect(written()).toMatchObject({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62, resolutions: renditions });
  });

  it('stores the error code next to the error text on FAILED', async () => {
    const res = await request(app).post(url).set(key)
      .send({ status: 'FAILED', error: 'unsupported or corrupt video: moov atom not found', errorCode: 'CORRUPT_OR_UNSUPPORTED' });
    expect(res.status).toBe(200);
    expect(written().metadata).toEqual({ error: 'unsupported or corrupt video: moov atom not found', errorCode: 'CORRUPT_OR_UNSUPPORTED' });
  });

  it('accepts each of the four error codes', async () => {
    for (const errorCode of ['CORRUPT_OR_UNSUPPORTED', 'SOURCE_MISSING', 'GAVE_UP', 'UNKNOWN']) {
      prisma.video.update.mockClear();
      await request(app).post(url).set(key).send({ status: 'FAILED', error: 'x', errorCode }).expect(200);
      expect(written().metadata.errorCode).toBe(errorCode);
    }
  });

  it('ignores an unknown error code but keeps the error text', async () => {
    await request(app).post(url).set(key).send({ status: 'FAILED', error: 'boom', errorCode: 'DISK_ON_FIRE' }).expect(200);
    expect(written().metadata).toEqual({ error: 'boom' });
  });

  it('drops malformed metadata rather than losing the READY', async () => {
    const malformed = [
      { duration: -3, resolutions: [{ label: '720p', width: 1280 }] },
      { duration: '62', resolutions: 'all of them' },
      { duration: 61.6, resolutions: [{ label: '720p', width: '1280', height: 720, bandwidth: 1 }] },
    ];
    for (const extras of malformed) {
      prisma.video.update.mockClear();
      const res = await request(app).post(url).set(key).send({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', ...extras });
      expect(res.status).toBe(200);
      expect(written().status).toBe('READY');
      expect(written()).not.toHaveProperty('duration');
      expect(written()).not.toHaveProperty('resolutions');
    }
  });

  it('keeps only the known fields of each rendition', async () => {
    await request(app).post(url).set(key)
      .send({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', resolutions: [{ ...renditions[0], fps: 30 }] })
      .expect(200);
    expect(written().resolutions).toEqual([renditions[0]]);
  });

  it('answers 404 for a video that no longer exists, so the transcoder stops reporting', async () => {
    prisma.video.findUnique.mockResolvedValue(null);
    const res = await request(app).post(url).set(key).send({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8' });
    expect(res.status).toBe(404);
    expect(prisma.video.update).not.toHaveBeenCalled();
  });

  it('still requires hlsMasterPath with READY', async () => {
    const res = await request(app).post(url).set(key).send({ status: 'READY', duration: 62 });
    expect(res.status).toBe(400);
  });
});

describe('replace and retry a lesson', () => {
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const { mockClient } = require('aws-sdk-client-mock');
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const { S3Client, HeadObjectCommand, ListObjectsV2Command } = require('@aws-sdk/client-s3');
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const { publishVideoUploaded } = require('../../services/kafka.service');
  const s3 = mockClient(S3Client);
  const failed = { id: 'vid-1', userId: 'u1', status: 'FAILED', originalKey: 'vid-1/original.mp4', title: 'L', description: null };

  beforeEach(() => {
    s3.reset();
    s3.on(ListObjectsV2Command).resolves({ Contents: [] });
    process.env.S3_RAW_VIDEO_BUCKET = process.env.S3_RAW_VIDEO_BUCKET || 'raw-video';
    (publishVideoUploaded as jest.Mock).mockClear();
    prisma.video.update.mockImplementation(({ data }: any) => Promise.resolve({ ...failed, ...data }));
  });

  const notFound = Object.assign(new Error('NotFound'), { name: 'NotFound', $metadata: { httpStatusCode: 404 } });

  it('retries a failed lesson from its original and republishes it', async () => {
    prisma.video.findUnique.mockResolvedValue(failed);
    s3.on(HeadObjectCommand).resolves({});
    const res = await request(app).post('/api/v1/video-upload/vid-1/retry').set('Cookie', cookie('INSTRUCTOR', 'u1'));
    expect(res.status).toBe(200);
    expect(res.body.video.status).toBe('UPLOADED');
    expect(prisma.video.update.mock.calls[0][0].data).toMatchObject({ status: 'UPLOADED', hlsMasterPath: null, readyAt: null, duration: null });
    expect(publishVideoUploaded).toHaveBeenCalledWith(expect.objectContaining({ videoId: 'vid-1', key: 'vid-1/original.mp4' }));
    expect(publishVideoLifecycle).toHaveBeenCalledWith(expect.objectContaining({ eventType: 'video.removed', videoId: 'vid-1', reason: 'RETRANSCODE' }));
    expect((publishVideoLifecycle as jest.Mock).mock.invocationCallOrder[0]).toBeLessThan(
      (publishVideoUploaded as jest.Mock).mock.invocationCallOrder[0]
    );
  });

  it('only retries failed lessons', async () => {
    prisma.video.findUnique.mockResolvedValue({ ...failed, status: 'READY' });
    const res = await request(app).post('/api/v1/video-upload/vid-1/retry').set('Cookie', cookie('INSTRUCTOR', 'u1'));
    expect(res.status).toBe(409);
    expect(publishVideoUploaded).not.toHaveBeenCalled();
  });

  it('asks for a replacement when the original is gone', async () => {
    prisma.video.findUnique.mockResolvedValue(failed);
    s3.on(HeadObjectCommand).rejects(notFound);
    const res = await request(app).post('/api/v1/video-upload/vid-1/retry').set('Cookie', cookie('INSTRUCTOR', 'u1'));
    expect(res.status).toBe(409);
    expect(res.body.message).toMatch(/replace the video/);
  });

  it("refuses someone else's lesson", async () => {
    prisma.video.findUnique.mockResolvedValue({ ...failed, userId: 'other' });
    const res = await request(app).post('/api/v1/video-upload/vid-1/retry').set('Cookie', cookie('INSTRUCTOR', 'u1'));
    expect(res.status).toBe(403);
  });

  it('presigns a replacement for the same lesson', async () => {
    prisma.video.findUnique.mockResolvedValue(failed);
    const res = await request(app)
      .post('/api/v1/video-upload/vid-1/replace/presign')
      .set('Cookie', cookie('INSTRUCTOR', 'u1'))
      .send({ contentType: 'video/mp4' });
    expect(res.status).toBe(200);
    expect(res.body.videoId).toBe('vid-1');
    expect(res.body.key).toBe('vid-1/original.mp4');
  });

  it('confirms a replacement only once the new file is there', async () => {
    prisma.video.findUnique.mockResolvedValue(failed);
    s3.on(HeadObjectCommand).rejects(notFound);
    const early = await request(app)
      .post('/api/v1/video-upload/vid-1/replace')
      .set('Cookie', cookie('INSTRUCTOR', 'u1'))
      .send({ mimeType: 'video/mp4', fileName: 'new.mp4', fileSize: 10 });
    expect(early.status).toBe(409);

    s3.on(HeadObjectCommand).resolves({});
    const res = await request(app)
      .post('/api/v1/video-upload/vid-1/replace')
      .set('Cookie', cookie('INSTRUCTOR', 'u1'))
      .send({ mimeType: 'video/mp4', fileName: 'new.mp4', fileSize: 10 });
    expect(res.status).toBe(200);
    expect(prisma.video.update.mock.calls.at(-1)[0].data).toMatchObject({ mimeType: 'video/mp4', fileName: 'new.mp4', fileSize: 10, status: 'UPLOADED', readyAt: null });
    expect(publishVideoUploaded).toHaveBeenCalledTimes(1);
    expect(publishVideoLifecycle).toHaveBeenCalledWith(expect.objectContaining({ eventType: 'video.removed', videoId: 'vid-1', reason: 'REPLACED' }));
  });
});

describe('lesson thumbnail', () => {
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const { mockClient } = require('aws-sdk-client-mock');
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const { S3Client, HeadObjectCommand, DeleteObjectCommand } = require('@aws-sdk/client-s3');
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  const { getSignedUrl } = require('@aws-sdk/s3-request-presigner');
  const key = 'lesson-thumbnails/vid-1/0b5e7a2c-1d2f-4c3b-9a8e-123456789abc.webp';
  const previous = 'lesson-thumbnails/vid-1/1c6f8b3d-2e3a-4d4c-8b9f-23456789abcd.png';
  const lesson = { id: 'vid-1', userId: 'u1', courseId: 'c1', thumbnail: previous };
  // created here rather than at collection time, so it does not displace the mock of the block above
  let s3: any;
  const deletedKeys = () => s3.commandCalls(DeleteObjectCommand).map((c: any) => c.args[0].input.Key);

  beforeAll(() => {
    s3 = mockClient(S3Client);
  });
  afterAll(() => s3.restore());
  beforeEach(() => {
    s3.reset();
    s3.on(DeleteObjectCommand).resolves({});
    prisma.video.update.mockResolvedValue({});
  });

  const presign = (contentType: unknown, id = 'u1') =>
    request(app)
      .post('/api/v1/video-upload/vid-1/thumbnail/presign')
      .set('Cookie', cookie('INSTRUCTOR', id))
      .send({ contentType });
  const confirm = (body: object, id = 'u1') =>
    request(app).put('/api/v1/video-upload/vid-1/thumbnail').set('Cookie', cookie('INSTRUCTOR', id)).send(body);

  it('presigns an upload under the lesson folder for its owner', async () => {
    prisma.video.findUnique.mockResolvedValue(lesson);
    const res = await presign('image/webp');
    expect(res.status).toBe(200);
    expect(res.body.success).toBe(true);
    expect(res.body.uploadUrl).toBe('https://storage.example/signed-upload');
    expect(res.body.key).toMatch(/^lesson-thumbnails\/vid-1\/[0-9a-f-]{36}\.webp$/);
  });

  it('refuses to presign a type it does not serve', async () => {
    prisma.video.findUnique.mockResolvedValue(lesson);
    expect((await presign('image/gif')).status).toBe(400);
  });

  it("refuses someone else's lesson with 403", async () => {
    prisma.video.findUnique.mockResolvedValue({ ...lesson, userId: 'other' });
    expect((await presign('image/png')).status).toBe(403);
    expect((await confirm({ key })).status).toBe(403);
    expect(prisma.video.update).not.toHaveBeenCalled();
  });

  it('saves a good upload and deletes the image it replaces', async () => {
    prisma.video.findUnique.mockResolvedValue(lesson);
    s3.on(HeadObjectCommand).resolves({ ContentLength: 80_000, ContentType: 'image/webp' });
    const res = await confirm({ key });
    expect(res.status).toBe(200);
    expect(res.body).toEqual({ success: true, thumbnail: key });
    expect(prisma.video.update.mock.calls[0][0]).toEqual({ where: { id: 'vid-1' }, data: { thumbnail: key } });
    expect(deletedKeys()).toEqual([previous]);
  });

  it("refuses another lesson's key without deleting it", async () => {
    prisma.video.findUnique.mockResolvedValue(lesson);
    const res = await confirm({ key: 'lesson-thumbnails/vid-2/0b5e7a2c-1d2f-4c3b-9a8e-123456789abc.webp' });
    expect(res.status).toBe(400);
    expect(prisma.video.update).not.toHaveBeenCalled();
    expect(deletedKeys()).toEqual([]);
  });

  it('refuses and deletes an upload that is too big', async () => {
    prisma.video.findUnique.mockResolvedValue(lesson);
    s3.on(HeadObjectCommand).resolves({ ContentLength: 6 * 1024 * 1024, ContentType: 'image/webp' });
    expect((await confirm({ key })).status).toBe(400);
    expect(deletedKeys()).toEqual([key]);
  });

  it('removes the thumbnail', async () => {
    prisma.video.findUnique.mockResolvedValue(lesson);
    const res = await request(app).delete('/api/v1/video-upload/vid-1/thumbnail').set('Cookie', cookie('INSTRUCTOR'));
    expect(res.status).toBe(200);
    expect(prisma.video.update.mock.calls[0][0].data).toEqual({ thumbnail: null });
    expect(deletedKeys()).toEqual([previous]);
  });

  it('serves the image publicly as a short-cached redirect to a signed URL', async () => {
    prisma.video.findUnique.mockResolvedValue({ id: 'vid-1', thumbnail: key });
    const res = await request(app).get('/api/v1/video-upload/vid-1/thumbnail');
    expect(res.status).toBe(302);
    expect(res.headers.location).toBe('https://storage.example/signed-upload');
    expect(res.headers['cache-control']).toBe('public, max-age=300');
    expect((getSignedUrl as jest.Mock).mock.calls[0][1].input).toEqual({ Bucket: 'course-assets', Key: key });
  });

  it('answers 404 without auth when the lesson uses the poster', async () => {
    prisma.video.findUnique.mockResolvedValue({ id: 'vid-1', thumbnail: null });
    const res = await request(app).get('/api/v1/video-upload/vid-1/thumbnail');
    expect(res.status).toBe(404);
  });

  it('deletes the thumbnail with the lesson', async () => {
    prisma.video.findUnique.mockResolvedValue({ ...lesson, originalKey: 'vid-1/original.mp4' });
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const { ListObjectsV2Command } = require('@aws-sdk/client-s3');
    s3.on(ListObjectsV2Command).resolves({ Contents: [] });
    const res = await request(app).delete('/api/v1/video-upload/vid-1').set('Cookie', cookie('INSTRUCTOR'));
    expect(res.status).toBe(200);
    expect(deletedKeys()).toEqual(expect.arrayContaining(['vid-1/original.mp4', previous]));
  });
});

describe('free preview lessons', () => {
  const paid = { id: 'c1', isPublished: true, price: 499 };
  const lesson = (over: object = {}) => ({ id: 'vid-1', userId: 'owner', courseId: 'c1', title: 'L', status: 'READY', isPreview: false, Course: paid, ...over });
  const patch = (body: object, id = 'owner') =>
    request(app).patch('/api/v1/video-upload/vid-1').set('Cookie', cookie('INSTRUCTOR', id)).send(body);

  beforeEach(() => {
    prisma.$transaction.mockImplementation((fn: any) => fn(prisma));
    prisma.$queryRaw.mockResolvedValue([{ id: 'c1' }]);
    prisma.video.update.mockImplementation(({ data }: any) => Promise.resolve({ ...lesson(), ...data }));
  });

  describe('GET /video-upload/:videoId', () => {
    it('plays a preview of a published course for a logged-in non-buyer', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson({ isPreview: true }));
      const res = await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('STUDENT', 'viewer'));
      expect(res.status).toBe(200);
      expect(res.body.video.isPreview).toBe(true);
      expect(prisma.enrollment.findUnique).not.toHaveBeenCalled();
    });

    it('still 403s a locked lesson for the same viewer', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      prisma.enrollment.findUnique.mockResolvedValue(null);
      expect((await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('STUDENT', 'viewer'))).status).toBe(403);
    });

    it('does not open a preview of an unpublished course', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson({ isPreview: true, Course: { ...paid, isPublished: false } }));
      prisma.enrollment.findUnique.mockResolvedValue(null);
      expect((await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('STUDENT', 'viewer'))).status).toBe(403);
    });

    it('plays the first lesson of a published course for a logged-out visitor', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      prisma.video.findFirst.mockResolvedValue({ id: 'vid-1' });
      const res = await request(app).get('/api/v1/video-upload/vid-1');
      expect(res.status).toBe(200);
      expect(prisma.enrollment.findUnique).not.toHaveBeenCalled();
    });

    it('plays the first lesson for a logged-in non-buyer without an enrolment check', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      prisma.video.findFirst.mockResolvedValue({ id: 'vid-1' });
      expect((await request(app).get('/api/v1/video-upload/vid-1').set('Cookie', cookie('STUDENT', 'viewer'))).status).toBe(200);
      expect(prisma.enrollment.findUnique).not.toHaveBeenCalled();
    });

    it("does not open a draft course's first lesson", async () => {
      prisma.video.findUnique.mockResolvedValue(lesson({ Course: { ...paid, isPublished: false } }));
      prisma.video.findFirst.mockResolvedValue({ id: 'vid-1' });
      expect((await request(app).get('/api/v1/video-upload/vid-1')).status).toBe(401);
    });

    it('answers 401 to a logged-out visitor on any other lesson', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      prisma.video.findFirst.mockResolvedValue({ id: 'some-other-first' });
      expect((await request(app).get('/api/v1/video-upload/vid-1')).status).toBe(401);
    });

    it('needs a login, preview or not', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson({ isPreview: true }));
      expect((await request(app).get('/api/v1/video-upload/vid-1')).status).toBe(401);
    });
  });

  describe('PATCH /video-upload/:videoId { isPreview }', () => {
    it('marks a lesson as a preview under a lock on the course row, not counting the free first lesson', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      prisma.video.findFirst.mockResolvedValue({ id: 'first-1' });
      prisma.video.count.mockResolvedValue(1);
      const res = await patch({ isPreview: true });
      expect(res.status).toBe(200);
      expect(res.body.video.isPreview).toBe(true);
      expect(prisma.$queryRaw).toHaveBeenCalled();
      expect(prisma.$queryRaw.mock.invocationCallOrder[0]).toBeLessThan(prisma.video.count.mock.invocationCallOrder[0]);
      expect(prisma.video.count.mock.calls[0][0].where).toEqual({
        courseId: 'c1', isPreview: true, status: { not: 'FAILED' }, id: { notIn: ['vid-1', 'first-1'] },
      });
    });

    it('refuses a third preview with 409 PREVIEW_LIMIT', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      prisma.video.count.mockResolvedValue(2);
      const res = await patch({ isPreview: true });
      expect(res.status).toBe(409);
      expect(res.body.code).toBe('PREVIEW_LIMIT');
      expect(prisma.video.update).not.toHaveBeenCalled();
    });

    it('refuses a preview on a free course with 400', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson({ Course: { ...paid, price: 0 } }));
      expect((await patch({ isPreview: true })).status).toBe(400);
      expect(prisma.$transaction).not.toHaveBeenCalled();
    });

    it('turns a preview off without counting', async () => {
      prisma.video.findUnique.mockResolvedValue(lesson({ isPreview: true }));
      const res = await patch({ isPreview: false });
      expect(res.status).toBe(200);
      expect(res.body.video.isPreview).toBe(false);
      expect(prisma.video.count).not.toHaveBeenCalled();
    });

    it("refuses someone else's lesson with 403", async () => {
      prisma.video.findUnique.mockResolvedValue(lesson());
      expect((await patch({ isPreview: true }, 'intruder')).status).toBe(403);
    });

    it('rejects a non-boolean isPreview', async () => {
      expect((await patch({ isPreview: 'yes' })).status).toBe(400);
    });
  });
});
