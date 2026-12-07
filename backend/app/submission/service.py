"""Authorized participant, acknowledgement, and submission checklist data."""
from backend.app.auth.authorization import authorize_case_access


def submission_detail(conn,case_id):
    authorize_case_access(conn,case_id,"VIEW")
    result=dict(conn.execute("SELECT public.app_submission_requirements(%s)",(case_id,)).fetchone()[0])
    rows=conn.execute("""
        SELECT cp.participant_id,p.role_type,t.first_name,t.last_name,t.contact_email,
               cp.is_required_kyc,cp.is_required_signer
        FROM public.case_participants cp JOIN public.party_participants p USING(tenant_id,party_id,participant_id)
        JOIN public.tenant_person_profiles t USING(tenant_id,person_id)
        WHERE cp.case_id=%s ORDER BY cp.created_at,cp.participant_id
    """,(case_id,)).fetchall()
    result['participants']=[dict(zip(['participant_id','role','first_name','last_name','email','requires_kyc','requires_signature'],row)) for row in rows]
    result['signature_categories']=conn.execute("""
        SELECT COALESCE(w.approval_policy->'signature_document_categories','[]'::jsonb)
        FROM public.onboarding_cases c JOIN public.workflow_versions w ON w.tenant_id=c.tenant_id
          AND w.workflow_id=c.workflow_id AND w.version_number=c.workflow_version WHERE c.case_id=%s
    """,(case_id,)).fetchone()[0]
    signatures=conn.execute("""SELECT signature_id,participant_id,document_id,document_sha256,signature_type,signed_at
         FROM public.case_signatures WHERE case_id=%s ORDER BY signed_at""",(case_id,)).fetchall()
    result['signatures']=[dict(zip(['signature_id','participant_id','document_id','document_sha256','type','signed_at'],row)) for row in signatures]
    for signature in result['signatures']:signature['signed_at']=signature['signed_at'].isoformat()
    result['editable']=result['state'] in ('Draft','InProgress','ChangesRequested')
    people={p['participant_id']:p['first_name']+' '+p['last_name'] for p in result['participants']}
    files=dict(conn.execute('SELECT document_id,file_name FROM public.case_documents WHERE case_id=%s',(case_id,)).fetchall())
    blockers=[]
    for code in result['missing']:
        parts=code.split(':');kind=parts[0];target='/submission/'+case_id
        if kind in ('FIELD_INVALID','FIELD_MISSING'):
            field=parts[1].split('.')[-1].replace('_',' ').title()
            message='Complete a valid '+field+'.';target='/intake/'+case_id
        elif kind=='DOCUMENT_MISSING':message='Upload '+parts[1].replace('_',' ').title()+'.';target='/documents/'+case_id
        elif kind=='DOCUMENT_NOT_ACCEPTED':message='An adviser must accept '+files.get(parts[1],'the current document')+'.';target='/documents/'+case_id
        elif kind=='SIGNATURE_MISSING':message=people.get(parts[1],'A required participant')+' must acknowledge '+parts[2].replace('_',' ').title()+'.'
        elif kind.startswith('CHECK_'):message=people.get(parts[1],'A required participant')+': '+parts[2].replace('_',' ').title()+' requires authorized verification.'
        elif kind=='NO_KYC_PARTICIPANTS':message='Add at least one participant for verification.'
        elif kind=='SIGNER_NOT_AUTHORIZED':message=people.get(parts[1],'A required signer')+' needs confirmed signing authority.'
        elif kind.startswith(('SIGNER_','PARTICIPANT_')):message='An operator must complete the required participant and signer enrollment.'
        else:message='An operator must resolve this workflow requirement.'
        blockers.append({'code':code,'message':message,'href':target})
    result['blockers']=blockers
    return result
