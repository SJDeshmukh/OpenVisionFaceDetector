import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { CheckCircle2, ChevronDown, ChevronUp, GraduationCap, Send, XCircle } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import { confirmDialog } from '../lib/dialogService';

const collegeAdminRoles = new Set(['super_admin', 'vendor_admin', 'admin', 'owner']);

export default function PromotionQueue() {
  const { user } = useAuth();
  const collegeAdmin = collegeAdminRoles.has(user?.role);
  const [options, setOptions] = useState({ sessions: [], programs: [], classes: [] });
  const [batches, setBatches] = useState([]);
  const [form, setForm] = useState({ source_class_id: '', target_session_id: '' });
  const [expanded, setExpanded] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  const load = async () => {
    const { data } = await axios.get(`${API_URL}/academic/promotion-queue`);
    setOptions(data?.options || { sessions: [], programs: [], classes: [] });
    setBatches(data?.batches || []);
  };

  useEffect(() => {
    load().catch(error => setMessage(error.response?.data?.error || 'Unable to load promotion queues.'));
  }, [user?.username, user?.role]);

  const selectedClass = useMemo(
    () => options.classes.find(item => String(item.id) === String(form.source_class_id)),
    [options.classes, form.source_class_id],
  );
  const targetSessions = options.sessions.filter(
    session => String(session.id) !== String(selectedClass?.academic_session_id) &&
      (!selectedClass?.session_start || new Date(session.start_date) > new Date(selectedClass.session_start)),
  );

  const createQueue = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      const { data } = await axios.post(`${API_URL}/academic/promotion-queue`, {
        source_class_id: Number(form.source_class_id),
        target_session_id: Number(form.target_session_id),
      });
      setForm({ source_class_id: '', target_session_id: '' });
      setExpanded(data.id);
      setMessage('Promotion queue created. All students are selected by default.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to create promotion queue.'); }
    finally { setBusy(false); }
  };

  const updateItem = (batchId, itemId, changes) => setBatches(current => current.map(batch => (
    batch.id !== batchId ? batch : {
      ...batch,
      items: batch.items.map(item => item.id === itemId ? { ...item, ...changes } : item),
    }
  )));

  const saveDraft = async batch => {
    await axios.put(`${API_URL}/academic/promotion-queue/${batch.id}`, {
      items: batch.items.map(item => ({
        id: item.id, selected: Boolean(item.selected), reason: item.reason || '',
        target_division: item.target_division || '', target_roll_number: item.target_roll_number || '',
      })),
    });
  };

  const submit = async batch => {
    if (!(await confirmDialog(
      `${batch.items.filter(item => item.selected).length} selected students will be sent to the College Admin for review. Deselected students will remain in their current year.`,
      { title: 'Submit promotion queue?', confirmLabel: 'Submit' },
    ))) return;
    setBusy(true); setMessage('');
    try {
      await saveDraft(batch);
      await axios.post(`${API_URL}/academic/promotion-queue/${batch.id}/submit`);
      setMessage('Promotion queue submitted for College Admin review. No enrollment has changed yet.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to submit promotion queue.'); }
    finally { setBusy(false); }
  };

  const apply = async batch => {
    if (!(await confirmDialog(
      `Apply promotion for ${batch.selected_count} selected students? Existing students in the target year will not be replaced.`,
      { title: 'Apply approved promotions?', confirmLabel: 'Apply promotions' },
    ))) return;
    setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/promotion-queue/${batch.id}/apply`);
      setMessage('Promotions applied successfully. Deselected students remain unchanged.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to apply promotions.'); }
    finally { setBusy(false); }
  };

  const cancel = async batch => {
    if (!(await confirmDialog(
      'Cancel this queue? No student enrollment will be changed.',
      { title: 'Cancel promotion queue?', confirmLabel: 'Cancel queue', tone: 'danger' },
    ))) return;
    try { await axios.post(`${API_URL}/academic/promotion-queue/${batch.id}/cancel`); await load(); }
    catch (error) { setMessage(error.response?.data?.error || 'Unable to cancel promotion queue.'); }
  };

  const input = 'mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800';
  const statusStyle = {
    DRAFT: 'bg-amber-50 text-amber-700', SUBMITTED: 'bg-blue-50 text-blue-700',
    APPLIED: 'bg-emerald-50 text-emerald-700', CANCELLED: 'bg-slate-100 text-slate-500',
    APPLYING: 'bg-violet-50 text-violet-700',
  };

  return <div className="space-y-6">
    <div>
      <h1 className="text-2xl font-bold text-slate-800">Student Promotion Queue</h1>
      <p className="mt-1 text-sm text-slate-500">Prepare the next-year roster without changing current enrollments. College Admin approval performs the final promotion.</p>
    </div>
    {message && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{message}</div>}

    <form onSubmit={createQueue} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4 flex items-center gap-2"><GraduationCap size={20} className="text-indigo-600"/><h2 className="font-bold text-slate-800">Prepare a promotion queue</h2></div>
      <div className="grid gap-3 md:grid-cols-[1fr_1fr_auto]">
        <label className="text-xs font-medium text-slate-600">Source class
          <select required className={input} value={form.source_class_id} onChange={event => setForm({ source_class_id: event.target.value, target_session_id: '' })}>
            <option value="">Select year, branch and division</option>
            {options.classes.map(item => <option key={item.id} value={item.id}>{item.session_code} · {item.program_code} · Year {item.year_of_study} · {item.label || item.division}</option>)}
          </select>
        </label>
        <label className="text-xs font-medium text-slate-600">Target academic session
          <select required disabled={!selectedClass} className={input} value={form.target_session_id} onChange={event => setForm(current => ({ ...current, target_session_id: event.target.value }))}>
            <option value="">Select the next session</option>
            {targetSessions.map(session => <option key={session.id} value={session.id}>{session.code} · {session.status}</option>)}
          </select>
        </label>
        <button disabled={busy || !selectedClass} className="mt-5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Load students</button>
      </div>
    </form>

    <section className="space-y-3">
      <h2 className="font-bold text-slate-800">Promotion queues</h2>
      {batches.length === 0 && <div className="rounded-xl border bg-white p-6 text-sm text-slate-500">No promotion queues have been created.</div>}
      {batches.map(batch => {
        const open = expanded === batch.id;
        const editable = batch.status === 'DRAFT';
        const selected = batch.items.filter(item => Boolean(item.selected)).length;
        return <article key={batch.id} className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
          <button type="button" onClick={() => setExpanded(open ? null : batch.id)} className="flex w-full items-center justify-between gap-4 p-4 text-left">
            <div><div className="flex flex-wrap items-center gap-2"><strong className="text-slate-800">{batch.program_code} · Year {batch.source_year_of_study} · {batch.class_label || batch.division}</strong><span className={`rounded-full px-2 py-1 text-[11px] font-bold ${statusStyle[batch.status] || statusStyle.DRAFT}`}>{batch.status}</span></div><p className="mt-1 text-xs text-slate-500">{batch.source_session_code} → {batch.target_session_code} · {batch.selected_count}/{batch.student_count} selected · Prepared by {batch.created_by}</p></div>
            {open ? <ChevronUp size={18}/> : <ChevronDown size={18}/>}
          </button>
          {open && <div className="border-t p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2"><p className="text-sm text-slate-600"><strong>{selected}</strong> selected. Deselect students who must remain in the current year.</p>{editable && <div className="flex gap-2"><button type="button" onClick={() => setBatches(current => current.map(row => row.id === batch.id ? { ...row, items: row.items.map(item => ({ ...item, selected: 1 })) } : row))} className="text-xs font-semibold text-indigo-600">Select all</button><button type="button" onClick={() => setBatches(current => current.map(row => row.id === batch.id ? { ...row, items: row.items.map(item => ({ ...item, selected: 0 })) } : row))} className="text-xs font-semibold text-slate-500">Clear all</button></div>}</div>
            <div className="max-h-[460px] divide-y overflow-auto rounded-lg border">{batch.items.map(item => <div key={item.id} className={`grid gap-3 p-3 md:grid-cols-[36px_1fr_150px_180px] ${item.selected ? '' : 'bg-slate-50 opacity-70'}`}>
              <input aria-label={`Promote ${item.student_name}`} type="checkbox" disabled={!editable} checked={Boolean(item.selected)} onChange={event => updateItem(batch.id, item.id, { selected: event.target.checked ? 1 : 0 })}/>
              <div><strong className="text-sm text-slate-800">{item.student_name}</strong><p className="text-xs text-slate-500">Roll: {item.roll_number || '—'} · {item.action === 'GRADUATE' ? 'Complete program' : 'Promote to next year'}</p></div>
              <input disabled={!editable} className="rounded border px-2 py-1 text-sm" placeholder="Target division" value={item.target_division || ''} onChange={event => updateItem(batch.id, item.id, { target_division: event.target.value })}/>
              <input disabled={!editable} className="rounded border px-2 py-1 text-sm" placeholder="Reason / note" maxLength={255} value={item.reason || ''} onChange={event => updateItem(batch.id, item.id, { reason: event.target.value })}/>
            </div>)}</div>
            <div className="mt-4 flex flex-wrap gap-2">
              {editable && <><button disabled={busy} onClick={() => submit(batch)} className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white"><Send size={15}/>Save and submit</button><button onClick={() => cancel(batch)} className="inline-flex items-center gap-2 rounded-lg border border-red-200 px-4 py-2 text-sm font-semibold text-red-600"><XCircle size={15}/>Cancel queue</button></>}
              {batch.status === 'SUBMITTED' && collegeAdmin && <><button disabled={busy} onClick={() => apply(batch)} className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white"><CheckCircle2 size={15}/>Approve and apply</button><button onClick={() => cancel(batch)} className="rounded-lg border border-red-200 px-4 py-2 text-sm font-semibold text-red-600">Reject queue</button></>}
              {batch.status === 'SUBMITTED' && !collegeAdmin && <p className="text-sm font-medium text-blue-700">Waiting for College Admin approval.</p>}
            </div>
          </div>}
        </article>;
      })}
    </section>
  </div>;
}
