'use client';

import { AppShell } from '@/components/app-shell';
import { PublicHeader } from '@/components/public-header';
import type { CurrentUser } from '@/lib/api';

// The app shell for a signed-in viewer, the public header for everyone else.
export function ViewerShell({ user, next, children }: { user: CurrentUser | null; next?: string; children: React.ReactNode }) {
  if (user) return <AppShell user={user}>{children}</AppShell>;
  return (
    <div className="min-h-screen bg-background">
      <PublicHeader links={[{ href: '/explore', label: 'Courses' }]} next={next} />
      <main>{children}</main>
    </div>
  );
}
