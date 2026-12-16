import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import faceless from '../../engine/test/fixtures/faceless-ai-voice.storyboard.json' with { type: 'json' };
import { sign, startHarness, USER_A, type Harness } from './harness';

let h: Harness;
let api: Harness['api'];
let session: string;
let apiKey: string;

beforeAll(async () => {
  h = await startHarness();
  api = h.api;
  session = await sign(USER_A, { email: 'ada@example.com' });
  h.as(session);
  const created = await api.apiKeys.create({ body: { name: 'Agent' } });
  if (!created.ok) throw new Error(created.error.message);
  apiKey = created.data.key;
});
afterAll(() => h.close());

describe('Microsoft online voice consent boundary', () => {
  it('refuses Microsoft narration in a storyboard when the user has not opted in via Settings', async () => {
    h.as(apiKey);
    const sb = structuredClone(faceless) as Record<string, unknown>;
    sb.language = 'pt-BR';
    sb.voice = { provider: 'microsoft', speed: 1.0 };
    const proj = await api.projects.create({ body: { name: 'ms-consent', storyboard: sb } });
    expect(proj.ok).toBe(true);

    const job = await api.jobs.start({ params: { name: 'ms-consent' }, body: { kind: 'voice' } });
    expect(job).toMatchObject({ ok: false, status: 422 });
    if (!job.ok) expect(job.error.message).toMatch(/sends narration text to Microsoft/i);
  });

  it('forbids an agent (API key) from enabling Microsoft voice in settings, requiring a web session', async () => {
    h.as(apiKey);
    const denied = await api.settings.update({ body: { own: { voice: { provider: 'microsoft' } } } });
    expect(denied).toMatchObject({ ok: false, status: 403 });

    // The user enables it in their own web session:
    h.as(session);
    const enabled = await api.settings.update({ body: { own: { voice: { provider: 'microsoft' } } } });
    expect(enabled).toMatchObject({ ok: true, data: { merged: { voice: { provider: 'microsoft' } } } });

    // Once the user has opted in, an agent updating other settings (preserving voice.provider) succeeds,
    // and starting a Microsoft voice job is now allowed:
    h.as(apiKey);
    const updatedOther = await api.settings.update({ body: { own: { me: { name: 'Ada' }, voice: { provider: 'microsoft' } } } });
    expect(updatedOther.ok).toBe(true);

    const job = await api.jobs.start({ params: { name: 'ms-consent' }, body: { kind: 'voice' } });
    expect(job.ok).toBe(true);
  });
});
