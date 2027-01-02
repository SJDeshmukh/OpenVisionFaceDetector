import SearchableSelect from "../components/SearchableSelect";
import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { Archive, Download, History, Loader2, Pencil, Plus, Search, Trash2, Type, Upload, Users, X } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import RegistrationFieldsManager from '../components/RegistrationFieldsManager';
import InternationalPhoneInput, { isValidInternationalPhone, toInternationalPhone } from '../components/InternationalPhoneInput';
import { useRealtimeRefresh } from '../hooks/useRealtimeRefresh';
import { useUploadBeforeUnload } from '../hooks/useUploadSessionGuard';

const today = () => new Date().toISOString().slice(0, 10);
const emptyForm = { name: '', admission_number: '', phone: '', parent_name: '', parent_phone: '', email: '', roll_number: '', class_id: '', original_class_id: '', effective_from: '', change_reason: '', face_image: '' };
const PAGE_SIZE = 20;

const fileAsDataUrl = file => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result);
  reader.onerror = reject;
  reader.readAsDataURL(file);
});

const classLabel = item => item.label || [item.session_code, item.program_code || item.branch, `Year ${item.year_of_study || item.class_year}`, item.semester ? `Semester ${item.semester}` : '', item.division ? `Division ${item.division}` : ''].filter(Boolean).join(' · ');
const scopeOrder = ['session', 'program', 'year', 'semester', 'division'];
const emptyScopeFilters = { session: '', program: '', year: '', semester: '', division: '' };
const scopeValue = (item, key) => ({
  session: item.session_code || item.academic_session_id || '',
  program: item.program_code || item.branch || item.program_id || '',
  year: item.year_of_study || item.class_year || '',
  semester: item.semester == null ? '' : item.semester,
  division: item.division || '',
}[key]);
const uniqueSorted = values => [...new Set(values.filter(value => value !== '' && value != null).map(String))]
  .sort((left, right) => left.localeCompare(right, undefined, { numeric: true }));
const safeCachedValue = value => (['string', 'number'].includes(typeof value) ? String(value) : '');
const safeStatusFilter = value => (
  ['active', 'left_college', 'graduated', 'suspended', 'all'].includes(String(value))
    ? String(value)
    : 'active'
);
const studentStatusLabel = status => ({
  graduated: 'Program completed',
  left_college: 'Archived / left college',
}[String(status || '').toLowerCase()] || String(status || 'active').replaceAll('_', ' '));
const parentNameFor = student => student.custom_data?.parent_name
  || student.custom_data?.guardian_name
  || student.linked_parent_name
  || '';
const parentPhoneFor = student => student.custom_data?.parent_phone
  || student.custom_data?.guardian_phone
  || student.custom_data?.parent_mobile
  || student.linked_parent_phone
  || '';
const readStudentFilterCache = key => {
  if (!key) return {};
  try {
    const cached = JSON.parse(localStorage.getItem(key) || '{}');
    return cached && typeof cached === 'object' && !Array.isArray(cached) ? cached : {};
  } catch {
    return {};
  }
};

const BranchStudents = () => {
  const { user } = useAuth();
  const isTuition = user?.vertical === 'tuition_bulk_attendance';
  const isInstitutionAdmin = ['vendor_admin', 'admin', 'owner'].includes(user?.role);
  const canManageStudents = isInstitutionAdmin || user?.role === 'year_admin';
  const parentPhoneRequired = user?.features?.includes('parent_alerts');
  const filterCacheKey = useMemo(() => {
    if (!user?.vendor_id || !user?.username) return '';
    return `tapinx:student-list-filters:v1:${encodeURIComponent(String(user.vendor_id))}:${encodeURIComponent(String(user.username).toLowerCase())}`;
  }, [user?.vendor_id, user?.username]);
  const cachedFilters = useMemo(() => readStudentFilterCache(filterCacheKey), [filterCacheKey]);
  const [classes, setClasses] = useState([]);
  const [students, setStudents] = useState([]);
  const [scopeFilters, setScopeFilters] = useState(() => ({
    ...emptyScopeFilters,
    ...Object.fromEntries(scopeOrder.map(key => [key, safeCachedValue(cachedFilters.scope?.[key])])),
  }));
  const [classId, setClassId] = useState(() => safeCachedValue(cachedFilters.class_id));
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState(() => safeStatusFilter(cachedFilters.status));
  const [filtersHydrated, setFiltersHydrated] = useState(Boolean(filterCacheKey));
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState(emptyForm);
  const [showAdd, setShowAdd] = useState(false);
  const [editingId, setEditingId] = useState(null);
  const [showImport, setShowImport] = useState(false);
  const [importFile, setImportFile] = useState(null);
  const [importing, setImporting] = useState(false);
  useUploadBeforeUnload(importing);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [historyData, setHistoryData] = useState(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [lifecycleAction, setLifecycleAction] = useState(null);
  const [lifecycleReason, setLifecycleReason] = useState('');
  const [deletionConfirmation, setDeletionConfirmation] = useState('');
  const [lifecycleDate, setLifecycleDate] = useState(today());
  const [correctionMode, setCorrectionMode] = useState(false);
  const [showFieldManager, setShowFieldManager] = useState(false);

  const loadStudents = useCallback(async () => {
    setLoading(true);
    try {
      const response = await axios.get(`${API_URL}/persons`, {
        params: { person_type: 'student', include_images: false, status: statusFilter, limit: 0 },
        headers: { 'Cache-Control': 'no-cache' },
      });
      setStudents(response.data?.persons || []);
      setError('');
    } catch (requestError) {
      setStudents([]);
      setError(requestError.response?.data?.error || 'Could not load branch students.');
    } finally { setLoading(false); }
  }, [statusFilter]);

  useEffect(() => {
    axios.get(`${API_URL}/classes?include_archived=1`).then(response => {
      const rows = response.data?.classes || [];
      setClasses(rows);
      if (rows.length === 1) {
        setClassId(current => current || String(rows[0].id));
        setForm(current => current.class_id ? current : { ...current, class_id: String(rows[0].id) });
      }
    }).catch(requestError => setError(requestError.response?.data?.error || 'Could not load assigned branch classes.'));
  }, []);

  useEffect(() => { setPage(1); loadStudents(); }, [loadStudents]);

  useRealtimeRefresh(() => {
    loadStudents();
  }, ['persons', 'students', 'academic', 'classes', 'student-imports']);

  useEffect(() => {
    if (!filterCacheKey) {
      setFiltersHydrated(false);
      return;
    }
    const cached = readStudentFilterCache(filterCacheKey);
    setScopeFilters({
      ...emptyScopeFilters,
      ...Object.fromEntries(scopeOrder.map(key => [key, safeCachedValue(cached.scope?.[key])])),
    });
    setClassId(safeCachedValue(cached.class_id));
    setStatusFilter(safeStatusFilter(cached.status));
    setFiltersHydrated(true);
  }, [filterCacheKey]);

  useEffect(() => {
    if (!filterCacheKey || !filtersHydrated) return;
    try {
      localStorage.setItem(filterCacheKey, JSON.stringify({
        scope: scopeFilters,
        class_id: classId,
        status: statusFilter,
      }));
    } catch { /* Browser storage may be unavailable. */ }
  }, [classId, filterCacheKey, filtersHydrated, scopeFilters, statusFilter]);

  useEffect(() => {
    if (!classes.length) return;
    setScopeFilters(current => {
      const next = { ...current };
      let changed = false;
      scopeOrder.forEach((key, index) => {
        if (!next[key]) return;
        const allowed = uniqueSorted(classes.filter(item => (
          scopeOrder.slice(0, index).every(previous => (
            !next[previous] || String(scopeValue(item, previous)) === next[previous]
          ))
        )).map(item => scopeValue(item, key)));
        if (!allowed.includes(next[key])) {
          next[key] = '';
          scopeOrder.slice(index + 1).forEach(child => { next[child] = ''; });
          changed = true;
        }
      });
      return changed ? next : current;
    });
  }, [classes]);

  const scopeOptions = key => uniqueSorted(classes.filter(item => (
    scopeOrder.slice(0, scopeOrder.indexOf(key)).every(previous => (
      !scopeFilters[previous] || String(scopeValue(item, previous)) === scopeFilters[previous]
    ))
  )).map(item => scopeValue(item, key)));

  const matchingClasses = useMemo(() => classes.filter(item => scopeOrder.every(key => (
    !scopeFilters[key] || String(scopeValue(item, key)) === scopeFilters[key]
  ))), [classes, scopeFilters]);

  useEffect(() => {
    if (classId && !matchingClasses.some(item => String(item.id) === String(classId))) {
      setClassId('');
    } else if (!classId && matchingClasses.length === 1) {
      setClassId(String(matchingClasses[0].id));
    }
  }, [classId, matchingClasses]);

  const changeScopeFilter = (key, value) => {
    setScopeFilters(current => {
      const next = { ...current, [key]: value };
      scopeOrder.slice(scopeOrder.indexOf(key) + 1).forEach(child => { next[child] = ''; });
      return next;
    });
    setClassId('');
    setPage(1);
  };

  const resetFilters = () => {
    setScopeFilters(emptyScopeFilters);
    setClassId('');
    setStatusFilter('active');
    setSearch('');
    setPage(1);
  };

  const scopeIsFiltered = Boolean(classId || scopeOrder.some(key => scopeFilters[key]));
  const matchingClassIds = useMemo(
    () => new Set((classId ? classes.filter(item => String(item.id) === String(classId)) : matchingClasses).map(item => String(item.id))),
    [classId, classes, matchingClasses],
  );

  const filtered = useMemo(() => students.filter(student => {
    const text = `${student.name || ''} ${student.display_id || ''} ${student.custom_data?.student_id || ''} ${student.custom_data?.roll_number || ''}`.toLowerCase();
    if (!text.includes(search.trim().toLowerCase())) return false;
    if (!scopeIsFiltered) return true;
    const custom = student.custom_data || {};
    const studentClassId = String(custom.class_id || '');
    if (studentClassId) return matchingClassIds.has(studentClassId);
    return (classId ? classes.filter(item => String(item.id) === String(classId)) : matchingClasses).some(item => (
      String(item.class_year || item.year_of_study || '') === String(custom.class_year || '')
      && String(item.division || '') === String(custom.division || '')
      && String(item.branch || item.program_code || '') === String(custom.branch || '')
    ));
  }), [classId, classes, matchingClassIds, matchingClasses, scopeIsFiltered, search, students]);
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const visible = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

  const openAdd = () => {
    if (!canManageStudents) return;
    setCorrectionMode(false);
    setEditingId(null);
    setForm({ ...emptyForm, class_id: classId || (matchingClasses.length === 1 ? String(matchingClasses[0].id) : '') });
    setMessage(''); setError(''); setShowAdd(true);
  };
  const openEdit = student => {
    if (!canManageStudents) return;
    setCorrectionMode(false);
    const custom = student.custom_data || {};
    setEditingId(student.id);
    setForm({
      ...emptyForm,
      name: student.name || '',
      admission_number: custom.student_id || custom.admission_number || '',
      phone: student.phone || custom.phone || '',
      parent_name: custom.parent_name || custom.guardian_name || '',
      parent_phone: custom.parent_phone || custom.guardian_phone || custom.parent_mobile || '',
      email: custom.email || '',
      roll_number: custom.roll_number || '',
      class_id: String(custom.class_id || classId || ''),
      original_class_id: String(custom.class_id || classId || ''),
      effective_from: today(),
      change_reason: '',
    });
    setMessage(''); setError(''); setShowAdd(true);
  };
  const openCorrection = student => {
    if (!canManageStudents) return;
    openEdit(student);
    setCorrectionMode(true);
    setHistoryData(null);
  };
  const submitStudent = async event => {
    event.preventDefault();
    if (!form.class_id || !form.name.trim() || !form.admission_number.trim()) {
      setError('Class, student name and admission number are required.'); return;
    }
    if (!isValidInternationalPhone(form.phone) || !isValidInternationalPhone(form.parent_phone)) {
      setError('Enter student and parent mobile numbers with a valid country code.'); return;
    }
    if (parentPhoneRequired && !form.parent_phone) {
      setError('Parent / guardian WhatsApp number is required while Parent Alerts are enabled.'); return;
    }
    const selectedClass = classes.find(item => String(item.id) === String(form.class_id));
    if (!selectedClass) { setError('Select one of your assigned classes.'); return; }
    const isTransfer = Boolean(editingId && form.original_class_id && String(form.class_id) !== String(form.original_class_id));
    const isEnrollmentChange = isTransfer || correctionMode;
    if (isEnrollmentChange && (!form.effective_from || form.change_reason.trim().length < (correctionMode ? 10 : 5))) {
      setError(`Select the effective date and enter a ${correctionMode ? 'correction' : 'transfer'} reason of at least ${correctionMode ? 10 : 5} characters.`); return;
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
        parent_name: form.parent_name.trim(), parent_phone: toInternationalPhone(form.parent_phone),
      };
      await axios.post(`${API_URL}/sync/upload`, {
        person_id: editingId || undefined,
        name: form.name.trim(), phone: toInternationalPhone(form.phone), person_type: 'student',
        class_id: String(profileClass.id), class_year: profileClass.class_year,
        division: profileClass.division, branch: profileClass.branch,
        face_image: form.face_image || undefined, custom_data: JSON.stringify(customData),
      });
      if (isEnrollmentChange) {
        await axios.post(`${API_URL}/academic/enrollments/${correctionMode ? 'correct' : 'transfer'}`, {
          person_id: editingId,
          class_id: Number(selectedClass.id),
          roll_number: form.roll_number.trim(),
          effective_from: form.effective_from,
          change_reason: form.change_reason.trim(),
        });
      }
      setShowAdd(false); setEditingId(null); setCorrectionMode(false);
      setMessage(`${form.name.trim()} was ${correctionMode ? 'corrected' : isTransfer ? 'transferred' : editingId ? 'updated' : 'added'} in ${classLabel(selectedClass)}.`);
      if (classId !== String(selectedClass.id)) setClassId(String(selectedClass.id));
      await loadStudents();
    } catch (requestError) {
      setError(requestError.response?.data?.error || requestError.message || 'Could not save the student.');
    } finally { setSaving(false); }
  };
  const showHistory = async student => {
    setHistoryLoading(true); setError('');
    try {
      const response = await axios.get(`${API_URL}/academic/students/${student.id}/enrollment-history`);
      setHistoryData({ ...response.data, studentRecord: student });
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load enrollment history.');
    } finally { setHistoryLoading(false); }
  };
  const openLifecycleAction = (student, mode) => {
    if (!canManageStudents) return;
    setLifecycleAction({ student, mode }); setLifecycleReason(''); setDeletionConfirmation(''); setLifecycleDate(today()); setError('');
  };
  const submitLifecycleAction = async event => {
    event.preventDefault();
    if (!lifecycleAction) return;
    const { student, mode } = lifecycleAction;
    const minimum = mode === 'delete' ? 10 : 5;
    if (lifecycleReason.trim().length < minimum) {
      setError(`Enter a reason of at least ${minimum} characters.`); return;
    }
    setSaving(true); setError(''); setMessage('');
    try {
      if (mode === 'delete') {
        await axios.delete(`${API_URL}/sync/delete/id/${student.id}?permanent=true`, {
          data: { reason: lifecycleReason.trim(), confirmation: deletionConfirmation.trim() },
        });
        setMessage(`${student.name} was permanently deleted.`);
      } else {
        await axios.put(`${API_URL}/persons/${student.id}/status`, {
          status: 'left_college', effective_date: lifecycleDate, reason: lifecycleReason.trim(),
        });
        setMessage(`${student.name} was archived. Enrollment and attendance history were preserved.`);
      }
      setLifecycleAction(null);
      await loadStudents();
    } catch (requestError) {
      setError(requestError.response?.data?.error || `Could not ${mode === 'delete' ? 'delete' : 'archive'} the student.`);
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
      ['ADM-001', 'Sample Student', '1', '+919000000001', 'student@example.com', 'Sample Parent', '+919000000101'],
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
      await loadStudents();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not import students.');
    } finally { setImporting(false); }
  };

  return (
    <div className={`space-y-6 ${!canManageStudents ? '[&_tbody_td:last-child_button:not(:first-child)]:hidden' : ''}`}>
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-800">{isInstitutionAdmin ? 'Students' : 'Branch Students'}</h1>
          <p className="mt-1 text-sm text-slate-500">{canManageStudents ? 'Manage identities, dated enrollment history, transfers and archived students.' : 'Review students and enrollment history across all years in your assigned branch.'}</p>
        </div>
        {canManageStudents && <div className="flex flex-wrap gap-2">
          {isInstitutionAdmin && <button type="button" onClick={() => setShowFieldManager(true)} className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 font-semibold text-slate-700"><Type size={17} />Manage Import Fields</button>}
          <button onClick={() => { setShowImport(true); setError(''); setMessage(''); }} className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 font-semibold text-slate-700"><Upload size={17} />Bulk Import</button>
          <button onClick={openAdd} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white"><Plus size={17} />Add Student</button>
        </div>}
      </div>
      {message && <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-700">{message}</div>}
      {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
      {!canManageStudents && <div className="rounded-xl border border-blue-200 bg-blue-50 p-3 text-sm text-blue-800"><strong>Branch oversight:</strong> student creation, transfer, correction and archiving are handled by the assigned Year Admin.</div>}

      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2"><div><h2 className="text-sm font-bold text-slate-800">Student scope</h2><p className="mt-0.5 text-xs text-slate-500">Choose filters from left to right. Semester and division appear only when configured.</p></div><button type="button" onClick={resetFilters} className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-600 hover:bg-slate-50">Reset filters</button></div>
        {isTuition && <div className="mb-4 flex flex-wrap gap-2 border-b border-slate-100 pb-4" role="tablist" aria-label="Student lifecycle status">{[['active', 'Active'], ['graduated', 'Program Completed'], ['left_college', 'Archived'], ['all', 'All students']].map(([value, label]) => <button key={value} type="button" role="tab" aria-selected={statusFilter === value} onClick={() => { setStatusFilter(value); setPage(1); }} className={`rounded-full px-3 py-1.5 text-xs font-semibold ${statusFilter === value ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'}`}>{label}</button>)}</div>}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <label className="text-xs font-semibold text-slate-600">Academic session<SearchableSelect value={scopeFilters.session} onChange={event => changeScopeFilter('session', event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All configured sessions</option>{scopeOptions('session').map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>
          <label className="text-xs font-semibold text-slate-600">Branch / program<SearchableSelect value={scopeFilters.program} onChange={event => changeScopeFilter('program', event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All branches / programs</option>{scopeOptions('program').map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>
          <label className="text-xs font-semibold text-slate-600">Configured year<SearchableSelect value={scopeFilters.year} onChange={event => changeScopeFilter('year', event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All configured years</option>{scopeOptions('year').map(value => <option key={value} value={value}>Year {value}</option>)}</SearchableSelect></label>
          {scopeOptions('semester').length > 0 && <label className="text-xs font-semibold text-slate-600">Semester<SearchableSelect value={scopeFilters.semester} onChange={event => changeScopeFilter('semester', event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All semesters</option>{scopeOptions('semester').map(value => <option key={value} value={value}>Semester {value}</option>)}</SearchableSelect></label>}
          {scopeOptions('division').length > 0 && <label className="text-xs font-semibold text-slate-600">Division / section<SearchableSelect value={scopeFilters.division} onChange={event => changeScopeFilter('division', event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All divisions</option>{scopeOptions('division').map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>}
          <label className="text-xs font-semibold text-slate-600">Academic class<SearchableSelect value={classId} onChange={event => { setClassId(event.target.value); setPage(1); }} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All classes in selected scope</option>{matchingClasses.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect></label>
          <label className="text-xs font-semibold text-slate-600">Student status<SearchableSelect value={statusFilter} onChange={event => setStatusFilter(event.target.value)} className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="active">Active students</option><option value="left_college">Archived / left college</option><option value="graduated">Program Completed</option><option value="suspended">Suspended</option><option value="all">All statuses</option></SearchableSelect></label>
          <label className="text-xs font-semibold text-slate-600">Search<span className="relative mt-1 block"><Search size={17} className="absolute left-3 top-3 text-slate-400" /><input value={search} onChange={event => { setSearch(event.target.value); setPage(1); }} placeholder="Name, admission or roll number" className="w-full rounded-lg border border-slate-300 py-2.5 pl-10 pr-3 font-normal" /></span></label>
        </div>
      </section>

      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
        <div className="flex items-center justify-between border-b border-slate-200 p-4"><div className="flex items-center gap-2 font-semibold text-slate-800"><Users size={18} className="text-violet-600" />Students</div><span className="text-sm text-slate-500">{filtered.length} records</span></div>
        {loading ? <div className="flex justify-center py-16 text-slate-500"><Loader2 className="mr-2 animate-spin" />Loading students…</div> : !visible.length ? <div className="py-16 text-center text-sm text-slate-500">No students found in this scope.</div> : (
          <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-slate-50 text-left text-slate-500"><tr><th className="px-4 py-3">Student</th><th className="px-4 py-3">Parent / Guardian</th><th className="px-4 py-3">Admission No.</th><th className="px-4 py-3">Roll No.</th><th className="px-4 py-3">Class</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Face</th><th className="px-4 py-3 text-right">Actions</th></tr></thead><tbody>{visible.map(student => {
            const face = student.image_url || student.face_image;
            const active = (student.student_status || 'active') === 'active';
            return <tr key={student.id} className="border-t border-slate-100"><td className="px-4 py-3"><div className="font-medium text-slate-800">{student.name}</div><div className="text-xs text-slate-500">{student.phone || student.custom_data?.email || 'No contact'}</div></td><td className="min-w-48 px-4 py-3"><div className="font-medium text-slate-700">{parentNameFor(student) || 'Name not provided'}</div><div className="mt-0.5 text-xs text-slate-500">{parentPhoneFor(student) || 'Number not provided'}</div></td><td className="px-4 py-3 text-slate-600">{student.custom_data?.student_id || student.custom_data?.admission_number || '—'}</td><td className="px-4 py-3 text-slate-600">{student.custom_data?.roll_number || '—'}</td><td className="px-4 py-3 text-slate-600">{[student.custom_data?.branch, student.custom_data?.class_year ? `Year ${student.custom_data.class_year}` : '', student.custom_data?.semester ? `Semester ${student.custom_data.semester}` : '', student.custom_data?.division].filter(Boolean).join(' · ') || '—'}</td><td className="px-4 py-3"><span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${active ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>{studentStatusLabel(student.student_status)}</span></td><td className="px-4 py-3">{face ? <div className="flex items-center gap-2"><img src={face} alt={`${student.name} face`} loading="lazy" className="h-10 w-10 rounded-full border border-slate-200 object-cover" /><span className="text-xs font-semibold text-emerald-700">Registered</span></div> : <span className="rounded-full bg-amber-100 px-2.5 py-1 text-xs font-semibold text-amber-700">Pending</span>}</td><td className="px-4 py-3"><div className="flex justify-end gap-2"><button type="button" onClick={() => showHistory(student)} className="rounded-lg border border-violet-200 p-2 text-violet-600 hover:bg-violet-50" aria-label={`History for ${student.name}`} title="Enrollment history">{historyLoading ? <Loader2 size={16} className="animate-spin" /> : <History size={16} />}</button>{active && <button type="button" onClick={() => openEdit(student)} className="rounded-lg border border-slate-300 p-2 text-slate-600 hover:bg-slate-50" aria-label={`Edit ${student.name}`} title="Edit student"><Pencil size={16} /></button>}{active && <button type="button" disabled={saving} onClick={() => openLifecycleAction(student, 'archive')} className="rounded-lg border border-amber-200 p-2 text-amber-700 hover:bg-amber-50 disabled:opacity-50" aria-label={`Archive ${student.name}`} title="Archive student"><Archive size={16} /></button>}{isInstitutionAdmin && <button type="button" disabled={saving} onClick={() => openLifecycleAction(student, 'delete')} className="rounded-lg border border-rose-200 p-2 text-rose-600 hover:bg-rose-50 disabled:opacity-50" aria-label={`Permanently delete ${student.name}`} title="Permanently delete student and all linked records"><Trash2 size={16} /></button>}</div></td></tr>;
          })}</tbody></table></div>
        )}
        <div className="flex items-center justify-between border-t border-slate-200 p-4 text-sm"><span className="text-slate-500">Page {page} of {totalPages}</span><div className="flex gap-2"><button disabled={page <= 1} onClick={() => setPage(current => current - 1)} className="rounded-lg border px-3 py-1.5 disabled:opacity-40">Previous</button><button disabled={page >= totalPages} onClick={() => setPage(current => current + 1)} className="rounded-lg border px-3 py-1.5 disabled:opacity-40">Next</button></div></div>
      </section>

      {showAdd && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><form onSubmit={submitStudent} className="max-h-[92vh] w-full max-w-xl overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl"><div className="mb-5 flex items-center justify-between"><div><h2 className="text-xl font-bold text-slate-800">{correctionMode ? 'Correct Enrollment' : editingId ? 'Edit Student' : 'Add Student'}</h2><p className="text-sm text-slate-500">Transfers and corrections create dated history instead of replacing old records.</p></div><button type="button" aria-label="Close student form" onClick={() => { setShowAdd(false); setEditingId(null); setCorrectionMode(false); }}><X /></button></div>{error && <div className="mb-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}<div className="grid grid-cols-1 gap-4 sm:grid-cols-2"><label className="sm:col-span-2 text-sm font-medium text-slate-700">Academic class<SearchableSelect required value={form.class_id} onChange={event => setForm(current => ({ ...current, class_id: event.target.value }))} className="mt-1 w-full rounded-lg border px-3 py-2.5"><option value="">Select session, branch, year, semester and division</option>{classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect></label><label className="text-sm font-medium text-slate-700">Student name<input required value={form.name} onChange={event => setForm(current => ({ ...current, name: event.target.value }))} placeholder="Enter full name" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Admission number<input required value={form.admission_number} onChange={event => setForm(current => ({ ...current, admission_number: event.target.value }))} placeholder="Enter admission number" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Roll number<input value={form.roll_number} onChange={event => setForm(current => ({ ...current, roll_number: event.target.value }))} placeholder="Enter roll number" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Student mobile number<InternationalPhoneInput value={form.phone} onChange={phone => setForm(current => ({ ...current, phone }))} className="mt-1" /></label><label className="sm:col-span-2 text-sm font-medium text-slate-700">Student email<input type="email" value={form.email} onChange={event => setForm(current => ({ ...current, email: event.target.value }))} placeholder="Enter student email" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><div className="sm:col-span-2 grid grid-cols-1 gap-4 rounded-xl border border-violet-100 bg-violet-50/40 p-4 sm:grid-cols-2"><div className="sm:col-span-2"><h3 className="font-semibold text-slate-800">Parent / guardian contact</h3><p className="text-xs text-slate-500">Used for attendance WhatsApp notifications and parent access.</p></div><label className="text-sm font-medium text-slate-700">Parent / guardian name<input value={form.parent_name} onChange={event => setForm(current => ({ ...current, parent_name: event.target.value }))} placeholder="Enter full name" className="mt-1 w-full rounded-lg border bg-white px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">WhatsApp mobile number{parentPhoneRequired && <span className="text-rose-500"> *</span>}<InternationalPhoneInput required={parentPhoneRequired} value={form.parent_phone} onChange={parent_phone => setForm(current => ({ ...current, parent_phone }))} className="mt-1" /></label></div>{editingId && (correctionMode || (form.original_class_id && String(form.class_id) !== String(form.original_class_id))) && <div className="sm:col-span-2 grid grid-cols-1 gap-4 rounded-xl border border-amber-200 bg-amber-50 p-4 sm:grid-cols-2"><div className="sm:col-span-2"><h3 className="font-semibold text-amber-900">{correctionMode ? 'Enrollment correction details' : 'Academic transfer details'}</h3><p className="text-xs text-amber-700">The existing record remains visible in the student history.</p></div><label className="text-sm font-medium text-slate-700">Effective date<input required type="date" value={form.effective_from} onChange={event => setForm(current => ({ ...current, effective_from: event.target.value }))} className="mt-1 w-full rounded-lg border bg-white px-3 py-2.5" /></label><label className="text-sm font-medium text-slate-700">Reason<input required minLength={correctionMode ? 10 : 5} maxLength={255} value={form.change_reason} onChange={event => setForm(current => ({ ...current, change_reason: event.target.value }))} placeholder={correctionMode ? 'Explain what was incorrect' : 'Example: approved branch change'} className="mt-1 w-full rounded-lg border bg-white px-3 py-2.5" /></label></div>}<label className="sm:col-span-2 rounded-lg border border-dashed p-3 text-sm font-medium text-slate-700">{editingId ? 'Replace face photo (optional)' : 'Student face photo (optional)'}<input type="file" accept="image/jpeg,image/png,image/webp" onChange={selectPhoto} className="mt-2 block w-full text-xs font-normal" /></label></div><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => { setShowAdd(false); setEditingId(null); setCorrectionMode(false); }} className="rounded-lg border px-4 py-2">Cancel</button><button disabled={saving} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{saving && <Loader2 size={16} className="animate-spin" />}{correctionMode ? 'Save Correction' : editingId ? 'Save Changes' : 'Add Student'}</button></div></form></div>}

      {historyData && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><div className="max-h-[92vh] w-full max-w-4xl overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl"><div className="mb-5 flex items-start justify-between"><div><h2 className="text-xl font-bold text-slate-800">Enrollment History · {historyData.student?.name}</h2><p className="text-sm text-slate-500">Previous records are immutable; corrections create a new active record.</p></div><button type="button" aria-label="Close history" onClick={() => setHistoryData(null)}><X /></button></div><div className="space-y-3">{(historyData.enrollments || []).map(item => <article key={item.id} className="rounded-xl border border-slate-200 p-4"><div className="flex flex-wrap items-center justify-between gap-2"><div className="font-semibold text-slate-800">{item.session_code} · {item.program_code} · Year {item.year_of_study}{item.semester ? ` · Semester ${item.semester}` : ''}{item.division ? ` · Division ${item.division}` : ''}</div><span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${item.status === 'ACTIVE' ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>{studentStatusLabel(item.status)}</span></div><div className="mt-2 grid gap-2 text-sm text-slate-600 sm:grid-cols-3"><span>From: {String(item.effective_from || '—').slice(0, 10)}</span><span>To: {item.effective_to ? String(item.effective_to).slice(0, 10) : 'Current'}</span><span>Changed by: {item.created_by || 'System'}</span></div><p className="mt-2 text-sm text-slate-500">{item.change_reason || 'No reason recorded'}</p></article>)}{!(historyData.enrollments || []).length && <div className="rounded-xl border border-dashed p-8 text-center text-sm text-slate-500">No enrollment history is available.</div>}</div><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => setHistoryData(null)} className="rounded-lg border px-4 py-2">Close</button>{(historyData.enrollments || []).some(item => item.status === 'ACTIVE') && <button type="button" onClick={() => openCorrection(historyData.studentRecord)} className="rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white">Correct Active Enrollment</button>}</div></div></div>}

      {lifecycleAction && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><form onSubmit={submitLifecycleAction} className="w-full max-w-lg rounded-2xl bg-white p-6 shadow-2xl"><div className="mb-5 flex items-start justify-between"><div><h2 className="text-xl font-bold text-slate-800">{lifecycleAction.mode === 'delete' ? 'Permanently Delete Student' : 'Archive Student'}</h2><p className="text-sm text-slate-500">{lifecycleAction.mode === 'delete' ? 'This permanently removes the profile, login, enrollment, attendance, face data, parent links and notifications. It cannot be undone.' : 'Login access will stop, while enrollment and attendance history remain available.'}</p></div><button type="button" aria-label="Close action" onClick={() => setLifecycleAction(null)}><X /></button></div>{error && <div className="mb-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}{lifecycleAction.mode !== 'delete' && <label className="block text-sm font-medium text-slate-700">Effective date<input required type="date" value={lifecycleDate} onChange={event => setLifecycleDate(event.target.value)} className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label>}{lifecycleAction.mode === 'delete' && <label className="block text-sm font-medium text-slate-700">Type {lifecycleAction.student.custom_data?.student_id || lifecycleAction.student.custom_data?.admission_number || lifecycleAction.student.name} to confirm<input required autoComplete="off" value={deletionConfirmation} onChange={event => setDeletionConfirmation(event.target.value)} className="mt-1 w-full rounded-lg border border-rose-300 px-3 py-2.5" /></label>}<label className="mt-4 block text-sm font-medium text-slate-700">Reason<textarea required minLength={lifecycleAction.mode === 'delete' ? 10 : 5} maxLength={255} rows={3} value={lifecycleReason} onChange={event => setLifecycleReason(event.target.value)} placeholder="Record the approved reason" className="mt-1 w-full rounded-lg border px-3 py-2.5" /></label><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => setLifecycleAction(null)} className="rounded-lg border px-4 py-2">Cancel</button><button disabled={saving} className={`flex items-center gap-2 rounded-lg px-4 py-2 font-semibold text-white disabled:opacity-50 ${lifecycleAction.mode === 'delete' ? 'bg-rose-600' : 'bg-amber-600'}`}>{saving && <Loader2 size={16} className="animate-spin" />}{lifecycleAction.mode === 'delete' ? 'Delete Permanently' : 'Archive Student'}</button></div></form></div>}

      {showImport && <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/55 p-4"><form onSubmit={importStudents} className="w-full max-w-lg rounded-2xl bg-white p-6 shadow-2xl"><div className="mb-5 flex items-center justify-between"><div><h2 className="text-xl font-bold text-slate-800">Bulk Import Students</h2><p className="text-sm text-slate-500">Every row will be assigned to the selected class.</p></div><button type="button" onClick={() => setShowImport(false)}><X /></button></div>{error && <div className="mb-4 rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}<label className="block text-sm font-medium text-slate-700">Target class<SearchableSelect required value={classId} onChange={event => setClassId(event.target.value)} className="mt-1 w-full rounded-lg border px-3 py-2.5"><option value="">Select target class</option>{classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect></label><label className="mt-3 block text-sm font-medium text-slate-700">Import file<input required type="file" accept=".csv,.xls,.xlsx" onChange={event => setImportFile(event.target.files?.[0] || null)} className="mt-1 w-full rounded-lg border p-3 text-sm" /></label><button type="button" onClick={downloadTemplate} className="mt-3 flex w-full items-center justify-center gap-2 rounded-lg border px-4 py-2 text-sm font-semibold text-slate-700"><Download size={16} />Download CSV Template</button><p className="mt-3 text-xs text-slate-500">No row limit. Maximum file size is 10 MB. Admission number and student name are required.</p><div className="mt-5 flex justify-end gap-2"><button type="button" onClick={() => setShowImport(false)} className="rounded-lg border px-4 py-2">Cancel</button><button disabled={importing} className="flex items-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{importing && <Loader2 size={16} className="animate-spin" />}Import Students</button></div></form></div>}
      <RegistrationFieldsManager open={showFieldManager} vendorId={user?.vendor_id} onClose={() => setShowFieldManager(false)} onSaved={() => setMessage('Student import fields were updated.')} />
    </div>
  );
};

export default BranchStudents;
