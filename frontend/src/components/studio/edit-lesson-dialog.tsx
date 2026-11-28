'use client';

import { useEffect, useState } from 'react';
import { Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Dialog, DialogBody, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { toast } from '@/components/ui/toaster';
import { LessonThumbnail } from '@/components/lesson-thumbnail';
import { getApiErrorMessage, videosApi, MAX_PREVIEWS, type CourseVideo } from '@/lib/api';
import { cn } from '@/lib/utils';
import { ThumbnailField } from './thumbnail-field';

export function EditLessonDialog({
  video,
  paidCourse,
  alwaysFree = false,
  otherPreviews,
  onClose,
  onSaved,
}: {
  video: CourseVideo | null;
  /** the course's first ready lesson, free for everyone automatically: no switch to flip */
  alwaysFree?: boolean;
  /** previews exist only on paid courses — on a free one every lesson is already free */
  paidCourse: boolean;
  /** previews used by the course's other lessons (failed ones do not count) */
  otherPreviews: number;
  onClose: () => void;
  onSaved: () => Promise<unknown> | void;
}) {
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [thumbnail, setThumbnail] = useState<string | null>(null);
  const [isPreview, setIsPreview] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!video) return;
    setTitle(video.title);
    setDescription(video.description ?? '');
    setThumbnail(video.thumbnail ?? null);
    setIsPreview(Boolean(video.isPreview));
    setError(null);
  }, [video]);

  const save = async () => {
    if (!video) return;
    setSaving(true);
    setError(null);
    try {
      const previewChanged = paidCourse && !alwaysFree && isPreview !== Boolean(video.isPreview);
      await videosApi.update(video.id, {
        title: title.trim(),
        description: description.trim(),
        ...(previewChanged ? { isPreview } : {}),
      });
      await onSaved();
      toast.success('Lesson updated');
      onClose();
    } catch (e) {
      setError(getApiErrorMessage(e, 'Could not update the lesson.'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={Boolean(video)} onOpenChange={(o) => !o && !saving && onClose()}>
      <DialogContent size="lg">
        <DialogHeader>
          <DialogTitle>Edit lesson</DialogTitle>
        </DialogHeader>
        <DialogBody className="space-y-5">
          {video ? (
            <ThumbnailField
              target={{ kind: 'lesson', id: video.id }}
              current={thumbnail}
              automaticLabel={video.status === 'READY' ? 'A frame picked from the video' : 'A frame from the video, once it is processed'}
              onChange={(key) => {
                setThumbnail(key);
                void onSaved();
              }}
              preview={<LessonThumbnail video={{ ...video, thumbnail }} className="aspect-video w-full" />}
            />
          ) : null}
          <label className="block space-y-2">
            <span className="text-sm font-medium">Title</span>
            <Input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} disabled={saving} />
          </label>
          <label className="block space-y-2">
            <span className="text-sm font-medium">Description</span>
            <Textarea
              value={description}
              rows={4}
              maxLength={5000}
              onChange={(e) => setDescription(e.target.value)}
              disabled={saving}
            />
          </label>
          {paidCourse && alwaysFree ? (
            <div className="space-y-1 rounded-xl border border-border p-4">
              <p className="text-sm font-medium">Free preview · always on</p>
              <p className="text-sm text-muted-foreground">
                The first lesson of every course is free for anyone, logged in or not. It doesn&apos;t use one of
                your {MAX_PREVIEWS} preview picks.
              </p>
            </div>
          ) : paidCourse ? (
            <PreviewSwitch
              checked={isPreview}
              onChange={setIsPreview}
              disabled={saving || (!isPreview && otherPreviews >= MAX_PREVIEWS)}
              used={otherPreviews + (isPreview ? 1 : 0)}
            />
          ) : null}
          {error ? <p className="rounded-lg bg-danger/10 px-3 py-2 text-sm text-danger">{error}</p> : null}
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button onClick={save} disabled={saving || !title.trim()} className="gap-2">
            {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function PreviewSwitch({
  checked,
  onChange,
  disabled,
  used,
}: {
  checked: boolean;
  onChange: (on: boolean) => void;
  disabled: boolean;
  used: number;
}) {
  const full = disabled && !checked;
  return (
    <div className="flex items-start justify-between gap-4 rounded-xl border border-border p-4">
      <div className="space-y-1">
        <p id="preview-label" className="text-sm font-medium">Free preview</p>
        <p className="text-sm text-muted-foreground">
          {full
            ? `${MAX_PREVIEWS} of ${MAX_PREVIEWS} previews used — turn one off to pick this lesson.`
            : `Anyone logged in can watch it without buying. ${used} of ${MAX_PREVIEWS} previews used.`}
        </p>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-labelledby="preview-label"
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={cn(
          'relative mt-0.5 inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:cursor-not-allowed disabled:opacity-50',
          checked ? 'bg-foreground' : 'bg-foreground/15'
        )}
      >
        <span
          className={cn(
            'inline-block h-5 w-5 rounded-full bg-background shadow transition-transform',
            checked ? 'translate-x-[22px]' : 'translate-x-0.5'
          )}
        />
      </button>
    </div>
  );
}
