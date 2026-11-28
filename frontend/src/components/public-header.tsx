import Link from 'next/link';
import { Logo } from '@/components/brand';
import { Button } from '@/components/ui/button';
import { ThemeToggleButton } from '@/components/theme-toggle';

export type PublicHeaderLink = { href: string; label: string };

// The logged-out header, shared by the landing page and public pages. `next` brings a visitor back after logging in.
export function PublicHeader({ links = [], next }: { links?: PublicHeaderLink[]; next?: string }) {
  const suffix = next ? `?next=${encodeURIComponent(next)}` : '';
  return (
    <header className="sticky top-0 z-40 border-b border-border bg-background">
      <nav className="mx-auto flex h-16 max-w-[1200px] items-center justify-between gap-4 px-5" aria-label="Main">
        <Logo />
        {links.length ? (
          <div className="hidden items-center gap-7 text-sm text-body md:flex">
            {links.map((l) => (
              <Link key={l.href} href={l.href} className="transition-colors hover:text-foreground">
                {l.label}
              </Link>
            ))}
          </div>
        ) : null}
        <div className="flex items-center gap-1.5">
          <ThemeToggleButton />
          <Button variant="ghost" asChild className="hidden sm:inline-flex">
            <Link href={`/login${suffix}`}>Log in</Link>
          </Button>
          <Button asChild>
            <Link href={`/signup${suffix}`}>Get started</Link>
          </Button>
        </div>
      </nav>
    </header>
  );
}
