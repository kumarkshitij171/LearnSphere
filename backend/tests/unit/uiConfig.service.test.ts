import fs from 'fs';
import path from 'path';
import { PrismaClient } from '@prisma/client';
import { ensureUiConfigSeeded, getAdminView, publishDraft } from '../../services/uiConfig.service';
import { validateUiConfig } from '../../utils/uiConfigValidator';

const prisma: any = new PrismaClient();

describe('ensureUiConfigSeeded', () => {
  it('creates v1 from the checked-in default on an empty database', async () => {
    prisma.uiConfigState.findUnique.mockResolvedValue(null);
    prisma.$transaction.mockResolvedValue([]);
    expect(await ensureUiConfigSeeded()).toBe(true);
    expect(prisma.uiConfigVersion.create.mock.calls[0][0].data).toMatchObject({
      version: 1,
      message: 'seeded from config/ui/ui-config.default.json',
    });
    expect(prisma.uiConfigState.create).toHaveBeenCalledWith({ data: { id: 'ui', publishedVersion: 1 } });
  });

  it('does nothing when a config already exists', async () => {
    prisma.uiConfigState.findUnique.mockResolvedValue({ id: 'ui', publishedVersion: 7 });
    expect(await ensureUiConfigSeeded()).toBe(false);
    expect(prisma.$transaction).not.toHaveBeenCalled();
  });

  it('treats another replica seeding first as success', async () => {
    prisma.uiConfigState.findUnique.mockResolvedValue(null);
    prisma.$transaction.mockRejectedValue({ code: 'P2002' });
    expect(await ensureUiConfigSeeded()).toBe(false);
  });
});

// A draft saved before schema v2, with one admin edit (the tagline) that must survive the upgrade.
const v2Default = () =>
  JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/ui/ui-config.default.json'), 'utf8'));
const v1Draft = () => ({
  schemaVersion: 1,
  branding: {
    appName: 'LearnSphere',
    wordmark: { primary: 'Learn', accent: 'Sphere' },
    tagline: 'Our own tagline',
    logoUrl: null,
    supportEmail: 'support@learnsphere.dev',
  },
  theme: { primary: '83 78% 55%', accent: '83 78% 55%', background: '240 24% 5%', radius: '0.75rem' },
  navigation: v2Default().navigation,
  home: { hero: {}, sections: [{ type: 'features', enabled: true }] },
  features: { purchases: true, instructorRequests: true, studyProgress: true },
  copy: v2Default().copy,
  announcement: v2Default().announcement,
});

describe('drafts saved under an older schema', () => {
  it('reach the editor upgraded to the current schema, admin edits kept', async () => {
    prisma.uiConfigState.findUnique.mockResolvedValue({ id: 'ui', publishedVersion: 4 });
    prisma.uiConfigVersion.findUnique.mockResolvedValue({ version: 4, config: v2Default() });
    prisma.uiConfigDraft.findUnique.mockResolvedValue({ authorId: 'a1', baseVersion: 4, config: v1Draft() });
    expect(validateUiConfig(v1Draft()).ok).toBe(false);

    const { draft, published } = await getAdminView('a1');
    expect(validateUiConfig(draft!.config)).toEqual({ ok: true, problems: [] });
    expect((draft!.config as any).schemaVersion).toBe(2);
    expect((draft!.config as any).branding.tagline).toBe('Our own tagline');
    expect(validateUiConfig(published!.config).ok).toBe(true);
  });

  it('publishes the upgraded document, never the stored old shape', async () => {
    prisma.uiConfigDraft.findUnique.mockResolvedValue({ authorId: 'a1', baseVersion: 4, config: v1Draft() });
    prisma.$transaction.mockImplementation((fn: any) => fn(prisma));
    prisma.uiConfigState.updateMany.mockResolvedValue({ count: 1 });
    prisma.uiConfigVersion.create.mockResolvedValue({});

    const result = await publishDraft('a1', 4, 'publish an old draft');
    expect(result).toMatchObject({ ok: true });
    const stored = prisma.uiConfigVersion.create.mock.calls[0][0].data.config;
    expect(stored.schemaVersion).toBe(2);
    expect(validateUiConfig(stored).ok).toBe(true);
  });
});
