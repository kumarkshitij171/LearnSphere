import { describe, expect, it } from 'vitest';
import { isSubmittableOtp } from './otp';

describe('isSubmittableOtp', () => {
  it('accepts six digits', () => {
    expect(isSubmittableOtp('235366')).toBe(true);
    expect(isSubmittableOtp('526829')).toBe(true);
  });

  it.each(['', '1234', '12345', '1234567', 'abcdef', '12 456'])('refuses %p', (code) => {
    expect(isSubmittableOtp(code)).toBe(false);
  });
});
