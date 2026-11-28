'use client';

import { useEffect, useState } from 'react';
import { usersApi, onSessionExpired, type CurrentUser } from '@/lib/api';

// The current user or null, for pages anyone can see. Never redirects: a lost session drops to null.
export function useOptionalUser() {
  const [user, setUser] = useState<CurrentUser | null>(null);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    let active = true;
    usersApi
      .getCurrentUser()
      .then((u) => active && setUser(u))
      .catch(() => active && setUser(null))
      .finally(() => active && setChecking(false));
    const unsubscribe = onSessionExpired(() => {
      if (active) setUser(null);
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, []);

  return { user, checking };
}
