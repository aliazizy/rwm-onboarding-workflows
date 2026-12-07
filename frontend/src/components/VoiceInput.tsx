"use client";
import {useEffect,useRef,useState} from 'react';
import {api,describeError} from '@/lib/api';

export function VoiceInput({draft,disabled,onTranscript,onBusy}: {draft:string;disabled:boolean;onTranscript:(text:string)=>void;onBusy:(busy:boolean)=>void}) {
 const host=useRef<HTMLDivElement>(null);const generation=useRef(0);const stream=useRef<MediaStream|null>(null);const recorder=useRef<MediaRecorder|null>(null);const request=useRef<AbortController|null>(null);const timer=useRef<ReturnType<typeof setTimeout>|null>(null);
 const [enabled,setEnabled]=useState(false);const [processing,setProcessing]=useState<'local'|'remote'>('remote');const [supported,setSupported]=useState(false);const [phase,setPhase]=useState<'idle'|'permission'|'recording'|'transcribing'>('idle');const [consent,setConsent]=useState(false);const [notice,setNotice]=useState('');
 const callbacks=useRef({draft,onTranscript,onBusy});callbacks.current={draft,onTranscript,onBusy};
 function release(){if(timer.current)clearTimeout(timer.current);timer.current=null;stream.current?.getTracks().forEach(t=>t.stop());stream.current=null;}
 function cancel(update=true){generation.current++;request.current?.abort();request.current=null;if(recorder.current){recorder.current.onstop=null;if(recorder.current.state!=='inactive')recorder.current.stop();recorder.current=null;}release();if(update){setPhase('idle');callbacks.current.onBusy(false);}}
 useEffect(()=>{
  setSupported(!!(window.isSecureContext&&typeof navigator.mediaDevices?.getUserMedia==='function'&&typeof window.MediaRecorder==='function'));const c=new AbortController();api<{enabled:boolean;processing?:string}>('/api/assistant/voice/capabilities',{signal:c.signal}).then(r=>{if(!c.signal.aborted){setEnabled(r.enabled);setProcessing(r.processing==='local'?'local':'remote');}}).catch(()=>{});
  const stop=()=>cancel();const hide=()=>{if(document.hidden)stop();};const dialog=host.current?.closest('dialog');dialog?.addEventListener('close',stop);document.addEventListener('visibilitychange',hide);window.addEventListener('pagehide',stop);
  return()=>{c.abort();cancel(false);callbacks.current.onBusy(false);dialog?.removeEventListener('close',stop);document.removeEventListener('visibilitychange',hide);window.removeEventListener('pagehide',stop);};
 // The parent keys this component by user/tenant/session and case. No cross-scope audio survives.
 // eslint-disable-next-line react-hooks/exhaustive-deps
 },[]);
 async function start(){
  if(!enabled||!supported||!consent||disabled||phase!=='idle')return;
  const id=++generation.current;setNotice('');setPhase('permission');callbacks.current.onBusy(true);
  try{
   const mic=await navigator.mediaDevices.getUserMedia({audio:true,video:false});
   if(id!==generation.current){mic.getTracks().forEach(t=>t.stop());return;}stream.current=mic;
   const mime=['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus'].find(t=>MediaRecorder.isTypeSupported(t));if(!mime)throw new Error('This browser cannot record a supported audio format. Please type your message.');
   const rec=new MediaRecorder(mic,{mimeType:mime,audioBitsPerSecond:64000});recorder.current=rec;let chunks:Blob[]=[];let bytes=0;
   rec.ondataavailable=e=>{if(id!==generation.current)return;bytes+=e.data.size;if(bytes>5*1024*1024){cancel();setNotice('Recording is too large. Please record a shorter message.');return;}chunks.push(e.data);};
   rec.onerror=()=>{cancel();setNotice('Recording failed. Please try again or type your message.');};
   rec.onstop=async()=>{
    release();recorder.current=null;if(id!==generation.current)return;setPhase('transcribing');const c=new AbortController();request.current=c;
    try{const audio=new Blob(chunks,{type:mime});chunks=[];if(!audio.size)throw new Error('No audio was recorded.');const result=await api<{text:string}>('/api/assistant/voice/transcribe',{method:'POST',headers:{'Content-Type':mime,'X-Voice-Consent':'true'},body:audio,signal:c.signal});
     if(id!==generation.current)return;const merged=[callbacks.current.draft.trim(),result.text.trim()].filter(Boolean).join(' ');if(merged.length>2000)throw new Error('The combined message exceeds 2,000 characters. Shorten your draft and record again.');callbacks.current.onTranscript(merged);setNotice('Transcribed. Review and edit your message, then press Send.');
    }catch(e){if(id===generation.current)setNotice(describeError(e));}finally{chunks=[];if(id===generation.current){setPhase('idle');callbacks.current.onBusy(false);}}
   };
   rec.start(1000);setPhase('recording');timer.current=setTimeout(()=>{if(rec.state==='recording')rec.stop();},60000);
  }catch(e){if(id!==generation.current)return;cancel();setNotice(e instanceof DOMException&&e.name==='NotAllowedError'?'Microphone permission was denied. You can still type your message.':describeError(e));}
 }
 return <div ref={host} className="assistantVoice" aria-label="Microphone input">
  <div className="voiceActions"><button type="button" aria-label={phase==='recording'?'Stop recording':'Start microphone'} disabled={phase!=='recording'&&(disabled||phase!=='idle'||!enabled||!supported||!consent)} onClick={()=>phase==='recording'?recorder.current?.stop():void start()}>
   <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8"/></svg>{phase==='recording'?'Stop recording':'Microphone'}</button>
   {phase!=='idle'&&<button type="button" onClick={()=>{cancel();setNotice('Recording cancelled. Your draft is unchanged.');}}>Cancel voice input</button>}
  </div>
  {enabled&&supported&&<label className="voiceConsent"><input type="checkbox" checked={consent} disabled={phase!=='idle'} onChange={e=>setConsent(e.target.checked)}/>{processing==='local'?'Allow this recording to be transcribed locally on this computer when I stop. Review the text before Send.':'Allow this recording to be sent to the configured transcription service when I stop. Review the text before Send.'}</label>}
  {!enabled?<p>Voice input is unavailable until an approved transcription provider is configured.</p>:!supported?<p>Microphone recording requires a supported browser and HTTPS or localhost. You can still type.</p>:null}
  {(phase!=='idle'||notice)&&<p role="status" aria-live="polite">{phase==='recording'?'Recording — microphone on. Stops automatically after 60 seconds.':phase==='permission'?'Waiting for microphone permission…':phase==='transcribing'?'Transcribing… Nothing has been sent to chat.':notice}</p>}
 </div>;
}
