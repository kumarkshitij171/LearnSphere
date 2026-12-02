'use client';

import Link from 'next/link';
import { Loader2 } from 'lucide-react';
import { AppShell } from '@/components/app-shell';
import { AiOverviewPanel } from '@/components/ai-admin/overview';
import { PageHeader } from '@/components/ui/page-header';
import { useRequireRole } from '@/hooks/useRequireAuth';

/**
 * The AI console (frontend SYSTEM_DESIGN.md §36.9), Overview only for now. Admin-only: the guard is
 * convenience, ai-service answers 403 to anyone else.
 */
export default function AiConsolePage() {
  const { user, checking } = useRequireRole('ADMIN');

  if (checking || !user) {
    return (
      <main className="flex min-h-screen items-center justify-center bg-background">
        <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
      </main>
    );
  }

  return (
    <AppShell user={user}>
      <div className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <PageHeader
          eyebrow={
            <Link href="/admin" className="hover:text-foreground">
              Admin
            </Link>
          }
          title="AI service"
          description="Captions and transcripts for every lesson. The tutor, voice and the lesson check join this console in later phases."
        />
        <AiOverviewPanel />
      </div>
    </AppShell>
  );
}
