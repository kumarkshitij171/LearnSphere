'use client';

import { useEffect, useState } from 'react';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';

const TAB_KEY = 'learnsphere.rail.tab';
type RailTab = 'lessons' | 'transcript';

const isRailTab = (value: string | null): value is RailTab => value === 'lessons' || value === 'transcript';

/** The lesson page's right rail for viewers with full access: the playlist and the transcript (§36.1). */
export function LessonRail({ lessons, transcript }: { lessons: React.ReactNode; transcript: React.ReactNode }) {
  const [tab, setTab] = useState<RailTab>('lessons');

  // read after mount, so the server render and the first client render agree
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(TAB_KEY);
      if (isRailTab(saved)) setTab(saved);
    } catch {
      // a preference, not state
    }
  }, []);

  const choose = (value: string) => {
    if (!isRailTab(value)) return;
    setTab(value);
    try {
      window.localStorage.setItem(TAB_KEY, value);
    } catch {
      // a preference, not state
    }
  };

  return (
    <Tabs value={tab} onValueChange={choose} className="overflow-hidden rounded-[14px] border border-border bg-background">
      <div className="border-b border-border px-3 py-2.5">
        <TabsList aria-label="Lesson panel">
          <TabsTrigger value="lessons">Lessons</TabsTrigger>
          <TabsTrigger value="transcript">Transcript</TabsTrigger>
        </TabsList>
      </div>
      <TabsContent value="lessons">{lessons}</TabsContent>
      <TabsContent value="transcript">{transcript}</TabsContent>
    </Tabs>
  );
}
