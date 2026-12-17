"""Word-level transcript of a recording, made locally with faster-whisper (nothing leaves this machine once cached).
  python pipeline/transcribe.py <video or audio> <words.json> <models dir> [--model small.en] [--language pt] [--clean] [--names "Claude Code, ChatGPT"]
Writes {"source", "transcriber", "language", "duration", "words": [{"text", "start", "end"}]}, times in seconds.
Built-in models (small.en for English, multilingual small for other languages) are pinned to immutable Hugging Face
revisions and verified against SHA-256 checksums before loading. By default the transcript is VERBATIM: Whisper is nudged
to write down fillers and restarts (um, uh, repeated words) so the clean-up edit can find and cut them.
--clean turns that off. A short recording (one line of a voiceover) is only heard reliably without it. --names gives
the recogniser the spelling of names it could not know. Word times are its estimates, good to a few hundredths of a second.
"""
import hashlib, json, subprocess, sys
from pathlib import Path
import numpy as np
from faster_whisper import WhisperModel, download_model

# Immutable Hugging Face commits and SHA-256 checksums for built-in Systran/faster-whisper-* models.
PINNED_MODELS = {
    'small.en': {
        'revision': 'd1d751a5f8271d482d14ca55d9e2deeebbae577f',
        'files': {
            'config.json': '666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae',
            'model.bin': '62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a',
            'tokenizer.json': '929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df',
            'vocabulary.txt': 'ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf',
        },
    },
    'small': {
        'revision': '536b0662742c02347bc0e980a01041f333bce120',
        'files': {
            'config.json': 'b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828',
            'model.bin': '3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671',
            'tokenizer.json': 'fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab',
            'vocabulary.txt': '34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913',
        },
    },
}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def verify_pinned(model_dir, name):
    spec = PINNED_MODELS.get(name)
    if not spec:
        return
    base = Path(model_dir)
    stamp_file = base / '.verified.json'
    current_meta = {}
    for filename in spec['files']:
        target = base / filename
        if not target.is_file():
            sys.exit(f'Whisper model "{name}" is missing expected file "{filename}" in {base}.')
        st = target.stat()
        current_meta[filename] = [st.st_size, st.st_mtime_ns]
    if stamp_file.is_file():
        try:
            saved = json.loads(stamp_file.read_text(encoding='utf-8'))
            if saved.get('revision') == spec['revision'] and saved.get('files') == current_meta:
                return
        except (OSError, ValueError):
            pass
    for filename, expected in spec['files'].items():
        actual = sha256_file(base / filename)
        if actual != expected:
            sys.exit(f'Whisper model "{name}" checksum mismatch for {filename} (expected {expected}, got {actual}). Refusing to load unverified model.')
    try:
        stamp_file.write_text(json.dumps({'revision': spec['revision'], 'files': current_meta}) + '\n', encoding='utf-8')
    except OSError:
        pass


def load_model(name, models):
    local = models / f'faster-whisper-{name}'
    if (local / 'model.bin').exists():
        verify_pinned(local, name)
        return WhisperModel(str(local), device='cpu', compute_type='int8', cpu_threads=4, local_files_only=True)
    spec = PINNED_MODELS.get(name)
    if spec:
        try:
            cached = download_model(name, cache_dir=str(models), revision=spec['revision'], local_files_only=True)
        except Exception:
            print(f'Downloading the pinned {name} speech model ({spec["revision"][:12]}) into {models} (once)…')
            cached = download_model(name, cache_dir=str(models), revision=spec['revision'], local_files_only=False)
        verify_pinned(cached, name)
        return WhisperModel(str(cached), device='cpu', compute_type='int8', cpu_threads=4, local_files_only=True)
    print(f'Downloading the {name} speech model into {models} (once)…')
    return WhisperModel(name, device='cpu', compute_type='int8', cpu_threads=4, download_root=str(models))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    if len(args) < 3: sys.exit(__doc__)
    source, output, models = args[0], args[1], Path(args[2])
    language = sys.argv[sys.argv.index('--language') + 1] if '--language' in sys.argv else 'en'
    # English has its own, smaller model; any other language uses the pinned multilingual model (downloaded once on first use).
    name = sys.argv[sys.argv.index('--model') + 1] if '--model' in sys.argv else ('small.en' if language == 'en' else 'small')
    model = load_model(name, models)
    # A prompt written the way the speech should be transcribed keeps the hesitations in.
    verbatim = None if '--clean' in sys.argv or language != 'en' else 'Um, uh, so, like, you know, I, I mean, uh, okay.'
    names = sys.argv[sys.argv.index('--names') + 1] if '--names' in sys.argv else None
    # Decode with FFmpeg so word times are clip times: a recording's audio track often starts a little after its
    # picture (0.13 s on a phone), and first_pts=0 pads that gap instead of silently dropping it.
    decoded = subprocess.run(['ffmpeg', '-v', 'error', '-i', source, '-vn', '-ac', '1', '-ar', '16000', '-af', 'aresample=async=1:first_pts=0', '-f', 'f32le', '-'], capture_output=True)
    if decoded.returncode != 0 or not decoded.stdout: sys.exit('Could not read the audio of ' + source + '\n' + decoded.stderr.decode()[-500:])
    effective_lang = 'en' if name.endswith('.en') else language
    segments, info = model.transcribe(np.frombuffer(decoded.stdout, dtype=np.float32), language=effective_lang, word_timestamps=True, vad_filter=True,
                                      condition_on_previous_text=False, beam_size=5, initial_prompt=verbatim, hotwords=names or None)
    words = []
    for segment in segments:
        for word in segment.words or []:
            text = word.word.strip()
            if text and word.end > word.start: words.append({'text': text, 'start': round(float(word.start), 3), 'end': round(float(word.end), 3)})
    Path(output).write_text(json.dumps({'source': Path(source).name, 'transcriber': f'faster-whisper {name} (local)', 'language': effective_lang, 'duration': round(float(info.duration), 3), 'words': words}, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'Transcribed {len(words)} words locally ({effective_lang}) -> {output}')


if __name__ == '__main__':
    main()
