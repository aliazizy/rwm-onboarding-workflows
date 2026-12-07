let sessionCsrf = '';

export function setCsrfToken(value: string) {
  sessionCsrf = value;
}

export function parseCookie(cookie: string, name: string): string {
  const part = cookie
    .split(';')
    .map((x) => x.trim())
    .find((x) => x.startsWith(name + '='));
  if (!part) return '';
  try {
    return decodeURIComponent(part.slice(name.length + 1));
  } catch {
    return '';
  }
}

export function csrfToken(): string {
  const cookie = typeof document === 'undefined' ? '' : document.cookie;
  return (
    parseCookie(cookie, process.env.NEXT_PUBLIC_CSRF_COOKIE_NAME || 'brades_csrf') ||
    sessionCsrf
  );
}
