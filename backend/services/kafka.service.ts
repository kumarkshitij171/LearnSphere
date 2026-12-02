import { randomUUID } from 'crypto';
import { Kafka, Producer } from 'kafkajs';

const brokers = (process.env.KAFKA_BROKERS || 'localhost:9092').split(',');
export const kafka = new Kafka({
  clientId: process.env.KAFKA_CLIENT_ID || 'lms-backend',
  brokers,
});

let producer: Producer | null = null;

export interface VideoUploadedEvent {
  videoId: string;
  userId: string;
  bucket: string;
  key: string;
  inputS3Path: string;
  // optional cap; when absent the transcoder builds the ladder from the source itself
  resolutions?: string[];
}

// A lesson's content became new (`video.ready`) or went away (`video.removed`), for ai-service
// (SYSTEM_DESIGN.md Part VI). Additive-only.
export type VideoRemovedReason = 'DELETED' | 'REPLACED' | 'RETRANSCODE';

export interface VideoReadyEvent {
  eventType: 'video.ready';
  videoId: string;
  courseId: string | null;
  readyAt: string;
  hlsMasterPath: string;
  duration: number | null;
}

export interface VideoRemovedEvent {
  eventType: 'video.removed';
  videoId: string;
  courseId: string | null;
  reason: VideoRemovedReason;
}

export type VideoLifecycleEvent = VideoReadyEvent | VideoRemovedEvent;

const TOPIC_VIDEO_UPLOADED = process.env.KAFKA_TOPIC_VIDEO_UPLOADED || 'video.uploaded';
const TOPIC_VIDEO_LIFECYCLE = process.env.KAFKA_TOPIC_VIDEO_LIFECYCLE || 'video.lifecycle';
const TOPIC_PARTITIONS = Number(process.env.KAFKA_TOPIC_PARTITIONS) || 3;
const TENANT_ID = process.env.TENANT_ID || 'learnsphere';

let topicsEnsured = false;

// Pre-creates the topics and waits for their partition leaders so the first
// produce never races topic auto-creation ("does not host this topic-partition").
export const ensureKafkaTopics = async (): Promise<void> => {
  if (topicsEnsured) return;
  const topics = [TOPIC_VIDEO_UPLOADED, TOPIC_VIDEO_LIFECYCLE];
  const admin = kafka.admin();
  await admin.connect();
  try {
    await admin.createTopics({
      topics: topics.map((topic) => ({ topic, numPartitions: TOPIC_PARTITIONS })),
      waitForLeaders: true,
    });
    topicsEnsured = true;
    console.log(`[Kafka] Ensured topics ${topics.map((t) => `'${t}'`).join(', ')} (${TOPIC_PARTITIONS} partition(s))`);
  } finally {
    await admin.disconnect();
  }
};

export const getKafkaProducer = async (): Promise<Producer> => {
  if (producer) return producer;
  await ensureKafkaTopics();
  producer = kafka.producer();
  await producer.connect();
  return producer;
};

export const publishVideoUploaded = async (event: VideoUploadedEvent): Promise<void> => {
  try {
    const p = await getKafkaProducer();
    await p.send({
      topic: TOPIC_VIDEO_UPLOADED,
      messages: [
        {
          key: event.videoId,
          value: JSON.stringify({
            videoId: event.videoId,
            userId: event.userId,
            bucket: event.bucket,
            key: event.key,
            inputS3Path: event.inputS3Path,
            ...(event.resolutions && { resolutions: event.resolutions }),
            timestamp: new Date().toISOString(),
          }),
        },
      ],
    });
    console.log(`[Kafka] Published video.uploaded for videoId=${event.videoId}`);
  } catch (error) {
    console.error('[Kafka] Failed to publish video.uploaded:', error);
    throw error;
  }
};

// Best-effort, unlike publishVideoUploaded: ai-service repairs a lost event with its reconcile
// sweep, so a Kafka blip must never fail a transcoder callback or a delete. Keyed by videoId, so a
// replace's removed-then-ready stays in order.
export const publishVideoLifecycle = async (...events: VideoLifecycleEvent[]): Promise<void> => {
  if (events.length === 0) return;
  try {
    const p = await getKafkaProducer();
    await p.send({
      topic: TOPIC_VIDEO_LIFECYCLE,
      messages: events.map(({ eventType, ...fields }) => ({
        key: fields.videoId,
        value: JSON.stringify({
          eventId: randomUUID(),
          eventType,
          occurredAt: new Date().toISOString(),
          tenantId: TENANT_ID,
          ...fields,
        }),
      })),
    });
  } catch (error) {
    const ids = events.map((e) => e.videoId).join(', ');
    console.error(`[Kafka] Failed to publish ${TOPIC_VIDEO_LIFECYCLE} for videoId=${ids}:`, error);
  }
};

export const disconnectKafkaProducer = async (): Promise<void> => {
  if (producer) {
    await producer.disconnect();
    producer = null;
    console.log('[Kafka] Producer disconnected');
  }
};
