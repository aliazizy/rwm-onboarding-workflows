"use client";
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, describeError } from './api';
import { useAuth } from '@/context/AuthContext';

export function useApi<T>(paths: string[], enabled = true, retainOnReload = false) {
  const { tenantEpoch } = useAuth();
  const key = JSON.stringify(paths);
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const previousScope = useRef('');
  const [version, setVersion] = useState(0);

  const reload = useCallback(() => setVersion((v) => v + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    let live = true;
    const scope = `${key}:${tenantEpoch}:${enabled}`;
    const retain = retainOnReload && previousScope.current === scope;
    previousScope.current = scope;
    if (!retain) setData(null);
    setError('');
    if (!enabled) {
      setLoading(false);
      return () => {
        live = false;
        controller.abort();
      };
    }
    setLoading(!retain);
    Promise.all(
      (JSON.parse(key) as string[]).map((p) =>
        api(p, { signal: controller.signal }),
      ),
    )
      .then((items) => {
        if (live && !controller.signal.aborted) {
          setData((items.length === 1 ? items[0] : items) as T);
        }
      })
      .catch((e) => {
        if (
          live &&
          !controller.signal.aborted &&
          !(e instanceof DOMException && e.name === 'AbortError')
        ) {
          setError(describeError(e));
        }
      })
      .finally(() => {
        if (live && !controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => {
      live = false;
      controller.abort();
    };
  }, [key, enabled, version, tenantEpoch, retainOnReload]);

  return { data, error, loading, reload };
}
