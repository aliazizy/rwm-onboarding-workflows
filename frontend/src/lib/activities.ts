export interface Activity {
  activity_id: string; case_id: string; kind: 'Task' | 'Appointment' | 'Notification'; title: string;
  recipient_user_id: string; created_by: string; due_date: string | null; starts_at: string | null;
  ends_at: string | null; source_meeting_id?: string | null; recipient_name?: string; creator_name?: string; can_manage_session?: boolean;
  meeting_data?: {workflow_id?: string; activity_id?: string; response_user_id?: string; proposed_by?: string; transcript?: string; summary?: string; notes_at?: string}; status: string; display_status: string; revision: number; client_name: string;
}
export function activityActions(item: Activity, userId: string, now = new Date()): string[] {
  if (item.kind === 'Notification') return item.recipient_user_id === userId && item.status === 'Unread' ? ['Read'] : [];
  if (item.kind === 'Task') return item.status !== 'Open' ? [] : [
    ...(item.recipient_user_id === userId ? ['Complete'] : []), ...(item.created_by === userId ? ['Cancel'] : []),
  ];
  if (![item.recipient_user_id, item.created_by].includes(userId)) return [];
  if (item.status === 'Confirmed' && item.ends_at && new Date(item.ends_at) <= now && item.can_manage_session) return ['Complete'];
  if (!['Requested', 'Confirmed'].includes(item.status) || !item.starts_at || new Date(item.starts_at) <= now) return [];
  const responder = item.meeting_data?.response_user_id || item.recipient_user_id;
  return [...(responder === userId && item.status === 'Requested' ? ['Accept', 'Decline'] : []), 'Propose time', 'Cancel'];
}
export function browserTimezone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/London';
}
