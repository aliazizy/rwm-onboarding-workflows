"use client";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { api, post, describeError } from "@/lib/api";
import { browserTimezone } from "@/lib/activities";
import { isPortalClient } from "@/lib/journey";
import { OnboardingChat } from "./OnboardingChat";
import { AssistantAgenda } from "./AssistantAgenda";
import {InvestmentPlanning} from "./InvestmentPlanning";
import { AppointmentChat } from "./AppointmentChat";
import { Icon } from "./Icon";
import { VoiceInput } from "./VoiceInput";
interface Answer {
  answer: string;
  mode: string;
  sources: string[];
  actions: { label: string; href: string }[];
}
interface Message {
  role: "user" | "assistant";
  text: string;
  result?: Answer;
}
export function AssistantPanel() {
  const { account } = useAuth();
  const path = usePathname();
  const caseId = /^\/(?:intake|documents|submission|review)\/([^/]+)/.exec(path)?.[1];
  const scope = `${account?.user.user_id}:${account?.session.active_tenant_id}:${account?.session.csrf_token}`;
  const client = isPortalClient(account);
  const [briefingVersion, setBriefingVersion] = useState(0);
  const [briefing, setBriefing] = useState<{answer: string; suggestions: {label: string; href: string}[]} | null>(null);
  const [briefingError, setBriefingError] = useState(false);
  const [investmentPlanning,setInvestmentPlanning]=useState(false);
  const [scheduling, setScheduling] = useState(false);
  const [journey, setJourney] = useState(false);
  const [journeyCase, setJourneyCase] = useState<string | undefined>();
  const onCase = useCallback((id: string) => {setJourneyCase(id);setMessages([]);setError('');request.current?.abort();setBusy(false);}, []);
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<AbortController | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [error, setError] = useState("");
  const [mode, setMode] = useState("guided");
  useEffect(() => {
    const open = (event: Event) => {
      if (!account?.session.active_tenant_id) return;
      const question = (event as CustomEvent<{ question?: string }>).detail
        ?.question;
      if (question) setInput(question);
      if ((event as CustomEvent<{onboarding?: boolean}>).detail?.onboarding && client) setJourney(true);
      setBriefingVersion(v => v+1);
      dialog.current?.showModal();
    };
    window.addEventListener("brades:assistant-open", open);
    return () => window.removeEventListener("brades:assistant-open", open);
  }, [account, client]);
  useEffect(() => {
    request.current?.abort();
    dialog.current?.close();
    setBriefing(null);
    setBriefingError(false);
    setMessages([]);
    setInput("");
    setError("");
    setBusy(false);
    setMode("guided");
    setJourney(false);setScheduling(false);setInvestmentPlanning(false);setJourneyCase(undefined);
    return () => request.current?.abort();
  }, [scope]);
  useEffect(() => {
    if (!account?.session.active_tenant_id) return;
    const key = `brades-welcome:${account.user.user_id}:${account.session.active_tenant_id}:${account.session.expires_at}`;
    const timer = window.setTimeout(() => {
      try {
        if (sessionStorage.getItem(key)) return;
        sessionStorage.setItem(key, 'shown');
      } catch { /* Storage can be disabled. No client answers are stored here. */ }
      dialog.current?.showModal();
    }, 0);
    return () => window.clearTimeout(timer);
  }, [scope, account]);
  useEffect(() => {
    if (!account?.session.active_tenant_id) return;
    const controller = new AbortController();
    api<{answer: string; suggestions: {label: string; href: string}[]}>('/api/assistant/briefing?timezone='+encodeURIComponent(browserTimezone()), {signal: controller.signal})
      .then(data => {if (!controller.signal.aborted) {setBriefing(data); setBriefingError(false);}})
      .catch(() => {if (!controller.signal.aborted) setBriefingError(true);});
    return () => controller.abort();
  }, [scope, briefingVersion]);
  useEffect(() => {
    const refresh = () => setBriefingVersion(v => v+1);
    window.addEventListener('brades:activities-changed', refresh);
    window.addEventListener('focus', refresh);
    const timer = window.setInterval(refresh, 60000);
    return () => {window.clearInterval(timer);window.removeEventListener('brades:activities-changed', refresh);window.removeEventListener('focus', refresh);};
  }, []);
  useEffect(() => {
    if (dialog.current?.open) end.current?.scrollIntoView({ block: "nearest" });
  }, [messages, busy]);
  async function ask(question: string) {
    if (!question.trim() || busy || voiceBusy) return;
    if (/\b(investment|portfolio|financial|tailored)\b/i.test(question) && /\b(plan|planning|proposal|strategy|start|build)\b/i.test(question)) {
      setInvestmentPlanning(true);setScheduling(false);setJourney(false);setInput('');setMessages(m=>[...m,{role:'user',text:question}]);return;
    }
    if (/\b(appointment|meeting)\b/i.test(question) && /\b(set|book|schedule|arrange|request|make)\b/i.test(question)) {
      setScheduling(true);setInvestmentPlanning(false);setJourney(false);setInput('');setMessages(m=>[...m,{role:'user',text:question}]);return;
    }
    if (client && /\b(onboard(?:ing)?|start|fill|intake)\b/i.test(question)) {setJourney(true);setInvestmentPlanning(false);setScheduling(false);}
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setMessages((m) => [...m, { role: "user", text: question }]);
    setInput("");
    setBusy(true);
    setError("");
    try {
      const result = await post<Answer>(
        "/api/assistant",
        { message: question, case_id: journeyCase || caseId || null, timezone: browserTimezone() },
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) {
        setMessages((m) => [
          ...m,
          { role: "assistant", text: result.answer, result },
        ]);
        setMode(result.mode);
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(describeError(e));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  return (
    <dialog
      id="brades-assistant-panel"
      ref={dialog}
      className="assistantPanel"
      aria-labelledby="assistant-title"
      onClose={() => {
        request.current?.abort();
        setBusy(false);
      }}
    >
      <header className="assistantHeader">
        <span className="assistantEmblem">
          <Icon name="spark" />
        </span>
        <div>
          <h2 id="assistant-title">RWM intelligence</h2>
          <p>Your workspace companion</p>
        </div>
        <button
          className="iconButton"
          aria-label="Close assistant"
          onClick={() => dialog.current?.close()}
        >
          <Icon name="close" />
        </button>
      </header>
      <div className="assistantContext">
        <span className="liveDot" />
        {mode === "ai" ? "AI connected" : "Guided mode"}
        <span>·</span>
        {journeyCase || caseId ? "This case only" : "Your authorised workspace"}
      </div>
      <div
        className="assistantMessages"
        role="log"
        aria-label="Assistant conversation"
        aria-live="polite"
      >
        {!messages.length && !journey && !scheduling && !investmentPlanning && (
          <div className="assistantWelcome">
            <span className="largeSpark">
              <Icon name="spark" width="32" height="32" />
            </span>
            <p className="eyebrow">A LITTLE MORE CLARITY</p>
            <h3>
              Hello and welcome.
              <br />
              How can I help you today?
            </h3>
            <p>
              {briefing?.answer || 'I can help you find your next step, or you can type a question below.'}
            </p>
            {briefingError && <p role="status">Your priorities could not be loaded. You can still ask a question or use your dashboard.</p>}
            <div className="assistantSuggestions">
              {briefing?.suggestions?.map(item => <Link key={item.href} href={item.href} onClick={() => {
                if (item.href.startsWith('/activities?activity=')) window.dispatchEvent(new CustomEvent('brades:activity-open', {detail: {activityId: new URL(item.href, window.location.origin).searchParams.get('activity')}}));
                dialog.current?.close();
              }}>{item.label}<Icon name="arrow" /></Link>)}
              <button onClick={()=>{setInvestmentPlanning(true);setJourney(false);setScheduling(false);}}>Start tailored investment planning<Icon name="arrow"/></button>
              <button onClick={() => {setScheduling(true);setJourney(false);}}>Arrange an appointment<Icon name="arrow" /></button>
              <button onClick={() => dialog.current?.close()}>Continue on my own<Icon name="arrow" /></button>
              {client && <button onClick={() => setJourney(true)}>Help with my onboarding journey<Icon name="arrow" /></button>}
              {[
                "What should I do next?",
                client ? "Explain my document requirements" : "Explain my review responsibilities",
                "What can I access?",
              ].map((q) => (
                <button key={q} onClick={() => void ask(q)}>
                  {q}
                  <Icon name="arrow" />
                </button>
              ))}
            </div>
          </div>
        )}
        {!scheduling && !journey && !investmentPlanning && account && <AssistantAgenda key={scope} userId={account.user.user_id} onClose={()=>dialog.current?.close()}/>}
        {investmentPlanning && account && <InvestmentPlanning key={scope} embedded initialCaseId={journeyCase || caseId}/>}
        {scheduling && account && <AppointmentChat key={scope} userId={account.user.user_id} staff={!client} initialCaseId={journeyCase || caseId} onClose={() => {setScheduling(false);dialog.current?.close();}} />}
        {journey && client && <OnboardingChat key={scope} initialCaseId={caseId} onCase={onCase} onClose={() => dialog.current?.close()} />}
        {messages.map((m, i) => (
          <div key={i} className={`chatMessage ${m.role}`}>
            <span className="chatLabel">
              {m.role === "assistant" ? "RWM" : "You"}
            </span>
            <p>{m.text}</p>
            {m.result && (
              <>
                <div className="sourceLabels">
                  {m.result.sources.map((s) => (
                    <span key={s}>
                      <Icon name="check" width="12" height="12" />
                      {s}
                    </span>
                  ))}
                </div>
                <div className="chatActions">
                  {m.result.actions.map((a) => (
                    <Link
                      key={a.href}
                      href={a.href}
                      onClick={() => dialog.current?.close()}
                    >
                      {a.label}
                      <Icon name="arrow" width="14" height="14" />
                    </Link>
                  ))}
                </div>
              </>
            )}
          </div>
        ))}
        {busy && (
          <p className="assistantThinking" role="status">
            Checking your latest records<span>···</span>
          </p>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div ref={end} />
      </div>
      <form
        className="assistantComposer"
        onSubmit={(e) => {
          e.preventDefault();
          void ask(input);
        }}
      >
        <label className="srOnly" htmlFor="assistant-message">
          Ask RWM
        </label>
        <input
          id="assistant-message"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask about your workspace…"
          maxLength={2000}
          required
          disabled={busy || voiceBusy}
        />
        <button
          type="submit"
          className="iconButton"
          aria-label="Send message"
          disabled={busy || voiceBusy || !input.trim()}
        >
          <Icon name="arrow" />
        </button>
      </form>
      {account?.session.active_tenant_id && <VoiceInput key={scope+':'+(caseId||journeyCase||'')} draft={input} disabled={busy} onTranscript={setInput} onBusy={setVoiceBusy} />}
      <p className="assistantFootnote">
        {mode === "ai"
          ? "AI responses may need adviser verification."
          : mode === "guided_fallback"
            ? "AI is unavailable. Showing verified guided help."
            : "Verified guidance. Connect an AI provider for generated answers."}{" "}
        Answers are saved only after your confirmation. Approvals and signatures remain with authorised people.
      </p>
    </dialog>
  );
}
