export interface ReviewDetail {
  case_id: string;
  state: string;
  revision: number;
  snapshot_hash: string | null;
  reviewer_id: string | null;
  compliance_id: string | null;
  reviewer_name: string | null;
  compliance_name: string | null;
  is_intake_only: boolean;
  engagement_status: string;
  approval_missing: string[];
  allowed_actions: string[];
  history: {
    event_id: string;
    event_type: string;
    reason: string;
    revision: number;
    created_at: string;
    actor_name: string;
  }[];
  staff: { membership_id: string; name: string; roles: string[] }[];
}
export function canReviewAction(review: ReviewDetail, action: string) {
  if (!review.allowed_actions.includes(action)) return false;
  if (action === "ASSIGN_REVIEW")
    return ["Submitted", "UnderReview"].includes(review.state);
  if (action === "BEGIN_REVIEW")
    return (
      review.state === "Submitted" &&
      !!review.reviewer_id &&
      !!review.compliance_id
    );
  if (action === "REQUEST_CHANGES") return review.state === "UnderReview";
  if (action === "APPROVE")
    return (
      review.state === "UnderReview" &&
      !review.is_intake_only &&
      !!review.snapshot_hash &&
      review.approval_missing.length === 0
    );
  if (action === "SUBMIT") return review.state === "ChangesRequested";
  return false;
}
