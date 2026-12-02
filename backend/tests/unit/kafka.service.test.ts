const mockSend = jest.fn().mockResolvedValue(undefined);
const mockConnect = jest.fn().mockResolvedValue(undefined);
const mockCreateTopics = jest.fn().mockResolvedValue(true);

jest.mock('kafkajs', () => ({
  Kafka: jest.fn(() => ({
    producer: () => ({ connect: mockConnect, send: mockSend, disconnect: jest.fn() }),
    admin: () => ({ connect: jest.fn(), createTopics: mockCreateTopics, disconnect: jest.fn() }),
  })),
}));

import { publishVideoLifecycle, publishVideoUploaded } from '../../services/kafka.service';

const event = {
  videoId: 'vid-1',
  userId: 'user-1',
  bucket: 'raw-video',
  key: 'vid-1/original.mp4',
  inputS3Path: 's3://raw-video/vid-1/original.mp4',
  resolutions: ['240p', '480p', '720p', '1080p'],
};

describe('publishVideoUploaded', () => {
  it('sends a video.uploaded message keyed by videoId with the event payload', async () => {
    await publishVideoUploaded(event);

    expect(mockSend).toHaveBeenCalledTimes(1);
    const arg = mockSend.mock.calls[0][0];
    expect(arg.topic).toBe('video.uploaded');

    const msg = arg.messages[0];
    expect(msg.key).toBe('vid-1');
    const payload = JSON.parse(msg.value);
    expect(payload).toMatchObject({
      videoId: 'vid-1',
      userId: 'user-1',
      bucket: 'raw-video',
      key: 'vid-1/original.mp4',
      resolutions: event.resolutions,
    });
    expect(payload.timestamp).toBeDefined();
  });

  it('omits resolutions when the event carries none', async () => {
    const { resolutions, ...uncapped } = event;
    await publishVideoUploaded(uncapped);
    expect(JSON.parse(mockSend.mock.calls[0][0].messages[0].value)).not.toHaveProperty('resolutions');
  });

  it('propagates a send failure', async () => {
    mockSend.mockRejectedValueOnce(new Error('broker down'));
    await expect(publishVideoUploaded(event)).rejects.toThrow('broker down');
  });
});

describe('ensureKafkaTopics', () => {
  it('creates video.uploaded and video.lifecycle with the same partition count', async () => {
    await jest.isolateModulesAsync(async () => {
      const fresh = await import('../../services/kafka.service');
      await fresh.ensureKafkaTopics();
    });
    const { topics } = mockCreateTopics.mock.calls[0][0];
    expect(topics).toEqual([
      { topic: 'video.uploaded', numPartitions: 3 },
      { topic: 'video.lifecycle', numPartitions: 3 },
    ]);
  });
});

describe('publishVideoLifecycle', () => {
  const ready = {
    eventType: 'video.ready' as const,
    videoId: 'vid-1',
    courseId: 'course-1',
    readyAt: '2026-12-02T10:00:00.000Z',
    hlsMasterPath: 'vid-1/master.m3u8',
    duration: 62,
  };
  const removed = { eventType: 'video.removed' as const, videoId: 'vid-2', courseId: 'course-1', reason: 'DELETED' as const };

  it('sends to video.lifecycle keyed by videoId, with the envelope the consumer reads', async () => {
    await publishVideoLifecycle(ready);

    const arg = mockSend.mock.calls[0][0];
    expect(arg.topic).toBe('video.lifecycle');
    expect(arg.messages[0].key).toBe('vid-1');
    const payload = JSON.parse(arg.messages[0].value);
    expect(payload).toEqual({
      eventId: expect.stringMatching(/^[0-9a-f-]{36}$/),
      eventType: 'video.ready',
      occurredAt: expect.any(String),
      tenantId: 'learnsphere',
      videoId: 'vid-1',
      courseId: 'course-1',
      readyAt: '2026-12-02T10:00:00.000Z',
      hlsMasterPath: 'vid-1/master.m3u8',
      duration: 62,
    });
  });

  it('sends several events in one batch, each keyed by its own videoId', async () => {
    await publishVideoLifecycle(removed, { ...removed, videoId: 'vid-3' });
    expect(mockSend).toHaveBeenCalledTimes(1);
    const { messages } = mockSend.mock.calls[0][0];
    expect(messages.map((m: { key: string }) => m.key)).toEqual(['vid-2', 'vid-3']);
    expect(JSON.parse(messages[0].value)).toMatchObject({ eventType: 'video.removed', reason: 'DELETED' });
  });

  it('sends nothing for no events', async () => {
    await publishVideoLifecycle();
    expect(mockSend).not.toHaveBeenCalled();
  });

  it('never throws: a broker failure is logged and the caller carries on', async () => {
    mockSend.mockRejectedValueOnce(new Error('broker down'));
    const quiet = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    await expect(publishVideoLifecycle(removed)).resolves.toBeUndefined();
    expect(quiet).toHaveBeenCalledWith(expect.stringContaining('vid-2'), expect.any(Error));
    quiet.mockRestore();
  });
});
