export function resolveBackendOrigin(
  env: Record<string, string | undefined> = process.env,
): string {
  const raw =
    env.BRADES_BACKEND_URL || env.API_BACKEND_URL || 'http://127.0.0.1:8001';
  const url = new URL(raw);
  if (
    !['http:', 'https:'].includes(url.protocol) ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    url.pathname !== '/'
  ) {
    throw new Error(
      'BRADES_BACKEND_URL / API_BACKEND_URL must be an HTTP(S) origin without credentials or a path',
    );
  }
  return url.origin;
}

export function buildUpstreamUrl(
  origin: string,
  pathSegments: string[],
  search: string,
): string {
  if (
    !Array.isArray(pathSegments) ||
    pathSegments.length === 0 ||
    pathSegments.some(
      (seg) => !seg || seg === '.' || seg === '..' || seg.includes('\\'),
    )
  ) {
    throw new Error('Invalid API proxy path');
  }
  const encodedPath = pathSegments.map((seg) => encodeURIComponent(seg)).join('/');
  return `${origin}/api/${encodedPath}${search || ''}`;
}
