"""Stage 1b (optional, opt-in, online): narrate a storyboard with a Microsoft neural voice through Edge's read-aloud service.
Opt-in via `"voice": {"provider": "microsoft"}` (the default remains the local offline Kokoro voice). Narration text is sent
to Microsoft over the internet using edge-tts (Edge's unofficial read-aloud endpoint, no API key or SLA); if the service is
unreachable, voice.mjs falls back to the offline Kokoro voice for the same language when available.
Writes projects/<name>/voice/<shot>.wav and voice/voice.json (durations + word timings), like voice.py.

  python voice_microsoft.py <project dir> [--language pt-BR]     narrate (only new or changed lines are sent again)

The language (--language, from the storyboard's "language" or the user's settings) picks the voice: pipeline/languages.json.
Storyboard, to choose another voice of that language: "voice": {"provider": "microsoft", "voice": "pt-BR-AntonioNeural", "speed": 1.0}
Optional bilingual mode: set "englishTerms" (list of English words/phrases) and optional "englishVoice" (e.g. "en-US-AvaNeural")
and "englishSpeak" (pronunciation overrides) so English terms inside a non-English narration are spoken in native English.
"speed" is applied afterwards with ffmpeg atempo (pitch kept), like the other voices; word timings are scaled to match.
"""
import asyncio, base64, json, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

try:
    import edge_tts
except ImportError:
    print('The optional Microsoft voice dependency (edge-tts) is not installed yet. Run:  npm run setup -- --microsoft', file=sys.stderr)
    sys.exit(2)

from settings import settings
from voice_languages import entry, language_arg

# Resource limits protecting against excessive external synthesis calls or oversized FFmpeg filter graphs.
MAX_BILINGUAL_TERMS = 50
MAX_TERM_CHARS = 80
MAX_SEGMENTS_PER_SHOT = 25
MAX_SYNTHESIS_CALLS = 200


def fail_config(msg):
    """Stop with exit code 2 for configuration, consent, or validation errors (never treated as a network fallback by voice.mjs)."""
    print(msg, file=sys.stderr)
    sys.exit(2)


def require_consent():
    """Enforce explicit user opt-in at the network boundary (even when voice_microsoft.py is invoked directly)."""
    if os.environ.get('CONTENTSKILLS_ALLOW_MICROSOFT') == '1':
        return
    if settings().get('voice', {}).get('provider') == 'microsoft':
        return
    fail_config(
        'Microsoft neural voice sends narration text to Microsoft over the internet and is disabled by default. '
        'Enable it in Settings (Voice -> Microsoft neural voice, or voice.provider: "microsoft" in settings/user.json), '
        'or set CONTENTSKILLS_ALLOW_MICROSOFT=1.'
    )


def words_from_boundaries(events):
    """WordBoundary events come in 100 ns ticks: turn them into seconds."""
    return [{'text': text, 'start': offset / 1e7, 'end': (offset + duration) / 1e7} for text, offset, duration in events]


async def synthesize(text, voice):
    communicate = edge_tts.Communicate(text, voice, boundary='WordBoundary')
    audio, events = b'', []
    async for chunk in communicate.stream():
        if chunk['type'] == 'audio': audio += chunk['data']
        elif chunk['type'] == 'WordBoundary': events.append((chunk['text'], chunk['offset'], chunk['duration']))
    if not audio: raise RuntimeError('Microsoft returned no audio')
    return audio, words_from_boundaries(events)


def split_bilingual(text, terms):
    """Split narration into alternating (segment_text, is_english) chunks matching terms (longest first)."""
    if terms is not None and not isinstance(terms, list):
        raise ValueError('"englishTerms" must be a list of strings.')
    clean_terms = sorted({t.strip() for t in (terms or []) if isinstance(t, str) and t.strip()}, key=len, reverse=True)
    if len(clean_terms) > MAX_BILINGUAL_TERMS:
        raise ValueError(f'"englishTerms" has {len(clean_terms)} entries (maximum {MAX_BILINGUAL_TERMS}).')
    too_long = [t for t in clean_terms if len(t) > MAX_TERM_CHARS]
    if too_long:
        raise ValueError(f'An entry in "englishTerms" exceeds {MAX_TERM_CHARS} characters.')
    if not clean_terms:
        return [(text, False)]
    pat = re.compile(
        r'(?<![\wÀ-ÿ])(?:' + '|'.join(re.escape(t) for t in clean_terms) + r')(?![\wÀ-ÿ])[,.:;!?…]*',
        re.IGNORECASE,
    )
    parts, pos = [], 0
    for m in pat.finditer(text):
        before = text[pos:m.start()].strip()
        if before:
            parts.append((before, False))
        hit = m.group(0).strip()
        if hit:
            parts.append((hit, True))
        pos = m.end()
    tail = text[pos:].strip()
    if tail:
        parts.append((tail, False))
    parts = parts or [(text, False)]
    if len(parts) > MAX_SEGMENTS_PER_SHOT:
        raise ValueError(f'Bilingual splitting produced {len(parts)} segments for one shot (maximum {MAX_SEGMENTS_PER_SHOT}). Reduce "englishTerms" or split the shot.')
    return parts


def spoken_english(raw_text, speak_map):
    """Apply optional spoken pronunciation override while preserving trailing punctuation."""
    if not speak_map:
        return raw_text
    m = re.match(r'^(.+?)([,.:;!?…]*)$', raw_text.strip())
    core, punct = (m.group(1), m.group(2)) if m else (raw_text.strip(), '')
    low = core.lower()
    for k, v in speak_map.items():
        if k.strip().lower() == low:
            return v + punct
    return raw_text


def ffprobe_duration(path):
    return float(subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)],
        capture_output=True, text=True, check=True,
    ).stdout)


def mp3_to_trimmed_wav(mp3_bytes, out_wav, pad_start, pad_end):
    with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmp:
        tmp.write(mp3_bytes)
        tmp_path = Path(tmp.name)
    try:
        af = (
            'silenceremove=start_periods=1:start_duration=0.005:start_threshold=-42dB,'
            'areverse,silenceremove=start_periods=1:start_duration=0.005:start_threshold=-42dB,areverse,'
            f'adelay={int(round(pad_start * 1000))}|{int(round(pad_start * 1000))},'
            f'apad=pad_dur={pad_end:.4f}'
        )
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(tmp_path), '-ar', '44100', '-ac', '1', '-af', af, str(out_wav)], check=True)
    finally:
        tmp_path.unlink(missing_ok=True)
    return ffprobe_duration(out_wav)


async def synthesize_bilingual(text, main_voice, english_voice, terms, speak_map, parts=None):
    parts = split_bilingual(text, terms) if parts is None else parts
    if len(parts) == 1 and not parts[0][1]:
        return await synthesize(text, main_voice)
    xfade = 0.016
    tmpdir = Path(tempfile.mkdtemp(prefix='cs-bilingual-'))
    try:
        wavs, all_words, cursor = [], [], 0.0
        for idx, (seg_text, is_en) in enumerate(parts):
            voice = english_voice if is_en else main_voice
            speak_txt = spoken_english(seg_text, speak_map) if is_en else seg_text
            mp3_bytes, seg_events = await synthesize(speak_txt, voice)
            is_first = idx == 0
            is_last = idx == len(parts) - 1
            ends_punct = bool(re.search(r'[,.:;!?…]$', seg_text))
            pad_start = 0.03 if is_first else 0.012
            pad_end = 0.06 if is_last else (0.075 if ends_punct else 0.018)
            wav_path = tmpdir / f'seg_{idx:02d}.wav'
            seg_dur = mp3_to_trimmed_wav(mp3_bytes, wav_path, pad_start, pad_end)
            wavs.append(str(wav_path))

            seg_tokens = seg_text.split()
            speech_start = cursor + pad_start
            speech_dur = max(0.05, seg_dur - pad_start - pad_end)
            if len(seg_events) == len(seg_tokens) and seg_events:
                e0 = seg_events[0]['start']
                e_span = max(0.05, seg_events[-1]['end'] - e0)
                for tok, ev in zip(seg_tokens, seg_events):
                    w_start = speech_start + (ev['start'] - e0) / e_span * speech_dur
                    w_end = speech_start + (ev['end'] - e0) / e_span * speech_dur
                    all_words.append({'text': tok, 'start': w_start, 'end': max(w_start + 0.02, w_end)})
            else:
                weights = [len(t) + 2 for t in seg_tokens]
                total_w = sum(weights) or 1
                at = speech_start
                for tok, wt in zip(seg_tokens, weights):
                    end = at + speech_dur * wt / total_w
                    all_words.append({'text': tok, 'start': at, 'end': max(at + 0.02, end)})
                    at = end
            cursor += seg_dur - (0.0 if is_last else xfade)

        stitched_mp3 = tmpdir / 'stitched.mp3'
        if len(wavs) == 1:
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', wavs[0], '-b:a', '128k', str(stitched_mp3)], check=True)
        else:
            inputs = []
            for w in wavs:
                inputs += ['-i', w]
            fc, prev = [], '[0:a]'
            for i in range(1, len(wavs)):
                nxt = f'[a{i}]' if i < len(wavs) - 1 else '[out]'
                fc.append(f'{prev}[{i}:a]acrossfade=d={xfade}:c1=tri:c2=tri{nxt}')
                prev = nxt
            subprocess.run(
                ['ffmpeg', '-v', 'error', '-y', *inputs, '-filter_complex', ';'.join(fc), '-map', '[out]', '-b:a', '128k', str(stitched_mp3)],
                check=True,
            )
        return stitched_mp3.read_bytes(), all_words
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main():
    require_consent()
    project = Path(sys.argv[1])
    storyboard = json.loads((project / 'storyboard.json').read_text(encoding='utf-8'))
    language = language_arg()
    s = {'provider': 'microsoft', 'language': language, 'speed': 1.0, **storyboard.get('voice', {})}
    s['language'] = language
    try:
        lang_row = entry(language)
    except SystemExit as err:
        fail_config(str(err))
    s['voice'] = s.get('voice') or lang_row['microsoft']
    if not s['voice'].startswith(language + '-'):
        print(f"  note: the voice {s['voice']} is not a {language} voice, so it will not speak {language} well.", file=sys.stderr)
    if s['provider'] != 'microsoft':
        fail_config(f"voice_microsoft.py narrates only the 'microsoft' provider (storyboard asks for '{s['provider']}').")
    english_terms = s.get('englishTerms') or []
    if not isinstance(english_terms, list) or any(not isinstance(t, str) or not t.strip() for t in english_terms):
        fail_config('"voice.englishTerms" must be a list of non-empty strings.')
    english_voice = s.get('englishVoice') or s['voice']
    if not isinstance(english_voice, str) or not english_voice.strip():
        fail_config('"voice.englishVoice" must be a non-empty string.')
    english_speak = s.get('englishSpeak') or {}
    if not isinstance(english_speak, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip() for k, v in english_speak.items()):
        fail_config('"voice.englishSpeak" must be an object mapping strings to spoken pronunciation strings.')
    out = project / 'voice'; out.mkdir(exist_ok=True)
    index_file = out / 'voice.json'
    previous = json.loads(index_file.read_text(encoding='utf-8')) if index_file.exists() else {}
    same_voice = all(previous.get(k) == s.get(k) for k in ('provider', 'voice', 'language', 'englishVoice', 'englishTerms', 'englishSpeak'))
    speed = float(s['speed'])
    shots, sent, synthesis_calls = {}, 0, 0
    for shot in storyboard['shots']:
        # A shot id becomes a file name here: the same rule as the check (pipeline/timeline.js), so it cannot name a path.
        if not re.fullmatch(r'[a-z0-9-]+', str(shot.get('id') or '')):
            fail_config(f"Shot {str(shot.get('id'))[:40]!r} needs an \"id\" made of lowercase letters, digits and dashes. Run the check on the storyboard first.")
        text = (shot.get('narration') or '').strip()
        if not text: continue
        raw = out / f"{shot['id']}.ms.json"
        old = json.loads(raw.read_text(encoding='utf-8')) if raw.exists() else None
        if not (same_voice and old and old.get('text') == text):
            if english_terms:
                try:
                    parts = split_bilingual(text, english_terms)
                except ValueError as err:
                    fail_config(f"Shot {shot['id']!r}: {err}")
                needed = len(parts)
                if synthesis_calls + needed > MAX_SYNTHESIS_CALLS:
                    fail_config(f'Microsoft narration exceeded the per-run limit of {MAX_SYNTHESIS_CALLS} synthesis requests.')
                audio, words = asyncio.run(synthesize_bilingual(text, s['voice'], english_voice, english_terms, english_speak, parts=parts))
                synthesis_calls += needed
            else:
                if synthesis_calls + 1 > MAX_SYNTHESIS_CALLS:
                    fail_config(f'Microsoft narration exceeded the per-run limit of {MAX_SYNTHESIS_CALLS} synthesis requests.')
                audio, words = asyncio.run(synthesize(text, s['voice']))
                synthesis_calls += 1
            old = {'text': text, 'audio': base64.b64encode(audio).decode(), 'words': words}
            raw.write_text(json.dumps(old), encoding='utf-8'); sent += 1
        file = f"{shot['id']}.wav"
        with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmp:
            tmp.write(base64.b64decode(old['audio']))
            tmp_path = Path(tmp.name)
        try:
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(tmp_path), '-af', f'atempo={speed}', '-ar', '44100', '-ac', '1', str(out / file)], check=True)
        finally:
            tmp_path.unlink(missing_ok=True)
        duration = ffprobe_duration(out / file)
        tokens = text.split()
        words = [{'text': w['text'], 'start': round(w['start'] / speed, 3), 'end': round(w['end'] / speed, 3)} for w in old['words']]
        if len(words) == len(tokens):
            for w, t in zip(words, tokens): w['text'] = t
            timing = 'model'
        else:
            # Share the real duration between the words by letter count, the same fallback as the Kokoro voice.
            weights = [len(t) + 2 for t in tokens]; total = sum(weights); at = 0.0; words = []
            for token, weight in zip(tokens, weights):
                end = at + duration * weight / total; words.append({'text': token, 'start': round(at, 3), 'end': round(end, 3)}); at = end
            timing = 'spread'
        shots[shot['id']] = {'text': text, 'file': file, 'duration': round(duration, 3), 'timing': timing, 'words': words}
        print(f"  {shot['id']}: {duration:.2f}s, {len(words)} words ({timing} timing)", flush=True)
    index_file.write_text(json.dumps({**s, 'shots': shots}, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    bilingual_note = f" + {english_voice} (EN)" if english_terms else ''
    print(f"Narrated {len(shots)} shots with Microsoft {s['voice']}{bilingual_note} at x{speed} -> {out.name}/  ({sent} sent to Microsoft this run)")


if __name__ == '__main__':
    main()
