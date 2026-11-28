import { describe, expect, it } from 'vitest';
import { safeNextPath, withNext } from './next-path';

describe('safeNextPath', () => {
  it.each(['/courses/abc', '/dashboard?tab=1', '/'])('keeps the same-origin path %s', (p) => {
    expect(safeNextPath(p)).toBe(p);
  });

  it.each([null, '', 'courses', '//evil.example', '/\\evil.example', 'https://evil.example', 'javascript:alert(1)'])(
    'falls back for %p',
    (p) => expect(safeNextPath(p)).toBe('/dashboard')
  );
});

describe('withNext', () => {
  it('appends with the right separator and encodes', () => {
    expect(withNext('/signup', '/courses/a')).toBe('/signup?next=%2Fcourses%2Fa');
    expect(withNext('/verify?email=x', '/courses/a')).toBe('/verify?email=x&next=%2Fcourses%2Fa');
    expect(withNext('/signup', null)).toBe('/signup');
  });
});
