"use client";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { api, ApiError, describeError, post } from '@/lib/api';
import { setCsrfToken } from '@/lib/csrf';
import { LatestRequest } from '@/lib/latestRequest';
import type { Account } from '@/lib/types';

interface Auth {
  account: Account | null;
  loading: boolean;
  error: string;
  notice: string;
  tenantEpoch: number;
  refresh: () => Promise<Account | null>;
  selectTenant: (tenantId: string) => Promise<void>;
  signOut: () => Promise<void>;
  clearNotice: () => void;
}

const Context = createContext<Auth | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [account, setAccount] = useState<Account | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [tenantEpoch, setTenantEpoch] = useState(0);
  const lastTenantRef = useRef<string | null>(null);
  const router = useRouter();
  const requests = useRef(new LatestRequest());
  const transitioning = useRef(false);

  const refresh = useCallback(async () => {
    if (transitioning.current) return null;
    const request = requests.current.begin();
    try {
      const data = await api<Account>('/api/auth/me', { signal: request.signal });
      if (!request.isCurrent()) return null;
      if (lastTenantRef.current !== data.session.active_tenant_id) {
        lastTenantRef.current = data.session.active_tenant_id;
        setTenantEpoch((prev) => prev + 1);
      }
      setAccount(data);
      setCsrfToken(data.session.csrf_token);
      setError('');
      return data;
    } catch (e) {
      if (!request.isCurrent()) return null;
      setAccount(null);
      setCsrfToken('');
      lastTenantRef.current = null;
      setTenantEpoch((prev) => prev + 1);
      setError('');
      if (!(e instanceof ApiError && e.status === 401)) {
        setError(describeError(e));
      }
      return null;
    } finally {
      if (request.isCurrent()) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => requests.current.invalidate();
  }, [refresh]);

  useEffect(() => {
    const onAccessRequired = (event: Event) => {
      const { target, message } = (
        event as CustomEvent<{ target: string; message: string }>
      ).detail;
      setNotice(message);
      setTenantEpoch((prev) => prev + 1);
      if (target === '/login') {
        setAccount(null);
        setCsrfToken('');
      }
      void refresh();
      router.replace(target);
    };

    const onCsrfExpired = (event: Event) => {
      const { message } = (event as CustomEvent<{ message: string }>).detail;
      setNotice(message || 'Your security token expired. Please try your action again.');
      void refresh();
    };

    window.addEventListener('brades:access-required', onAccessRequired);
    window.addEventListener('brades:csrf-expired', onCsrfExpired);
    return () => {
      window.removeEventListener('brades:access-required', onAccessRequired);
      window.removeEventListener('brades:csrf-expired', onCsrfExpired);
    };
  }, [refresh, router]);

  const selectTenant = useCallback(
    async (tenantId: string) => {
      if (transitioning.current) return;
      transitioning.current = true;
      requests.current.invalidate();
      setAccount(null);
      setLoading(true);
      setTenantEpoch((prev) => prev + 1);
      try {
        await post('/api/auth/select-tenant', { tenant_id: tenantId });
      } catch (error) {
        transitioning.current = false;
        await refresh();
        throw error;
      }
      transitioning.current = false;
      await refresh();
      router.push('/workspace');
    },
    [refresh, router],
  );

  const signOut = useCallback(async () => {
    if (transitioning.current) return;
    transitioning.current = true;
    requests.current.invalidate();
    setAccount(null);
    setLoading(true);
    setTenantEpoch((prev) => prev + 1);
    try {
      await post('/api/auth/logout', {});
    } finally {
      requests.current.invalidate();
      transitioning.current = false;
      setLoading(false);
      setError('');
      setAccount(null);
      setCsrfToken('');
      lastTenantRef.current = null;
      router.push('/login');
    }
  }, [router]);

  const clearNotice = useCallback(() => setNotice(''), []);

  return (
    <Context.Provider
      value={{
        account,
        loading,
        error,
        notice,
        tenantEpoch,
        refresh,
        selectTenant,
        signOut,
        clearNotice,
      }}
    >
      {children}
    </Context.Provider>
  );
}

export function useAuth() {
  const auth = useContext(Context);
  if (!auth) throw new Error('AuthProvider is required');
  return auth;
}

export function useProtected(tenant = true) {
  const auth = useAuth();
  const router = useRouter();
  const path = usePathname();
  useEffect(() => {
    if (!auth.loading && !auth.error) {
      if (!auth.account) router.replace('/login');
      else if (tenant && !auth.account.session.active_tenant_id)
        router.replace('/select-tenant');
    }
  }, [auth.account, auth.loading, auth.error, tenant, router, path]);
  return auth;
}
