import type { TranscriptSegment } from '@/lib/api';

const pad = (n: number, width = 2) => String(n).padStart(width, '0');

/** 83456 → "00:01:23.456" */
export function vttTime(ms: number): string {
  const total = Math.max(0, Math.round(ms));
  const h = Math.floor(total / 3_600_000);
  const m = Math.floor((total % 3_600_000) / 60_000);
  const s = Math.floor((total % 60_000) / 1000);
  return `${pad(h)}:${pad(m)}:${pad(s)}.${pad(total % 1000, 3)}`;
}

// Cue text is markup: escaping `>` also keeps "-->" out of it, and a blank line would end the cue.
function cueText(text: string): string {
  return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/\s+/g, ' ').trim();
}

/** The segment being spoken at `ms`: the last one that has started, or -1. Segments are in time order. */
export function segmentAt(segments: readonly TranscriptSegment[], ms: number): number {
  let lo = 0;
  let hi = segments.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const segment = segments[mid];
    if (segment && segment.startMs <= ms) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return found;
}

/** Transcript segments as a WebVTT file for a captions <track>. */
export function buildWebVtt(segments: readonly TranscriptSegment[]): string {
  const cues: string[] = [];
  for (const segment of segments) {
    const text = cueText(segment.text);
    if (!text) continue;
    const start = Math.max(0, Math.round(segment.startMs));
    // a cue must end after it starts, or the browser drops it
    const end = Math.max(Math.round(segment.endMs), start + 1);
    cues.push(`${vttTime(start)} --> ${vttTime(end)}\n${text}`);
  }
  return `${['WEBVTT', ...cues].join('\n\n')}\n`;
}
