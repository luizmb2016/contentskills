import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
// @ts-expect-error untyped ESM pipeline module
import { languageForPaths, parseTranscribeArgs } from '../../../pipeline/transcribe.mjs';

describe('transcribe.mjs project language discovery', () => {
  it('reads storyboard.language from the project folder containing the media or output file', () => {
    const root = mkdtempSync(join(tmpdir(), 'cs-transcribe-lang-'));
    try {
      const proj = join(root, 'projects', 'meu-video');
      const rawDir = join(proj, 'raw');
      mkdirSync(rawDir, { recursive: true });
      writeFileSync(join(proj, 'storyboard.json'), JSON.stringify({ title: 'Teste', language: 'pt-BR' }));

      expect(languageForPaths(join(rawDir, 'clip.mp4'), join(proj, 'words.json'))).toBe('pt-BR');
      expect(languageForPaths(join(root, 'outside.wav'), join(proj, 'words.json'))).toBe('pt-BR');
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('returns undefined when there is no storyboard or no language field', () => {
    const root = mkdtempSync(join(tmpdir(), 'cs-transcribe-nolang-'));
    try {
      const proj = join(root, 'projects', 'en-video');
      mkdirSync(proj, { recursive: true });
      writeFileSync(join(proj, 'storyboard.json'), JSON.stringify({ title: 'English' }));

      expect(languageForPaths(join(proj, 'footage.mp4'), join(proj, 'words.json'))).toBeUndefined();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('parses CLI args both with and without --language', () => {
    expect(parseTranscribeArgs(['raw/clip.mp4', 'words.json'])).toEqual({
      media: 'raw/clip.mp4',
      output: 'words.json',
      explicitLang: undefined,
    });
    expect(parseTranscribeArgs(['raw/clip.mp4', 'words.json', '--language', 'pt-BR'])).toEqual({
      media: 'raw/clip.mp4',
      output: 'words.json',
      explicitLang: 'pt-BR',
    });
    expect(parseTranscribeArgs(['--language', 'es', 'raw/clip.mp4', 'words.json'])).toEqual({
      media: 'raw/clip.mp4',
      output: 'words.json',
      explicitLang: 'es',
    });
    expect(() => parseTranscribeArgs(['raw/clip.mp4', 'words.json', '--language'])).toThrow(/Usage:/);
    expect(() => parseTranscribeArgs(['raw/clip.mp4'])).toThrow(/Usage:/);
  });
});
