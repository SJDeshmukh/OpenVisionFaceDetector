import SearchableSelect from "../components/SearchableSelect";
import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { BellRing, CheckCircle2, ChevronDown, ChevronUp, GraduationCap, Mail, MessageCircle, Save, Send, XCircle } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import { confirmDialog } from '../lib/dialogService';

const collegeAdminRoles = new Set(['super_admin', 'vendor_admin', 'admin', 'owner']);

export default function PromotionQueue() {
  const { user } = useAuth();
  const collegeAdmin = collegeAdminRoles.has(user?.role);
  const branchAdmin = user?.role === 'branch_admin';
  const yearAdmin = user?.role === 'year_admin';
  const [options, setOptions] = useState({ sessions: [], programs: [], classes: [] });
  const [batches, setBatches] = useState([]);
  const [form, setForm] = useState({ source_class_id: '', target_session_id: '' });
  const [expanded, setExpanded] = useState(null);
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [notificationSettings, setNotificationSettings] = useState(null);
  const [notificationSaving, setNotificationSaving] = useState(false);
  const [rejectionBatch, setRejectionBatch] = useState(null);
  const [rejectionReason, setRejectionReason] = useState('');

  const load = async () => {
    const { data } = await axios.get(`${API_URL}/academic/promotion-queue`);
    setOptions(data?.options || { sessions: [], programs: [], classes: [] });
    setBatches(data?.batches || []);
  };

  useEffect(() => {
    load().catch(error => setMessage(error.response?.data?.error || 'Unable to load promotion queues.'));
  }, [user?.username, user?.role]);

  useEffect(() => {
    if (!collegeAdmin) return;
    axios.get(`${API_URL}/academic/promotion-notification-settings`)
      .then(response => setNotificationSettings(response.data?.settings || null))
      .catch(error => setMessage(error.response?.data?.error || 'Unable to load promotion notification settings.'));
  }, [collegeAdmin]);

  const selectedClass = useMemo(
    () => options.classes.find(item => String(item.id) === String(form.source_class_id)),
    [options.classes, form.source_class_id],
  );
  const selectedClassFinalYear = selectedClass && Number(selectedClass.year_of_study) >= Number(selectedClass.duration_years);
  const targetSessions = options.sessions.filter(
    session => String(session.id) !== String(selectedClass?.academic_session_id) &&
      (!selectedClass?.session_start || new Date(session.start_date) > new Date(selectedClass.session_start)),
  );
  const visibleBatches = statusFilter === 'ALL'
    ? batches
    : batches.filter(batch => batch.status === statusFilter);
  const queueCounts = useMemo(() => batches.reduce((counts, batch) => ({
    ...counts, [batch.status]: (counts[batch.status] || 0) + 1,
  }), {}), [batches]);

  useEffect(() => {
    if (selectedClass && targetSessions.length === 1 && !form.target_session_id) {
      setForm(current => ({ ...current, target_session_id: String(targetSessions[0].id) }));
    }
  }, [selectedClass, targetSessions, form.target_session_id]);

  const createQueue = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      const { data } = await axios.post(`${API_URL}/academic/promotion-queue`, {
        source_class_id: Number(form.source_class_id),
        target_session_id: Number(form.target_session_id),
      });
      setForm({ source_class_id: '', target_session_id: '' });
      setExpanded(data.id);
      setMessage(selectedClassFinalYear
        ? 'Program completion queue created. Final-year students are selected by default.'
        : 'Promotion queue created. All students are selected by default.');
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

  const save = async batch => {
    setBusy(true); setMessage('');
    try {
      await saveDraft(batch);
      setMessage('Draft saved. Student enrolments have not been changed.');
      await load();
      setExpanded(batch.id);
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to save the draft queue.'); }
    finally { setBusy(false); }
  };

  const submit = async batch => {
    const destination = yearAdmin ? 'Branch Admin' : 'College Admin';
    if (!(await confirmDialog(
      `${batch.items.filter(item => item.selected).length} selected students will be sent to the ${destination} for review. Deselected students will remain in their current year.`,
      { title: 'Submit promotion queue?', confirmLabel: 'Submit' },
    ))) return;
    setBusy(true); setMessage('');
    try {
      if (batch.status === 'DRAFT') await saveDraft(batch);
      const { data } = await axios.post(`${API_URL}/academic/promotion-queue/${batch.id}/submit`);
      setMessage(data.status === 'YEAR_SUBMITTED'
        ? 'Promotion queue submitted to the Branch Admin. No enrollment has changed yet.'
        : 'Promotion queue submitted to the College Admin for final approval. No enrollment has changed yet.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to submit promotion queue.'); }
    finally { setBusy(false); }
  };

  const apply = async batch => {
    const graduationCount = batch.items.filter(item => item.selected && item.action === 'GRADUATE').length;
    const promotionCount = batch.items.filter(item => item.selected && item.action !== 'GRADUATE').length;
    if (!(await confirmDialog(
      `Apply ${promotionCount} promotion${promotionCount === 1 ? '' : 's'} and mark ${graduationCount} final-year student${graduationCount === 1 ? '' : 's'} as Program Completed? Existing target-year records will not be replaced.`,
      { title: 'Apply approved academic outcomes?', confirmLabel: 'Approve and apply' },
    ))) return;
    setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/promotion-queue/${batch.id}/apply`);
      setMessage('Academic outcomes applied. Completed students are now under Students → Program Completed with their history retained and login disabled.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to apply promotions.'); }
    finally { setBusy(false); }
  };

  const performCancel = async (batch, reason = '') => {
    if (!(await confirmDialog(
      batch.status === 'DRAFT' ? 'Cancel this draft? No student enrollment will be changed.' : 'Reject this promotion queue? No student enrollment will be changed.',
      { title: batch.status === 'DRAFT' ? 'Cancel promotion queue?' : 'Reject promotion queue?', confirmLabel: batch.status === 'DRAFT' ? 'Cancel queue' : 'Reject queue', tone: 'danger' },
    ))) return;
    try {
      await axios.post(`${API_URL}/academic/promotion-queue/${batch.id}/cancel`, { reason });
      setRejectionBatch(null); setRejectionReason('');
      await load();
    }
    catch (error) { setMessage(error.response?.data?.error || 'Unable to cancel promotion queue.'); }
  };

  const cancel = batch => {
    if (batch.status === 'DRAFT') return performCancel(batch);
    setRejectionReason('');
    setRejectionBatch(batch);
  };

  const saveNotificationSettings = async () => {
    setNotificationSaving(true); setMessage('');
    try {
      const response = await axios.put(`${API_URL}/academic/promotion-notification-settings`, notificationSettings);
      setNotificationSettings(response.data?.settings || notificationSettings);
      setMessage('Promotion approval notification settings saved.');
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to save notification settings.'); }
    finally { setNotificationSaving(false); }
  };

  const retryDelivery = async delivery => {
    setMessage('');
    try {
      await axios.post(`${API_URL}/academic/promotion-notification-deliveries/${delivery.id}/retry`);
      setNotificationSettings(current => ({
        ...current,
        deliveries: (current.deliveries || []).map(item => item.id === delivery.id ? { ...item, status: 'processing', error: null } : item),
      }));
      setMessage('Notification retry queued. Refresh this page shortly to see the final delivery status.');
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to retry notification delivery.'); }
  };

  const input = 'mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800';
  const statusStyle = {
    DRAFT: 'bg-amber-50 text-amber-700', YEAR_SUBMITTED: 'bg-violet-50 text-violet-700', SUBMITTED: 'bg-blue-50 text-blue-700',
    APPLIED: 'bg-emerald-50 text-emerald-700', CANCELLED: 'bg-slate-100 text-slate-500',
    APPLYING: 'bg-violet-50 text-violet-700',
  };

  return <div className="space-y-6">
    <div>
      <h1 className="text-2xl font-bold text-slate-800">Student Promotion Queue</h1>
      <p className="mt-1 text-sm text-slate-500">Year Admin prepares the roster, Branch Admin reviews and submits it, and College Admin performs the final promotion.</p>
    </div>
    {message && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{message}</div>}

    {yearAdmin && <form onSubmit={createQueue} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4 flex items-center gap-2"><GraduationCap size={20} className="text-indigo-600"/><h2 className="font-bold text-slate-800">Prepare a promotion queue</h2></div>
      <div className="grid gap-3 md:grid-cols-[1fr_1fr_auto]">
        <label className="text-xs font-medium text-slate-600">Source class
          <SearchableSelect required className={input} value={form.source_class_id} onChange={event => setForm({ source_class_id: event.target.value, target_session_id: '' })}>
            <option value="">Select year, branch and division</option>
            {options.classes.map(item => <option key={item.id} value={item.id} disabled={!item.active_student_count || item.has_open_queue}>{item.session_code} · {item.program_code} · Year {item.year_of_study} · {item.label || item.division} · {item.active_student_count || 0} students{item.has_open_queue ? ' · queue already open' : ''}</option>)}
          </SearchableSelect>
        </label>
        <label className="text-xs font-medium text-slate-600">Target academic session
          <SearchableSelect required disabled={!selectedClass} className={input} value={form.target_session_id} onChange={event => setForm(current => ({ ...current, target_session_id: event.target.value }))}>
            <option value="">Select the next session</option>
            {targetSessions.map(session => <option key={session.id} value={session.id}>{session.code} · {session.status}</option>)}
          </SearchableSelect>
        </label>
        <button disabled={busy || !selectedClass || !form.target_session_id || !selectedClass.active_student_count || selectedClass.has_open_queue} className="mt-5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Create draft queue</button>
      </div>
      {options.classes.length === 0 && <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">No eligible source classes are available. The College Admin must first configure an active session, branch, year/division and student enrolments.</p>}
      {selectedClass && targetSessions.length === 0 && <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">No later academic session is configured. Ask the College Admin to create the next session before preparing promotions.</p>}
      {selectedClassFinalYear && <div className="mt-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"><strong>Final-year completion:</strong> this queue will mark selected students as Program Completed. It will not create another year enrollment. Their attendance, face profile and enrollment history remain available.</div>}
      <p className="mt-3 text-xs text-slate-500">Creating a draft does not promote anyone. Students remain in their current enrolments until the queue is submitted and approved by the College Admin.</p>
    </form>}

    {collegeAdmin && notificationSettings && <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3"><div className="flex items-start gap-3"><span className="rounded-lg bg-violet-100 p-2 text-violet-700"><BellRing size={19}/></span><div><h2 className="font-bold text-slate-800">Promotion approval notifications</h2><p className="mt-1 text-xs text-slate-500">College-wide templates for Year Admin, Branch Admin and final approval transitions. Draft saves never send messages.</p></div></div><button type="button" disabled={notificationSaving} onClick={saveNotificationSettings} className="inline-flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"><Save size={15}/>{notificationSaving ? 'Saving…' : 'Save notification settings'}</button></div>
      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <label className="flex items-center justify-between rounded-xl border p-3 text-sm font-semibold text-slate-700"><span className="flex items-center gap-2"><Mail size={16}/>Email notifications</span><input type="checkbox" checked={Boolean(notificationSettings.email_enabled)} onChange={event => setNotificationSettings(current => ({ ...current, email_enabled: event.target.checked }))} className="h-4 w-4 accent-violet-600"/></label>
        <label className="flex items-center justify-between rounded-xl border p-3 text-sm font-semibold text-slate-700"><span><span className="flex items-center gap-2"><MessageCircle size={16}/>WhatsApp notifications</span><span className={`mt-1 block text-[10px] ${notificationSettings.gateway_status === 'connected' ? 'text-emerald-600' : 'text-amber-600'}`}>{notificationSettings.gateway_status === 'connected' ? `Connected: +${notificationSettings.gateway_phone || ''}` : 'Gateway is not connected'}</span></span><input type="checkbox" disabled={notificationSettings.gateway_status !== 'connected'} checked={Boolean(notificationSettings.whatsapp_enabled)} onChange={event => setNotificationSettings(current => ({ ...current, whatsapp_enabled: event.target.checked }))} className="h-4 w-4 accent-violet-600 disabled:opacity-50"/></label>
      </div>
      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        {[
          ['year_submitted_template', 'Year Admin → Branch Admin'],
          ['branch_submitted_template', 'Branch Admin → College Admin'],
          ['applied_template', 'Final approval → Year & Branch Admin'],
          ['rejected_template', 'Rejection → Previous administrators'],
        ].map(([key, label]) => <label key={key} className="text-xs font-semibold text-slate-700">{label}<textarea rows={5} maxLength={4000} value={notificationSettings[key] || ''} onChange={event => setNotificationSettings(current => ({ ...current, [key]: event.target.value }))} className="mt-1 w-full rounded-lg border border-slate-300 p-3 text-sm font-normal leading-5"/></label>)}
      </div>
      <p className="mt-3 text-xs text-slate-500">Available fields: {(notificationSettings.template_fields || []).map(field => `{${field}}`).join(', ')}</p>
      {(notificationSettings.deliveries || []).length > 0 && <details className="mt-4 rounded-xl border"><summary className="cursor-pointer p-3 text-sm font-semibold text-slate-700">Recent delivery status</summary><div className="max-h-64 overflow-auto border-t"><table className="w-full text-left text-xs"><thead className="bg-slate-50 text-slate-500"><tr><th className="p-2">Queue</th><th className="p-2">Recipient</th><th className="p-2">Channel</th><th className="p-2">Status</th><th className="p-2">Action</th></tr></thead><tbody>{notificationSettings.deliveries.map(item => <tr key={item.id} className="border-t"><td className="p-2">#{item.batch_id}</td><td className="p-2">{item.recipient_username}</td><td className="p-2 capitalize">{item.channel}</td><td className="p-2 capitalize">{item.status}</td><td className="p-2">{['failed', 'skipped'].includes(item.status) && <button type="button" onClick={() => retryDelivery(item)} className="font-semibold text-violet-600">Retry</button>}</td></tr>)}</tbody></table></div></details>}
    </section>}

    <section className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-4">
        <div className="rounded-xl border bg-white p-4"><p className="text-xs font-medium text-slate-500">Draft queues</p><strong className="mt-1 block text-2xl text-amber-600">{queueCounts.DRAFT || 0}</strong></div>
        <div className="rounded-xl border bg-white p-4"><p className="text-xs font-medium text-slate-500">Waiting for Branch Admin</p><strong className="mt-1 block text-2xl text-violet-600">{queueCounts.YEAR_SUBMITTED || 0}</strong></div>
        <div className="rounded-xl border bg-white p-4"><p className="text-xs font-medium text-slate-500">Waiting for College Admin</p><strong className="mt-1 block text-2xl text-blue-600">{queueCounts.SUBMITTED || 0}</strong></div>
        <div className="rounded-xl border bg-white p-4"><p className="text-xs font-medium text-slate-500">Applied</p><strong className="mt-1 block text-2xl text-emerald-600">{queueCounts.APPLIED || 0}</strong></div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="font-bold text-slate-800">Promotion queues</h2><SearchableSelect aria-label="Filter promotion queues by status" className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm" value={statusFilter} onChange={event => setStatusFilter(event.target.value)}><option value="ALL">All statuses</option><option value="DRAFT">Draft</option><option value="YEAR_SUBMITTED">Waiting for Branch Admin</option><option value="SUBMITTED">Waiting for College Admin</option><option value="APPLIED">Applied</option><option value="CANCELLED">Cancelled / rejected</option></SearchableSelect></div>
      {batches.length === 0 && <div className="rounded-xl border bg-white p-6 text-sm text-slate-500">No promotion queues have been created.</div>}
      {batches.length > 0 && visibleBatches.length === 0 && <div className="rounded-xl border bg-white p-6 text-sm text-slate-500">No queues match this status filter.</div>}
      {visibleBatches.map(batch => {
        const open = expanded === batch.id;
        const editable = batch.status === 'DRAFT' && yearAdmin && String(batch.created_by).toLowerCase() === String(user?.username || '').toLowerCase();
        const selected = batch.items.filter(item => Boolean(item.selected)).length;
        return <article key={batch.id} className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
          <button type="button" onClick={() => setExpanded(open ? null : batch.id)} className="flex w-full items-center justify-between gap-4 p-4 text-left">
            <div><div className="flex flex-wrap items-center gap-2"><strong className="text-slate-800">{batch.program_code} · Year {batch.source_year_of_study} · {batch.class_label || batch.division}</strong><span className={`rounded-full px-2 py-1 text-[11px] font-bold ${statusStyle[batch.status] || statusStyle.DRAFT}`}>{batch.status}</span>{batch.items.some(item => item.action === 'GRADUATE') && <span className="rounded-full bg-emerald-50 px-2 py-1 text-[11px] font-bold text-emerald-700">PROGRAM COMPLETION</span>}</div><p className="mt-1 text-xs text-slate-500">{batch.source_session_code} → {batch.target_session_code} · {batch.selected_count}/{batch.student_count} selected · Prepared by {batch.created_by}</p></div>
            {open ? <ChevronUp size={18}/> : <ChevronDown size={18}/>}
          </button>
          {open && <div className="border-t p-4">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2"><p className="text-sm text-slate-600"><strong>{selected}</strong> selected. Deselect students who must remain in the current year.</p>{editable && <div className="flex gap-2"><button type="button" onClick={() => setBatches(current => current.map(row => row.id === batch.id ? { ...row, items: row.items.map(item => ({ ...item, selected: 1 })) } : row))} className="text-xs font-semibold text-indigo-600">Select all</button><button type="button" onClick={() => setBatches(current => current.map(row => row.id === batch.id ? { ...row, items: row.items.map(item => ({ ...item, selected: 0 })) } : row))} className="text-xs font-semibold text-slate-500">Clear all</button></div>}</div>
            <div className="max-h-[460px] divide-y overflow-auto rounded-lg border">{batch.items.map(item => <div key={item.id} className={`grid gap-3 p-3 md:grid-cols-[36px_1fr_130px_140px_180px] ${item.selected ? '' : 'bg-slate-50 opacity-70'}`}>
              <input aria-label={`Promote ${item.student_name}`} type="checkbox" disabled={!editable} checked={Boolean(item.selected)} onChange={event => updateItem(batch.id, item.id, { selected: event.target.checked ? 1 : 0 })}/>
              <div><strong className="text-sm text-slate-800">{item.student_name}</strong><p className="text-xs text-slate-500">Roll: {item.roll_number || '—'} · {item.action === 'GRADUATE' ? 'Complete program' : 'Promote to next year'}</p></div>
              {item.action === 'GRADUATE' ? <span className="self-center text-xs font-medium text-emerald-700 md:col-span-2">Program completion</span> : <><input aria-label={`Target division for ${item.student_name}`} disabled={!editable} maxLength={50} className="rounded border px-2 py-1 text-sm" placeholder="Target division" value={item.target_division || ''} onChange={event => updateItem(batch.id, item.id, { target_division: event.target.value })}/><input aria-label={`Target roll number for ${item.student_name}`} disabled={!editable} maxLength={80} className="rounded border px-2 py-1 text-sm" placeholder="Target roll no." value={item.target_roll_number || ''} onChange={event => updateItem(batch.id, item.id, { target_roll_number: event.target.value })}/></>}
              <input aria-label={`Reason or note for ${item.student_name}`} disabled={!editable} className="rounded border px-2 py-1 text-sm" placeholder={item.selected ? 'Note (optional)' : 'Reason for holding back'} maxLength={255} value={item.reason || ''} onChange={event => updateItem(batch.id, item.id, { reason: event.target.value })}/>
            </div>)}</div>
            <div className="mt-4 flex flex-wrap gap-2">
              {editable && <><button type="button" disabled={busy} onClick={() => save(batch)} className="inline-flex items-center gap-2 rounded-lg border border-indigo-200 px-4 py-2 text-sm font-semibold text-indigo-700"><Save size={15}/>Save draft</button><button type="button" disabled={busy || selected === 0} onClick={() => submit(batch)} className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"><Send size={15}/>Submit for approval</button><button type="button" disabled={busy} onClick={() => cancel(batch)} className="inline-flex items-center gap-2 rounded-lg border border-red-200 px-4 py-2 text-sm font-semibold text-red-600"><XCircle size={15}/>Cancel queue</button></>}
              {batch.status === 'YEAR_SUBMITTED' && branchAdmin && <><button type="button" disabled={busy} onClick={() => submit(batch)} className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50"><Send size={15}/>Submit to College Admin</button><button type="button" disabled={busy} onClick={() => cancel(batch)} className="rounded-lg border border-red-200 px-4 py-2 text-sm font-semibold text-red-600">Reject queue</button></>}
              {batch.status === 'YEAR_SUBMITTED' && !branchAdmin && <p className="text-sm font-medium text-violet-700">Waiting for Branch Admin review.</p>}
              {batch.status === 'SUBMITTED' && collegeAdmin && <><button disabled={busy} onClick={() => apply(batch)} className="inline-flex items-center gap-2 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white"><CheckCircle2 size={15}/>Approve and apply</button><button onClick={() => cancel(batch)} className="rounded-lg border border-red-200 px-4 py-2 text-sm font-semibold text-red-600">Reject queue</button></>}
              {batch.status === 'SUBMITTED' && !collegeAdmin && <p className="text-sm font-medium text-blue-700">Waiting for College Admin approval.</p>}
            </div>
          </div>}
        </article>;
      })}
    </section>

    {rejectionBatch && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><form onSubmit={event => { event.preventDefault(); performCancel(rejectionBatch, rejectionReason); }} className="w-full max-w-lg rounded-2xl bg-white p-6 shadow-2xl"><div className="flex items-start justify-between gap-3"><div><h2 className="text-lg font-bold text-slate-800">Reject promotion queue #{rejectionBatch.id}</h2><p className="mt-1 text-sm text-slate-500">The reason will be stored in the audit trail and sent to the previous approval level.</p></div><button type="button" onClick={() => setRejectionBatch(null)} aria-label="Close"><XCircle size={20}/></button></div><label className="mt-5 block text-sm font-semibold text-slate-700">Rejection reason<textarea required minLength={5} maxLength={500} rows={4} value={rejectionReason} onChange={event => setRejectionReason(event.target.value)} className="mt-1 w-full rounded-xl border border-slate-300 p-3 font-normal"/></label><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => setRejectionBatch(null)} className="rounded-lg border px-4 py-2 text-sm">Cancel</button><button className="rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white">Reject and notify</button></div></form></div>}
  </div>;
}
