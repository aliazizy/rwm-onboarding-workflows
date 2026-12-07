import test from 'node:test';
import assert from 'node:assert/strict';
import { NextRequest } from 'next/server';
import { GET, POST } from '../src/app/api/[...path]/route.ts';

test('actual proxy handler forwards cookies, CSRF and exact binary upload bytes', async () => {
  const original = globalThis.fetch;
  const payload = new Uint8Array([37, 80, 68, 70, 0, 255]);
  globalThis.fetch = async (url, options) => {
    assert.match(String(url), /\/api\/cases\/synthetic\/documents\?category=PROOF_OF_IDENTITY$/);
    const headers = new Headers(options?.headers);
    assert.equal(headers.get('cookie'), 'brades_session=synthetic-session');
    assert.equal(headers.get('x-csrf-token'), 'synthetic-csrf');
    assert.equal(headers.get('content-type'), 'application/pdf');
    assert.deepEqual(new Uint8Array(options?.body as ArrayBuffer), payload);
    return Response.json({ document_id: 'synthetic-document', revision: 2 });
  };
  try {
    const response = await POST(new NextRequest('http://localhost:3000/api/cases/synthetic/documents?category=PROOF_OF_IDENTITY', {
      method: 'POST', headers: { cookie: 'brades_session=synthetic-session', 'X-CSRF-Token': 'synthetic-csrf', 'Content-Type': 'application/pdf' }, body: payload,
    }), { params: Promise.resolve({ path: ['cases', 'synthetic', 'documents'] }) });
    assert.equal(response.status, 200);
    assert.equal((await response.json()).document_id, 'synthetic-document');
  } finally { globalThis.fetch = original; }
});

test('actual proxy handler preserves protected download headers and multiple session cookies', async () => {
  const original = globalThis.fetch;
  const payload = new Uint8Array([37, 80, 68, 70, 0, 255]);
  globalThis.fetch = async () => {
    const headers = new Headers({
      'Content-Type': 'application/pdf', 'Content-Disposition': 'attachment; filename="synthetic.pdf"',
      'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff', 'Content-Security-Policy': 'sandbox', 'Retry-After': '30',
    });
    headers.append('Set-Cookie', 'brades_session=synthetic; Path=/; HttpOnly; SameSite=Lax');
    headers.append('Set-Cookie', 'brades_csrf=synthetic-csrf; Path=/; SameSite=Lax');
    return new Response(payload, { headers });
  };
  try {
    const response = await GET(new NextRequest('http://localhost:3000/api/cases/synthetic/documents/doc/download'), {
      params: Promise.resolve({ path: ['cases', 'synthetic', 'documents', 'doc', 'download'] }),
    });
    assert.deepEqual(new Uint8Array(await response.arrayBuffer()), payload);
    assert.equal(response.headers.get('content-disposition'), 'attachment; filename="synthetic.pdf"');
    assert.equal(response.headers.get('cache-control'), 'no-store');
    assert.equal(response.headers.get('x-content-type-options'), 'nosniff');
    assert.equal(response.headers.get('content-security-policy'), 'sandbox');
    assert.equal(response.headers.get('retry-after'), '30');
    assert.equal(response.headers.getSetCookie().length, 2);
  } finally { globalThis.fetch = original; }
});


test('intake assistant proxy forwards the complete JSON batch and CSRF header', async () => {
  const original = globalThis.fetch;
  const payload = JSON.stringify({consent:true, expected_revision:3, files:[{name:'synthetic.png',content:'AA=='}]});
  globalThis.fetch = async (_url, options) => {
    assert.equal(new TextDecoder().decode(options?.body as ArrayBuffer), payload);
    assert.equal(new Headers(options?.headers).get('x-csrf-token'),'synthetic');
    return Response.json({suggestions:[], persisted:false});
  };
  try {
    const response = await POST(new NextRequest('http://localhost:3000/api/cases/synthetic/intake-assistant', {method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':'synthetic'},body:payload}), {params:Promise.resolve({path:['cases','synthetic','intake-assistant']})});
    assert.equal(response.status,200);
    assert.equal((await response.json()).persisted,false);
  } finally {globalThis.fetch=original;}
});

test('intake assistant oversized streamed requests are rejected before upstream fetch', async () => {
  const original = globalThis.fetch;
  let called=false;
  globalThis.fetch=async () => {called=true;return Response.json({});};
  try {
    const request=new NextRequest('http://localhost:3000/api/cases/synthetic/intake-assistant',{method:'POST',body:new Uint8Array(36*1024*1024+1)});
    const response=await POST(request,{params:Promise.resolve({path:['cases','synthetic','intake-assistant']})});
    assert.equal(response.status,413);assert.equal(called,false);
  } finally {globalThis.fetch=original;}
});

test('voice proxy preserves explicit consent and exact audio without sending chat',async()=>{
 const original=globalThis.fetch;const payload=new Uint8Array([26,69,223,163,0,255]);
 globalThis.fetch=async(url,options)=>{
  assert.match(String(url),/\/api\/assistant\/voice\/transcribe$/);const headers=new Headers(options?.headers);
  assert.equal(headers.get('x-voice-consent'),'true');assert.equal(headers.get('x-csrf-token'),'csrf');assert.equal(headers.get('content-type'),'audio/webm;codecs=opus');
  assert.deepEqual(new Uint8Array(options?.body as ArrayBuffer),payload);assert.ok(options?.signal);
  return Response.json({text:'Review me',requires_review:true},{headers:{'Cache-Control':'no-store'}});
 };
 try{
  const r=await POST(new NextRequest('http://localhost:3000/api/assistant/voice/transcribe',{method:'POST',headers:{'Content-Type':'audio/webm;codecs=opus','X-CSRF-Token':'csrf','X-Voice-Consent':'true'},body:payload}),{params:Promise.resolve({path:['assistant','voice','transcribe']})});
  assert.equal(r.status,200);assert.equal(r.headers.get('cache-control'),'no-store');assert.deepEqual(await r.json(),{text:'Review me',requires_review:true});
 }finally{globalThis.fetch=original;}
});

test('oversized voice upload is rejected at proxy before provider or backend call',async()=>{
 const original=globalThis.fetch;let called=false;globalThis.fetch=async()=>{called=true;return Response.json({});};
 try{
  const r=await POST(new NextRequest('http://localhost:3000/api/assistant/voice/transcribe',{method:'POST',body:new Uint8Array(5*1024*1024+1)}),{params:Promise.resolve({path:['assistant','voice','transcribe']})});assert.equal(r.status,413);assert.equal(called,false);
 }finally{globalThis.fetch=original;}
});
