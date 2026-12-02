import { describe, expect, it } from 'vitest';
import { buildWebVtt, segmentAt, vttTime } from './captions';

describe('segmentAt', () => {
  const segments = [
    { startMs: 1_000, endMs: 3_000, text: 'a' },
    { startMs: 3_000, endMs: 6_000, text: 'b' },
    { startMs: 8_000, endMs: 9_000, text: 'c' },
  ];
  it('finds the last segment that has started, through a pause after it', () => {
    expect(segmentAt(segments, 1_000)).toBe(0);
    expect(segmentAt(segments, 2_999)).toBe(0);
    expect(segmentAt(segments, 3_000)).toBe(1);
    expect(segmentAt(segments, 7_000)).toBe(1);
    expect(segmentAt(segments, 60_000)).toBe(2);
  });
  it('is -1 before the first word and for an empty transcript', () => {
    expect(segmentAt(segments, 999)).toBe(-1);
    expect(segmentAt([], 5_000)).toBe(-1);
  });
});

describe('vttTime', () => {
  it('writes hours, minutes, seconds and milliseconds', () => {
    expect(vttTime(0)).toBe('00:00:00.000');
    expect(vttTime(83_456)).toBe('00:01:23.456');
    expect(vttTime(3_723_004)).toBe('01:02:03.004');
  });
  it('never goes negative', () => {
    expect(vttTime(-50)).toBe('00:00:00.000');
  });
});

describe('buildWebVtt', () => {
  it('writes one cue per segment after the header', () => {
    const vtt = buildWebVtt([
      { startMs: 0, endMs: 4_200, text: 'Welcome to the course.' },
      { startMs: 4_200, endMs: 9_000, text: 'Today: recursion.' },
    ]);
    expect(vtt).toBe(
      'WEBVTT\n\n00:00:00.000 --> 00:00:04.200\nWelcome to the course.\n\n00:00:04.200 --> 00:00:09.000\nToday: recursion.\n'
    );
  });

  it('escapes markup and keeps the timing arrow out of cue text', () => {
    const vtt = buildWebVtt([{ startMs: 0, endMs: 1_000, text: 'if a < b && b --> c <i>x</i>' }]);
    const cue = vtt.split('\n')[3];
    expect(cue).toBe('if a &lt; b &amp;&amp; b --&gt; c &lt;i&gt;x&lt;/i&gt;');
    expect(vtt.match(/-->/g)).toHaveLength(1);
  });

  it('keeps each cue on one line, so a blank line cannot end it early', () => {
    const vtt = buildWebVtt([{ startMs: 0, endMs: 1_000, text: 'first line\n\nsecond   line ' }]);
    expect(vtt).toBe('WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nfirst line second line\n');
  });

  it('skips empty text and makes every cue end after it starts', () => {
    const vtt = buildWebVtt([
      { startMs: 0, endMs: 500, text: '   ' },
      { startMs: 2_000, endMs: 2_000, text: 'Hi' },
      { startMs: 3_000, endMs: 2_500, text: 'Back' },
    ]);
    expect(vtt).toBe('WEBVTT\n\n00:00:02.000 --> 00:00:02.001\nHi\n\n00:00:03.000 --> 00:00:03.001\nBack\n');
  });

  it('is a valid empty file with no segments', () => {
    expect(buildWebVtt([])).toBe('WEBVTT\n');
  });
});
