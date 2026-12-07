import path from 'node:path';
import { fileURLToPath } from 'node:url';
const rawBackendUrl = process.env.BRADES_BACKEND_URL || process.env.API_BACKEND_URL || 'http://127.0.0.1:8001';
const backend = new URL(rawBackendUrl);
if (
  !['http:', 'https:'].includes(backend.protocol) ||
  backend.username ||
  backend.password ||
  backend.search ||
  backend.hash ||
  backend.pathname !== '/'
) {
  throw new Error('BRADES_BACKEND_URL / API_BACKEND_URL must be an HTTP(S) origin without credentials or a path');
}

/** @type {import('next').NextConfig} */
const config = {
  output: 'standalone',
  outputFileTracingRoot: path.dirname(fileURLToPath(import.meta.url)),
  poweredByHeader: false,
  devIndicators: false,
  async headers() {
    return [
      {
        source: '/:path*',
        headers: [
          { key: 'X-Content-Type-Options', value: 'nosniff' },
          { key: 'X-Frame-Options', value: 'DENY' },
          { key: 'Referrer-Policy', value: 'no-referrer' },
          { key: 'Permissions-Policy', value: 'microphone=(self)' },
        ],
      },
    ];
  },
};

export default config;
