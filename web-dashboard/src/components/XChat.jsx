import { useEffect, useMemo, useRef, useState } from 'react';
import axios from 'axios';
import { Bot, ChevronLeft, Clock3, History, Loader2, Mic, Plus, RotateCcw, Send, Square, TimerReset, Trash2, X } from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import { useVoiceRecorder } from '../hooks/useVoiceRecorder';
import XChatPresentation, { FormattedText } from './XChatPresentation';
import BrandLogo from './BrandLogo';
import { confirmDialog } from '../lib/dialogService';

const allowedRoles = new Set(['vendor_admin', 'admin', 'owner']);

const iso = (value) => value.toISOString().slice(0, 10);
const dateRange = (days = 7) => {
  const end = new Date();
  const start = new Date(end);
  start.setDate(start.getDate() - days + 1);
  return { start: iso(start), end: iso(end) };
};

const Suggestions = ({ path, features, onSelect }) => {
  const week = dateRange(7);
  const monthStart = `${week.end.slice(0, 8)}01`;
  let suggestions;
  if (path.includes('/owner/advances')) {
    suggestions = [
      'How many advances are remaining for approval?',
      'List all pending employee advance requests and their amounts.',
    ];
  } else if ((path.includes('wage') || path.includes('payroll')) && features.includes('payroll')) {
    suggestions = [
        `What are my estimated wages from ${monthStart} to ${week.end}?`,
        `Who recorded the most payable hours from ${week.start} to ${week.end}?`,
      ];
  } else if (path.includes('leave') && features.includes('leave_management')) {
    suggestions = [
      `List pending leave requests from ${monthStart} to ${week.end}.`,
      `Show a pie chart of leave requests by status from ${monthStart} to ${week.end}.`,
    ];
  } else if ((path.includes('class') || path.includes('bulk-image')) && features.some((feature) => ['classes', 'lecture_wise_reports', 'bulk_image_attendance'].includes(feature))) {
    suggestions = [
      `List lecture activity from ${week.start} to ${week.end}.`,
      `Show a bar chart of lectures by subject from ${monthStart} to ${week.end}.`,
    ];
  } else if (path.includes('camera') && features.some((feature) => ['cameras', 'mobile_app', 'geofencing'].includes(feature))) {
    suggestions = ['List my registered devices and their status.', 'Show a chart of device battery levels.'];
  } else if (path.includes('timetable') && features.some((feature) => ['shifts', 'add_shift', 'night_shift_logic'].includes(feature))) {
    suggestions = ['Show my published shift configuration.', 'Which configured activities run overnight?'];
  } else if (path.includes('people') || path.includes('users')) {
    suggestions = ['List registered people by department.', 'Show a pie chart of people by department.'];
  } else if (path.includes('report') && features.includes('automated_email_reports')) {
    suggestions = ['Show my automated report schedule and recent deliveries.', 'Which report frequencies and report types are configured?'];
  } else if ((path.includes('settings') || path.includes('face-reset')) && features.some((feature) => ['parent_login', 'parent_alerts'].includes(feature))) {
    suggestions = ['Summarize parent accounts and linked students.', 'How many parent face-reset requests are pending?'];
  } else if (features.some((feature) => ['reports', 'report_detailed', 'live_attendance', 'enable_attendance'].includes(feature))) {
    suggestions = [
        `Summarize attendance from ${week.start} to ${week.end}.`,
        `Which attendance records are incomplete from ${week.start} to ${week.end}?`,
      ];
  } else {
    suggestions = ['Which features are enabled for me, and what can I ask?', 'List registered people by department.'];
  }
  return (
    <div className="grid gap-2 px-4 pb-4">
      {suggestions.map((suggestion) => (
        <button key={suggestion} type="button" onClick={() => onSelect(suggestion)}
          className="rounded-xl border border-slate-700/80 bg-slate-800/60 px-3 py-2.5 text-left text-xs text-slate-200 transition hover:border-cyan-500/60 hover:bg-slate-800">
          {suggestion}
        </button>
      ))}
    </div>
  );
};

const XChat = () => {
  const { user } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [conversations, setConversations] = useState([]);
  const [credits, setCredits] = useState(null);
  const [conversationId, setConversationId] = useState(null);
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [retryJob, setRetryJob] = useState(null);
  const [lastFailedPrompt, setLastFailedPrompt] = useState('');
  const [deletingConversationId, setDeletingConversationId] = useState(null);
  const bottomRef = useRef(null);
  const sendRef = useRef(null);

  const enabled = Boolean(user?.features?.includes('xchat_ai') && allowedRoles.has(user?.role));
  const voice = useVoiceRecorder({
    active: open && enabled,
    blocked: loading,
    onTranscript: (text) => sendRef.current?.(text),
    onError: setError,
  });
  const filters = useMemo(() => {
    const values = new URLSearchParams(location.search);
    return ['start_date', 'end_date', 'department'].reduce((result, key) => {
      if (values.get(key)) result[key] = values.get(key);
      return result;
    }, {});
  }, [location.search]);

  const loadConversations = async () => {
    try {
      const { data } = await axios.get(`${API_URL}/xchat/conversations`);
      setConversations(data.conversations || []);
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load chat history.');
    }
  };

  const loadCredits = async () => {
    try {
      const { data } = await axios.get(`${API_URL}/xchat/credits`);
      setCredits(data.credits || null);
    } catch {
      // Credit status is supplementary; a temporary failure must not hide XChat.
    }
  };

  useEffect(() => {
    if (open && enabled) {
      loadConversations();
      loadCredits();
    }
  }, [open, enabled]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, loading]);

  useEffect(() => {
    const closeOnEscape = (event) => event.key === 'Escape' && setOpen(false);
    window.addEventListener('keydown', closeOnEscape);
    return () => window.removeEventListener('keydown', closeOnEscape);
  }, []);

  useEffect(() => {
    if (!retryJob) return undefined;
    if (retryJob.remaining <= 0) {
      const prompt = retryJob.text;
      setRetryJob(null);
      sendRef.current?.(prompt, { isRetry: true });
      return undefined;
    }
    const timer = window.setTimeout(() => {
      setRetryJob((current) => current ? { ...current, remaining: current.remaining - 1 } : null);
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [retryJob]);

  const newChat = () => {
    voice.cancel();
    setConversationId(null);
    setMessages([]);
    setError('');
    setRetryJob(null);
    setLastFailedPrompt('');
    setHistoryOpen(false);
  };

  const openConversation = async (conversation) => {
    setLoading(true);
    setError('');
    try {
      const { data } = await axios.get(`${API_URL}/xchat/conversations/${conversation.id}/messages`);
      setConversationId(conversation.id);
      setMessages(data.messages || []);
      setHistoryOpen(false);
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not open this conversation.');
    } finally {
      setLoading(false);
    }
  };

  const removeConversation = async (event, id) => {
    event.stopPropagation();
    const conversation = conversations.find((item) => item.id === id);
    if (!(await confirmDialog(
      `This will permanently delete “${conversation?.title || 'this conversation'}”.`,
      { title: 'Delete conversation?', confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    setDeletingConversationId(id);
    setError('');
    try {
      await axios.delete(`${API_URL}/xchat/conversations/${id}`);
      if (conversationId === id) newChat();
      await loadConversations();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not delete this conversation.');
    } finally {
      setDeletingConversationId(null);
    }
  };

  const send = async (preset, options = {}) => {
    const text = String(preset || draft).trim();
    if (!text || loading) return;
    setDraft('');
    setError('');
    if (!options.isRetry) {
      setRetryJob(null);
      setMessages((current) => [...current, { id: `local-${Date.now()}`, role: 'user', content: text }]);
    }
    setLoading(true);
    try {
      const { data } = await axios.post(`${API_URL}/xchat/messages`, {
        message: text,
        conversation_id: conversationId,
        page_context: { page: location.pathname, filters },
      });
      setConversationId(data.conversation_id);
      if (data.credits) setCredits(data.credits);
      setRetryJob(null);
      setLastFailedPrompt('');
      setMessages((current) => [...current, {
        id: data.message_id || `assistant-${Date.now()}`, role: 'assistant', content: data.answer,
        metadata: { tools_used: data.tools_used || [], sources: data.sources || [], presentation: data.presentation || {} },
      }]);
      loadConversations();
    } catch (requestError) {
      const status = requestError.response?.status;
      const code = String(requestError.response?.data?.code || '');
      const responseError = String(requestError.response?.data?.error || '').trim();
      const transient = (!status || status === 429 || status >= 500) && !code.includes('CONFIGURATION');
      setLastFailedPrompt(text);
      if (transient && !options.isRetry) {
        setRetryJob({ text, remaining: 60, error: responseError });
      } else {
        if (status === 402 || code.includes('CREDITLIMIT')) {
          setCredits((current) => current ? { ...current, blocked: true, remaining_tokens: 0 } : current);
          setError(requestError.response?.data?.error || 'XChat token credits are exhausted. Please contact your administrator.');
        } else {
          setError(code.includes('CONFIGURATION')
            ? 'XChat is not configured. Please ask an administrator to check the selected AI provider and credentials.'
            : 'Something went wrong while contacting the AI service. Your prompt was not lost.');
        }
      }
    } finally {
      setLoading(false);
    }
  };
  sendRef.current = send;

  const retryNow = () => {
    const text = retryJob?.text || lastFailedPrompt;
    if (!text || loading) return;
    setRetryJob(null);
    sendRef.current?.(text, { isRetry: true });
  };

  const cancelRetry = () => {
    setRetryJob(null);
    setError('Automatic retry cancelled. Your prompt is saved and can be retried.');
  };

  if (!enabled) return null;

  return (
    <>
      {!open && (
        <button type="button" onClick={() => setOpen(true)} aria-label="Open XChat assistant"
          className="xchat-launcher group fixed bottom-5 right-5 z-40 flex items-center overflow-hidden rounded-full p-1.5 text-white focus:outline-none focus:ring-2 focus:ring-cyan-300 focus:ring-offset-2 focus:ring-offset-slate-950">
          <span className="xchat-orb relative grid h-12 w-12 shrink-0 place-items-center overflow-hidden rounded-full" aria-hidden="true">
            <span className="xchat-orb-ring absolute inset-0 rounded-full" />
            <span className="xchat-orb-core absolute inset-[3px] rounded-full" />
            <span className="xchat-orb-scan absolute inset-x-2 top-1/2 h-px" />
            <BrandLogo className="relative z-10 h-8 w-8 transition-transform duration-300 group-hover:scale-110" alt="" />
          </span>
          <span className="xchat-launcher-label text-left">
            <span className="block text-sm font-semibold leading-tight">Ask XChat</span>
            <span className="block text-[9px] font-medium uppercase tracking-[0.16em] text-cyan-200/70">AI assistant</span>
          </span>
        </button>
      )}
      {open && (
        <section aria-label="XChat business assistant"
          className="fixed inset-0 z-50 flex flex-col overflow-hidden border-slate-700 bg-slate-950 text-slate-100 shadow-2xl sm:inset-auto sm:bottom-5 sm:right-5 sm:h-[min(680px,calc(100vh-40px))] sm:w-[410px] sm:rounded-2xl sm:border">
          <header className="flex h-16 shrink-0 items-center gap-3 border-b border-slate-800 bg-slate-900/95 px-4">
            {historyOpen && <button type="button" onClick={() => setHistoryOpen(false)} aria-label="Back to chat" className="rounded-lg p-2 text-slate-300 hover:text-white hover:bg-slate-800 transition-colors"><ChevronLeft size={20} /></button>}
            <span className="grid h-9 w-9 place-items-center rounded-xl bg-cyan-500/15"><BrandLogo className="h-7 w-7" /></span>
            <div className="min-w-0 flex-1">
              <h2 className="text-sm font-semibold text-white">XChat</h2>
              <p className={`truncate text-[11px] ${credits?.blocked ? 'text-red-400' : 'text-slate-400'}`}>
                {credits?.billing_mode === 'fixed'
                  ? `${Number(credits.remaining_tokens || 0).toLocaleString()} tokens remaining`
                  : credits?.billing_mode === 'payg'
                    ? `Pay as you go · ${Number(credits.tokens_used || 0).toLocaleString()} used`
                    : 'Assistant for your enabled features'}
              </p>
            </div>
            <button type="button" onClick={() => { voice.cancel(); setHistoryOpen(!historyOpen); }} className="rounded-lg p-2 text-slate-300 hover:text-cyan-300 hover:bg-slate-800 transition-colors" aria-label="Chat history" title="Chat history"><History size={19} /></button>
            <button type="button" onClick={newChat} className="rounded-lg p-2 text-slate-300 hover:text-cyan-300 hover:bg-slate-800 transition-colors" aria-label="New chat" title="New chat"><Plus size={19} /></button>
            <button type="button" onClick={() => { voice.cancel(); setOpen(false); }} className="rounded-lg p-2 text-slate-300 hover:text-rose-300 hover:bg-slate-800 transition-colors" aria-label="Close XChat" title="Close XChat"><X size={19} /></button>
          </header>

          {historyOpen ? (
            <div className="min-h-0 flex-1 overflow-y-auto p-3">
              <p className="px-2 pb-2 text-xs font-medium uppercase tracking-wider text-slate-500">Recent conversations</p>
              {!conversations.length && <p className="p-5 text-center text-sm text-slate-500">No conversations yet.</p>}
              {conversations.map((conversation) => (
                <div key={conversation.id} className="group mb-1 flex w-full items-center rounded-xl hover:bg-slate-900">
                  <button type="button" onClick={() => openConversation(conversation)}
                    className="flex min-w-0 flex-1 items-center gap-3 px-3 py-3 text-left">
                    <Clock3 size={16} className="shrink-0 text-slate-500" />
                    <span className="min-w-0 flex-1 truncate text-sm">{conversation.title}</span>
                  </button>
                  <button type="button" onClick={(event) => removeConversation(event, conversation.id)}
                    disabled={deletingConversationId === conversation.id}
                    className="mr-2 grid h-8 w-8 shrink-0 place-items-center rounded-lg text-slate-400 hover:bg-red-950/60 hover:text-red-400 disabled:cursor-wait disabled:opacity-50"
                    aria-label={`Delete ${conversation.title || 'conversation'}`} title="Delete conversation">
                    {deletingConversationId === conversation.id ? <Loader2 size={15} className="animate-spin" /> : <Trash2 size={15} />}
                  </button>
                </div>
              ))}
            </div>
          ) : (
            <>
              <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
                {!messages.length && (
                  <div className="flex min-h-full flex-col justify-center">
                    <div className="mb-5 text-center"><Bot className="mx-auto mb-3 text-cyan-400" size={34} /><h3 className="font-medium">Ask about your enabled features</h3><p className="mt-1 text-xs leading-5 text-slate-400">Feature-aware, read-only answers with private vendor data. Dates make reports more precise.</p></div>
                    <Suggestions path={location.pathname} features={user?.features || []} onSelect={send} />
                  </div>
                )}
                <div className="space-y-4">
                  {messages.map((message) => (
                    <div key={message.id} className={message.role === 'user' ? 'flex justify-end' : 'flex justify-start'}>
                      <div className={`${message.role === 'user' ? 'max-w-[88%] rounded-br-md bg-blue-600 text-white' : 'w-full rounded-bl-md border border-slate-800 bg-slate-900 text-slate-200'} rounded-2xl px-3.5 py-3 text-sm leading-6`}>
                        {message.role === 'assistant' ? <FormattedText>{message.content}</FormattedText> : <div className="whitespace-pre-wrap break-words">{message.content}</div>}
                        {message.role === 'assistant' && <XChatPresentation presentation={message.metadata?.presentation} conversationId={conversationId} messageId={message.id} />}
                        {message.role === 'assistant' && message.metadata?.sources?.length > 0 && (
                          <div className="mt-2 flex flex-wrap gap-1.5 border-t border-slate-800 pt-2">
                            {message.metadata.sources.map((source) => <button key={source} type="button" onClick={() => { setOpen(false); navigate(source); }} className="rounded-full bg-cyan-950/60 px-2 py-0.5 text-[10px] text-cyan-300 hover:bg-cyan-900">View source</button>)}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                  {loading && <div className="flex items-center gap-2 text-xs text-slate-400"><Loader2 className="animate-spin" size={16} /> Checking your data…</div>}
                  <div ref={bottomRef} />
                </div>
              </div>
              {retryJob && (
                <div role="status" className="mx-4 mb-2 overflow-hidden rounded-xl border border-amber-700/50 bg-amber-950/35">
                  <div className="flex items-center gap-3 px-3 py-2.5">
                    <span className="relative grid h-9 w-9 shrink-0 place-items-center rounded-full bg-amber-500/15 text-amber-300">
                      <TimerReset size={18} className="animate-pulse" />
                      <span className="absolute -right-1 -top-1 rounded-full bg-amber-400 px-1 text-[9px] font-bold text-slate-950">{retryJob.remaining}</span>
                    </span>
                    <div className="min-w-0 flex-1"><p className="text-xs font-medium text-amber-200">AI response could not be completed</p><p className="mt-0.5 text-[10px] text-amber-300/70">{retryJob.error || 'The request ended before a response could be shown.'} Automatically retrying in {retryJob.remaining} second{retryJob.remaining === 1 ? '' : 's'}…</p></div>
                    <button type="button" onClick={retryNow} disabled={loading} className="rounded-lg bg-amber-400 px-2 py-1.5 text-[10px] font-semibold text-slate-950 hover:bg-amber-300">Retry now</button>
                    <button type="button" onClick={cancelRetry} className="rounded-lg p-1 text-amber-300/70 hover:bg-amber-900/50 hover:text-amber-200" aria-label="Cancel automatic retry"><X size={15} /></button>
                  </div>
                  <div className="h-1 bg-amber-950"><div className="h-full bg-amber-400 transition-all duration-1000 ease-linear" style={{ width: `${((60 - retryJob.remaining) / 60) * 100}%` }} /></div>
                </div>
              )}
              {error && (
                <div role="alert" className="mx-4 mb-2 flex items-center gap-2 rounded-lg border border-red-900/60 bg-red-950/40 px-3 py-2 text-xs text-red-300">
                  <span className="min-w-0 flex-1">{error}</span>
                  {lastFailedPrompt && <button type="button" onClick={retryNow} disabled={loading} className="flex shrink-0 items-center gap-1 rounded-md bg-red-900/60 px-2 py-1 text-[10px] text-red-100 hover:bg-red-800"><RotateCcw size={12} /> Retry</button>}
                </div>
              )}
              <footer className="shrink-0 border-t border-slate-800 bg-slate-900/80 p-3">
                {voice.phase !== 'idle' && (
                  <div role="status" className={`mb-2 flex items-center gap-3 rounded-xl border px-3 py-2.5 ${voice.phase === 'listening' ? 'border-cyan-500/50 bg-cyan-950/35' : 'border-violet-500/40 bg-violet-950/30'}`}>
                    {voice.phase === 'listening' ? (
                      <>
                        <span className="relative grid h-9 w-9 shrink-0 place-items-center rounded-full bg-cyan-400/15 text-cyan-300">
                          <span className="absolute inset-0 animate-ping rounded-full bg-cyan-400/15" />
                          <Mic size={17} className="relative" />
                        </span>
                        <div className="min-w-0 flex-1">
                          <p className="text-xs font-medium text-cyan-100">{voice.speechDetected ? 'Listening…' : 'Start speaking…'}</p>
                          <p className="mt-0.5 text-[10px] text-cyan-300/70">Stops automatically when you pause</p>
                        </div>
                        <div className="flex h-7 items-center gap-0.5" aria-hidden="true">
                          {[0.55, 0.85, 1, 0.72, 0.45].map((factor, index) => (
                            <span key={index} className="w-1 rounded-full bg-cyan-300 transition-[height] duration-75"
                              style={{ height: `${Math.max(4, Math.round(4 + voice.level * 22 * factor))}px` }} />
                          ))}
                        </div>
                        <button type="button" onClick={voice.stop} className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-red-500/15 text-red-300 hover:bg-red-500/25" aria-label="Stop and transcribe recording">
                          <Square size={13} fill="currentColor" />
                        </button>
                      </>
                    ) : (
                      <>
                        <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-violet-400/15 text-violet-300"><Loader2 size={18} className="animate-spin" /></span>
                        <div><p className="text-xs font-medium text-violet-100">Transcribing your question…</p><p className="mt-0.5 text-[10px] text-violet-300/70">Running Whisper locally on the server</p></div>
                      </>
                    )}
                  </div>
                )}
                {messages.length > 0 && !loading && (
                  <div className="mb-2 flex items-center gap-1.5 overflow-x-auto pb-1">
                    <span className="shrink-0 text-[10px] font-semibold uppercase tracking-wider text-slate-400">Quick:</span>
                    {[
                      'Daily breakdown',
                      'Who is late?',
                      'Summarize last 7 days',
                      'Summarize this month',
                      'List all employees',
                    ].map((suggestion) => (
                      <button
                        key={suggestion}
                        type="button"
                        onClick={() => send(suggestion)}
                        className="shrink-0 rounded-full border border-slate-700/80 bg-slate-800/80 px-2.5 py-1 text-[11px] font-medium text-slate-200 hover:border-cyan-400 hover:bg-cyan-950/40 hover:text-cyan-200 transition-all active:scale-95"
                      >
                        {suggestion}
                      </button>
                    ))}
                  </div>
                )}
                <div className={`flex items-end gap-2 rounded-xl border bg-slate-950 p-2 ${voice.phase === 'listening' ? 'border-cyan-500/70 shadow-sm shadow-cyan-500/20' : 'border-slate-700 focus-within:border-cyan-500 focus-within:ring-1 focus-within:ring-cyan-500/30'}`}>
                  <textarea value={draft} onChange={(event) => setDraft(event.target.value)} rows={1} maxLength={1000}
                    placeholder={credits?.blocked ? 'Token credits exhausted' : 'Ask about any enabled feature…'}
                    onKeyDown={(event) => { if (event.key === 'Enter' && !event.shiftKey) { event.preventDefault(); send(); } }}
                    disabled={voice.phase !== 'idle' || credits?.blocked}
                    className="max-h-24 min-h-9 flex-1 resize-none bg-transparent px-2 py-2 text-sm font-normal text-slate-100 placeholder:text-slate-500 outline-none caret-cyan-400 selection:bg-cyan-500/30 selection:text-white disabled:opacity-50" />
                  {voice.available && (
                    <button type="button" disabled={loading || voice.phase === 'transcribing'} onClick={voice.phase === 'listening' ? voice.stop : voice.start}
                      aria-label={voice.phase === 'listening' ? 'Stop and transcribe recording' : 'Ask with your voice'} aria-pressed={voice.phase === 'listening'}
                      title={voice.phase === 'listening' ? 'Stop recording' : 'Voice input'}
                      className={`relative grid h-9 w-9 shrink-0 place-items-center rounded-lg transition-all disabled:cursor-not-allowed disabled:opacity-40 ${voice.phase === 'listening' ? 'bg-red-500 text-white shadow-lg shadow-red-950/50 animate-pulse' : 'border border-slate-700/80 bg-slate-800 text-cyan-300 hover:bg-slate-700 hover:text-cyan-200'}`}>
                      {voice.phase === 'listening' && <span className="absolute inset-0 animate-ping rounded-lg bg-red-400/25" />}
                      <Mic size={17} className="relative" />
                    </button>
                  )}
                  <button type="button" disabled={!draft.trim() || loading || voice.phase !== 'idle' || credits?.blocked} onClick={() => send()} aria-label="Send message"
                    title={draft.trim() ? 'Send prompt' : 'Type a prompt to send'}
                    className={`grid h-9 w-9 place-items-center rounded-lg transition-all ${
                      draft.trim() && !loading && voice.phase === 'idle' && !credits?.blocked
                        ? 'bg-cyan-500 text-slate-950 hover:bg-cyan-400 shadow-md shadow-cyan-500/25 active:scale-95 cursor-pointer'
                        : 'border border-slate-800 bg-slate-800/80 text-slate-400 cursor-not-allowed'
                    }`}>
                    <Send size={16} />
                  </button>
                </div>
                <p className="mt-2 text-center text-[10px] text-slate-400">Read-only insights{voice.available ? ' · Voice enabled' : ''} · Limited to your enabled features</p>
              </footer>
            </>
          )}
        </section>
      )}
    </>
  );
};

export default XChat;
