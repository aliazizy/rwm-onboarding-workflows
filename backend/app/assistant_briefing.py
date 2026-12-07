"""Deterministic workspace priorities using authorised case inputs only."""
from urllib.parse import quote

def workspace_briefing(cases, roles, user_id):
    """Read-only priorities from already-authorised records; never infer deadlines."""
    items = []
    for case in sorted(cases, key=lambda c: (c['case_state'] != 'ChangesRequested', c['case_id'])):
        state = case['case_state']
        own = case.get('assigned_operator_id') == user_id
        if not roles and state in ('Draft', 'ChangesRequested'):
            label = 'Respond to correction request' if state == 'ChangesRequested' else 'Continue onboarding'
            path = 'submission' if state == 'ChangesRequested' else 'intake'
        elif own and state in ('Draft', 'ChangesRequested') and set(roles) & {'AdviserOperator', 'CaseManager'}:
            label, path = 'Follow up on client corrections' if state == 'ChangesRequested' else 'Check assigned client progress', 'submission'
        elif state in ('Submitted', 'UnderReview') and set(roles) & {'CaseManager', 'ComplianceOfficer'}:
            label, path = 'View case review requirements', 'review'
        elif 'Auditor' in roles:
            label, path = 'View case history', 'review'
        else:
            continue
        items.append({'label': label + ': ' + case['party_display_name'],
                      'href': '/' + path + '/' + quote(case['case_id'], safe='')})
        if len(items) == 4:
            break
    return {'answer': ('Welcome back. How can I help you today? ' +
                       ('Here are some next steps from your authorised cases.' if items else
                        'You can ask about your workspace or continue through your dashboard.')),
            'suggestions': items, 'read_only': True,
            'unavailable': ['Task deadlines', 'Notifications', 'Appointments'],
            'sources': ['Authorised onboarding cases']}



def activity_priorities(items, user_id, timezone, now):
    """Rank only persisted, authorised personal actions using an explicit local day."""
    from datetime import datetime, date
    today = now.astimezone(timezone).date()
    priorities = []
    for item in items:
        label = None
        rank = 9
        if item['kind'] == 'Task' and item['status'] == 'Open' and item['recipient_user_id'] == user_id:
            due = date.fromisoformat(item['due_date'])
            if due <= today:
                rank = 0 if due < today else 1
                label = ('Overdue task' if rank == 0 else 'Task due today') + ': ' + item['title']
        elif item['kind'] == 'Appointment' and item['status'] in ('Requested', 'Confirmed'):
            start = datetime.fromisoformat(item['starts_at'])
            end = datetime.fromisoformat(item['ends_at'])
            if end > now and start.astimezone(timezone).date() == today:
                rank = 2
                label = ('Appointment request today' if item['status'] == 'Requested' else 'Appointment today') + ': ' + item['title']
        elif item['kind'] == 'Notification' and item['status'] == 'Unread' and item['recipient_user_id'] == user_id:
            rank, label = 3, 'Unread notification: ' + item['title']
        if label:
            priorities.append((rank, item.get('due_date') or item.get('starts_at') or '', item['activity_id'], {
                'label': label + ' · ' + item['client_name'],
                'href': '/activities?activity=' + quote(item['activity_id'], safe='') + '#' + quote(item['activity_id'], safe=''),
                'kind': item['kind'], 'case_id': item['case_id'],
            }))
    return [item[-1] for item in sorted(priorities)[:6]]
