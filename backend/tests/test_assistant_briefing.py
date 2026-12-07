"""Pure prioritisation regressions; no provider or database needed."""
import unittest
from backend.app.assistant_briefing import workspace_briefing

class BriefingTests(unittest.TestCase):
    def case(self, state='Draft', operator='me', cid='case-1'):
        return dict(case_id=cid, case_state=state, assigned_operator_id=operator, party_display_name='Synthetic Client')

    def test_adviser_only_suggests_assigned_cases(self):
        result = workspace_briefing([self.case(operator='other'), self.case(cid='mine')], ['AdviserOperator'], 'me')
        self.assertEqual(len(result['suggestions']), 1)
        self.assertEqual(result['suggestions'][0]['href'], '/submission/mine')
        self.assertTrue(result['read_only'])

    def test_corrections_first_and_bounded(self):
        cases = [self.case(cid=str(i)) for i in range(6)] + [self.case('ChangesRequested', cid='last')]
        result = workspace_briefing(cases, [], 'client')
        self.assertEqual(len(result['suggestions']), 4)
        self.assertEqual(result['suggestions'][0]['href'], '/submission/last')

    def test_no_fabricated_dates_or_alerts(self):
        result = workspace_briefing([], ['TenantAdmin'], 'me')
        self.assertEqual(result['suggestions'], [])
        self.assertIn('Appointments', result['unavailable'])
        self.assertNotIn('due today', result['answer'])

    def test_roles_and_encoded_links(self):
        case = self.case('Submitted', cid='unsafe/id')
        self.assertEqual(workspace_briefing([case], ['AdviserOperator'], 'me')['suggestions'], [])
        for role in ['CaseManager', 'ComplianceOfficer', 'Auditor']:
            self.assertEqual(workspace_briefing([case], [role], 'me')['suggestions'][0]['href'], '/review/unsafe%2Fid')

if __name__ == '__main__':
    unittest.main()


class ActivityPriorityTests(unittest.TestCase):
    def test_timezone_boundaries_and_completed_filtering(self):
        from backend.app.assistant_briefing import activity_priorities
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        now = datetime(2026, 10, 23, 23, 30, tzinfo=timezone.utc)
        items = [dict(activity_id='task',case_id='c',kind='Task',status='Open',title='Review evidence',recipient_user_id='me',client_name='Synthetic',due_date='2026-10-24'),
                 dict(activity_id='meeting',case_id='c',kind='Appointment',status='Confirmed',title='Review meeting',recipient_user_id='me',client_name='Synthetic',starts_at='2026-10-24T00:15:00+00:00',ends_at='2026-10-24T01:15:00+00:00')]
        london=activity_priorities(items,'me',ZoneInfo('Europe/London'),now)
        self.assertEqual([i['kind'] for i in london],['Task','Appointment'])
        self.assertEqual([i['kind'] for i in activity_priorities(items,'me',ZoneInfo('America/New_York'),now)],['Appointment'])
        items[0]['status']='Completed'
        self.assertEqual(len(activity_priorities(items,'me',ZoneInfo('Europe/London'),now)),1)

    def test_ranking_ownership_and_past_pending_appointments(self):
        from backend.app.assistant_briefing import activity_priorities
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        now=datetime(2026,10,23,12,tzinfo=timezone.utc)
        base=dict(case_id='c',title='Synthetic',client_name='Client',recipient_user_id='me')
        items=[dict(base,activity_id='today',kind='Task',status='Open',due_date='2026-10-23'),
               dict(base,activity_id='overdue',kind='Task',status='Open',due_date='2026-10-22'),
               dict(base,activity_id='old',kind='Appointment',status='Requested',starts_at='2026-10-23T09:00:00+00:00',ends_at='2026-10-23T10:00:00+00:00')]
        result=activity_priorities(items,'me',ZoneInfo('Europe/London'),now)
        self.assertEqual([i['href'] for i in result],['/activities?activity=overdue#overdue','/activities?activity=today#today'])
        self.assertEqual(activity_priorities(items,'other',ZoneInfo('Europe/London'),now),[])
