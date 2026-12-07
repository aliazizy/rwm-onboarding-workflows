import base64
import io
from types import SimpleNamespace

import httpx
import pymupdf
import pytest
from PIL import Image
from pydantic import SecretStr
from backend.app.intake.extraction import prepare_documents, parse_suggestions, extract_suggestions, MAX_FILE_BYTES
from backend.app.intake.schema import WEALTH_INTAKE_FORM_SCHEMA as SCHEMA


def pdf_file(pages=1):
    with pymupdf.open() as doc:
        for _ in range(pages):
            page = doc.new_page();page.insert_text((40, 60), 'First name: Taylor. Last name: Morgan. This document contains synthetic test information.')
        return {"name": "client.pdf", "content": base64.b64encode(doc.tobytes()).decode()}


def image_file():
    output=io.BytesIO();Image.new('RGB',(80,80),'white').save(output,format='PNG')
    return {"name":"client.png","content":base64.b64encode(output.getvalue()).decode()}


def candidate(**changes):
    return {"step_key":"personal_details","field_key":"first_name","field_value":"Taylor","file":0,"page":1,"quote":"First name: Taylor",**changes}


def test_pdf_and_image_are_read_without_persistence():
    pages=prepare_documents([pdf_file(),image_file()])
    assert len(pages)==2 and 'Taylor' in pages[0]['text'] and pages[1]['image']


@pytest.mark.parametrize('files',[[],[image_file()]*6,[{'name':'fake.pdf','content':base64.b64encode(b'not a pdf').decode()}],[{'name':'../image.png','content':'AA=='}],[{'name':'a.png','content':'bad base64'}],[{'name':'a.png','content':base64.b64encode(b'a'*(MAX_FILE_BYTES+1)).decode()}]])
def test_reject_invalid_uploads(files):
    with pytest.raises(ValueError):prepare_documents(files)


def test_page_and_password_limits():
    with pytest.raises(ValueError):prepare_documents([pdf_file(11)])
    with pytest.raises(ValueError):prepare_documents([pdf_file(10),pdf_file(10),pdf_file()])
    with pymupdf.open() as doc:
        doc.new_page();raw=doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,owner_pw='secret',user_pw='secret')
    with pytest.raises(ValueError):prepare_documents([{'name':'locked.pdf','content':base64.b64encode(raw).decode()}])


def test_filter_unsafe_invalid_ungrounded_and_conflicting_output():
    pages=prepare_documents([pdf_file()])
    rows=[candidate(),candidate(),candidate(field_key='last_name',field_value=123),candidate(field_value='Morgan',quote='Last name: Morgan'),candidate(field_value='Invented',quote='not in document'),candidate(page=999),candidate(step_key='investment_objectives',field_key='risk_tolerance',field_value='High'),candidate(field_key='unknown'),candidate(field_value=None)]
    result=parse_suggestions({'suggestions':rows},SCHEMA,pages)
    assert [x['field_value'] for x in result]==['Taylor','Morgan']
    assert result[0]['source']['name']=='client.pdf'


def test_pinned_schema_and_nonfinite_values_rejected():
    schema={'steps':[{'step_key':'personal_details','fields':[{'field_key':'first_name','type':'string','options':['Alex']}]}]}
    assert parse_suggestions({'suggestions':[candidate()]},schema,prepare_documents([pdf_file()]))==[]
    assert parse_suggestions({'suggestions':[candidate(step_key='financial_profile',field_key='annual_income',field_value=float('nan'))]},SCHEMA,prepare_documents([pdf_file()]))==[]


def test_provider_contract_is_vision_capable_and_structured(monkeypatch):
    seen={}
    class Provider:
        def __init__(self,**kwargs):assert kwargs['follow_redirects'] is False
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,url,**kwargs):
            seen.update(kwargs['json']);return httpx.Response(200,json={'choices':[{'message':{'content':'{"suggestions":[]}'}}]},request=httpx.Request('POST',url))
    monkeypatch.setattr('backend.app.intake.extraction.httpx.Client',Provider)
    settings=SimpleNamespace(AI_BASE_URL='https://provider.example/v1',AI_MODEL='vision-test',AI_API_KEY=SecretStr('synthetic'))
    assert extract_suggestions([image_file()],SCHEMA,settings)==[]
    assert seen['response_format']=={'type':'json_object'}
    assert any(x['type']=='image_url' for x in seen['messages'][1]['content'])
    assert 'untrusted' in seen['messages'][0]['content']
