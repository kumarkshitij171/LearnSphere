jest.mock('../../services/kafka.service', () => ({
  publishVideoUploaded: jest.fn().mockResolvedValue(undefined),
  publishVideoLifecycle: jest.fn().mockResolvedValue(undefined),
}));

import { PrismaClient } from '@prisma/client';
import {
  createVideoRecord,
  markVideoProcessed,
  getVideoById,
  freePreviewFor,
  withPositions,
  encodeLessonCursor,
  decodeLessonCursor,
} from '../../services/video.service';
import { publishVideoLifecycle, publishVideoUploaded } from '../../services/kafka.service';

const prisma: any = new PrismaClient();

const input = {
  videoId: 'vid-1',
  userId: 'user-1',
  courseId: 'course-1',
  originalKey: 'vid-1/original.mp4',
  title: 'Intro',
  mimeType: 'video/mp4',
};

describe('createVideoRecord', () => {
  it('creates an UPLOADED video and publishes video.uploaded', async () => {
    prisma.video.create.mockResolvedValue({ id: 'vid-1' });

    await createVideoRecord(input);

    const createArg = prisma.video.create.mock.calls[0][0];
    expect(createArg.data.status).toBe('UPLOADED');
    expect(createArg.data.id).toBe('vid-1');
    expect(createArg.data.courseId).toBe('course-1');

    expect(publishVideoUploaded).toHaveBeenCalledWith(
      expect.objectContaining({
        videoId: 'vid-1',
        bucket: 'raw-video',
        key: 'vid-1/original.mp4',
        inputS3Path: 's3://raw-video/vid-1/original.mp4',
      })
    );
  });

  it('sends no resolutions list, so the transcoder builds the ladder from the source', async () => {
    prisma.video.create.mockResolvedValue({ id: 'vid-1' });
    await createVideoRecord(input);
    expect((publishVideoUploaded as jest.Mock).mock.calls[0][0]).not.toHaveProperty('resolutions');
  });
});

describe('markVideoProcessed', () => {
  const readyAt = new Date('2026-12-02T10:00:00.000Z');
  const readyRow = {
    id: 'vid-1',
    courseId: 'course-1',
    status: 'READY',
    hlsMasterPath: 'vid-1/master.m3u8',
    duration: 62,
    readyAt,
  };

  it('a transition into READY sets readyAt in a conditional update and publishes video.ready once', async () => {
    prisma.video.findUnique.mockResolvedValueOnce({ id: 'vid-1', status: 'TRANSCODING' }).mockResolvedValueOnce(readyRow);
    prisma.video.updateMany.mockResolvedValue({ count: 1 });

    await markVideoProcessed({ videoId: 'vid-1', status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62 });

    const { where, data } = prisma.video.updateMany.mock.calls[0][0];
    expect(where).toEqual({ id: 'vid-1', status: { not: 'READY' } });
    expect(data).toMatchObject({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62 });
    expect(data.readyAt).toBeInstanceOf(Date);
    expect(prisma.video.update).not.toHaveBeenCalled();
    expect(publishVideoLifecycle).toHaveBeenCalledTimes(1);
    expect(publishVideoLifecycle).toHaveBeenCalledWith({
      eventType: 'video.ready',
      videoId: 'vid-1',
      courseId: 'course-1',
      readyAt: '2026-12-02T10:00:00.000Z',
      hlsMasterPath: 'vid-1/master.m3u8',
      duration: 62,
    });
  });

  it('a repeated READY report takes the plain update, keeps readyAt and publishes nothing', async () => {
    prisma.video.findUnique.mockResolvedValue(readyRow);
    prisma.video.updateMany.mockResolvedValue({ count: 0 });
    prisma.video.update.mockResolvedValue({});

    await markVideoProcessed({ videoId: 'vid-1', status: 'READY', hlsMasterPath: 'vid-1/master.m3u8' });

    const { data } = prisma.video.update.mock.calls[0][0];
    expect(data).toMatchObject({ status: 'READY', hlsMasterPath: 'vid-1/master.m3u8' });
    expect(data).not.toHaveProperty('readyAt');
    expect(publishVideoLifecycle).not.toHaveBeenCalled();
  });

  it('stores the duration and renditions the transcoder reports with READY', async () => {
    prisma.video.findUnique.mockResolvedValue(readyRow);
    prisma.video.updateMany.mockResolvedValue({ count: 1 });
    const resolutions = [{ label: '720p', width: 1280, height: 720, bandwidth: 3_124_000 }];

    await markVideoProcessed({ videoId: 'vid-1', status: 'READY', hlsMasterPath: 'vid-1/master.m3u8', duration: 62, resolutions });

    const { data } = prisma.video.updateMany.mock.calls[0][0];
    expect(data.duration).toBe(62);
    expect(data.resolutions).toEqual(resolutions);
    expect(data).not.toHaveProperty('metadata');
  });

  it('stores the error code next to the error text on FAILED, and announces nothing', async () => {
    prisma.video.findUnique.mockResolvedValue({ id: 'vid-1' });
    prisma.video.update.mockResolvedValue({});

    await markVideoProcessed({ videoId: 'vid-1', status: 'FAILED', error: 'moov atom not found', errorCode: 'CORRUPT_OR_UNSUPPORTED' });

    expect(prisma.video.update.mock.calls[0][0].data.metadata).toEqual({ error: 'moov atom not found', errorCode: 'CORRUPT_OR_UNSUPPORTED' });
    expect(prisma.video.updateMany).not.toHaveBeenCalled();
    expect(publishVideoLifecycle).not.toHaveBeenCalled();
  });

  it('leaves duration, renditions and metadata alone when a report does not carry them', async () => {
    prisma.video.findUnique.mockResolvedValue({ id: 'vid-1' });
    prisma.video.update.mockResolvedValue({});

    await markVideoProcessed({ videoId: 'vid-1', status: 'TRANSCODING' });

    const { data } = prisma.video.update.mock.calls[0][0];
    expect(data).not.toHaveProperty('duration');
    expect(data).not.toHaveProperty('resolutions');
    expect(data).not.toHaveProperty('metadata');
    expect(publishVideoLifecycle).not.toHaveBeenCalled();
  });

  it('returns null when the video does not exist, without writing', async () => {
    prisma.video.findUnique.mockResolvedValue(null);
    await expect(markVideoProcessed({ videoId: 'missing', status: 'READY' })).resolves.toBeNull();
    expect(prisma.video.update).not.toHaveBeenCalled();
    expect(prisma.video.updateMany).not.toHaveBeenCalled();
    expect(publishVideoLifecycle).not.toHaveBeenCalled();
  });
});

describe('freePreviewFor — who may watch without full access', () => {
  it.each([
    [{ published: true, isFirstReadyLesson: true, isPreview: false }, 'ANYONE'],
    [{ published: true, isFirstReadyLesson: true, isPreview: true }, 'ANYONE'],
    [{ published: true, isFirstReadyLesson: false, isPreview: true }, 'LOGGED_IN'],
    [{ published: true, isFirstReadyLesson: false, isPreview: false }, null],
    [{ published: false, isFirstReadyLesson: true, isPreview: true }, null],
  ])('%o → %s', (lesson, expected) => {
    expect(freePreviewFor(lesson)).toBe(expected);
  });
});

describe('withPositions', () => {
  it('numbers READY lessons from 1 in the order given and drops the rest', () => {
    const lessons = [
      { id: 'a', status: 'UPLOADED' as const },
      { id: 'b', status: 'READY' as const },
      { id: 'c', status: 'FAILED' as const },
      { id: 'd', status: 'READY' as const },
    ];
    expect(withPositions(lessons).map((l) => [l.id, l.position])).toEqual([['b', 1], ['d', 2]]);
  });
});

describe('lesson cursor', () => {
  it('round-trips a keyset', () => {
    const at = { createdAt: new Date('2026-11-01T08:00:00.123Z'), id: '3f2c8a3e-1b2d-4c5e-8f9a-0b1c2d3e4f5a' };
    expect(decodeLessonCursor(encodeLessonCursor(at))).toEqual(at);
  });

  it.each(['', 'not-base64-at-all', Buffer.from('12345').toString('base64url'), Buffer.from('abc.id').toString('base64url'), Buffer.from('-5.id').toString('base64url'), Buffer.from('100.').toString('base64url')])(
    'rejects %p',
    (cursor) => {
      expect(decodeLessonCursor(cursor)).toBeNull();
    }
  );
});

describe('getVideoById', () => {
  it('looks up the video with its owner', async () => {
    prisma.video.findUnique.mockResolvedValue({ id: 'vid-1' });
    const res = await getVideoById('vid-1');
    expect(res).toEqual({ id: 'vid-1' });
    expect(prisma.video.findUnique.mock.calls[0][0].where).toEqual({ id: 'vid-1' });
  });
});
