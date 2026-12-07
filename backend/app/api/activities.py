"""Personal tasks, appointment requests and transactional in-app notifications."""
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import APIRouter, Depends, Response, HTTPException
from pydantic import BaseModel, Field, AwareDatetime, StrictInt, model_validator
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.api.cases import _raise_http_for_auth_error

router = APIRouter(prefix='/api/activities', tags=['activities'])

class NewActivity(BaseModel):
    case_id: str = Field(min_length=1, max_length=36)
    kind: Literal['Task', 'Appointment']
    title: str = Field(min_length=1, max_length=180)
    recipient_user_id: str = Field(min_length=1, max_length=36)
    due_date: date | None = None
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None

    @model_validator(mode='after')
    def dates_match_kind(self):
        if not self.title.strip():
            raise ValueError('Enter a title')
        if self.kind == 'Task' and (self.due_date is None or self.starts_at is not None or self.ends_at is not None):
            raise ValueError('Tasks require a due date only')
        if self.kind == 'Appointment' and (self.due_date is not None or self.starts_at is None or self.ends_at is None or self.ends_at <= self.starts_at):
            raise ValueError('Appointments require a valid start and end with timezone')
        return self

class ActivityAction(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    action: Literal['Complete', 'Cancel', 'Accept', 'Decline', 'Read']


def list_activities(conn):
    return conn.execute('SELECT public.app_list_workspace_activities()').fetchone()[0]


def checked_timezone(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(422, detail={'code': 'INVALID_TIMEZONE', 'message': 'Choose a valid IANA timezone'})

@router.get('')
def get_activities(response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return {'items': list_activities(ctx.conn)}
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.get('/recipients/{case_id}')
def recipients(case_id: str, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return {'items': ctx.conn.execute('SELECT public.app_activity_recipients(%s)', (case_id,)).fetchone()[0]}
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.post('')
def create_activity(body: NewActivity, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_create_workspace_activity(%s,%s,%s,%s,%s,%s,%s)',
            (body.case_id, body.kind, body.title, body.recipient_user_id, body.due_date, body.starts_at, body.ends_at)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.post('/{activity_id}/actions')
def act(activity_id: str, body: ActivityAction, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_update_workspace_activity(%s,%s,%s)',
            (activity_id, body.expected_revision, body.action)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)


class MeetingProposal(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class MeetingNotes(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    transcript: str = Field(min_length=1, max_length=60000)
    summary: str = Field(default='', max_length=8000)


class Followup(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    recipient_user_id: str = Field(min_length=1, max_length=36)
    due_date: date


class SelectedFollowups(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    tasks: list[Followup] = Field(min_length=1, max_length=20)


class EditTask(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    recipient_user_id: str = Field(min_length=1, max_length=36)
    due_date: date


class AnalyseMeeting(BaseModel):
    expected_revision: StrictInt = Field(ge=1)
    consent: bool = False


@router.post('/{activity_id}/propose-time')
def propose_time(activity_id: str, body: MeetingProposal, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_propose_meeting_time(%s,%s,%s,%s)',
            (activity_id, body.expected_revision, body.starts_at, body.ends_at)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post('/{activity_id}/notes')
def save_notes(activity_id: str, body: MeetingNotes, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_save_meeting_notes(%s,%s,%s,%s)',
            (activity_id, body.expected_revision, body.transcript, body.summary)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post('/{activity_id}/followups')
def save_followups(activity_id: str, body: SelectedFollowups, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    from psycopg.types.json import Jsonb
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_save_meeting_followups(%s,%s,%s)',
            (activity_id, body.expected_revision, Jsonb([t.model_dump(mode='json') for t in body.tasks]))).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post('/{activity_id}/task')
def edit_task(activity_id: str, body: EditTask, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return ctx.conn.execute('SELECT public.cmd_edit_workspace_task(%s,%s,%s,%s)',
            (activity_id, body.expected_revision, body.recipient_user_id, body.due_date)).fetchone()[0]
    except Exception as exc:
        _raise_http_for_auth_error(exc)


@router.post('/{activity_id}/analyse')
def analyse_meeting(activity_id: str, body: AnalyseMeeting, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    from backend.app.meetings import analyse_transcript
    response.headers['Cache-Control'] = 'no-store'
    try:
        meeting = next((item for item in list_activities(ctx.conn) if item['activity_id'] == activity_id), None)
        if not meeting or not meeting.get('can_manage_session'):
            raise HTTPException(403, detail={'code': 'NOT_AUTHORIZED', 'message': 'Only the assigned adviser can analyse this meeting'})
        if meeting['revision'] != body.expected_revision:
            raise HTTPException(409, detail={'code': 'CONFLICT', 'message': 'Refresh the meeting before generating suggestions'})
        transcript = meeting.get('meeting_data', {}).get('transcript', '')
        if meeting['status'] != 'Completed' or not transcript:
            raise HTTPException(422, detail={'code': 'VALIDATION_ERROR', 'message': 'Save a transcript for a completed meeting first'})
        return {**analyse_transcript(transcript, body.consent), 'source_revision': meeting['revision']}
    except HTTPException:
        raise
    except Exception as exc:
        _raise_http_for_auth_error(exc)
