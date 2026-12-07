"""Ephemeral dictation only: no assistant invocation or business command execution."""
import httpx
from urllib.parse import urlsplit
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.config import get_settings

router = APIRouter(prefix='/voice')
MAX_AUDIO_BYTES = 5 * 1024 * 1024
FORMATS = {'audio/webm': ('webm', lambda b: b.startswith(b'\x1aE\xdf\xa3')),
           'audio/ogg': ('ogg', lambda b: b.startswith(b'OggS')),
           'audio/mp4': ('m4a', lambda b: len(b) > 8 and b[4:8] == b'ftyp')}


def available(s):
    if s.VOICE_PROVIDER == 'local':
        from backend.app.local_speech import local_available
        return bool(s.VOICE_ENABLED and s.APP_ENV in ('development', 'test')
                    and local_available(s.VOICE_LOCAL_MODEL_PATH))
    try:
        url = urlsplit(s.VOICE_BASE_URL or '')
        return bool(s.VOICE_ENABLED and s.VOICE_API_KEY and s.VOICE_MODEL
                    and url.scheme == 'https' and url.hostname
                    and not (url.username or url.password or url.query or url.fragment))
    except ValueError:
        return False


@router.get('/capabilities')
def capabilities(response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    s = get_settings()
    return {'enabled': available(s), 'max_bytes': MAX_AUDIO_BYTES, 'max_seconds': 60,
            'processing': s.VOICE_PROVIDER}


def transcribe(audio, mime, settings):
    if settings.VOICE_PROVIDER == 'local':
        if not available(settings):
            raise HTTPException(503, detail='Local transcription is unavailable')
        from backend.app.local_speech import transcribe_local
        return transcribe_local(audio, settings.VOICE_LOCAL_MODEL_PATH)
    extension = FORMATS[mime][0]
    try:
        with httpx.Client(timeout=45, follow_redirects=False) as client:
            r = client.post(settings.VOICE_BASE_URL.rstrip('/') + '/audio/transcriptions',
                headers={'Authorization': 'Bearer ' + settings.VOICE_API_KEY.get_secret_value()},
                files={'file': ('dictation.' + extension, audio, mime)},
                data={'model': settings.VOICE_MODEL, 'response_format': 'json'})
            r.raise_for_status()
            text = r.json()['text']
            if not isinstance(text, str) or not text.strip() or len(text.strip()) > 2000:
                raise ValueError('Invalid transcript')
            return text.strip()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
        raise HTTPException(503, detail={'code': 'VOICE_UNAVAILABLE', 'message': 'Unable to transcribe. Your chat draft has not changed. Please try again or type your message.'}) from None


@router.post('/transcribe')
async def dictation(request: Request, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    if request.headers.get('x-voice-consent') != 'true':
        raise HTTPException(422, detail={'code': 'VOICE_CONSENT_REQUIRED', 'message': 'Confirm audio transcription first.'})
    s = get_settings()
    if not available(s):
        raise HTTPException(503, detail={'code': 'VOICE_DISABLED', 'message': 'Voice input is not configured. Please type your message.'})
    mime = request.headers.get('content-type', '').split(';')[0].strip().lower()
    if mime not in FORMATS:
        raise HTTPException(415, detail='Unsupported audio format')
    audio = bytearray()
    async for chunk in request.stream():
        if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
            raise HTTPException(413, detail='Recording exceeds 5 MiB')
        audio.extend(chunk)
    if not audio or not FORMATS[mime][1](audio):
        raise HTTPException(422, detail='Invalid or empty recording')
    # No file, database, transcript history, or object-storage writes. Only audio goes to STT.
    text = await run_in_threadpool(transcribe, bytes(audio), mime, s)
    return {'text': text, 'requires_review': True}
