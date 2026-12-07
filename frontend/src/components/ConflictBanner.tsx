"use client";

export function ConflictBanner({ onReload }: { onReload: () => void }) {
  return (
    <div id="conflict-banner" className="warning" role="alert">
      <strong>Revision Conflict (409) · This case changed in another session.</strong>
      <p>
        Your edits have not been saved. Reload the latest version before continuing.
      </p>
      <button className="secondary" onClick={onReload}>
        Reload latest
      </button>
    </div>
  );
}
