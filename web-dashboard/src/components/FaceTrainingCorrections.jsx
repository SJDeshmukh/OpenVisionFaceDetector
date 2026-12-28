import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import {
  CheckCircle2, Clock3, ImageOff, Loader2, RefreshCw, Search,
  ShieldAlert, Trash2, UserRound,
} from 'lucide-react';

import { API_URL, BASE_URL } from '../config';
import { useSocket } from '../context/SocketContext';
import { confirmDialog, promptDialog, showAlert } from '../lib/dialogService';


const imageSource = value => {
  if (!value) return '';
  if (/^(?:https?:|data:|blob:)/i.test(value)) return value;
  return `${BASE_URL}${value.startsWith('/') ? '' : '/'}${value}`;
};

const statusStyle = status => ({
  trusted: 'bg-emerald-100 text-emerald-700',
  pending: 'bg-amber-100 text-amber-700',
  flagged: 'bg-orange-100 text-orange-700',
  quarantined: 'bg-rose-100 text-rose-700',
  revoked: 'bg-slate-200 text-slate-700',
}[status] || 'bg-slate-100 text-slate-600');

const FaceTrainingCorrections = ({ galleryStudents = [] }) => {
  const { on, off } = useSocket() || {};
  const [students, setStudents] = useState([]);
  const [selectedId, setSelectedId] = useState('');
  const [samples, setSamples] = useState([]);
  const [student, setStudent] = useState(null);
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('all');
  const [loading, setLoading] = useState(true);
  const [sampleLoading, setSampleLoading] = useState(false);
  const [savingId, setSavingId] = useState(null);
  const [error, setError] = useState('');

  const loadStudents = useCallback(async ({ quiet = false } = {}) => {
    if (!quiet) setLoading(true);
    try {
      const response = await axios.get(`${API_URL}/face-training/students`, {
        params: { query, status, nocache: Date.now() },
        headers: { 'Cache-Control': 'no-cache' },
      });
      const apiRows = response.data?.students || [];
      const apiById = new Map(apiRows.map(item => [String(item.id), item]));
      const normalizedQuery = query.trim().toLowerCase();
      const fallbackRows = status === 'all' ? galleryStudents.map(item => ({
        id: item.id,
        name: item.name || '',
        display_id: item.display_id,
        student_number: item.custom?.student_number || item.custom?.student_id || '',
        image_url: item.image || item.image_url || '',
        sample_count: 0,
        trusted_count: 0,
        pending_count: 0,
        correction_count: 0,
      })).filter(item => !normalizedQuery || `${item.name} ${item.student_number} ${item.display_id || ''}`.toLowerCase().includes(normalizedQuery)) : [];
      const rows = [
        ...fallbackRows.map(item => ({ ...item, ...(apiById.get(String(item.id)) || {}) })),
        ...apiRows.filter(item => !fallbackRows.some(fallback => String(fallback.id) === String(item.id))),
      ];
      setStudents(rows);
      setSelectedId(current => rows.some(item => String(item.id) === String(current))
        ? current
        : (rows[0]?.id ? String(rows[0].id) : ''));
      setError('');
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load the face correction gallery.');
    } finally {
      if (!quiet) setLoading(false);
    }
  }, [galleryStudents, query, status]);

  const loadSamples = useCallback(async (personId, { quiet = false } = {}) => {
    if (!personId) { setStudent(null); setSamples([]); return; }
    if (!quiet) setSampleLoading(true);
    try {
      const response = await axios.get(`${API_URL}/face-training/students/${personId}/samples`, {
        params: { nocache: Date.now() },
        headers: { 'Cache-Control': 'no-cache' },
      });
      const nextSamples = response.data?.samples || [];
      setStudent(response.data?.student || null);
      setSamples(nextSamples);
      setStudents(current => current.map(item => String(item.id) === String(personId) ? {
        ...item,
        sample_count: nextSamples.length,
        trusted_count: nextSamples.filter(sample => sample.status === 'trusted').length,
        pending_count: nextSamples.filter(sample => sample.status === 'pending').length,
        correction_count: nextSamples.filter(sample => ['flagged', 'quarantined', 'revoked'].includes(sample.status)).length,
      } : item));
      setError('');
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load this student’s training samples.');
    } finally {
      if (!quiet) setSampleLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => loadStudents(), 250);
    return () => window.clearTimeout(timer);
  }, [loadStudents]);

  useEffect(() => { loadSamples(selectedId); }, [selectedId, loadSamples]);

  useEffect(() => {
    if (!on || !off) return undefined;
    const refresh = event => {
      loadStudents({ quiet: true });
      const ids = (event?.person_ids || []).map(String);
      if (selectedId && (!ids.length || ids.includes(String(selectedId)))) {
        loadSamples(selectedId, { quiet: true });
      }
    };
    on('face_training_updated', refresh);
    return () => off('face_training_updated', refresh);
  }, [on, off, selectedId, loadStudents, loadSamples]);

  const updateSample = async (sample, action) => {
    const actionLabel = action === 'trust' ? 'approve this face for recognition' : 'remove this face from recognition';
    const reason = await promptDialog(
      `Enter the reason to ${actionLabel}. This change and the original label remain in the audit history.`,
      { title: action === 'trust' ? 'Approve training face' : 'Remove incorrect face', required: true, placeholder: 'Correction reason' },
    );
    if (!reason) return;
    if (action === 'remove' && !(await confirmDialog(
      'This face and every linked augmented embedding will stop participating in recognition. Continue?',
      { title: 'Remove from recognition', confirmLabel: 'Remove face', tone: 'danger' },
    ))) return;
    setSavingId(sample.embedding_id);
    try {
      await axios.post(`${API_URL}/face-training/samples/${sample.embedding_id}/correct`, { action, reason });
      await Promise.all([loadStudents({ quiet: true }), loadSamples(selectedId, { quiet: true })]);
      await showAlert(action === 'trust'
        ? 'The face is now trusted and the recognition gallery is rebuilding.'
        : 'The incorrect face was removed from recognition and the gallery is rebuilding.',
      { tone: 'success' });
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not save the face correction.');
    } finally { setSavingId(null); }
  };

  const summary = useMemo(() => students.reduce((total, item) => ({
    samples: total.samples + item.sample_count,
    pending: total.pending + item.pending_count,
    corrections: total.corrections + item.correction_count,
  }), { samples: 0, pending: 0, corrections: 0 }), [students]);

  return <div className="space-y-4">
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
      {[
        ['Training samples', summary.samples, CheckCircle2, 'text-emerald-600'],
        ['Awaiting review', summary.pending, Clock3, 'text-amber-600'],
        ['Removed / flagged', summary.corrections, ShieldAlert, 'text-rose-600'],
      ].map(([label, value, Icon, color]) => <div key={label} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm"><div className="flex items-center justify-between"><div><p className="text-xs text-slate-500">{label}</p><p className="mt-1 text-2xl font-bold text-slate-900">{value}</p></div><Icon className={color} /></div></div>)}
    </div>

    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}

    <div className="grid min-h-[540px] grid-cols-1 overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm lg:grid-cols-[320px_minmax(0,1fr)]">
      <aside className="border-b border-slate-200 lg:border-b-0 lg:border-r">
        <div className="space-y-3 border-b border-slate-200 p-3">
          <div className="relative"><Search size={16} className="absolute left-3 top-3 text-slate-400" /><input value={query} onChange={event => setQuery(event.target.value)} className="w-full rounded-lg border border-slate-300 py-2 pl-9 pr-3 text-sm" placeholder="Search student or ID" /></div>
          <select value={status} onChange={event => setStatus(event.target.value)} className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm"><option value="all">All face statuses</option><option value="pending">Awaiting review</option><option value="trusted">Trusted</option><option value="revoked">Removed / flagged</option></select>
        </div>
        <div className="max-h-[470px] overflow-y-auto">
          {loading ? <div className="flex justify-center py-12 text-slate-500"><Loader2 className="mr-2 animate-spin" />Loading…</div> : students.map(item => <button type="button" key={item.id} onClick={() => setSelectedId(String(item.id))} className={`flex w-full items-center gap-3 border-b border-slate-100 p-3 text-left hover:bg-violet-50 ${String(selectedId) === String(item.id) ? 'bg-violet-50 ring-1 ring-inset ring-violet-200' : ''}`}><div className="h-11 w-11 shrink-0 overflow-hidden rounded-full bg-slate-100"><img src={imageSource(item.image_url)} alt="" className="h-full w-full object-cover" /></div><div className="min-w-0 flex-1"><p className="truncate text-sm font-semibold text-slate-800">{item.name}</p><p className="text-xs text-slate-500">{item.student_number || `ID ${item.display_id || item.id}`}</p><p className="mt-1 text-[11px] text-slate-500">{item.trusted_count} trusted · {item.pending_count} pending</p></div></button>)}
          {!loading && !students.length && <div className="p-8 text-center text-sm text-slate-500">No students match this filter.</div>}
        </div>
      </aside>

      <main className="min-w-0 p-4">
        <div className="mb-4 flex items-center justify-between"><div><h2 className="font-semibold text-slate-900">{student?.name || 'Select a student'}</h2><p className="text-xs text-slate-500">Original captures, augmentation lineage and recognition status</p></div><button type="button" onClick={() => loadSamples(selectedId)} disabled={!selectedId || sampleLoading} className="rounded-lg border border-slate-200 p-2 text-slate-500 hover:bg-slate-50 disabled:opacity-50"><RefreshCw size={17} className={sampleLoading ? 'animate-spin' : ''} /></button></div>
        {sampleLoading ? <div className="flex justify-center py-20 text-slate-500"><Loader2 className="mr-2 animate-spin" />Loading samples…</div> : <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">{samples.map(sample => {
          const views = sample.augmentation_manifest?.accepted_views || [];
          return <article key={sample.embedding_id} className="overflow-hidden rounded-xl border border-slate-200 bg-slate-50"><div className="flex aspect-[16/9] items-center justify-center bg-slate-900">{sample.image_url ? <img src={imageSource(sample.image_url)} alt="Training face" className="h-full w-full object-contain" onError={event => { event.currentTarget.style.display = 'none'; }} /> : <div className="text-center text-slate-400"><ImageOff className="mx-auto" /><p className="mt-2 text-xs">Legacy source image unavailable</p></div>}</div><div className="space-y-3 p-4"><div className="flex flex-wrap items-center justify-between gap-2"><span className={`rounded-full px-2 py-1 text-[10px] font-bold uppercase ${statusStyle(sample.status)}`}>{sample.status}</span><span className="text-[11px] text-slate-500">Embedding #{sample.embedding_id}</span></div><dl className="grid grid-cols-2 gap-2 text-xs"><div><dt className="text-slate-400">Source</dt><dd className="break-all font-medium text-slate-700">{sample.source}</dd></div><div><dt className="text-slate-400">Quality</dt><dd className="font-medium text-slate-700">{sample.quality_score == null ? 'Not recorded' : Number(sample.quality_score).toFixed(2)}</dd></div><div><dt className="text-slate-400">Model</dt><dd className="break-all font-medium text-slate-700">{sample.model_version || 'Legacy'}</dd></div><div><dt className="text-slate-400">Confirmed by</dt><dd className="break-all font-medium text-slate-700">{sample.confirmed_by || sample.embedding_confirmed_by || 'Pending'}</dd></div></dl><div><p className="text-xs text-slate-400">Augmented views</p><div className="mt-1 flex flex-wrap gap-1">{views.length ? views.map(view => <span key={view} className="rounded bg-violet-100 px-2 py-1 text-[10px] text-violet-700">{view}</span>) : <span className="text-xs text-slate-500">Legacy sample — augmentation details unavailable</span>}</div></div>{sample.correction_reason && <p className="rounded-lg bg-rose-50 p-2 text-xs text-rose-700">Correction: {sample.correction_reason}</p>}<div className="flex flex-wrap gap-2 border-t border-slate-200 pt-3">{sample.status !== 'trusted' && <button type="button" disabled={savingId === sample.embedding_id} onClick={() => updateSample(sample, 'trust')} className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white disabled:opacity-50"><CheckCircle2 size={14} />Trust face</button>}{sample.status !== 'revoked' && <button type="button" disabled={savingId === sample.embedding_id} onClick={() => updateSample(sample, 'remove')} className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-white px-3 py-2 text-xs font-semibold text-rose-700 disabled:opacity-50">{savingId === sample.embedding_id ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}Remove from recognition</button>}</div></div></article>;
        })}</div>}
        {!sampleLoading && selectedId && !samples.length && <div className="flex flex-col items-center justify-center py-20 text-slate-400"><ImageOff size={32} /><p className="mt-2 text-sm">No server-side training samples are stored for this student.</p></div>}
        {!selectedId && <div className="flex flex-col items-center justify-center py-20 text-slate-400"><UserRound size={32} /><p className="mt-2 text-sm">Choose a student to inspect face training history.</p></div>}
      </main>
    </div>
  </div>;
};

export default FaceTrainingCorrections;
