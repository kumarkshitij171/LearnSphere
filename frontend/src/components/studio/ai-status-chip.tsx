import { Badge } from '@/components/ui/badge';
import type { AiLessonState } from '@/lib/api';
import { aiFailureReason } from '@/lib/ai-status';

/** A lesson's captions in Studio: Transcribing, Captions ready, No speech, or Failed with the reason. */
export function AiStatusChip({ state }: { state: AiLessonState }) {
  switch (state.status) {
    case 'PENDING':
    case 'PROCESSING':
      return (
        <Badge tone="info" dot>
          Transcribing
        </Badge>
      );
    case 'READY':
      return <Badge tone="success">Captions ready</Badge>;
    case 'NO_AUDIO':
      return <Badge>No speech</Badge>;
    case 'FAILED':
      return <Badge tone="danger">Captions failed: {aiFailureReason(state.errorCode)}</Badge>;
  }
}
