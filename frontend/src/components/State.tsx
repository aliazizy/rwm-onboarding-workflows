"use client";

export function Loading() {
  return (
    <div className="card" role="status" aria-live="polite">
      Loading your workspace…
    </div>
  );
}

export function Failure({
  error,
  retry,
}: {
  error: string;
  retry?: () => void;
}) {
  return (
    <div className="error" role="alert">
      <p>{error}</p>
      {retry && (
        <button className="secondary" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function Status({ value }: { value: string }) {
  return (
    <span
      className={
        'badge ' +
        (['Accepted', 'Approved', 'ACTIVE', 'Submitted'].includes(value)
          ? 'success'
          : value === 'ChangesRequested'
            ? 'attention'
            : '')
      }
    >
      {value.replaceAll('_', ' ').replace(/([a-z])([A-Z])/g, '$1 $2')}
    </span>
  );
}

export function human(value: string) {
  return value
    .toLowerCase()
    .replaceAll('_', ' ')
    .replace(/\b\w/g, (x) => x.toUpperCase());
}
