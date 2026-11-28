'use client';

import { useEffect, useState } from 'react';

// Only a same-origin path: "/" followed by something other than "/" or "\" (no protocol-relative hops).
export function safeNextPath(raw: string | null | undefined, fallback = '/dashboard'): string {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return fallback;
  return raw;
}

export function nextFromLocation(fallback = '/dashboard'): string {
  if (typeof window === 'undefined') return fallback;
  return safeNextPath(new URLSearchParams(window.location.search).get('next'), fallback);
}

// The validated ?next= of the current page, or null; read after mount so pages need no Suspense.
export function useNextPath(): string | null {
  const [next, setNext] = useState<string | null>(null);
  useEffect(() => {
    const raw = new URLSearchParams(window.location.search).get('next');
    setNext(raw ? safeNextPath(raw, '') || null : null);
  }, []);
  return next;
}

export const withNext = (path: string, next: string | null) =>
  next ? `${path}${path.includes('?') ? '&' : '?'}next=${encodeURIComponent(next)}` : path;
