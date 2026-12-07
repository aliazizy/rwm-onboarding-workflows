"use client";
import { useEffect, useRef, useState } from "react";
import { describeError } from "@/lib/api";
import { createOnboardingCase, issueCaseInvitation } from "@/lib/onboarding";

export interface CreatedCaseResult {
  case_id: string;
  invitation_link?: string;
}

export function CreateCaseModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (result: CreatedCaseResult) => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [partyDisplayName, setPartyDisplayName] = useState("");
  const [firstName, setFirstName] = useState("");
  const [lastName, setLastName] = useState("");
  const [email, setEmail] = useState("");
  const [issueInvite, setIssueInvite] = useState(true);
  const [onboardingMode, setOnboardingMode] = useState<"intake" | "full">(
    "intake",
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [createdCaseId, setCreatedCaseId] = useState<string | null>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  if (!open) return null;

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="create-case-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) onClose();
      }}
    >
      <form
        className="stack"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            let caseId = createdCaseId;
            if (!caseId) {
              const created = await createOnboardingCase({
                party_name: partyDisplayName.trim(),
                onboarding_mode: onboardingMode,
                first_name: firstName.trim(),
                last_name: lastName.trim(),
                email: email.trim(),
              });
              caseId = created.case_id;
              setCreatedCaseId(caseId);
            }
            let invitationLink: string | undefined;
            if (issueInvite) {
              const inv = await issueCaseInvitation(caseId, email.trim());
              invitationLink = inv.invite_url;
            }
            setCreatedCaseId(null);
            setPartyDisplayName("");
            setFirstName("");
            setLastName("");
            setEmail("");
            onCreated({ case_id: caseId, invitation_link: invitationLink });
          } catch (err) {
            setError(describeError(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <h2 id="create-case-title">Start client onboarding</h2>
        <p className="muted">
          Create a new onboarding case and optionally issue an invitation link
          for the primary client.
        </p>
        {error && (
          <div className="error" role="alert">
            {error}
          </div>
        )}
        <fieldset disabled={busy || !!createdCaseId} className="stack">
          <label>
            Onboarding journey
            <select
              value={onboardingMode}
              onChange={(e) =>
                setOnboardingMode(e.target.value as "intake" | "full")
              }
            >
              <option value="intake">
                Intake only — no engagement activation
              </option>
              <option value="full">
                Full onboarding — independent compliance approval required
              </option>
            </select>
          </label>
          <label>
            Client or household display name
            <input
              required
              value={partyDisplayName}
              onChange={(e) => setPartyDisplayName(e.target.value)}
              placeholder="e.g. Sterling Family Trust"
            />
          </label>
          <div className="formGrid">
            <label>
              First name
              <input
                required
                value={firstName}
                onChange={(e) => setFirstName(e.target.value)}
              />
            </label>
            <label>
              Last name
              <input
                required
                value={lastName}
                onChange={(e) => setLastName(e.target.value)}
              />
            </label>
          </div>
          <label>
            Client email
            <input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </label>
          <label style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <input
              type="checkbox"
              checked={issueInvite}
              onChange={(e) => setIssueInvite(e.target.checked)}
            />
            <span>Immediately issue client invitation</span>
          </label>
        </fieldset>
        {createdCaseId && (
          <p role="status">
            Case {createdCaseId} created. Retry to finish its invitation; no
            duplicate case will be created.
          </p>
        )}
        <div className="actions">
          <button type="submit" disabled={busy}>
            {busy
              ? "Saving…"
              : createdCaseId
                ? "Retry invitation"
                : "Create onboarding case"}
          </button>
          <button
            type="button"
            className="secondary"
            disabled={busy}
            onClick={() => {
              if (createdCaseId) {
                onCreated({ case_id: createdCaseId });
                setCreatedCaseId(null);
              } else onClose();
            }}
          >
            Cancel
          </button>
        </div>
      </form>
    </dialog>
  );
}
