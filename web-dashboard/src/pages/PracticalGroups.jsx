import SearchableSelect from '../components/SearchableSelect';
import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { Beaker, Loader2, Pencil, Plus, Search, Trash2, Users, X } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';

const emptyForm = {
  id: '', class_id: '', name: '', subject_name: '', session_type: 'Practical/Lab',
  faculty_username: '', room: '', status: 'DRAFT', creation_mode: 'EQUAL_BATCHES',
  factor: 2, use_all_students: true, student_ids: [],
};

const classLabel = item => item.label || [
  item.session_code, item.program_code || item.branch,
  item.year_of_study ? `Year ${item.year_of_study}` : '',
  item.semester ? `Semester ${item.semester}` : '',
  item.division ? `Division ${item.division}` : 'No division',
].filter(Boolean).join(' · ');

export default function PracticalGroups() {
  const { user } = useAuth();
  const canManagePracticals = user?.role === 'year_admin';
  const [access, setAccess] = useState({ classes: [], subjects: [], faculty: [] });
  const [practicals, setPracticals] = useState([]);
  const [students, setStudents] = useState([]);
  const [form, setForm] = useState(emptyForm);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [studentSearch, setStudentSearch] = useState('');
  const [memberEditor, setMemberEditor] = useState(null);
  const [newGroupNames, setNewGroupNames] = useState({});

  const load = async () => {
    setLoading(true);
    try {
      const [accessResponse, practicalResponse] = await Promise.all([
        axios.get(`${API_URL}/academic/access`),
        axios.get(`${API_URL}/academic/practicals`),
      ]);
      setAccess(accessResponse.data || { classes: [], subjects: [], faculty: [] });
      setPracticals(practicalResponse.data?.practicals || []);
      setError('');
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load practical groups.');
    } finally { setLoading(false); }
  };

  useEffect(() => { load(); }, []);

  const loadStudents = async classId => {
    if (!classId) { setStudents([]); return; }
    try {
      const response = await axios.get(`${API_URL}/persons`, {
        params: { person_type: 'student', include_images: false, class_id: classId },
        headers: { 'Cache-Control': 'no-cache' },
      });
      setStudents(response.data?.persons || []);
    } catch (requestError) {
      setStudents([]);
      setError(requestError.response?.data?.error || 'Could not load students for this class.');
    }
  };

  const selectedClass = useMemo(
    () => access.classes?.find(item => String(item.id) === String(form.class_id)),
    [access.classes, form.class_id],
  );
  const availableSubjects = useMemo(() => (access.subjects || []).filter(item => (
    selectedClass
    && String(item.academic_session_id) === String(selectedClass.academic_session_id)
    && String(item.program_id) === String(selectedClass.program_id)
    && String(item.year_of_study) === String(selectedClass.year_of_study)
    && (item.semester == null || String(item.semester) === String(selectedClass.semester))
  )), [access.subjects, selectedClass]);
  const visibleStudents = useMemo(() => {
    const query = studentSearch.trim().toLowerCase();
    if (!query) return students;
    return students.filter(student => `${student.name || ''} ${student.display_id || ''} ${student.custom_data?.roll_number || ''} ${student.custom_data?.student_id || ''}`.toLowerCase().includes(query));
  }, [students, studentSearch]);

  const chooseClass = value => {
    setForm(current => ({ ...current, class_id: value, subject_name: '', student_ids: [] }));
    setStudentSearch('');
    loadStudents(value);
  };
  const toggleStudent = personId => setForm(current => ({
    ...current,
    student_ids: current.student_ids.includes(personId)
      ? current.student_ids.filter(id => id !== personId)
      : [...current.student_ids, personId],
  }));

  const savePractical = async event => {
    event.preventDefault(); setSaving(true); setError(''); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/practicals`, {
        ...form,
        class_id: Number(form.class_id),
        factor: Number(form.factor || 1),
      });
      setMessage(form.id ? 'Practical configuration updated.' : 'Practical and its initial student groups created.');
      setForm(emptyForm); setStudents([]); setStudentSearch('');
      await load();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not save the practical configuration.');
    } finally { setSaving(false); }
  };

  const editPractical = practical => {
    setForm({
      ...emptyForm, id: practical.id, class_id: String(practical.class_id), name: practical.name,
      subject_name: practical.subject_name, session_type: practical.session_type,
      faculty_username: practical.faculty_username || '', room: practical.room || '', status: practical.status,
    });
    loadStudents(practical.class_id);
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const removePractical = async practical => {
    if (!window.confirm(`Delete ${practical.name} and all of its practical groups?`)) return;
    try {
      await axios.delete(`${API_URL}/academic/practicals/${practical.id}`);
      setMessage(`${practical.name} deleted.`); await load();
    } catch (requestError) { setError(requestError.response?.data?.error || 'Could not delete the practical.'); }
  };

  const addGroup = async practical => {
    const name = (newGroupNames[practical.id] || '').trim();
    if (!name) { setError('Enter a group name before adding it.'); return; }
    try {
      await axios.post(`${API_URL}/academic/practical-groups`, { practical_id: practical.id, name });
      setNewGroupNames(current => ({ ...current, [practical.id]: '' }));
      setMessage(`${name} added.`); await load();
    } catch (requestError) { setError(requestError.response?.data?.error || 'Could not add the group.'); }
  };

  const renameGroup = async (practical, group) => {
    const name = window.prompt('Group name', group.name)?.trim();
    if (!name || name === group.name) return;
    try {
      await axios.post(`${API_URL}/academic/practical-groups`, { id: group.id, practical_id: practical.id, name });
      setMessage('Group renamed.'); await load();
    } catch (requestError) { setError(requestError.response?.data?.error || 'Could not rename the group.'); }
  };

  const removeGroup = async group => {
    if (!window.confirm(`Delete ${group.name}? Its student mapping will be removed.`)) return;
    try {
      await axios.delete(`${API_URL}/academic/practical-groups/${group.id}`);
      setMessage(`${group.name} deleted.`); await load();
    } catch (requestError) { setError(requestError.response?.data?.error || 'Could not delete the group.'); }
  };

  const openMembers = async (practical, group) => {
    await loadStudents(practical.class_id);
    setStudentSearch('');
    setMemberEditor({ practical, group, personIds: group.members.map(member => member.person_id) });
  };
  const saveMembers = async () => {
    if (!memberEditor) return;
    setSaving(true); setError('');
    try {
      await axios.put(`${API_URL}/academic/practical-groups/${memberEditor.group.id}/members`, { person_ids: memberEditor.personIds });
      setMessage(`${memberEditor.group.name} now contains ${memberEditor.personIds.length} students.`);
      setMemberEditor(null); await load();
    } catch (requestError) { setError(requestError.response?.data?.error || 'Could not save group students.'); }
    finally { setSaving(false); }
  };

  const input = 'mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm text-slate-800';
  const label = 'text-xs font-semibold text-slate-600';
  const showStudentPicker = !form.id && form.creation_mode !== 'EMPTY' && (!form.use_all_students || form.creation_mode === 'MANUAL');

  return <div className={`space-y-6 ${!canManagePracticals ? '[&_section_button]:hidden [&_section_input]:hidden [&_section_label]:hidden' : ''}`}>
    <header><h1 className="text-2xl font-bold text-slate-800">Practical Groups</h1><p className="mt-1 text-sm text-slate-500">{canManagePracticals ? 'Configure labs and practicals, create unequal student groups, and keep optional practicals limited to opted-in students.' : 'Review practical and elective groups across all years in your assigned branch.'}</p></header>
    {message && <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">{message}</div>}
    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">{error}</div>}

    {canManagePracticals && <form onSubmit={savePractical} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-5 flex items-start justify-between gap-3"><div><div className="flex items-center gap-2 font-bold text-slate-800"><Beaker size={20} className="text-violet-600" />{form.id ? 'Edit practical configuration' : 'Create a practical and groups'}</div><p className="mt-1 text-xs text-slate-500">Subject, session type, faculty and lab/room remain editable after creation.</p></div>{form.id && <button type="button" onClick={() => { setForm(emptyForm); setStudents([]); }} className="rounded-lg border px-3 py-1.5 text-sm">Cancel editing</button>}</div>
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <label className={label}>Class scope<SearchableSelect required className={input} value={form.class_id} onChange={event => chooseClass(event.target.value)}><option value="">Select session, branch, year and division</option>{(access.classes || []).map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect></label>
        <label className={label}>Subject<SearchableSelect required disabled={!form.class_id} className={input} value={form.subject_name} onChange={event => setForm(current => ({ ...current, subject_name: event.target.value }))}><option value="">Select configured subject</option>{availableSubjects.map(item => <option key={item.id} value={item.name}>{item.name}</option>)}</SearchableSelect></label>
        <label className={label}>Practical name<input required maxLength={120} className={input} placeholder="Example: Data Structures Lab" value={form.name} onChange={event => setForm(current => ({ ...current, name: event.target.value }))} /></label>
        <label className={label}>Session type<input required maxLength={60} className={input} placeholder="Practical, Lab, Workshop…" value={form.session_type} onChange={event => setForm(current => ({ ...current, session_type: event.target.value }))} /></label>
        <label className={label}>Faculty member (optional)<SearchableSelect className={input} value={form.faculty_username} onChange={event => setForm(current => ({ ...current, faculty_username: event.target.value }))}><option value="">Assign later</option>{(access.faculty || []).map(item => <option key={item.username} value={item.username}>{item.name ? `${item.name} — ` : ''}{item.username}</option>)}</SearchableSelect></label>
        <label className={label}>Lab or room (optional)<input maxLength={80} className={input} placeholder="Example: Computer Lab 2" value={form.room} onChange={event => setForm(current => ({ ...current, room: event.target.value }))} /></label>
        <label className={label}>Configuration status<SearchableSelect className={input} value={form.status} onChange={event => setForm(current => ({ ...current, status: event.target.value }))}><option value="DRAFT">Draft — finish later</option><option value="ACTIVE">Active — ready to schedule</option></SearchableSelect></label>
      </div>

      {!form.id && <div className="mt-5 rounded-xl border border-violet-100 bg-violet-50/50 p-4">
        <h2 className="font-semibold text-slate-800">Initial group creation</h2><p className="mb-4 text-xs text-slate-500">Use quick division as a starting point, or create an incomplete/manual configuration and finish mapping later.</p>
        <div className="grid gap-4 md:grid-cols-3">
          <label className={label}>Creation method<SearchableSelect className={input} value={form.creation_mode} onChange={event => setForm(current => ({ ...current, creation_mode: event.target.value, use_all_students: event.target.value !== 'MANUAL' }))}><option value="EQUAL_BATCHES">Divide into equal groups</option><option value="MAX_SIZE">Maximum students per group</option><option value="MANUAL">Select students for one group</option><option value="EMPTY">Create empty groups</option></SearchableSelect></label>
          {form.creation_mode !== 'MANUAL' && <label className={label}>{form.creation_mode === 'MAX_SIZE' ? 'Maximum students per group' : 'Number of groups'}<input required type="number" min="1" max={form.creation_mode === 'MAX_SIZE' ? undefined : 200} className={input} value={form.factor} onChange={event => setForm(current => ({ ...current, factor: event.target.value }))} /></label>}
          {['EQUAL_BATCHES', 'MAX_SIZE'].includes(form.creation_mode) && <label className="flex items-center gap-2 self-end rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-700"><input type="checkbox" checked={form.use_all_students} onChange={event => setForm(current => ({ ...current, use_all_students: event.target.checked, student_ids: [] }))} />Use every student in the class</label>}
        </div>
        {showStudentPicker && <div className="mt-4 rounded-xl border border-slate-200 bg-white p-3"><div className="mb-3 flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between"><div><strong className="text-sm text-slate-800">Choose students</strong><p className="text-xs text-slate-500">Partial selection is allowed for optional practicals.</p></div><label className="relative"><Search size={15} className="absolute left-3 top-2.5 text-slate-400" /><input className="rounded-lg border py-2 pl-9 pr-3 text-sm" placeholder="Search student or roll number" value={studentSearch} onChange={event => setStudentSearch(event.target.value)} /></label></div><div className="max-h-64 divide-y overflow-y-auto rounded-lg border">{visibleStudents.length === 0 ? <p className="p-4 text-sm text-slate-500">No students available in this class.</p> : visibleStudents.map(student => <label key={student.id} className="flex cursor-pointer items-center gap-3 p-3 hover:bg-slate-50"><input type="checkbox" checked={form.student_ids.includes(student.id)} onChange={() => toggleStudent(student.id)} /><span className="min-w-0"><strong className="block text-sm text-slate-800">{student.name}</strong><span className="text-xs text-slate-500">Roll {student.custom_data?.roll_number || '—'} · {student.display_id || student.custom_data?.student_id || 'No admission number'}</span></span></label>)}</div><p className="mt-2 text-xs font-medium text-violet-700">{form.student_ids.length} students selected</p></div>}
      </div>}
      <button disabled={saving || loading} className="mt-5 inline-flex items-center gap-2 rounded-lg bg-violet-600 px-5 py-2.5 text-sm font-semibold text-white disabled:opacity-50">{saving && <Loader2 size={16} className="animate-spin" />}{form.id ? 'Save practical changes' : 'Create practical groups'}</button>
    </form>}

    <section className="space-y-4"><div className="flex items-center justify-between"><h2 className="text-lg font-bold text-slate-800">Configured practicals</h2><span className="text-sm text-slate-500">{practicals.length} practicals</span></div>{loading ? <div className="flex justify-center rounded-xl border bg-white py-16 text-slate-500"><Loader2 className="mr-2 animate-spin" />Loading practicals…</div> : practicals.length === 0 ? <div className="rounded-xl border border-dashed bg-white py-16 text-center text-sm text-slate-500">No practicals configured yet.</div> : practicals.map(practical => <article key={practical.id} className="rounded-2xl border border-slate-200 bg-white shadow-sm"><header className="flex flex-col gap-3 border-b border-slate-200 p-4 sm:flex-row sm:items-start sm:justify-between"><div><div className="flex flex-wrap items-center gap-2"><h3 className="font-bold text-slate-800">{practical.name}</h3><span className={`rounded-full px-2 py-0.5 text-[11px] font-semibold ${practical.status === 'ACTIVE' ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}>{practical.status}</span><span className="rounded-full bg-violet-100 px-2 py-0.5 text-[11px] font-semibold text-violet-700">{practical.session_type}</span></div><p className="mt-1 text-xs text-slate-500">{practical.session_code} · {practical.program_code} · Year {practical.year_of_study}{practical.semester ? ` · Semester ${practical.semester}` : ''}{practical.division ? ` · Division ${practical.division}` : ''}</p><p className="mt-1 text-sm text-slate-700">{practical.subject_name} · {practical.faculty_username || 'Faculty not assigned'} · {practical.room || 'Room not assigned'}</p></div><div className="flex gap-2"><button onClick={() => editPractical(practical)} className="rounded-lg border p-2 text-slate-600" title="Edit practical"><Pencil size={16} /></button><button onClick={() => removePractical(practical)} className="rounded-lg border border-rose-200 p-2 text-rose-600" title="Delete practical"><Trash2 size={16} /></button></div></header><div className="grid gap-3 p-4 lg:grid-cols-2 xl:grid-cols-3">{practical.groups.map(group => <div key={group.id} className="rounded-xl border border-slate-200 p-3"><div className="flex items-start justify-between gap-2"><div><strong className="text-sm text-slate-800">{group.name}</strong><p className="text-xs text-slate-500">{group.student_count} students</p></div><div className="flex gap-1"><button onClick={() => renameGroup(practical, group)} className="rounded p-1.5 text-slate-500" title="Rename group"><Pencil size={14} /></button><button onClick={() => removeGroup(group)} className="rounded p-1.5 text-rose-500" title="Delete group"><Trash2 size={14} /></button></div></div><div className="mt-3 flex -space-x-1 overflow-hidden">{group.members.slice(0, 6).map(member => <span key={member.person_id} title={member.name} className="flex h-7 w-7 items-center justify-center rounded-full border-2 border-white bg-violet-100 text-[10px] font-bold text-violet-700">{member.name?.slice(0, 1)?.toUpperCase()}</span>)}{group.student_count > 6 && <span className="flex h-7 items-center rounded-full border-2 border-white bg-slate-100 px-2 text-[10px] text-slate-600">+{group.student_count - 6}</span>}</div><button onClick={() => openMembers(practical, group)} className="mt-3 flex w-full items-center justify-center gap-2 rounded-lg border border-violet-200 px-3 py-2 text-xs font-semibold text-violet-700"><Users size={14} />Manage students</button></div>)}<div className="rounded-xl border border-dashed border-slate-300 p-3"><label className={label}>New group name<input maxLength={80} className={input} placeholder="Example: Batch A3" value={newGroupNames[practical.id] || ''} onChange={event => setNewGroupNames(current => ({ ...current, [practical.id]: event.target.value }))} /></label><button onClick={() => addGroup(practical)} className="mt-3 flex w-full items-center justify-center gap-2 rounded-lg bg-slate-800 px-3 py-2 text-xs font-semibold text-white"><Plus size={14} />Add group</button></div></div></article>)}</section>

    {memberEditor && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><div className="flex max-h-[90vh] w-full max-w-2xl flex-col rounded-2xl bg-white shadow-2xl"><header className="flex items-start justify-between border-b p-5"><div><h2 className="text-lg font-bold text-slate-800">Students in {memberEditor.group.name}</h2><p className="text-sm text-slate-500">Students can be moved from another group in this practical. Unequal group sizes are allowed.</p></div><button onClick={() => setMemberEditor(null)}><X /></button></header><div className="p-4"><label className="relative block"><Search size={16} className="absolute left-3 top-3 text-slate-400" /><input className="w-full rounded-lg border py-2.5 pl-10 pr-3" placeholder="Search student, roll or admission number" value={studentSearch} onChange={event => setStudentSearch(event.target.value)} /></label><div className="mt-3 max-h-[52vh] divide-y overflow-y-auto rounded-lg border">{visibleStudents.map(student => <label key={student.id} className="flex cursor-pointer items-center gap-3 p-3 hover:bg-slate-50"><input type="checkbox" checked={memberEditor.personIds.includes(student.id)} onChange={() => setMemberEditor(current => ({ ...current, personIds: current.personIds.includes(student.id) ? current.personIds.filter(id => id !== student.id) : [...current.personIds, student.id] }))} /><span><strong className="block text-sm text-slate-800">{student.name}</strong><span className="text-xs text-slate-500">Roll {student.custom_data?.roll_number || '—'} · {student.display_id || student.custom_data?.student_id || '—'}</span></span></label>)}</div></div><footer className="flex items-center justify-between border-t p-4"><span className="text-sm font-medium text-violet-700">{memberEditor.personIds.length} selected</span><div className="flex gap-2"><button onClick={() => setMemberEditor(null)} className="rounded-lg border px-4 py-2">Cancel</button><button disabled={saving} onClick={saveMembers} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{saving && <Loader2 size={16} className="animate-spin" />}Save students</button></div></footer></div></div>}
  </div>;
}
