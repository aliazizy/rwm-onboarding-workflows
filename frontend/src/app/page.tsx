"use client";
import { useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { useAuth } from '@/context/AuthContext';
import { Loading, Failure } from '@/components/State';

export default function Home() {
  const { account, loading, error, refresh } = useAuth();
  const router = useRouter();
  useEffect(() => {
    if (!loading && !error) {
      router.replace(
        !account
          ? '/login'
          : account.session.active_tenant_id
            ? '/workspace'
            : '/select-tenant',
      );
    }
  }, [account, loading, error, router]);
  return (
    <main className="shell">
      {error ? <Failure error={error} retry={() => void refresh()} /> : <Loading />}
    </main>
  );
}
