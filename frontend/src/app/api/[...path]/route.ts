import { NextRequest, NextResponse } from 'next/server';
import { buildUpstreamUrl, resolveBackendOrigin } from '@/lib/proxy';

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

const FORWARDED_REQUEST_HEADERS = [
  'cookie',
  'x-csrf-token',
  'x-voice-consent',
  'content-type',
  'accept',
  'user-agent',
  'x-forwarded-for',
  'x-forwarded-proto',
] as const;

const FORWARDED_RESPONSE_HEADERS = [
  'content-type',
  'content-disposition',
  'cache-control',
  'x-content-type-options',
  'content-security-policy',
  'retry-after',
] as const;

async function proxyRequest(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
): Promise<NextResponse> {
  const { path } = await context.params;
  let targetUrl: string;
  try {
    targetUrl = buildUpstreamUrl(
      resolveBackendOrigin(),
      path,
      request.nextUrl.search,
    );
  } catch (err) {
    return NextResponse.json(
      { detail: { code: 'INVALID_PROXY_PATH', message: (err as Error).message } },
      { status: 400 },
    );
  }

  const upstreamHeaders = new Headers();
  for (const name of FORWARDED_REQUEST_HEADERS) {
    const val = request.headers.get(name);
    if (val !== null) {
      upstreamHeaders.set(name, val);
    }
  }

  const method = request.method.toUpperCase();
  const hasBody = !['GET', 'HEAD'].includes(method);
  let bodyBytes: ArrayBuffer | undefined;
  const voiceUpload = path.join('/') === 'assistant/voice/transcribe';
  if (hasBody && (path[path.length - 1] === 'intake-assistant' || voiceUpload) && request.body) {
    const limit = (voiceUpload ? 5 : 36) * 1024 * 1024;
    const reader = request.body.getReader();
    const chunks: Uint8Array[] = []; let length = 0;
    while (true) {
      const {done, value} = await reader.read(); if (done) break;
      length += value.byteLength;
      if (length > limit) {await reader.cancel(); return NextResponse.json({detail: 'Upload request is too large'}, {status: 413});}
      chunks.push(value);
    }
    const combined = new Uint8Array(length); let offset = 0;
    for (const chunk of chunks) {combined.set(chunk, offset); offset += chunk.byteLength;}
    bodyBytes = combined.buffer;
  } else {bodyBytes = hasBody ? await request.arrayBuffer() : undefined;}

  const upstreamResponse = await fetch(targetUrl, {
    method,
    headers: upstreamHeaders,
    body: hasBody && bodyBytes && bodyBytes.byteLength > 0 ? bodyBytes : undefined,
    redirect: 'manual',
    cache: 'no-store',
    signal: request.signal,
  });

  const responseHeaders = new Headers();
  for (const name of FORWARDED_RESPONSE_HEADERS) {
    const val = upstreamResponse.headers.get(name);
    if (val !== null) {
      responseHeaders.set(name, val);
    }
  }

  const setCookies =
    typeof upstreamResponse.headers.getSetCookie === 'function'
      ? upstreamResponse.headers.getSetCookie()
      : [];
  if (setCookies.length > 0) {
    for (const cookie of setCookies) {
      responseHeaders.append('Set-Cookie', cookie);
    }
  } else {
    const singleCookie = upstreamResponse.headers.get('set-cookie');
    if (singleCookie) {
      responseHeaders.set('Set-Cookie', singleCookie);
    }
  }

  const responseBody = await upstreamResponse.arrayBuffer();
  return new NextResponse(responseBody, {
    status: upstreamResponse.status,
    headers: responseHeaders,
  });
}

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function PUT(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function DELETE(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}

export async function PATCH(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  return proxyRequest(request, context);
}
