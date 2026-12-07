"""Appointment orchestration pilot: checkpointed drafts and explicit human commands.

No detached process holds a session or transaction during human waits. Provider
failures cannot advance the workflow. All effects and receipts commit together.
"""
from concurrent.futures import ThreadPoolExecutor
from typing import Literal
from fastapi import APIRouter, Depends, Response, HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt, ConfigDict
from psycopg.types.json import Jsonb
from backend.app.auth.dependencies import TenantContext, require_tenant_context
from backend.app.api.activities import NewActivity, SelectedFollowups, AnalyseMeeting, analyse_meeting
from backend.app.api.cases import _raise_http_for_auth_error

router = APIRouter(prefix='/api/appointment-workflows', tags=['appointment-workflows'])

class DraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool = False


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str | None = Field(default=None, max_length=36)
    expected_revision: StrictInt = Field(default=1, ge=1)
    event_key: str = Field(min_length=1, max_length=100)
    action: Literal['Start', 'Prepare', 'ConfirmRequest', 'Sync', 'DraftFollowups', 'ConfirmTasks']
    data: dict = Field(default_factory=dict)


def execute(ctx, wid, revision, key, action, data, case=None):
    return ctx.conn.execute('SELECT public.cmd_appointment_workflow(%s,%s,%s,%s,%s,%s)',
        (wid, case, revision, key, action, Jsonb(data))).fetchone()[0]


def prepare_specialists(request, participants):
    # Independent, read-only specialists operate on an already authorised snapshot.
    # Database connections are never shared between these threads.
    with ThreadPoolExecutor(max_workers=2) as workers:
        people = workers.submit(lambda: {'recipient_user_id': request['recipient_user_id'],
            'eligible': any(p['user_id'] == request['recipient_user_id'] and not p['staff'] for p in participants)})
        agenda = workers.submit(lambda: {'title': request['title'], 'starts_at': request['starts_at'],
            'ends_at': request['ends_at'], 'availability': 'Not checked against an external calendar'})
        result = {'participants': people.result(), 'agenda': agenda.result()}
    if not result['participants']['eligible']:
        raise ValueError('Choose a client with active case access')
    return result

@router.get('/{workflow_id}')
def read(workflow_id: str, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        return execute(ctx, workflow_id, 1, 'read', 'Read', {})
    except Exception as exc:
        _raise_http_for_auth_error(exc)

@router.post('/{workflow_id}')
def command(workflow_id: str, body: Command, response: Response, ctx: TenantContext = Depends(require_tenant_context)):
    response.headers['Cache-Control'] = 'no-store'
    try:
        data = body.data
        if body.action == 'Start':
            request = NewActivity.model_validate({**data, 'case_id': body.case_id, 'kind': 'Appointment'})
            data = request.model_dump(mode='json')
        if body.action in ('Prepare', 'DraftFollowups'):
            snapshot = execute(ctx, workflow_id, 1, 'read', 'Read', {})
            command_input = DraftInput.model_validate(data).model_dump() if body.action == 'DraftFollowups' else {}
            if body.action == 'Prepare' and data:
                raise ValueError('Preparation accepts no caller-supplied specialist output')
            receipt = execute(ctx, workflow_id, 1, 'read', 'Read', {'receipt_key': body.event_key})['receipt']
            if receipt:
                if receipt['action'] != body.action or receipt['request'].get('command_input') != command_input:
                    raise HTTPException(409, detail={'code':'CONFLICT','message':'Event key belongs to a different command'})
                return execute(ctx, workflow_id, body.expected_revision, body.event_key,
                    body.action, receipt['request'])
            if snapshot['revision'] != body.expected_revision:
                raise HTTPException(409, detail={'code':'CONFLICT','message':'Refresh the workflow before preparing drafts'})
            allowed = ('Preparing', 'Ready') if body.action == 'Prepare' else ('Completed', 'DraftFollowups')
            if snapshot['state'] not in allowed:
                raise HTTPException(422, detail={'code':'VALIDATION_ERROR','message':'Workflow is not ready for this preparation step'})
            if body.action == 'Prepare':
                participants = ctx.conn.execute('SELECT public.app_activity_recipients(%s)', (snapshot['case_id'],)).fetchone()[0]
                data = prepare_specialists(snapshot['payload']['request'], participants)
            else:
                source = snapshot['payload'].get('meeting_revision')
                if source is None:
                    raise ValueError('Refresh the completed meeting before generating follow-ups')
                analysis = analyse_meeting(snapshot['activity_id'], AnalyseMeeting(expected_revision=source, consent=command_input['consent']), response, ctx)
                data = analysis
            data = {**data, 'command_input': command_input}
        if body.action == 'ConfirmTasks':
            data = SelectedFollowups.model_validate({'expected_revision': 1, **data}).model_dump(mode='json')
        return execute(ctx, workflow_id, body.expected_revision, body.event_key, body.action, data, body.case_id)
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        _raise_http_for_auth_error(exc)
