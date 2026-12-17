import { builtinCatalog, indexCatalog } from '@contentskills/library';
import { describe, expect, it } from 'vitest';
import { checkProject, settingsProblems, type Storyboard } from '../src';
import { languageOf } from '../vendor/timeline.js';
import faceless from './fixtures/faceless-ai-voice.storyboard.json' with { type: 'json' };
import talking from './fixtures/talking-head.storyboard.json' with { type: 'json' };

const catalog = indexCatalog(builtinCatalog);
const check = (storyboard: Storyboard) =>
  checkProject({
    themes: (slug: string) => catalog.get(slug),
    shared: catalog.get('shared')!,
    safeZone: builtinCatalog.safeZone,
    storyboard,
  });

describe('the language a video is written and spoken in', () => {
  it('is the storyboard’s own, else the user’s, else English', () => {
    expect(languageOf({ language: 'es-MX' }, { me: { language: 'pt-BR' } })).toBe('es-MX');
    expect(languageOf({}, { me: { language: 'pt-BR' } })).toBe('pt-BR');
    expect(languageOf({}, { me: { language: '' } })).toBe('en-US');
    expect(languageOf({}, undefined)).toBe('en-US');
  });

  it('is checked on every save for shot storyboards: a code like pt-BR passes, a word like "portuguese" is named', () => {
    const ok = structuredClone(faceless) as Storyboard;
    Object.assign(ok, { language: 'pt-BR' });
    expect(check(ok).problems).toEqual([]);
    const bad = structuredClone(faceless) as Storyboard;
    Object.assign(bad, { language: 'portuguese' });
    expect(check(bad).problems).toEqual([
      '"language" is a locale code such as "en-US" or "pt-BR" (language, a dash, country in capitals), not "portuguese".',
    ]);
  });

  it('is checked on every save for footage storyboards too', () => {
    const ok = structuredClone(talking) as Storyboard;
    ok.footage = { ...ok.footage, uncut: true };
    Object.assign(ok, { language: 'es-MX' });
    expect(check(ok).problems).toEqual([]);
    const bad = structuredClone(talking) as Storyboard;
    bad.footage = { ...bad.footage, uncut: true };
    Object.assign(bad, { language: 'spanish' });
    expect(check(bad).problems).toEqual([
      '"language" is a locale code such as "en-US" or "pt-BR" (language, a dash, country in capitals), not "spanish".',
    ]);
  });

  it('rejects unknown language codes such as zz-ZZ before transcription runs', () => {
    const shotBad = structuredClone(faceless) as Storyboard;
    Object.assign(shotBad, { language: 'zz-ZZ' });
    expect(check(shotBad).problems).toEqual([
      '"language" ("zz-ZZ") is not in pipeline/languages.json or supported by Whisper (try a code such as "en-US", "pt-BR", "es-ES", "fr-FR", "de-DE", "ja-JP").',
    ]);
    const footageBad = structuredClone(talking) as Storyboard;
    footageBad.footage = { ...footageBad.footage, uncut: true };
    Object.assign(footageBad, { language: 'zz-ZZ' });
    expect(check(footageBad).problems).toEqual([
      '"language" ("zz-ZZ") is not in pipeline/languages.json or supported by Whisper (try a code such as "en-US", "pt-BR", "es-ES", "fr-FR", "de-DE", "ja-JP").',
    ]);
    expect(settingsProblems({ me: { language: 'zz-ZZ' } })).toEqual([
      '"me.language" ("zz-ZZ") is not in pipeline/languages.json or supported by Whisper (try a code such as "en-US", "pt-BR", "es-ES", "fr-FR", "de-DE", "ja-JP").',
    ]);
  });

  it('validates me.language in settings while allowing empty (unset)', () => {
    expect(settingsProblems({ me: { language: '' } })).toEqual([]);
    expect(settingsProblems({ me: { language: 'pt-BR' } })).toEqual([]);
    expect(settingsProblems({ me: { language: 'portuguese' } })).toEqual([
      '"me.language" is a locale code such as "en-US" or "pt-BR" (or empty: English).',
    ]);
  });

  it('validates bilingual voice.englishTerms, englishVoice, and englishSpeak on save', () => {
    const ok = structuredClone(faceless) as Storyboard;
    ok.language = 'pt-BR';
    ok.voice = { provider: 'microsoft', englishVoice: 'en-US-AvaNeural', englishTerms: ['OpenAI', 'MCP'], englishSpeak: { MCP: 'M C P' } };
    expect(check(ok).problems).toEqual([]);

    const bad = structuredClone(faceless) as Storyboard;
    bad.voice = { provider: 'microsoft', englishTerms: Array.from({ length: 51 }, (_, i) => `term${i}`), englishVoice: '', englishSpeak: ['not-an-object'] };
    const probs = check(bad).problems;
    expect(probs.some((p) => p.includes('englishTerms') && p.includes('maximum 50'))).toBe(true);
    expect(probs.some((p) => p.includes('englishVoice'))).toBe(true);
    expect(probs.some((p) => p.includes('englishSpeak'))).toBe(true);
  });
});
