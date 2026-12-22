import SearchableSelect from "../components/SearchableSelect";
import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { Download, Loader2, Pencil, Plus, Search, Trash2, Upload, Users, X } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';

const today = () => new Date().toISOString().slice(0, 10);
const emptyForm = { name: '', admission_number: '', phone: '', email: '', roll_number: '', class_id: '', original_class_id: '', effective_from: '', change_reason: '', face_image: '' };
const PAGE_SIZE = 20;

const fileAsDataUrl = file => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result);
  reader.onerror = reject;
  reader.readAsDataURL(file);
});

const classLabel = item => item.label || [item.session_code, item.program_code || item.branch, `Year ${item.year_of_study || item.class_year}`, item.semester ? `Semester ${item.semester}` : '', item.division ? `Division ${item.division}` : ''].filter(Boolean).join(' · ');

const BranchStudents = () => {
  const { user } = useAuth();
  const isInstitutionAdmin = ['vendor_admin', 'admin', 'owner'].includes(user?.role);
  const [classes, setClasses] = useState([]);
  const [students, setStudents] = useState([]);
  const [classId, setClassId] = useState('');
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(emptyForm);
  const [showAdd, setShowAdd] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [showImport, setShowImport] = useState(false);
  const [importFile, setImportFile] = useState(null);
  const [importing, setImporting] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const loadStudents = async selectedClass => {
    setLoading(true);
    try {
      const response = await axios.get(`${API_URL}/persons`, {
        params: { person_type: 'student', include_images: false, ...(selectedClass ? { class_id: selectedClass } : {}) },
        headers: { 'Cache-Control': 'no-cache' },
      });
      setStudents(response.data?.persons || []);
      setError('');
    } catch (requestError) {
      setStudents([]);
      setError(requestError.response?.data?.error || 'Could not load branch students.');
    } finally { setLoading(false); }
  };

  useEffect(() => {
    axios.get(`${API_URL}/classes`).then(response => {
      const rows = response.data?.classes || [];
      setClasses(rows);
      if (rows.length === 1) {
        setClassId(String(rows[0].id));
        setForm(current => ({ ...current, class_id: String(rows[0].id) }));
      }
    }).catch(requestError => setError(requestError.response?.data?.error || 'Could not load assigned branch classes.'));
    loadStudents('');
  }, []);

  useEffect(() => { setPage(1); loadStudents(classId); }, [classId]);
  const filtered = useMemo(() => students.filter(student => {
    const text = `${student.name || ''} ${student.display_id || ''} ${student.custom_data?.student_id || ''} ${student.custom_data?.roll_number || ''}`.toLowerCase();
    return text.includes(search.trim().toLowerCase());
  }), [students, search]);
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const visible = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

  const openAdd = () => {
    setEditingId(null);
    setForm({ ...emptyForm, class_id: classId || (classes.length === 1 ? String(classes[0].id) : '') });
    setMessage(''); setError(''); setShowAdd(true);
  };
  const openEdit = student => {
    const custom = student.custom_data || {};
    setEditingId(student.id);
    setForm({
      ...emptyForm,
      name: student.name || '',
      admission_number: custom.student_id || custom.admission_number || '',
      phone: student.phone || custom.phone || '',
      email: custom.email || '',
      roll_number: custom.roll_number || '',
      class_id: String(custom.class_id || classId || ''),
      original_class_id: String(custom.class_id || classId || ''),
      effective_from: today(),
      change_reason: '',
    });
    setMessage(''); setError(''); setShowAdd(true);
  };
  const submitStudent = async event => {
    event.preventDefault();
    if (!form.class_id || !form.name.trim() || !form.admission_number.trim()) {
      setError('Class, student name and admission number are required.'); return;
    }
    const selectedClass = classes.find(item => String(item.id) === String(form.class_id));
    if (!selectedClass) { setError('Select one of your assigned classes.'); return; }
    const isTransfer = Boolean(editingId && form.original_class_id && String(form.class_id) !== String(form.original_class_id));
    if (isTransfer && (!form.effective_from || form.change_reason.trim().length < 5)) {
      setError('Select the transfer effective date and enter a reason of at least 5 characters.'); return;
    }
    setSaving(true); setError('');
    try {
      const profileClass = isTransfer
        ? classes.find(item => String(item.id) === String(form.original_class_id))
        : selectedClass;
      if (!profileClass) throw new Error('The student’s current class is no longer available.');
      const customData = {
        person_type: 'student', class_id: String(profileClass.id),
        student_id: form.admission_number.trim(), admission_number: form.admission_number.trim(),
        roll_number: form.roll_number.trim(), email: form.email.trim(),
      };
      await axios.post(`${API_URL}/sync/upload`, {
        person_id: editingId || undefined,
        name: form.name.trim(), phone: form.phone.trim(), person_type: 'student',
        class_id: String(profileClass.id), class_year: profileClass.class_year,
        division: profileClass.division, branch: profileClass.branch,
        face_image: form.face_image || undefined, custom_data: JSON.stringify(customData),
      });
      if (isTransfer) {
        await axios.post(`${API_URL}/academic/enrollments/transfer`, {
          person_id: editingId,
          class_id: Number(selectedClass.id),
          roll_number: form.roll_number.trim(),
          effective_from: form.effective_from,
          change_reason: form.change_reason.trim(),
        });
      }
      setShowAdd(false); setEditingId(null);
      setMessage(`${form.name.trim()} was ${isTransfer ? 'transferred' : editingId ? 'updated' : 'added'} in ${classLabel(selectedClass)}.`);
      if (classId !== String(selectedClass.id)) setClassId(String(selectedClass.id));
      else await loadStudents(classId);
    } catch (requestError) {
      setError(requestError.response?.data?.error || requestError.message || 'Could not save the student.');
    } finally { setSaving(false); }
  };
  const deleteStudent = async student => {
    if (!window.confirm(`Delete ${student.name}? This removes the student and linked attendance access.`)) return;
    setSaving(true); setError(''); setMessage('');
    try {
      await axios.delete(`${API_URL}/sync/delete/id/${student.id}`);
      setMessage(`${student.name} was deleted.`);
      await loadStudents(classId);
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not delete the student.');
    } finally { setSaving(false); }
  };
  const selectPhoto = async event => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (!file.type.startsWith('image/') || file.size > 5 * 1024 * 1024) {
      setError('Use a JPG, PNG or WebP photo smaller than 5 MB.'); return;
    }
    const image = await fileAsDataUrl(file);
    setForm(current => ({ ...current, face_image: image }));
  };
  const downloadTemplate = () => {
    const rows = [
      ['admission_number', 'student_name', 'roll_number', 'phone', 'email', 'parent_name', 'parent_phone'],
      ['ADM-001', 'Sample Student', '1', '9000000001', 'student@example.com', 'Sample Parent', '9000000101'],
    ];
    const csv = rows.map(row => row.map(value => `"${String(value).replaceAll('"', '""')}"`).join(',')).join('\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    const link = document.createElement('a'); link.href = url; link.download = 'branch_student_import_template.csv'; link.click(); URL.revokeObjectURL(url);
  };
  const importStudents = async event => {
    event.preventDefault();
    if (!classId || !importFile) { setError('Select a target class and import file.'); return; }
    if (importFile.size > 10 * 1024 * 1024) { setError('Import files must be 10 MB or smaller.'); return; }
    setImporting(true); setError('');
    try {
      const payload = new FormData(); payload.append('file', importFile); payload.append('class_id', classId);
      const response = await axios.post(`${API_URL}/bulk-registration/upload`, payload, { headers: { 'Content-Type': 'multipart/form-data' } });
      setShowImport(false); setImportFile(null);
      setMessage(response.data?.message || 'Student import completed.');
      if (response.data?.errors?.length) {
        setError(`${response.data.skipped || response.data.errors.length} row(s) were skipped. ${response.data.errors[0]}`);
      }
      await loadStudents(classId);
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not import students.');
    } finally { setImporting(false); }
  };

  return <div className="space-y-6">
    <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between"><div><h1 className="text-2xl font-bold text-slate-800">{isInstitutionAdmin ? 'Students' : 'Branch Students'}</h1><p className="mt-1 text-sm text-slate-500">{isInstitutionAdmin ? 'Manage student records and transfer students between configured academic classes.' : 'Add, edit and transfer students only within your assigned branch.'}</p></div><div className="flex gap-2"><button onClick={() => { setShowImport(true); setError(''); setMessage(''); }} className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 font-semibold text-slate-700"><Upload size={17} />Bulk Import</button><button onClick={openAdd} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white"><Plus size={17} />Add Student</button></div></div>
    {message && <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-700">{message}</div>}
    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
    <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm"><div className="grid grid-cols-1 gap-3 md:grid-cols-2"><SearchableSelect value={classId} onChange={event => setClassId(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All assigned classes</option>{classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect><label className="relative"><Search size={17} className="absolute left-3 top-3 text-slate-400" /><input value={search} onChange={event => { setSearch(event.target.value); setPage(1); }} placeholder="Search student, admission or roll number" className="w-full rounded-lg border border-slate-300 py-2.5 pl-10 pr-3" /></label></div></section>
    <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm"><div className="flex items-center justify-between border-b border-slate-200 p-4"><div className="flex items-center gap-2 font-semibold text-slate-800"><Users size={18} className="text-violet-600" />Students</div><span className="text-sm text-slate-500">{filtered.length} records</span></div>{loading ? <div className="flex justify-center py-16 text-slate-500"><Loader2 className="mr-2 animate-spin" />Loading students…</div> : !visible.length ? <div className="py-16 text-center text-sm text-slate-500">No students found in this scope.</div> : <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-slate-50 text-left text-slate-500"><tr><th className="px-4 py-3">Student</th><th className="px-4 py-3">Admission No.</th><th className="px-4 py-3">Roll No.</th><th className="px-4 py-3">Class</th><th className="px-4 py-3">Face</th><th className="px-4 py-3 text-right">Actions</th></tr></thead><tbody>{visible.map(student => { const face = student.image_url || student.face_image; return <tr key={student.id} className="border-t border-slate-100"><td className="px-4 py-3"><div className="font-medium text-slate-800">{student.name}</div><div className="text-xs text-slate-500">{student.phone || student.custom_data?.email || 'No contact'}</div></td><td className="px-4 py-3 text-slate-600">{student.custom_data?.student_id || student.custom_data?.admission_number || '—'}</td><td className="px-4 py-3 text-slate-600">{student.custom_data?.roll_number || '—'}</td><td className="px-4 py-3 text-slate-600">{[student.custom_data?.branch, student.custom_data?.class_year ? `Year ${student.custom_data.class_year}` : '', student.custom_data?.division].filter(Boolean).join(' · ') || '—'}</td><td className="px-4 py-3">{face ? <div className="flex items-center gap-2"><img src={face} alt={`${student.name} face`} loading="lazy" className="h-10 w-10 rounded-full border border-slate-200 object-cover" /><span className="text-xs font-semibold text-emerald-700">Registered</span></div> : <span className="rounded-full bg-amber-100 px-2.5 py-1 text-xs font-semibold text-amber-700">Pending</span>}</td><td className="px-4 py-3"><div className="flex justify-end gap-2"><button type="button" onClick={() => openEdit(student)} className="rounded-lg border border-slate-300 p-2 text-slate-600 hover:bg-slate-50" aria-label={`Edit ${student.name}`} title="Edit student"><Pencil size={16} /></button><button type="button" disabled={saving} onClick={() => deleteStudent(student)} className="rounded-lg border border-rose-200 p-2 text-rose-600 hover:bg-rose-50 disabled:opacity-50" aria-label={`Delete ${student.name}`} title="Delete student"><Trash2 size={16} /></button></div></td></tr>; })}</tbody></table></div>}<div className="flex items-center justify-between border-t border-slate-200 p-4 text-sm"><span className="text-slate-500">Page {page} of {totalPages}</span><div className="flex gap-2"><button disabled={page <= 1} onClick={() => setPage(current => current - 1)} className="rounded-lg border px-3 py-1.5 disabled:opacity-40">Previous</button><button disabled={page >= totalPages} onClick={() => setPage(current => current + 1)} className="rounded-lg border px-3 py-1.5 disabled:opacity-40">Next</button></div></div></section>
    {showAdd && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><form onSubmit={submitStudent} className="max-h-[92vh] w-full max-w-xl overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl"><div className="mb-5 flex items-center justify-between"><div><h2 className="text-xl font-bold text-slate-800">{editingId ? 'Edit Student' : 'Add Student'}</h2><p className="text-sm text-slate-500">Changing the academic class creates a dated transfer and preserves the previous enrollment.</p></div><button type="button" aria-label="Close student form" onClick={() => { setShowAdd(false); setEditingId(null); }}><X /></button></div>{error && <div className="mb-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}<div className="grid grid-cols-1 gap-4 sm:grid-cols-2"><label className="sm:col-span-2 text-sm font-medium text-slate-700">Academic class<SearchableSelect required value={form.class_id} onChange={event => setForm(current => ({ ...current, class_id: event.target.value }))} className="mt-1 w-full rounded-lg border px-3 py-2.5"><option value="">Select session, branch, year, semester and division</option>{classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect></label><label className="text-sm font-medium text-slate-700">Student name<input required value={form.name} onChange={event => setForm(current => ({ ...current, name: event.target.value }))} placeholder="Enter full name" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Admission number<input required value={form.admission_number} onChange={event => setForm(current => ({ ...current, admission_number: event.target.value }))} placeholder="Enter admission number" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Roll number<input value={form.roll_number} onChange={event => setForm(current => ({ ...current, roll_number: event.target.value }))} placeholder="Enter roll number" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Phone number<input value={form.phone} onChange={event => setForm(current => ({ ...current, phone: event.target.value }))} placeholder="Enter phone number" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="sm:col-span-2 text-sm font-medium text-slate-700">Student email<input type="email" value={form.email} onChange={event => setForm(current => ({ ...current, email: event.target.value }))} placeholder="Enter student email" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label>{editingId && form.original_class_id && String(form.class_id) !== String(form.original_class_id) && <div className="sm:col-span-2 grid grid-cols-1 gap-4 rounded-xl border border-amber-200 bg-amber-50 p-4 sm:grid-cols-2"><div className="sm:col-span-2"><h3 className="font-semibold text-amber-900">Academic transfer details</h3><p className="text-xs text-amber-700">The current enrollment will close on the day before this effective date.</p></div><label className="text-sm font-medium text-slate-700">Effective date<input required type="date" value={form.effective_from} onChange={event => setForm(current => ({ ...current, effective_from: event.target.value }))} className="mt-1 w-full rounded-lg border bg-white px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Reason for transfer<input required minLength={5} maxLength={255} value={form.change_reason} onChange={event => setForm(current => ({ ...current, change_reason: event.target.value }))} placeholder="Example: approved branch change" className="mt-1 w-full rounded-lg border bg-white px-3 py-2.5" /></label></div>}<label className="sm:col-span-2 rounded-lg border border-dashed p-3 text-sm font-medium text-slate-700">{editingId ? 'Replace face photo (optional)' : 'Student face photo (optional)'}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={selectPhoto} className="mt-2 block w-full text-xs font-normal" /></label></div><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => { setShowAdd(false); setEditingId(null); }} className="rounded-lg border px-4 py-2">Cancel</button><button disabled={saving} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{saving && <Loader2 size={16} className="animate-spin" />}{editingId ? 'Save Changes' : 'Add Student'}</button></div></form></div>}
    {showImport && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><form onSubmit={importStudents} className="w-full max-w-lg rounded-2xl bg-white p-6 shadow-2xl"><div className="mb-5 flex items-center justify-between"><div><h2 className="text-xl font-bold text-slate-800">Bulk Import Students</h2><p className="text-sm text-slate-500">Every row will be assigned to the selected class.</p></div><button type="button" onClick={() => setShowImport(false)}><X /></button></div>{error && <div className="mb-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}<SearchableSelect required value={classId} onChange={event => setClassId(event.target.value)} className="mb-3 w-full rounded-lg border px-3 py-2.5"><option value="">Select target class</option>{classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect><input required type="file" accept=".csv,.xls,.xlsx" onChange={event => setImportFile(event.target.files?.[0] || null)} className="w-full rounded-lg border p-3 text-sm" /><button type="button" onClick={downloadTemplate} className="mt-3 flex w-full items-center justify-center gap-2 rounded-lg border px-4 py-2 text-sm font-semibold text-slate-700"><Download size={16} />Download CSV Template</button><p className="mt-3 text-xs text-slate-500">No row limit. Maximum file size is 10 MB. Admission number and student name are required.</p><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => setShowImport(false)} className="rounded-lg border px-4 py-2">Cancel</button><button disabled={importing} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{importing && <Loader2 size={16} className="animate-spin" />}Import Students</button></div></form></div>}
  </div>;
};

export default BranchStudents;
