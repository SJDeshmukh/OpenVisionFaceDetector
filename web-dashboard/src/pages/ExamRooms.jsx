import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import {
  Building2, CalendarDays, CheckCircle2, Clock3, DoorOpen,
  Loader2, Pencil, Play, Search, ShieldCheck, Trash2, Users, X,
} from 'lucide-react';
import SearchableSelect from '../components/SearchableSelect';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';

const today = () => new Date().toLocaleDateString('en-CA');
const emptyForm = () => ({
  id: '', scope_type: 'BRANCH', exam_name: '', paper_code: '', paper_name: '',
  exam_date: today(), start_time: '10:00', end_time: '13:00', room: '',
  invigilator_username: '', status: 'DRAFT', class_ids: [], candidate_ids: [],
});

const classLabel = item => item.label || [
  item.session_code, item.program_code || item.branch,
  item.year_of_study ? `Year ${item.year_of_study}` : item.class_year,
  item.semester ? `Semester ${item.semester}` : '',
  item.division ? `Division ${item.division}` : 'No division',
].filter(Boolean).join(' · ');

const statusStyle = {
  DRAFT: 'border-amber-200 bg-amber-50 text-amber-700',
  READY: 'border-blue-200 bg-blue-50 text-blue-700',
  ACTIVE: 'border-emerald-200 bg-emerald-50 text-emerald-700',
  LOCKED: 'border-slate-200 bg-slate-100 text-slate-700',
  CANCELLED: 'border-rose-200 bg-rose-50 text-rose-700',
};

export default function ExamRooms() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const role = String(user?.role || '').toLowerCase();
  const canManage = ['super_admin', 'vendor_admin', 'admin', 'owner', 'branch_admin', 'year_admin'].includes(role);
  const canCreateCollegeRoom = ['super_admin', 'vendor_admin', 'admin', 'owner'].includes(role);
  const canTakeAttendance = ['super_admin', 'vendor_admin', 'admin', 'owner', 'faculty'].includes(role);
  const [access, setAccess] = useState({ classes: [], faculty: [] });
  const [sessions, setSessions] = useState([]);
  const [form, setForm] = useState(emptyForm);
  const [preview, setPreview] = useState([]);
  const [classSearch, setClassSearch] = useState('');
  const [candidateSearch, setCandidateSearch] = useState('');
  const [facultyBranchId, setFacultyBranchId] = useState('');
  const [loading, setLoading] = useState(true);
  const [previewing, setPreviewing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = async () => {
    setLoading(true);
    try {
      const requests = [axios.get(`${API_URL}/academic/exam-sessions`)];
      if (canManage) requests.push(axios.get(`${API_URL}/academic/access`));
      const [sessionResponse, accessResponse] = await Promise.all(requests);
      setSessions(sessionResponse.data?.exam_sessions || []);
      if (accessResponse) setAccess(accessResponse.data || { classes: [], faculty: [] });
      setError('');
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load examination rooms.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!canManage || form.class_ids.length === 0) {
      setPreview([]);
      return undefined;
    }
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      setPreviewing(true);
      try {
        const response = await axios.post(`${API_URL}/academic/exam-sessions/preview`, {
          class_ids: form.class_ids,
        });
        if (cancelled) return;
        const rows = response.data?.candidates || [];
        setPreview(rows);
        setForm(current => {
          const validIds = new Set(rows.map(item => Number(item.person_id)));
          const retained = current.candidate_ids.filter(id => validIds.has(Number(id)));
          const candidateIds = current.candidate_ids.length === 0
            ? rows.map(item => Number(item.person_id))
            : retained;
          return { ...current, candidate_ids: candidateIds };
        });
        setError('');
      } catch (requestError) {
        if (!cancelled) {
          setPreview([]);
          setError(requestError.response?.data?.error || 'Could not preview the candidate roster.');
        }
      } finally {
        if (!cancelled) setPreviewing(false);
      }
    }, 250);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [canManage, form.class_ids]);

  const visibleClasses = useMemo(() => {
    const term = classSearch.trim().toLowerCase();
    return (access.classes || []).filter(item => !term || classLabel(item).toLowerCase().includes(term));
  }, [access.classes, classSearch]);

  const selectedSourceClasses = useMemo(() => {
    const selectedIds = new Set(form.class_ids.map(Number));
    return (access.classes || []).filter(item => (
      selectedIds.size === 0 || selectedIds.has(Number(item.id))
    ));
  }, [access.classes, form.class_ids]);

  const facultyBranchOptions = useMemo(() => {
    const options = new Map();
    selectedSourceClasses.forEach(item => {
      const programId = String(item.program_id || '');
      if (!programId || options.has(programId)) return;
      options.set(programId, {
        id: programId,
        label: [item.program_code || item.branch, item.program_name].filter(Boolean).join(' — '),
      });
    });
    return [...options.values()].sort((left, right) => left.label.localeCompare(right.label));
  }, [selectedSourceClasses]);

  const filteredFaculty = useMemo(() => {
    if (!facultyBranchId) return access.faculty || [];

    const selectedClassIds = new Set(form.class_ids.map(Number));
    const branchClasses = (access.classes || []).filter(item => (
      String(item.program_id || '') === facultyBranchId
      && (selectedClassIds.size === 0 || selectedClassIds.has(Number(item.id)))
    ));
    const allowedSessionIds = new Set(branchClasses.map(item => String(item.academic_session_id || '')));
    const branchClassIds = new Set(branchClasses.map(item => Number(item.id)));
    const facultyUsernames = new Set();

    (access.scope_assignments || []).forEach(item => {
      if (String(item.program_id || '') !== facultyBranchId) return;
      if (selectedClassIds.size > 0 && !allowedSessionIds.has(String(item.academic_session_id || ''))) return;
      facultyUsernames.add(String(item.faculty_username || '').toLowerCase());
    });
    (access.assignments || []).forEach(item => {
      if (branchClassIds.has(Number(item.class_id))) {
        facultyUsernames.add(String(item.faculty_username || '').toLowerCase());
      }
    });

    return (access.faculty || []).filter(item => (
      facultyUsernames.has(String(item.username || '').toLowerCase())
    ));
  }, [access.assignments, access.classes, access.faculty, access.scope_assignments, facultyBranchId, form.class_ids]);

  useEffect(() => {
    setFacultyBranchId(current => {
      if (facultyBranchOptions.some(option => option.id === current)) return current;
      return facultyBranchOptions.length === 1 ? facultyBranchOptions[0].id : '';
    });
  }, [facultyBranchOptions]);

  useEffect(() => {
    if (!facultyBranchId || !form.invigilator_username) return;
    const remainsAvailable = filteredFaculty.some(item => (
      String(item.username || '').toLowerCase() === String(form.invigilator_username).toLowerCase()
    ));
    if (!remainsAvailable) {
      setForm(current => ({ ...current, invigilator_username: '' }));
    }
  }, [facultyBranchId, filteredFaculty, form.invigilator_username]);

  const visibleCandidates = useMemo(() => {
    const term = candidateSearch.trim().toLowerCase();
    return preview.filter(item => !term || [item.name, item.display_id, item.roll_number, item.program_code, item.class_label]
      .some(value => String(value || '').toLowerCase().includes(term)));
  }, [preview, candidateSearch]);

  const toggleClass = classId => {
    const id = Number(classId);
    setForm(current => ({
      ...current,
      class_ids: current.class_ids.includes(id)
        ? current.class_ids.filter(value => value !== id)
        : [...current.class_ids, id],
      candidate_ids: [],
    }));
  };

  const toggleCandidate = personId => {
    const id = Number(personId);
    setForm(current => ({
      ...current,
      candidate_ids: current.candidate_ids.includes(id)
        ? current.candidate_ids.filter(value => value !== id)
        : [...current.candidate_ids, id],
    }));
  };

  const resetForm = () => {
    setForm(emptyForm());
    setPreview([]);
    setClassSearch('');
    setCandidateSearch('');
    setFacultyBranchId('');
  };

  const save = async event => {
    event.preventDefault();
    if (!form.class_ids.length || !form.candidate_ids.length) {
      setError('Select at least one class and one candidate.');
      return;
    }
    setSaving(true); setError(''); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/exam-sessions`, form);
      setMessage(form.id ? 'Examination room updated.' : 'Examination room and candidate snapshot created.');
      resetForm();
      await load();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not save the examination room.');
    } finally { setSaving(false); }
  };

  const editSession = session => {
    setFacultyBranchId('');
    setForm({
      id: session.id,
      scope_type: session.scope_type,
      exam_name: session.exam_name,
      paper_code: session.paper_code || '',
      paper_name: session.paper_name,
      exam_date: String(session.exam_date || '').slice(0, 10),
      start_time: String(session.start_time || '').slice(0, 5),
      end_time: String(session.end_time || '').slice(0, 5),
      room: session.room,
      invigilator_username: session.invigilator_username,
      status: session.status === 'READY' ? 'READY' : 'DRAFT',
      class_ids: session.classes.map(item => Number(item.id)),
      candidate_ids: session.candidates.map(item => Number(item.person_id)),
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const changeStatus = async (session, status) => {
    setError(''); setMessage('');
    try {
      await axios.put(`${API_URL}/academic/exam-sessions/${session.id}/status`, { status });
      setMessage(`${session.exam_name} is now ${status.toLowerCase()}.`);
      await load();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not change examination status.');
    }
  };

  const remove = async session => {
    if (!window.confirm(`Delete draft room ${session.room}?`)) return;
    try {
      await axios.delete(`${API_URL}/academic/exam-sessions/${session.id}`);
      setMessage('Draft examination room deleted.');
      await load();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not delete the examination room.');
    }
  };

  const input = 'mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-800';
  const label = 'text-xs font-semibold text-slate-600';

  return <div className="space-y-6">
    <header className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
      <div><h1 className="text-2xl font-bold text-slate-800">Examination Rooms</h1><p className="mt-1 text-sm text-slate-500">{canManage ? 'Create branch or college-wide rooms with a fixed multi-class candidate roster and assigned invigilator.' : 'Open only the examination rooms assigned to you for invigilation.'}</p></div>
      <div className="rounded-xl border border-violet-200 bg-violet-50 px-4 py-2 text-xs font-medium text-violet-800"><ShieldCheck size={15} className="mr-1 inline" />Only the approved room roster is used for recognition.</div>
    </header>
    {message && <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">{message}</div>}
    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">{error}</div>}

    {canManage && <form onSubmit={save} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-5 flex items-start justify-between gap-3"><div><h2 className="flex items-center gap-2 font-bold text-slate-800"><DoorOpen size={20} className="text-violet-600" />{form.id ? 'Edit examination room' : 'Create examination room'}</h2><p className="mt-1 text-xs text-slate-500">College scope can combine branches. Branch and Year Admins remain limited to their assigned academic scope.</p></div>{form.id && <button type="button" onClick={resetForm} className="rounded-lg border p-2 text-slate-500" title="Cancel editing"><X size={17} /></button>}</div>
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
        <label className={label}>Examination scope<SearchableSelect className={input} disabled={!canCreateCollegeRoom} value={form.scope_type} onChange={event => setForm(current => ({ ...current, scope_type: event.target.value }))}><option value="BRANCH">Branch examination</option>{canCreateCollegeRoom && <option value="COLLEGE">College examination — mix branches</option>}</SearchableSelect></label>
        <label className={label}>Examination name<input required maxLength={120} className={input} placeholder="Example: End-Semester Examination" value={form.exam_name} onChange={event => setForm(current => ({ ...current, exam_name: event.target.value }))} /></label>
        <label className={label}>Canonical paper name<input required maxLength={150} className={input} placeholder="Example: Engineering Mathematics-I" value={form.paper_name} onChange={event => setForm(current => ({ ...current, paper_name: event.target.value }))} /></label>
        <label className={label}>Paper code (optional)<input maxLength={60} className={input} placeholder="Example: MTH-101" value={form.paper_code} onChange={event => setForm(current => ({ ...current, paper_code: event.target.value }))} /></label>
        <label className={label}>Exam date<input required type="date" className={input} value={form.exam_date} onChange={event => setForm(current => ({ ...current, exam_date: event.target.value }))} /></label>
        <label className={label}>Start time<input required type="time" className={input} value={form.start_time} onChange={event => setForm(current => ({ ...current, start_time: event.target.value }))} /></label>
        <label className={label}>End time<input required type="time" className={input} value={form.end_time} onChange={event => setForm(current => ({ ...current, end_time: event.target.value }))} /></label>
        <label className={label}>Room or examination hall<input required maxLength={80} className={input} placeholder="Example: A101" value={form.room} onChange={event => setForm(current => ({ ...current, room: event.target.value }))} /></label>
        <label className={`${label} md:col-span-2 xl:col-span-1`}>Filter faculty by branch<SearchableSelect className={input} value={facultyBranchId} onChange={event => setFacultyBranchId(event.target.value)}><option value="">All branches</option>{facultyBranchOptions.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</SearchableSelect></label>
        <label className={`${label} md:col-span-2 xl:col-span-2`}>Invigilating faculty<SearchableSelect required className={input} value={form.invigilator_username} onChange={event => setForm(current => ({ ...current, invigilator_username: event.target.value }))}><option value="">{facultyBranchId && filteredFaculty.length === 0 ? 'No assigned faculty in this branch' : 'Select faculty member'}</option>{filteredFaculty.map(item => <option key={item.username} value={item.username}>{item.name ? `${item.name} — ` : ''}{item.username}</option>)}</SearchableSelect><span className="mt-1 block text-[11px] font-normal text-slate-500">Choose All branches for a cross-branch examination invigilator.</span></label>
        <label className={`${label} md:col-span-2 xl:col-span-1`}>Initial status<SearchableSelect className={input} value={form.status} onChange={event => setForm(current => ({ ...current, status: event.target.value }))}><option value="DRAFT">Draft — roster can still change</option><option value="READY">Ready — faculty can start attendance</option></SearchableSelect></label>
      </div>

      <div className="mt-6 grid gap-5 xl:grid-cols-2">
        <section className="rounded-xl border border-slate-200 p-4"><div className="mb-3 flex items-center justify-between"><div><h3 className="font-semibold text-slate-800">1. Source classes</h3><p className="text-xs text-slate-500">Select multiple years or branches for this room.</p></div><span className="rounded-full bg-violet-100 px-2.5 py-1 text-xs font-semibold text-violet-700">{form.class_ids.length} selected</span></div><label className="relative block"><Search size={15} className="absolute left-3 top-3 text-slate-400" /><input className="w-full rounded-lg border py-2.5 pl-9 pr-3 text-sm" placeholder="Search session, branch, year or division" value={classSearch} onChange={event => setClassSearch(event.target.value)} /></label><div className="mt-3 max-h-72 divide-y overflow-y-auto rounded-lg border">{visibleClasses.map(item => <label key={item.id} className="flex cursor-pointer items-start gap-3 p-3 hover:bg-slate-50"><input className="mt-1" type="checkbox" checked={form.class_ids.includes(Number(item.id))} onChange={() => toggleClass(item.id)} /><span><strong className="block text-sm text-slate-800">{classLabel(item)}</strong><span className="text-xs text-slate-500">{item.program_name || item.branch}</span></span></label>)}</div></section>
        <section className="rounded-xl border border-slate-200 p-4"><div className="mb-3 flex items-center justify-between"><div><h3 className="font-semibold text-slate-800">2. Candidate snapshot</h3><p className="text-xs text-slate-500">Deselect absent, backlog-ineligible or reassigned students before saving.</p></div><span className="rounded-full bg-blue-100 px-2.5 py-1 text-xs font-semibold text-blue-700">{form.candidate_ids.length} / {preview.length}</span></div><label className="relative block"><Search size={15} className="absolute left-3 top-3 text-slate-400" /><input className="w-full rounded-lg border py-2.5 pl-9 pr-3 text-sm" placeholder="Search student, roll number or branch" value={candidateSearch} onChange={event => setCandidateSearch(event.target.value)} /></label><div className="mt-3 max-h-72 divide-y overflow-y-auto rounded-lg border">{previewing ? <div className="flex items-center justify-center p-8 text-sm text-slate-500"><Loader2 size={17} className="mr-2 animate-spin" />Building roster…</div> : visibleCandidates.length === 0 ? <p className="p-8 text-center text-sm text-slate-500">Select source classes to preview students.</p> : visibleCandidates.map(item => <label key={item.person_id} className="flex cursor-pointer items-start gap-3 p-3 hover:bg-slate-50"><input className="mt-1" type="checkbox" checked={form.candidate_ids.includes(Number(item.person_id))} onChange={() => toggleCandidate(item.person_id)} /><span><strong className="block text-sm text-slate-800">{item.name}</strong><span className="text-xs text-slate-500">{item.program_code} · Year {item.year_of_study} · {item.division || 'No division'} · Roll {item.roll_number || '—'}</span></span></label>)}</div></section>
      </div>
      <button disabled={saving || previewing} className="mt-5 inline-flex items-center gap-2 rounded-lg bg-violet-600 px-5 py-2.5 text-sm font-semibold text-white disabled:opacity-50">{saving && <Loader2 size={16} className="animate-spin" />}{form.id ? 'Save room changes' : 'Create room and freeze roster'}</button>
    </form>}

    <section className="space-y-4"><div className="flex items-center justify-between"><div><h2 className="text-lg font-bold text-slate-800">{role === 'faculty' ? 'My assigned examination rooms' : 'Configured examination rooms'}</h2><p className="text-xs text-slate-500">Candidate counts use the approved snapshot, not the full college directory.</p></div><span className="text-sm text-slate-500">{sessions.length} rooms</span></div>{loading ? <div className="flex justify-center rounded-xl border bg-white py-16 text-slate-500"><Loader2 className="mr-2 animate-spin" />Loading rooms…</div> : sessions.length === 0 ? <div className="rounded-xl border border-dashed bg-white py-16 text-center text-sm text-slate-500">No examination rooms are assigned yet.</div> : sessions.map(session => <article key={session.id} className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm"><header className="flex flex-col gap-4 border-b border-slate-200 p-5 lg:flex-row lg:items-start lg:justify-between"><div><div className="flex flex-wrap items-center gap-2"><h3 className="text-lg font-bold text-slate-800">{session.paper_name}</h3><span className={`rounded-full border px-2.5 py-1 text-[11px] font-bold ${statusStyle[session.status] || statusStyle.DRAFT}`}>{session.status}</span><span className="rounded-full border border-violet-200 bg-violet-50 px-2.5 py-1 text-[11px] font-bold text-violet-700">{session.scope_type}</span></div><p className="mt-1 text-sm text-slate-600">{session.exam_name}{session.paper_code ? ` · ${session.paper_code}` : ''}</p><div className="mt-3 flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-500"><span><CalendarDays size={14} className="mr-1 inline" />{String(session.exam_date).slice(0, 10)}</span><span><Clock3 size={14} className="mr-1 inline" />{String(session.start_time).slice(0, 5)}–{String(session.end_time).slice(0, 5)}</span><span><Building2 size={14} className="mr-1 inline" />{session.room}</span><span><Users size={14} className="mr-1 inline" />{session.candidate_count} candidates</span></div><p className="mt-2 text-xs text-slate-500">Invigilator: <strong className="text-slate-700">{session.invigilator_username}</strong></p></div><div className="flex flex-wrap gap-2">{canTakeAttendance && ['READY', 'ACTIVE'].includes(session.status) && <button onClick={() => navigate(`/bulk-image-attendance?exam_session_id=${session.id}`)} className="inline-flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white"><Play size={15} />Open attendance</button>}{session.can_manage && ['DRAFT', 'READY'].includes(session.status) && <button onClick={() => editSession(session)} className="rounded-lg border p-2 text-slate-600" title="Edit room"><Pencil size={16} /></button>}{session.can_manage && session.status === 'DRAFT' && <button onClick={() => changeStatus(session, 'READY')} className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 px-3 py-2 text-xs font-semibold text-blue-700"><CheckCircle2 size={14} />Mark ready</button>}{session.can_manage && session.status === 'ACTIVE' && <button onClick={() => changeStatus(session, 'LOCKED')} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-2 text-xs font-semibold text-slate-700"><ShieldCheck size={14} />Lock</button>}{session.can_manage && session.status === 'DRAFT' && <button onClick={() => remove(session)} className="rounded-lg border border-rose-200 p-2 text-rose-600" title="Delete draft"><Trash2 size={16} /></button>}</div></header><div className="grid gap-3 p-4 sm:grid-cols-2 xl:grid-cols-4">{session.classes.map(item => <div key={item.id} className="rounded-xl border border-slate-200 p-3"><strong className="text-sm text-slate-800">{item.program_code || item.branch} · Year {item.year_of_study || item.class_year}</strong><p className="mt-1 text-xs text-slate-500">{item.division ? `Division ${item.division}` : 'No division'}{item.semester ? ` · Semester ${item.semester}` : ''}</p><p className="mt-2 text-xs font-medium text-violet-700">{session.candidates.filter(candidate => Number(candidate.class_id) === Number(item.id)).length} candidates</p></div>)}</div></article>)}</section>
  </div>;
}
