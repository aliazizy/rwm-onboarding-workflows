"""Participants, local acknowledgements, and the complete submission checklist."""
import html
from typing import Literal
from pydantic import BaseModel,ConfigDict,StrictInt,StrictBool,Field
from fastapi import APIRouter,Depends,HTTPException
from fastapi.responses import HTMLResponse
from backend.app.auth.dependencies import TenantContext,require_tenant_context
from backend.app.auth.authorization import authorize_case_access,CaseAuthorizationError
from backend.app.api.documents import document_error
from backend.app.documents.service import list_case_documents
from backend.app.submission.service import submission_detail
from backend.app.ui_assets import SafeHTML, render_template

router=APIRouter(tags=['submission'])

class ParticipantInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:StrictInt=Field(ge=0)
    first_name:str=Field(min_length=1,max_length=128)
    last_name:str=Field(min_length=1,max_length=128)
    email:str=Field(min_length=3,max_length=255)
    role:Literal['JOINT_MEMBER','REPRESENTATIVE']

class AcknowledgementInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    expected_revision:StrictInt=Field(ge=0)
    typed_name:str=Field(min_length=1,max_length=257)
    acknowledged:StrictBool

@router.get('/api/cases/{case_id}/submission-requirements')
def requirements(case_id:str,ctx:TenantContext=Depends(require_tenant_context)):
    try:return submission_detail(ctx.conn,case_id)
    except Exception as exc:document_error(exc)

@router.post('/api/cases/{case_id}/participants')
def add_participant(case_id:str,payload:ParticipantInput,ctx:TenantContext=Depends(require_tenant_context)):
    try:
        return dict(ctx.conn.execute('SELECT public.cmd_add_case_participant(%s,%s,%s,%s,%s,%s)',
            (case_id,payload.expected_revision,payload.first_name,payload.last_name,payload.email,payload.role)).fetchone()[0])
    except Exception as exc:document_error(exc)

@router.post('/api/cases/{case_id}/participants/{participant_id}/acknowledgements/{document_id}')
def acknowledge(case_id:str,participant_id:str,document_id:str,payload:AcknowledgementInput,ctx:TenantContext=Depends(require_tenant_context)):
    try:
        return dict(ctx.conn.execute('SELECT public.cmd_acknowledge_case_document(%s,%s,%s,%s,%s,%s)',
            (case_id,participant_id,document_id,payload.expected_revision,payload.typed_name,payload.acknowledged)).fetchone()[0])
    except Exception as exc:document_error(exc)

@router.get('/submission/{case_id}',response_class=HTMLResponse)
def submission_screen(case_id:str,ctx:TenantContext=Depends(require_tenant_context)):
    try:
        data=submission_detail(ctx.conn,case_id);documents=list_case_documents(ctx.conn,case_id)['documents']
        can_edit=False;can_submit=False
        for action in ['EDIT_INTAKE','SUBMIT']:
            try:
                with ctx.conn.transaction():authorize_case_access(ctx.conn,case_id,action)
                if action=='EDIT_INTAKE':can_edit=data['editable']
                else:can_submit=data['editable'] and data['state']!='Draft'
            except CaseAuthorizationError:pass
        people=[];forms=[]
        for p in data['participants']:
            name=p['first_name']+' '+p['last_name']
            invitation=('<button type="button" class="btn btn-secondary invite" data-email="'+html.escape(p['email'] or '')+'">Issue invitation</button>') if ctx.is_staff and can_edit else ''
            people.append('<tr><td>'+html.escape(name)+'</td><td>'+html.escape(p['role'])+'</td><td>'+html.escape(p['email'] or '')+'</td><td>'
                +('Required' if p['requires_kyc'] else 'Optional')+'</td><td>'+('Required' if p['requires_signature'] else 'Optional')+'</td><td>'+invitation+'</td></tr>')
            if p['requires_signature']:
                for d in documents:
                    if d['is_superseded'] or d['category'] not in data['signature_categories']:continue
                    signed=next((s for s in data['signatures'] if s['participant_id']==p['participant_id'] and s['document_id']==d['document_id'] and s['document_sha256']==d['sha256']),None)
                    intro='<p><strong>'+html.escape(name)+'</strong> · '+html.escape(d['file_name'])+'</p>'
                    if signed:forms.append('<article class="card">'+intro+'<p>Acknowledged · '+html.escape(signed['signed_at'])+'</p></article>')
                    elif can_edit and ctx.is_client and (p['email'] or '').lower()==ctx.session.auth_email.lower():
                        forms.append('<form class="card acknowledgement" data-person="'+html.escape(p['participant_id'])+'" data-document="'+html.escape(d['document_id'])+'">'+intro
                          +'<a href="/api/cases/'+html.escape(case_id)+'/documents/'+html.escape(d['document_id'])+'/download">Download exact document</a>'
                          +'<label>Full name<input name="typed_name" required maxlength="257"></label><label><input name="acknowledged" type="checkbox" required> I acknowledge this document in the local demo. This is not a legal e-signature.</label><button class="btn btn-primary">Save local acknowledgement</button></form>')
                    else:forms.append('<article class="card">'+intro+'<p>Waiting for this participant to acknowledge the current document.</p></article>')
        missing=''.join('<li><a href="'+html.escape(item['href'])+'">'+html.escape(item['message'])+'</a></li>' for item in data['blockers']) or '<li>All configured requirements are satisfied.</li>'
        add=''
        if ctx.is_staff and can_edit:
            add='<section class="card"><h2>Add a joint member or representative</h2><form id="participant"><label>First name<input name="first_name" required maxlength="128"></label><label>Last name<input name="last_name" required maxlength="128"></label><label>Email<input name="email" type="email" required maxlength="255"></label><label>Role<select name="role"><option value="JOINT_MEMBER">Joint member</option><option value="REPRESENTATIVE">Representative</option></select></label><button class="btn btn-primary">Add participant</button></form></section>'
        submit_disabled='' if can_submit and data['ready'] else ' disabled'
        acks_html = ''.join(forms) or '<p>No acknowledgements are required by this case’s pinned workflow.</p>'
        return HTMLResponse(
            render_template(
                'submission.html',
                {
                    'CASE': case_id,
                    'STATE': data['state'],
                    'REV': str(data['revision']),
                    'CSRF': ctx.session.csrf_token,
                    'PEOPLE': SafeHTML(''.join(people)),
                    'ADD': SafeHTML(add),
                    'ACKS': SafeHTML(acks_html),
                    'MISSING': SafeHTML(missing),
                    'DISABLED': SafeHTML(submit_disabled),
                },
            ),
            headers={'Cache-Control': 'no-store'},
        )
    except Exception as exc:document_error(exc)
