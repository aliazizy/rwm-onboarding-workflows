"""Optional localhost development dictation. Model must be pre-downloaded; audio stays in memory."""
from functools import lru_cache
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from threading import Lock
from fastapi import HTTPException

_lock = Lock()


def local_available(path):
    return bool(path and all((Path(path) / name).is_file() for name in
                            ('model.bin', 'config.json', 'tokenizer.json'))
                and find_spec('faster_whisper') is not None)


@lru_cache(maxsize=1)
def _model(path):
    from faster_whisper import WhisperModel
    return WhisperModel(path, device='cpu', compute_type='int8', cpu_threads=2,
                        num_workers=1, local_files_only=True)


def _decode_limited(audio):
    import av
    import numpy as np
    chunks = []
    count = 0
    # Decode only a short dictation; reject long compressed recordings before allocating more.
    with av.open(BytesIO(audio)) as container:
        resampler = av.AudioResampler(format='s16', layout='mono', rate=16000)
        for frame in container.decode(audio=0):
            for converted in resampler.resample(frame):
                count += converted.samples
                if count > 61 * 16000:
                    raise HTTPException(422, detail='Please record no more than 60 seconds.')
                chunks.append(converted.to_ndarray().reshape(-1))
        for converted in resampler.resample(None):
            count += converted.samples
            if count > 61 * 16000:
                raise HTTPException(422, detail='Please record no more than 60 seconds.')
            chunks.append(converted.to_ndarray().reshape(-1))
    if not chunks:
        raise HTTPException(422, detail='No audio was recorded.')
    samples = np.concatenate(chunks).astype(np.float32) / 32768.0
    if float(np.max(np.abs(samples))) < 0.0001:
        raise HTTPException(422, detail='No speech was detected. Please try again.')
    return samples


def transcribe_local(audio, path):
    if not _lock.acquire(blocking=False):
        raise HTTPException(429, detail='Local transcription is busy. Please try again shortly.', headers={'Retry-After': '5'})
    try:
        samples = _decode_limited(audio)
        segments, _ = _model(path).transcribe(samples, language='en', beam_size=1,
                                              condition_on_previous_text=False)
        text = ' '.join(segment.text.strip() for segment in segments).strip()
        if not text:
            raise HTTPException(422, detail='No speech was detected. Please try again.')
        if len(text) > 2000:
            raise HTTPException(422, detail='Transcript exceeds 2,000 characters. Please record a shorter message.')
        return text
    except HTTPException:
        raise
    except Exception:
        # Do not expose audio, decoded text, filesystem paths, or model errors in HTTP responses.
        raise HTTPException(503, detail='Local transcription failed. Your chat draft is unchanged; please try again or type.') from None
    finally:
        _lock.release()
