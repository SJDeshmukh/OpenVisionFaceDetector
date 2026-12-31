import SearchableSelect from "../components/SearchableSelect";
import TuitionPromotionPanel from "../components/TuitionPromotionPanel";
import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { useAuth } from '../context/AuthContext';
import { API_URL } from '../config';
import { Plus, Trash2, Save, BookOpen, X, Search, ChevronDown, GraduationCap, Pencil, Loader2 } from 'lucide-react';
import { getBusinessTerminology } from '../lib/businessTerminology';
import { confirmDialog } from '../lib/dialogService';
import { useRealtimeRefresh } from '../hooks/useRealtimeRefresh';

const Classes = ({ embedded = false, lifecycleOnly = false, branchSetup = false, onConfigurationChanged }) => {
  const { user } = useAuth();
  const canManageClasses = !branchSetup || user?.role === 'year_admin';
  const terminology = getBusinessTerminology(user?.vertical);
  const isTuition = user?.vertical === 'tuition_bulk_attendance';
  const groupFields = terminology.groupFields || {
    primary: 'Department',
    secondary: 'Team',
    tertiary: 'Location / Branch',
    labelPlaceholder: 'Department label (e.g., Engineering)',
  };
  const [items, setItems] = useState([]);
  const [form, setForm] = useState({ class_year: '', division: '', branch: '', label: '', academic_session_id: '', program_id: '', year_of_study: '', semester: '' });
  const [loading, setLoading] = useState(false);
  const [managingClass, setManagingClass] = useState(null);
  const [masterSubjects, setMasterSubjects] = useState([]);
  const [facultyLogins, setFacultyLogins] = useState([]);
  const [showMasterPanel, setShowMasterPanel] = useState(false);
  const [masterForm, setMasterForm] = useState({ class_year: '', branch: '', subject_name: '' });
  const [editingMasterId, setEditingMasterId] = useState(null);
  const [academicConfig, setAcademicConfig] = useState({ sessions: [], programs: [] });
  const [branchScopes, setBranchScopes] = useState([]);
  const [yearScopes, setYearScopes] = useState([]);
  const [sessionForm, setSessionForm] = useState({ code: '', name: '', start_date: '', end_date: '', status: 'PLANNED', copy_from_session_id: '' });
  const [sessionNotice, setSessionNotice] = useState('');
  const [editingSessionId, setEditingSessionId] = useState(null);
  const [programForm, setProgramForm] = useState({ code: '', name: '', duration_years: 3, structure: 'SEMESTER', semesters_per_year: 2 });
  const [editingProgramId, setEditingProgramId] = useState(null);
  const [showAcademicSetup, setShowAcademicSetup] = useState(Boolean(embedded));
  const [listSessionFilter, setListSessionFilter] = useState('');
  const [listProgramFilter, setListProgramFilter] = useState('');
  const [showTuitionPromotionModal, setShowTuitionPromotionModal] = useState(false);

  const notifyConfigurationChanged = () => {
    if (typeof onConfigurationChanged === 'function') onConfigurationChanged();
  };

  const authConfig = user?.token ? { headers: { Authorization: `Bearer ${user.token}` } } : {};

  const fetchItems = async () => {
    setLoading(true);
    try {
      const includeArchived = terminology.academic && user?.role !== 'faculty';
      const res = await axios.get(
        `${API_URL}/classes${includeArchived ? '?include_archived=1' : ''}`,
        authConfig,
      );
      setItems(res.data?.classes || []);
    } catch (e) {
      alert(e.response?.data?.error || e.message || `Error loading ${terminology.groups.toLowerCase()}`);
    } finally {
      setLoading(false);
    }
  };

  const fetchMasterSubjects = async () => {
    try {
      const res = await axios.get(`${API_URL}/subject-master`, authConfig);
      setMasterSubjects(res.data?.subjects || []);
    } catch (e) {
      console.error('Error fetching master subjects', e);
    }
  };

  const fetchFaculty = async () => {
    try {
      const res = await axios.get(`${API_URL}/bulk-registration/faculty-logins`, authConfig);
      const emails = (res.data?.logins || [])
        .map(l => l.email || l.username)
        .filter(Boolean);
      setFacultyLogins(emails);
    } catch (e) {
      console.error('Error fetching faculty', e);
    }
  };

  const fetchAcademicConfig = async () => {
    if (!terminology.academic || user?.role === 'faculty') return;
    try {
      const res = await axios.get(`${API_URL}/academic/config`, authConfig);
      const sessions = res.data?.sessions || [];
      setAcademicConfig({ sessions, programs: res.data?.programs || [] });
      const recommendedSource = sessions.find(session => session.status === 'ACTIVE')
        || sessions.find(session => session.status === 'CLOSED');
      setSessionForm(current => editingSessionId || current.copy_from_session_id || !recommendedSource
        ? current
        : { ...current, copy_from_session_id: String(recommendedSource.id) });
    } catch (e) {
      console.error('Error fetching academic configuration', e);
    }
  };

  const fetchBranchScopes = async () => {
    if (!branchSetup) return;
    try {
      const res = await axios.get(`${API_URL}/academic/access`, authConfig);
      setBranchScopes(res.data?.branch_scopes || []);
      setYearScopes(res.data?.scopes || []);
    } catch (e) {
      console.error('Error fetching assigned branch scopes', e);
      setBranchScopes([]);
      setYearScopes([]);
    }
  };

  useRealtimeRefresh(() => {
    if (!user) return;
    if (!lifecycleOnly || terminology.academic) fetchItems();
    if (!lifecycleOnly && !branchSetup) {
      fetchMasterSubjects();
      fetchFaculty();
    }
    fetchAcademicConfig();
    fetchBranchScopes();
  }, ['classes', 'academic', 'subjects', 'faces']);

  useEffect(() => {
    if (!user) return;
    if (!lifecycleOnly || terminology.academic) fetchItems();
    if (!lifecycleOnly && !branchSetup) {
      fetchMasterSubjects();
      fetchFaculty();
    }
    fetchAcademicConfig();
    fetchBranchScopes();
  }, [user?.username, user?.vendor_id, user?.role, terminology.academic, lifecycleOnly, branchSetup]);

  useEffect(() => {
    if (!branchSetup || form.academic_session_id) return;
    const activeSessionIds = new Set(
      academicConfig.sessions.filter(session => session.status === 'ACTIVE').map(session => String(session.id)),
    );
    const assignedSessionIds = [...new Set(
      branchScopes
        .map(scope => String(scope.academic_session_id))
        .filter(sessionId => activeSessionIds.has(sessionId)),
    )];
    if (assignedSessionIds.length === 1) {
      setForm(current => ({ ...current, academic_session_id: assignedSessionIds[0] }));
    }
  }, [branchSetup, branchScopes, academicConfig.sessions, form.academic_session_id]);

  useEffect(() => {
    if (!branchSetup || !form.academic_session_id) return;
    const assignedProgramIds = [...new Set(
      branchScopes
        .filter(scope => String(scope.academic_session_id) === String(form.academic_session_id))
        .map(scope => String(scope.program_id)),
    )];
    if (assignedProgramIds.length === 1 && !form.program_id) {
      setForm(current => ({ ...current, program_id: assignedProgramIds[0] }));
    } else if (form.program_id && !assignedProgramIds.includes(String(form.program_id))) {
      setForm(current => ({ ...current, program_id: '', year_of_study: '', semester: '' }));
    }
  }, [branchSetup, branchScopes, form.academic_session_id, form.program_id]);

  useEffect(() => {
    if (!branchSetup || user?.role !== 'year_admin' || !form.academic_session_id || !form.program_id) return;
    const assignedYears = [...new Set(yearScopes
      .filter(scope => String(scope.academic_session_id) === String(form.academic_session_id)
        && String(scope.program_id) === String(form.program_id))
      .map(scope => String(scope.year_of_study)))];
    if (assignedYears.length === 1 && form.year_of_study !== assignedYears[0]) {
      setForm(current => ({ ...current, year_of_study: assignedYears[0], semester: '' }));
    }
  }, [branchSetup, user?.role, yearScopes, form.academic_session_id, form.program_id, form.year_of_study]);

  const createSession = async (e) => {
    e.preventDefault();
    setSessionNotice('');
    try {
      let response;
      if (editingSessionId) {
        response = await axios.patch(`${API_URL}/academic/sessions/${editingSessionId}`, sessionForm, authConfig);
      } else {
        response = await axios.post(`${API_URL}/academic/sessions`, {
          ...sessionForm,
          copy_previous_setup: Boolean(sessionForm.copy_from_session_id),
        }, authConfig);
      }
      setEditingSessionId(null);
      const reusableSource = academicConfig.sessions.find(session => session.status === 'ACTIVE')
        || academicConfig.sessions.find(session => session.status === 'CLOSED');
      setSessionForm({ code: '', name: '', start_date: '', end_date: '', status: 'PLANNED', copy_from_session_id: reusableSource ? String(reusableSource.id) : '' });
      if (!editingSessionId) {
        const copied = response?.data?.copied;
        setSessionNotice(copied
          ? `Session created. Copied ${copied.classes} classes, ${copied.subjects} subjects, ${copied.faculty_scope_assignments + copied.faculty_class_assignments} faculty assignments and ${copied.timetable_entries} timetable periods.`
          : 'Session created without copying previous configuration.');
      }
      await Promise.all([fetchAcademicConfig(), fetchItems()]);
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || `Failed to ${editingSessionId ? 'update' : 'create'} academic session`);
    }
  };

  const toDateInputValue = (val) => {
    if (!val) return '';
    const str = String(val).trim();
    if (/^\d{4}-\d{2}-\d{2}/.test(str)) return str.slice(0, 10);
    const parsed = new Date(str);
    if (Number.isNaN(parsed.getTime())) return '';
    const yyyy = parsed.getFullYear();
    const mm = String(parsed.getMonth() + 1).padStart(2, '0');
    const dd = String(parsed.getDate()).padStart(2, '0');
    return `${yyyy}-${mm}-${dd}`;
  };

  const startEditSession = (s) => {
    setEditingSessionId(s.id);
    setSessionForm({
      code: s.code || '',
      name: s.name || '',
      start_date: toDateInputValue(s.start_date),
      end_date: toDateInputValue(s.end_date),
      status: s.status || 'PLANNED',
      copy_from_session_id: '',
    });
  };

  const cancelEditSession = () => {
    setEditingSessionId(null);
    const reusableSource = academicConfig.sessions.find(session => session.status === 'ACTIVE')
      || academicConfig.sessions.find(session => session.status === 'CLOSED');
    setSessionForm({ code: '', name: '', start_date: '', end_date: '', status: 'PLANNED', copy_from_session_id: reusableSource ? String(reusableSource.id) : '' });
  };

  const deleteSession = async (sessionId) => {
    if (!(await confirmDialog(
      'Delete this planned academic session and its copied configuration? Sessions containing students, lectures, attendance or promotion queues remain protected.',
      { title: 'Delete academic session?', confirmLabel: 'Delete' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/academic/sessions/${sessionId}`, authConfig);
      if (editingSessionId === sessionId) cancelEditSession();
      await Promise.all([fetchAcademicConfig(), fetchItems()]);
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || 'Failed to delete academic session');
    }
  };

  const activateSession = async (sessionId) => {
    if (!(await confirmDialog(
      isTuition
        ? 'The current academic year will close. Eligible students will move to the next program year automatically, and final-year students will move to Program Completed.'
        : 'The currently active academic session will be closed.',
      { title: 'Activate this session?', confirmLabel: 'Activate' },
    ))) return;
    try {
      const response = await axios.patch(`${API_URL}/academic/sessions/${sessionId}`, { status: 'ACTIVE', auto_promote: isTuition }, authConfig);
      if (isTuition) {
        const results = response.data?.promotion_results || [];
        const promoted = results.filter(item => item.action === 'promote').length;
        const graduated = results.filter(item => item.action === 'graduate').length;
        setSessionNotice(`Academic year activated. ${promoted} student${promoted === 1 ? '' : 's'} promoted and ${graduated} marked Program Completed.`);
      }
      await Promise.all([fetchAcademicConfig(), fetchItems()]);
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || 'Failed to activate academic session');
    }
  };

  const createProgram = async (e) => {
    e.preventDefault();
    try {
      if (editingProgramId) {
        await axios.patch(`${API_URL}/academic/programs/${editingProgramId}`, programForm, authConfig);
      } else {
        await axios.post(`${API_URL}/academic/programs`, programForm, authConfig);
      }
      setEditingProgramId(null);
      setProgramForm({ code: '', name: '', duration_years: 3, structure: 'SEMESTER', semesters_per_year: 2 });
      await Promise.all([fetchAcademicConfig(), fetchItems()]);
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || `Failed to ${editingProgramId ? 'update' : 'create'} program`);
    }
  };

  const startEditProgram = (p) => {
    setEditingProgramId(p.id);
    setProgramForm({
      code: p.code || '',
      name: p.name || '',
      duration_years: Number(p.duration_years) || 3,
      structure: p.structure || 'SEMESTER',
      semesters_per_year: Number(p.semesters_per_year) || 2,
    });
  };

  const cancelEditProgram = () => {
    setEditingProgramId(null);
    setProgramForm({ code: '', name: '', duration_years: 3, structure: 'SEMESTER', semesters_per_year: 2 });
  };

  const deleteProgram = async (programId) => {
    if (!(await confirmDialog(
      'Delete this program? Programs already linked to classes or enrollments cannot be deleted.',
      { title: 'Delete program?', confirmLabel: 'Delete' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/academic/programs/${programId}`, authConfig);
      if (editingProgramId === programId) cancelEditProgram();
      await Promise.all([fetchAcademicConfig(), fetchItems()]);
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || 'Failed to delete program');
    }
  };

  const addMasterSubject = async (e) => {
    e.preventDefault();
    if (!masterForm.subject_name.trim()) return;
    try {
      if (editingMasterId) {
        await axios.put(`${API_URL}/subject-master/${editingMasterId}`, masterForm, authConfig);
      } else {
        await axios.post(`${API_URL}/subject-master`, masterForm, authConfig);
      }
      setEditingMasterId(null);
      setMasterForm({ class_year: '', branch: '', subject_name: '' });
      await fetchMasterSubjects();
    } catch (e) {
      alert(e.response?.data?.error || `Failed to ${editingMasterId ? 'update' : 'add'} master subject`);
    }
  };

  const startEditMasterSubject = (s) => {
    setEditingMasterId(s.id);
    setMasterForm({
      class_year: s.class_year || '',
      branch: s.branch || '',
      subject_name: s.subject_name || '',
    });
  };

  const cancelEditMasterSubject = () => {
    setEditingMasterId(null);
    setMasterForm({ class_year: '', branch: '', subject_name: '' });
  };

  const deleteMasterSubject = async (id) => {
    if (!(await confirmDialog(
      'This subject will be removed from the master subject list.',
      { title: 'Remove subject?', confirmLabel: 'Remove', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/subject-master/${id}`, authConfig);
      fetchMasterSubjects();
    } catch (e) {
      alert(e.response?.data?.error || 'Failed to delete master subject');
    }
  };

  const create = async (e) => {
    e.preventDefault();
    try {
      const normalized = terminology.academic && form.academic_session_id && form.program_id;
      const payload = normalized ? {
        academic_session_id: Number(form.academic_session_id),
        program_id: Number(form.program_id),
        year_of_study: Number(form.year_of_study),
        semester: form.semester ? Number(form.semester) : null,
        division: form.division,
        label: form.label,
        mapped_subjects: [],
      } : { ...form, mapped_subjects: [] };
      await axios.post(`${API_URL}/classes`, payload, authConfig);
      setForm({ class_year: '', division: '', branch: '', label: '', academic_session_id: '', program_id: '', year_of_study: '', semester: '' });
      await fetchItems();
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || e.message || 'Create failed');
    }
  };

  const activePrograms = academicConfig.programs.filter(p => Boolean(p.is_active));
  const assignedProgramIds = branchSetup && form.academic_session_id
    ? new Set(branchScopes
      .filter(scope => String(scope.academic_session_id) === String(form.academic_session_id))
      .map(scope => String(scope.program_id)))
    : null;
  const selectablePrograms = assignedProgramIds
    ? activePrograms.filter(program => assignedProgramIds.has(String(program.id)))
    : activePrograms;
  const selectedProgram = selectablePrograms.find(p => String(p.id) === String(form.program_id));
  const hasAcademicConfiguration = academicConfig.sessions.length > 0 && activePrograms.length > 0;
  const configuredYearOptions = selectedProgram ? Array.from({ length: Number(selectedProgram.duration_years) }, (_, i) => i + 1) : [];
  const yearOptions = user?.role === 'year_admin'
    ? configuredYearOptions.filter(year => yearScopes.some(scope => (
      String(scope.academic_session_id) === String(form.academic_session_id)
      && String(scope.program_id) === String(form.program_id)
      && Number(scope.year_of_study) === year
    )))
    : configuredYearOptions;
  const semesterOptions = selectedProgram?.structure === 'SEMESTER' && form.year_of_study
    ? Array.from({ length: Number(selectedProgram.semesters_per_year) }, (_, i) => ((Number(form.year_of_study) - 1) * Number(selectedProgram.semesters_per_year)) + i + 1)
    : [];
  const visibleItems = items.filter(item => (
    (!listSessionFilter || String(item.academic_session_id || '') === listSessionFilter)
    && (!listProgramFilter || String(item.program_id || '') === listProgramFilter)
  ));
  const listProgramIds = new Set(
    items
      .filter(item => !listSessionFilter || String(item.academic_session_id || '') === listSessionFilter)
      .map(item => String(item.program_id || ''))
      .filter(Boolean),
  );
  const listPrograms = academicConfig.programs.filter(program => listProgramIds.has(String(program.id)));

  const update = async (id, payload) => {
    try {
      await axios.put(`${API_URL}/classes/${id}`, payload, authConfig);
      await fetchItems();
      notifyConfigurationChanged();
      return true;
    } catch (e) {
      alert(e.response?.data?.error || e.message || 'Update failed');
      return false;
    }
  };

  const del = async (id) => {
    if (!(await confirmDialog(
      `This ${terminology.group.toLowerCase()} will be permanently deleted.`,
      { title: `Delete ${terminology.group.toLowerCase()}?`, confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/classes/${id}`, authConfig);
      await fetchItems();
      notifyConfigurationChanged();
    } catch (e) {
      alert(e.response?.data?.error || e.message || 'Delete failed');
    }
  };

  return (
    <div className="space-y-6">
      {!embedded && <div><h1 className="text-2xl font-bold text-slate-800">{branchSetup ? 'Class & Division Setup' : terminology.groups}</h1>{branchSetup && <p className="mt-1 text-sm text-slate-500">{canManageClasses ? 'Create or edit the optional semester, division and class label for your assigned branch and year. The assigned session, branch and year are protected.' : 'Review class and division setup across every Year Admin in your assigned branch.'}</p>}</div>}
      {branchSetup && !canManageClasses && <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800"><strong>Branch oversight:</strong> class changes are completed by the responsible Year Admin.</div>}
      {user?.role !== 'faculty' && user?.role !== 'year_admin' && user?.role !== 'branch_admin' && terminology.academic && (
        <div className={lifecycleOnly ? 'space-y-5' : 'overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm'}>
          {!lifecycleOnly && <button type="button" onClick={() => setShowAcademicSetup(v => !v)} className="flex w-full items-center justify-between p-4 text-left hover:bg-slate-50">
            <div className="flex items-center gap-3 text-left">
              <div className="p-2 bg-indigo-50 text-indigo-600 rounded-lg"><GraduationCap size={20} /></div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="font-bold text-slate-800">Academic year and programs</h2>
                  {academicConfig.sessions.find(s => s.status === 'ACTIVE') ? (
                    <span className="px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
                      Active: {academicConfig.sessions.find(s => s.status === 'ACTIVE').code}
                    </span>
                  ) : (
                    <span className="px-2.5 py-0.5 rounded-full text-xs font-semibold bg-amber-50 text-amber-700 border border-amber-200">
                      No active session
                    </span>
                  )}
                  {activePrograms.length > 0 && (
                    <span className="px-2.5 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-600 border border-slate-200">
                      {activePrograms.length} Program{activePrograms.length === 1 ? '' : 's'}
                    </span>
                  )}
                </div>
                <p className="text-xs text-slate-500 mt-0.5">First configure the academic year, then define the programs available for enrolment.</p>
              </div>
            </div>
            <span className="p-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-600">
              <ChevronDown size={18} className={`transition-transform ${showAcademicSetup ? 'rotate-180' : ''}`} />
            </span>
          </button>}
          {showAcademicSetup && (
            <div className={`${lifecycleOnly ? '' : 'border-t border-slate-100 bg-slate-50/50 p-5'} space-y-5`}>
              {lifecycleOnly && <div className="grid gap-3 sm:grid-cols-3">
                <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3"><p className="text-[11px] font-semibold uppercase tracking-wide text-emerald-700">Current academic year</p><p className="mt-1 text-base font-bold text-emerald-900">{academicConfig.sessions.find(s => s.status === 'ACTIVE')?.code || 'Not activated'}</p></div>
                <div className="rounded-xl border border-indigo-200 bg-indigo-50 px-4 py-3"><p className="text-[11px] font-semibold uppercase tracking-wide text-indigo-700">Configured programs</p><p className="mt-1 text-base font-bold text-indigo-900">{activePrograms.length}</p></div>
                <div className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3"><p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">Setup order</p><p className="mt-1 text-sm font-semibold text-slate-800">Academic year, then programs</p></div>
              </div>}

              <section className="overflow-hidden rounded-xl border border-slate-200 bg-white">
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 px-5 py-4">
                  <div className="flex items-start gap-3"><span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-100 text-sm font-bold text-indigo-700">1</span><div><h3 className="font-bold text-slate-800">Academic sessions</h3><p className="mt-0.5 text-xs leading-5 text-slate-500">Create the next academic year and carry forward reusable configuration from the current year.</p></div></div>
                  <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">{academicConfig.sessions.length} configured</span>
                </div>
                <div className="grid gap-5 p-5 xl:grid-cols-[minmax(0,1.6fr)_minmax(280px,0.8fr)]">
                  <form onSubmit={createSession} className="space-y-4">
                    <div><h4 className="text-sm font-semibold text-slate-800">{editingSessionId ? 'Edit academic session' : 'Create academic session'}</h4><p className="mt-1 text-xs text-slate-500">Fields marked with * are required.</p></div>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                      <label className="text-xs font-semibold text-slate-700">Academic year code *<input required className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" placeholder="Example: 2027-28" value={sessionForm.code} onChange={e => setSessionForm(p => ({ ...p, code: e.target.value }))} /></label>
                      <label className="text-xs font-semibold text-slate-700">Academic year name *<input required className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" placeholder="Example: Academic Year 2027-28" value={sessionForm.name} onChange={e => setSessionForm(p => ({ ...p, name: e.target.value }))} /></label>
                      <label className="text-xs font-semibold text-slate-700">Academic year starts *<input required type="date" className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" value={sessionForm.start_date} onChange={e => setSessionForm(p => ({ ...p, start_date: e.target.value }))} /></label>
                      <label className="text-xs font-semibold text-slate-700">Academic year ends *<input required type="date" className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" value={sessionForm.end_date} onChange={e => setSessionForm(p => ({ ...p, end_date: e.target.value }))} /></label>
                      {!editingSessionId && <label className="text-xs font-semibold text-slate-700">Copy setup from<SearchableSelect disabled={!academicConfig.sessions.some(session => ['ACTIVE', 'CLOSED'].includes(session.status))} className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800 disabled:bg-slate-100 disabled:text-slate-400" value={sessionForm.copy_from_session_id} onChange={e => setSessionForm(p => ({ ...p, copy_from_session_id: e.target.value, status: e.target.value ? 'PLANNED' : p.status }))}><option value="">{academicConfig.sessions.some(session => ['ACTIVE', 'CLOSED'].includes(session.status)) ? 'Start without previous configuration' : 'No previous session available'}</option>{academicConfig.sessions.filter(session => ['ACTIVE', 'CLOSED'].includes(session.status)).map(session => <option key={session.id} value={session.id}>{session.code} · {session.status}</option>)}</SearchableSelect><span className="mt-1 block text-[11px] font-normal leading-4 text-slate-500">The current or latest closed session is selected automatically.</span></label>}
                      <label className="text-xs font-semibold text-slate-700">Session status<SearchableSelect disabled={Boolean(sessionForm.copy_from_session_id)} className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800 disabled:bg-slate-100 disabled:text-slate-500" value={sessionForm.status} onChange={e => setSessionForm(p => ({ ...p, status: e.target.value }))}><option value="PLANNED">Planned / future</option><option value="ACTIVE">Active now</option><option value="CLOSED">Closed</option></SearchableSelect><span className="mt-1 block text-[11px] font-normal leading-4 text-slate-500">Copied sessions remain Planned until reviewed.</span></label>
                    </div>
                    {!editingSessionId && sessionForm.copy_from_session_id && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-2 text-xs leading-5 text-indigo-800"><strong>Configuration carried forward:</strong> years, semesters, divisions, subjects, administrator scopes, faculty mappings and timetable periods. Student records, attendance, holidays, exams and promotions are not copied.</div>}
                    {sessionNotice && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">{sessionNotice}</div>}
                    <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4"><button className="rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-indigo-700">{editingSessionId ? 'Save changes' : 'Create academic session'}</button>{editingSessionId && <button type="button" onClick={cancelEditSession} className="rounded-lg border border-slate-200 px-3 py-2.5 text-sm font-medium text-slate-600 hover:bg-slate-50">Cancel</button>}</div>
                  </form>
                  <aside className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
                    <h4 className="text-sm font-bold text-slate-800">Configured sessions</h4><p className="mt-1 text-xs text-slate-500">Review status or manage a planned session.</p>
                    <div className="mt-3 space-y-2">{academicConfig.sessions.length === 0 ? <p className="rounded-lg border border-dashed border-slate-300 p-4 text-center text-xs text-slate-500">No academic sessions configured.</p> : academicConfig.sessions.map(s => <div key={s.id} className={`rounded-lg border p-3 ${s.status === 'ACTIVE' ? 'border-emerald-200 bg-emerald-50' : 'border-slate-200 bg-white'}`}><div className="flex items-center justify-between gap-2"><div><p className="text-sm font-bold text-slate-800">{s.code}</p><p className="text-[11px] text-slate-500">{s.name}</p></div><span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${s.status === 'ACTIVE' ? 'bg-emerald-100 text-emerald-700' : s.status === 'PLANNED' ? 'bg-indigo-100 text-indigo-700' : 'bg-slate-200 text-slate-600'}`}>{s.status}</span></div><div className="mt-3 flex flex-wrap items-center gap-3 border-t border-slate-200/70 pt-2 text-xs">{s.status === 'PLANNED' && <button type="button" onClick={() => activateSession(s.id)} className="font-semibold text-indigo-700 hover:underline">Activate</button>}<button type="button" onClick={() => startEditSession(s)} className="inline-flex items-center gap-1 font-medium text-slate-600 hover:text-indigo-700"><Pencil size={13} />Edit</button>{s.status === 'PLANNED' && <button type="button" onClick={() => deleteSession(s.id)} className="inline-flex items-center gap-1 font-medium text-red-600 hover:text-red-700"><Trash2 size={13} />Delete</button>}</div></div>)}</div>
                  </aside>
                </div>
              </section>

              <section className="overflow-hidden rounded-xl border border-slate-200 bg-white">
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 px-5 py-4"><div className="flex items-start gap-3"><span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-violet-100 text-sm font-bold text-violet-700">2</span><div><h3 className="font-bold text-slate-800">Programs and enrolment structure</h3><p className="mt-0.5 text-xs leading-5 text-slate-500">Define each branch or program and whether it follows semesters or annual years.</p></div></div><span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">{activePrograms.length} active</span></div>
                <div className="grid gap-5 p-5 xl:grid-cols-[minmax(0,1.6fr)_minmax(280px,0.8fr)]">
                  <form onSubmit={createProgram} className="space-y-4">
                    <div><h4 className="text-sm font-semibold text-slate-800">{editingProgramId ? 'Edit program' : 'Add a program'}</h4><p className="mt-1 text-xs text-slate-500">Programs remain available across academic sessions.</p></div>
                    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                      <label className="text-xs font-semibold text-slate-700">Program code *<input required className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" placeholder="Example: BE-CSE" value={programForm.code} onChange={e => setProgramForm(p => ({ ...p, code: e.target.value }))} /></label>
                      <label className="text-xs font-semibold text-slate-700">Program name *<input required className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" placeholder="Example: B.E. Computer Science" value={programForm.name} onChange={e => setProgramForm(p => ({ ...p, name: e.target.value }))} /></label>
                      <label className="text-xs font-semibold text-slate-700">Program duration in years *<input required type="number" min="1" max="12" className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" value={programForm.duration_years} onChange={e => setProgramForm(p => ({ ...p, duration_years: Number(e.target.value) }))} /></label>
                      <label className="text-xs font-semibold text-slate-700">Academic structure<SearchableSelect className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" value={programForm.structure} onChange={e => setProgramForm(p => ({ ...p, structure: e.target.value, semesters_per_year: e.target.value === 'ANNUAL' ? 1 : (p.semesters_per_year || 2) }))}><option value="SEMESTER">Semester-based</option><option value="ANNUAL">Annual / year-based</option></SearchableSelect></label>
                      {programForm.structure === 'SEMESTER' && <label className="text-xs font-semibold text-slate-700">Semesters in each year *<input required type="number" min="1" max="4" className="mt-1.5 w-full rounded-lg border border-slate-300 p-2.5 text-sm text-slate-800" value={programForm.semesters_per_year} onChange={e => setProgramForm(p => ({ ...p, semesters_per_year: Number(e.target.value) }))} /></label>}
                    </div>
                    <div className="flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4"><button className="rounded-lg bg-violet-600 px-4 py-2.5 text-sm font-semibold text-white hover:bg-violet-700">{editingProgramId ? 'Save changes' : 'Add program'}</button>{editingProgramId && <button type="button" onClick={cancelEditProgram} className="rounded-lg border border-slate-200 px-3 py-2.5 text-sm font-medium text-slate-600 hover:bg-slate-50">Cancel</button>}</div>
                  </form>
                  <aside className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
                    <h4 className="text-sm font-bold text-slate-800">Configured programs</h4>
                    <p className="mt-1 text-xs text-slate-500">Programs stay in this master list, while the session badges show current and closed-session usage.</p>
                    <div className="mt-3 space-y-2">
                      {academicConfig.programs.length === 0 ? (
                        <p className="rounded-lg border border-dashed border-slate-300 p-4 text-center text-xs text-slate-500">No programs configured.</p>
                      ) : academicConfig.programs.map(p => (
                        <div key={p.id} className="rounded-lg border border-slate-200 bg-white p-3">
                          <div className="flex items-start justify-between gap-3">
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-2">
                                <p className="text-sm font-bold text-slate-800">{p.code}</p>
                                <span className={`rounded-full px-2 py-0.5 text-[9px] font-bold ${p.is_active ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-600'}`}>
                                  {p.is_active ? 'AVAILABLE' : 'RETIRED'}
                                </span>
                              </div>
                              <p className="mt-0.5 text-xs text-slate-600">{p.name}</p>
                              <p className="mt-1 text-[11px] text-slate-500">{p.duration_years} year{Number(p.duration_years) === 1 ? '' : 's'} · {p.structure === 'SEMESTER' ? `${p.semesters_per_year} semesters/year` : 'Annual'}</p>
                            </div>
                            <div className="flex shrink-0 items-center gap-2">
                              <button type="button" onClick={() => startEditProgram(p)} title="Edit program" className="text-slate-500 hover:text-indigo-600"><Pencil size={14} /></button>
                              <button type="button" onClick={() => deleteProgram(p.id)} title="Delete unused program" className="text-slate-400 hover:text-red-600"><Trash2 size={14} /></button>
                            </div>
                          </div>
                          <div className="mt-3 border-t border-slate-100 pt-2">
                            <p className="text-[10px] font-semibold uppercase tracking-wide text-slate-500">Academic session history</p>
                            {(p.session_usage || []).length === 0 ? (
                              <p className="mt-1 text-[11px] text-slate-400">Not yet used in a configured class.</p>
                            ) : (
                              <div className="mt-1.5 flex flex-wrap gap-1.5">
                                {p.session_usage.map(session => (
                                  <span
                                    key={session.id}
                                    className={`rounded-full px-2 py-1 text-[10px] font-semibold ${session.status === 'ACTIVE' ? 'bg-emerald-50 text-emerald-700' : session.status === 'PLANNED' ? 'bg-indigo-50 text-indigo-700' : 'bg-slate-100 text-slate-600'}`}
                                  >
                                    {session.code} · {session.status}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>
                        </div>
                      ))}
                    </div>
                  </aside>
                </div>
              </section>
              {isTuition ? (
                <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-indigo-200 bg-indigo-50 p-4">
                  <div>
                    <h3 className="font-semibold text-indigo-900">Dry-run promotion & rollback</h3>
                    <p className="text-xs text-indigo-700">Preview year-by-year student promotion across programs, guard against duplicate rollovers, and roll back the latest batch if needed.</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setShowTuitionPromotionModal(true)}
                    className="whitespace-nowrap rounded-lg bg-indigo-600 hover:bg-indigo-700 px-4 py-2 text-sm font-semibold text-white"
                  >
                    Open Year Promotion
                  </button>
                </div>
              ) : academicConfig.sessions.length >= 2 && (
                <div className="flex items-center justify-between gap-4 rounded-xl border border-indigo-200 bg-indigo-50 p-4"><div><h3 className="font-semibold text-indigo-900">Promotion and program completion</h3><p className="text-xs text-indigo-700">Promotions now use a review queue so current enrollments remain unchanged until College Admin approval.</p></div><a href="/promotion-queue" className="whitespace-nowrap rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white">Open Promotion Queue</a></div>
              )}
              {isTuition && showTuitionPromotionModal && (
                <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 backdrop-blur-sm p-4">
                  <div className="bg-white rounded-2xl w-full max-w-4xl max-h-[90vh] flex flex-col shadow-2xl border border-slate-200 overflow-hidden">
                    <div className="px-6 py-4 border-b border-slate-100 bg-slate-50/70 flex items-center justify-between">
                      <div>
                        <h2 className="text-lg font-bold text-slate-800">Tuition Year Promotion</h2>
                        <p className="text-xs text-slate-500">Preview, promote, and roll back student years across your configured programs.</p>
                      </div>
                      <button
                        type="button"
                        onClick={() => setShowTuitionPromotionModal(false)}
                        className="p-2 rounded-lg text-slate-500 hover:bg-slate-200"
                      >
                        <X size={20} />
                      </button>
                    </div>
                    <div className="p-6 overflow-y-auto flex-1">
                      <TuitionPromotionPanel
                        onChanged={() => {
                          fetchAcademicConfig();
                          fetchItems();
                          notifyConfigurationChanged();
                        }}
                      />
                    </div>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
      {!lifecycleOnly && user?.role !== 'faculty' && canManageClasses && (
        <form onSubmit={create} className="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-3">
          <div className="text-sm font-semibold text-slate-800">Add {terminology.group}</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-6 gap-3 items-end">
            {terminology.academic && hasAcademicConfiguration ? <>
              <label className="text-xs font-medium text-slate-600">
                Active Session *
                <SearchableSelect required className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800" value={form.academic_session_id} onChange={e => setForm({ ...form, academic_session_id: e.target.value })}>
                  <option value="">Select session</option>
                  {academicConfig.sessions.filter(s => s.status === 'ACTIVE').map(s => <option key={s.id} value={s.id}>{s.code}</option>)}
                </SearchableSelect>
              </label>
              <label className="text-xs font-medium text-slate-600">
                {branchSetup ? 'Branch / Program' : 'Program'} *
                <SearchableSelect required className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800" value={form.program_id} onChange={e => setForm({ ...form, program_id: e.target.value, year_of_study: '', semester: '' })}>
                  <option value="">Select branch / program</option>
                  {selectablePrograms.map(p => <option key={p.id} value={p.id}>{p.code} · {p.name} · {p.duration_years} yrs</option>)}
                </SearchableSelect>
              </label>
              <label className="text-xs font-medium text-slate-600">
                Year *
                <SearchableSelect required disabled={user?.role === 'year_admin' && yearOptions.length === 1} className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800 disabled:bg-slate-100" value={form.year_of_study} onChange={e => setForm({ ...form, year_of_study: e.target.value, semester: '' })}>
                  <option value="">Select year</option>
                  {yearOptions.map(year => <option key={year} value={year}>Year {year}</option>)}
                </SearchableSelect>
              </label>
              {selectedProgram?.structure === 'SEMESTER' && (
                <label className="text-xs font-medium text-slate-600">
                  Semester (optional)
                  <SearchableSelect disabled={!form.year_of_study} className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800 disabled:bg-slate-100 disabled:text-slate-400" value={form.semester} onChange={e => setForm({ ...form, semester: e.target.value })}>
                    <option value="">{form.year_of_study ? `All semesters in Year ${form.year_of_study}` : 'Select year first'}</option>
                    {semesterOptions.map(semester => <option key={semester} value={semester}>Sem {semester}</option>)}
                  </SearchableSelect>
                  {form.year_of_study && <span className="mt-1 block text-[11px] font-normal text-slate-500">Configured by College Admin: {selectedProgram.semesters_per_year} semester{Number(selectedProgram.semesters_per_year) === 1 ? '' : 's'} per year.</span>}
                </label>
              )}
              {selectedProgram?.structure === 'ANNUAL' && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-700"><span className="font-semibold">Annual structure</span><br/>No semester selection is required.</div>}
            </> : (
              <label className="text-xs font-medium text-slate-600">
                {groupFields.primary}
                <input className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800 focus:ring-2 focus:ring-indigo-500 outline-none transition-all" placeholder={groupFields.primary} value={form.class_year} onChange={e => setForm({ ...form, class_year: e.target.value })} />
              </label>
            )}
            <label className="text-xs font-medium text-slate-600">
              {groupFields.secondary} {terminology.academic ? '(optional)' : ''}
              <input className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800 focus:ring-2 focus:ring-indigo-500 outline-none transition-all" placeholder={groupFields.secondary} value={form.division} onChange={e => setForm({ ...form, division: e.target.value })} />
            </label>
            {(!terminology.academic || !hasAcademicConfiguration) && (
              <label className="text-xs font-medium text-slate-600">
                {groupFields.tertiary}
                <input className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800 focus:ring-2 focus:ring-indigo-500 outline-none transition-all" placeholder={groupFields.tertiary} value={form.branch} onChange={e => setForm({ ...form, branch: e.target.value })} />
              </label>
            )}
            <label className="text-xs font-medium text-slate-600">
              Label
              <input className="mt-1 w-full p-2 border rounded-lg text-sm text-slate-800 focus:ring-2 focus:ring-indigo-500 outline-none transition-all" placeholder={groupFields.labelPlaceholder} value={form.label} onChange={e => setForm({ ...form, label: e.target.value })} />
            </label>
            <button className="h-[38px] inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 text-white text-sm font-semibold hover:bg-indigo-700 transition-all shadow-sm hover:shadow-md whitespace-nowrap">
              <Plus size={16} /> Add {terminology.group}
            </button>
          </div>
        </form>
      )}

      {/* Subject Master Section */}
      {!embedded && !branchSetup && user?.role !== 'faculty' && terminology.academic && (
        <div className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden">
          <button
            onClick={() => setShowMasterPanel(!showMasterPanel)}
            className="w-full flex items-center justify-between p-4 hover:bg-slate-50 transition-colors"
          >
            <div className="flex items-center gap-2">
              <div className="p-2 bg-indigo-50 text-indigo-600 rounded-lg">
                <GraduationCap size={20} />
              </div>
              <div className="text-left">
                <h3 className="font-bold text-slate-800">Subject Master</h3>
                <p className="text-xs text-slate-500">Define subjects per year & branch for reuse</p>
              </div>
            </div>
            <span className="p-1.5 rounded-lg border border-slate-300 bg-slate-50 text-slate-600">
              <ChevronDown size={18} className={`transition-transform ${showMasterPanel ? 'rotate-180' : ''}`} />
            </span>
          </button>

          {showMasterPanel && (
            <div className="p-6 border-t border-slate-100 space-y-6 bg-slate-50/50">
              <form onSubmit={addMasterSubject} className="flex flex-wrap gap-3 items-end">
                <div className="flex-1 min-w-[140px]">
                  <label className="block text-xs font-semibold text-slate-500 mb-1 uppercase tracking-wider">Year</label>
                  <input list="master-year-options" className="w-full p-2 border border-slate-200 rounded-lg text-sm bg-white focus:ring-2 focus:ring-indigo-500 outline-none" placeholder="e.g. 1st Year or 1" value={masterForm.class_year} onChange={e => setMasterForm({...masterForm, class_year: e.target.value})} />
                  <datalist id="master-year-options">
                    {Array.from(new Set([
                      ...activePrograms.flatMap(p => Array.from({ length: Number(p.duration_years) || 0 }, (_, idx) => String(idx + 1))),
                      ...items.map(it => String(it.class_year || '').trim()).filter(Boolean),
                    ])).map(yr => <option key={yr} value={yr} />)}
                  </datalist>
                </div>
                <div className="flex-1 min-w-[180px]">
                  <label className="block text-xs font-semibold text-slate-500 mb-1 uppercase tracking-wider">Branch / Program</label>
                  {(() => {
                    const programOptions = activePrograms.map(p => ({
                      value: String(p.code || '').trim(),
                      label: p.name && p.name !== p.code ? `${p.code} — ${p.name}` : String(p.code || ''),
                    })).filter(o => o.value);
                    const seenValues = new Set(programOptions.map(o => o.value.toLowerCase()));
                    const classBranchOptions = Array.from(new Set(
                      items.map(it => String(it.branch || '').trim()).filter(Boolean)
                    ))
                      .filter(b => !seenValues.has(b.toLowerCase()))
                      .map(b => ({ value: b, label: b }));
                    const currentVal = String(masterForm.branch || '').trim();
                    const hasCurrent = !currentVal || [...programOptions, ...classBranchOptions].some(o => o.value.toLowerCase() === currentVal.toLowerCase());
                    const branchOptions = [
                      ...programOptions,
                      ...classBranchOptions,
                      ...(!hasCurrent ? [{ value: currentVal, label: currentVal }] : []),
                    ];
                    return branchOptions.length > 0 ? (
                      <select
                        className="w-full p-2 border border-slate-200 rounded-lg text-sm bg-white focus:ring-2 focus:ring-indigo-500 outline-none"
                        value={masterForm.branch}
                        onChange={e => setMasterForm({ ...masterForm, branch: e.target.value })}
                      >
                        <option value="">Any Branch / Program</option>
                        {branchOptions.map(opt => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    ) : (
                      <input className="w-full p-2 border border-slate-200 rounded-lg text-sm focus:ring-2 focus:ring-indigo-500 outline-none" placeholder="e.g. CSE" value={masterForm.branch} onChange={e => setMasterForm({...masterForm, branch: e.target.value})} />
                    );
                  })()}
                </div>
                <div className="flex-[2] min-w-[200px]">
                  <label className="block text-xs font-semibold text-slate-500 mb-1 uppercase tracking-wider">Subject Name *</label>
                  <input className="w-full p-2 border border-slate-200 rounded-lg text-sm focus:ring-2 focus:ring-indigo-500 outline-none" placeholder="e.g. Data Structures" value={masterForm.subject_name} onChange={e => setMasterForm({...masterForm, subject_name: e.target.value})} required />
                </div>
                <button className="px-5 py-2 bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 transition-all font-medium text-sm shadow-sm hover:shadow-md flex items-center gap-2">
                  <Plus size={16} /> {editingMasterId ? 'Save Subject' : 'Add to Master'}
                </button>
                {editingMasterId && (
                  <button type="button" onClick={cancelEditMasterSubject} className="px-4 py-2 border border-slate-200 text-slate-600 rounded-lg hover:bg-slate-50 transition-all font-medium text-sm">
                    Cancel
                  </button>
                )}
              </form>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
                {masterSubjects.length === 0 ? (
                  <p className="col-span-full py-6 text-center text-slate-400 text-sm">No master subjects defined yet.</p>
                ) : (
                  masterSubjects.map(s => (
                    <div key={s.id} className="bg-white p-3 rounded-xl border border-slate-200 shadow-sm flex items-center justify-between group hover:border-indigo-300 transition-all">
                      <div>
                        <div className="text-sm font-bold text-slate-800">{s.subject_name}</div>
                        <div className="text-[10px] text-slate-500 uppercase font-semibold">
                          {s.class_year || 'Any Year'} • {s.branch || 'Any Branch'}
                        </div>
                      </div>
                      <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-all">
                        <button type="button" onClick={() => startEditMasterSubject(s)} title="Edit subject" className="p-1.5 text-slate-400 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg transition-all">
                          <Pencil size={14} />
                        </button>
                        <button type="button" onClick={() => deleteMasterSubject(s.id)} title="Delete subject" className="p-1.5 text-slate-300 hover:text-red-500 hover:bg-red-50 rounded-lg transition-all">
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          )}
        </div>
      )}
      {terminology.academic && <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        {lifecycleOnly && <div className="mb-4 flex flex-wrap items-start justify-between gap-3"><div><h3 className="font-bold text-slate-800">Institution class inventory</h3><p className="mt-1 text-xs text-slate-500">Read-only visibility across active, closed, archived and legacy classes. Class changes remain with the assigned Year Admin.</p></div><span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">{items.length} classes</span></div>}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-xs font-semibold text-slate-600">Academic session
            <SearchableSelect className="mt-1 w-full rounded-lg border border-slate-300 bg-white p-2.5 text-sm" value={listSessionFilter} onChange={event => { setListSessionFilter(event.target.value); setListProgramFilter(''); }}>
              <option value="">All sessions, including closed</option>
              {academicConfig.sessions.map(session => <option key={session.id} value={session.id}>{session.code} · {session.status}</option>)}
            </SearchableSelect>
          </label>
          <label className="text-xs font-semibold text-slate-600">Program / branch
            <SearchableSelect className="mt-1 w-full rounded-lg border border-slate-300 bg-white p-2.5 text-sm" value={listProgramFilter} onChange={event => setListProgramFilter(event.target.value)}>
              <option value="">All programs</option>
              {listPrograms.map(program => <option key={program.id} value={program.id}>{program.code} — {program.name}{program.is_active ? '' : ' · Inactive'}</option>)}
            </SearchableSelect>
          </label>
        </div>
        <p className="mt-2 text-xs text-slate-500">Closed-session classes stay available for historical review. Legacy / unmapped records are kept visible so they can be investigated safely.</p>
      </div>}
      {(!lifecycleOnly || terminology.academic) && <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white shadow-sm">
        <table className="min-w-[980px] w-full text-left">
          <thead className="bg-slate-50 border-b border-slate-200">
            <tr>
              <th className="p-3">{terminology.academic ? 'Class label' : 'Label'}</th>
              {terminology.academic && <th className="p-3">Academic session</th>}
              <th className="p-3">{terminology.academic ? 'Year' : groupFields.primary}</th>
              {terminology.academic && <th className="p-3">Semester</th>}
              <th className="p-3">{terminology.academic ? 'Division' : groupFields.secondary}</th>
              <th className="p-3">{terminology.academic ? 'Branch / Program' : groupFields.tertiary}</th>
              {terminology.academic && !embedded && !branchSetup && <th className="p-3">Subjects/{terminology.staff}</th>}
              {user?.role !== 'faculty' && <th className="p-3 w-48">Actions</th>}
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr><td colSpan={(terminology.academic ? 6 : 4) + (terminology.academic && !embedded && !branchSetup ? 1 : 0) + (user?.role === 'faculty' ? 0 : 1)} className="p-6 text-center text-slate-400">Loading…</td></tr>
            ) : visibleItems.length === 0 ? (
              <tr><td colSpan={(terminology.academic ? 6 : 4) + (terminology.academic && !embedded && !branchSetup ? 1 : 0) + (user?.role === 'faculty' ? 0 : 1)} className="p-6 text-center text-slate-400">No {terminology.groups.toLowerCase()} yet</td></tr>
            ) : visibleItems.map(it => (
              <Row
                key={it.id}
                it={it}
                onSave={update}
                onDelete={del}
                onManageSubjects={() => {
                  setManagingClass(it);
                  fetchMasterSubjects();
                  fetchFaculty();
                }}
                role={user?.role}
                readOnly={lifecycleOnly || !canManageClasses}
                showSubjects={terminology.academic && !embedded && !branchSetup}
                canManageSubjects={!embedded && !branchSetup}
                showAcademicSession={terminology.academic}
                academicPrograms={academicConfig.programs}
              />
            ))}
          </tbody>
        </table>
      </div>}

      {!embedded && !branchSetup && terminology.academic && managingClass && (
        <ManageSubjectsModal
          cls={managingClass}
          onClose={() => setManagingClass(null)}
          onUpdate={(mapped_subjects) => {
            update(managingClass.id, { mapped_subjects });
            setManagingClass(null);
          }}
          masterSubjects={masterSubjects}
          facultyLogins={facultyLogins}
        />
      )}
    </div>
  );
};

const Row = ({ it, onSave, onDelete, onManageSubjects, role, readOnly = false, showSubjects, canManageSubjects = true, showAcademicSession, academicPrograms = [] }) => {
  const [edit, setEdit] = useState({ ...it });
  const [isEditing, setIsEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    setEdit({ ...it });
  }, [it]);

  const isFaculty = role === 'faculty';
  const isAcademicClass = Boolean(it.academic_session_id);
  const sessionStatus = it.session_status || (isAcademicClass ? it.status : 'UNMAPPED');
  const program = academicPrograms.find(item => String(item.id) === String(it.program_id));
  const editableYears = program
    ? Array.from({ length: Number(program.duration_years) || 0 }, (_, index) => index + 1)
    : [];
  const editableSemesters = program?.structure === 'SEMESTER' && edit.year_of_study
    ? Array.from(
      { length: Number(program.semesters_per_year) || 0 },
      (_, index) => ((Number(edit.year_of_study) - 1) * Number(program.semesters_per_year)) + index + 1,
    )
    : [];

  const beginEdit = () => {
    setEdit({ ...it });
    setIsEditing(true);
  };

  const cancelEdit = () => {
    setEdit({ ...it });
    setIsEditing(false);
  };

  const changeAcademicYear = value => {
    const allowedSemesters = program?.structure === 'SEMESTER'
      ? Array.from(
        { length: Number(program.semesters_per_year) || 0 },
        (_, index) => ((Number(value) - 1) * Number(program.semesters_per_year)) + index + 1,
      )
      : [];
    setEdit(current => ({
      ...current,
      year_of_study: value,
      semester: allowedSemesters.includes(Number(current.semester)) ? current.semester : '',
    }));
  };

  const saveChanges = async () => {
    const payload = isAcademicClass ? {
      label: edit.label || '',
      year_of_study: Number(edit.year_of_study),
      semester: edit.semester ? Number(edit.semester) : null,
      division: edit.division || '',
    } : {
      label: edit.label || '',
      class_year: edit.class_year || '',
      division: edit.division || '',
      branch: edit.branch || '',
    };
    const scopeChanged = isAcademicClass && (
      Number(edit.year_of_study) !== Number(it.year_of_study)
      || Number(edit.semester || 0) !== Number(it.semester || 0)
      || String(edit.division || '').trim() !== String(it.division || '').trim()
    );
    if (scopeChanged && !(await confirmDialog(
      'This corrects the class setup and updates the academic scope of every actively enrolled student in this class. Existing attendance history will remain unchanged.',
      { title: 'Save class scope correction?', confirmLabel: 'Save correction' },
    ))) return;
    setSaving(true);
    const saved = await onSave(it.id, payload);
    setSaving(false);
    if (saved) setIsEditing(false);
  };

  return (
    <tr className="border-b border-slate-100">
      <td className="p-3">
        {isFaculty || !isEditing ? (
          <span className="text-sm font-medium text-slate-700">{edit.label || '-'}</span>
        ) : (
          <input aria-label="Class label" maxLength={180} value={edit.label || ''} onChange={e => setEdit({ ...edit, label: e.target.value })} className="w-full rounded-lg border border-slate-300 p-2 text-sm" />
        )}
      </td>
      {showAcademicSession && (
        <td className="p-3">
          <div className="inline-flex items-center gap-1.5">
            <span className="text-sm text-slate-700 font-medium">{it.session_code || 'Legacy / unmapped'}</span>
            {sessionStatus && (
              <span className={`px-1.5 py-0.5 rounded text-[10px] font-semibold ${sessionStatus === 'ACTIVE' ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : sessionStatus === 'UNMAPPED' ? 'bg-amber-50 text-amber-700 border border-amber-200' : 'bg-slate-100 text-slate-500 border border-slate-200'}`}>
                {sessionStatus}
              </span>
            )}
          </div>
        </td>
      )}
      <td className="p-3">
        {isAcademicClass && isEditing && role !== 'year_admin' ? (
          <SearchableSelect aria-label="Year of study" value={edit.year_of_study || ''} onChange={event => changeAcademicYear(event.target.value)} className="w-full min-w-28 rounded-lg border border-slate-300 p-2 text-sm">
            {editableYears.map(year => <option key={year} value={year}>Year {year}</option>)}
          </SearchableSelect>
        ) : isFaculty || isAcademicClass ? (
          <span className="text-sm text-slate-600">{edit.year_of_study || edit.class_year || '-'}</span>
        ) : (
          isEditing ? <input aria-label="Class or year" value={edit.class_year || ''} onChange={e => setEdit({ ...edit, class_year: e.target.value })} className="w-full rounded-lg border border-slate-300 p-2 text-sm" /> : <span className="text-sm text-slate-600">{edit.class_year || '-'}</span>
        )}
      </td>
      {showAcademicSession && <td className="p-3">
        {isAcademicClass && isEditing && program?.structure === 'SEMESTER' ? (
          <SearchableSelect aria-label="Semester" value={edit.semester || ''} onChange={event => setEdit(current => ({ ...current, semester: event.target.value }))} className="w-full min-w-32 rounded-lg border border-slate-300 p-2 text-sm">
            <option value="">All semesters</option>
            {editableSemesters.map(semester => <option key={semester} value={semester}>Semester {semester}</option>)}
          </SearchableSelect>
        ) : <span className="text-sm text-slate-600">{edit.semester ? `Semester ${edit.semester}` : 'Not configured'}</span>}
      </td>}
      <td className="p-3">
        {!isFaculty && isEditing ? (
          <input aria-label="Division or section" maxLength={80} value={edit.division || ''} onChange={e => setEdit({ ...edit, division: e.target.value })} placeholder="Optional division" className="w-full min-w-28 rounded-lg border border-slate-300 p-2 text-sm" />
        ) : (
          <span className="text-sm text-slate-600">{edit.division || '-'}</span>
        )}
      </td>
      <td className="p-3">
        {isFaculty || isAcademicClass || !isEditing ? (
          <span className="text-sm text-slate-600">{edit.program_code || edit.branch || '-'}</span>
        ) : (
          <input aria-label="Branch or location" value={edit.branch || ''} onChange={e => setEdit({ ...edit, branch: e.target.value })} className="w-full rounded-lg border border-slate-300 p-2 text-sm" />
        )}
      </td>
      {showSubjects && <td className="p-3">
        <div className="space-y-1">
          {it.mapped_subjects && it.mapped_subjects.length > 0 ? (
            it.mapped_subjects.map((ms, idx) => (
              <div key={idx} className="flex items-center gap-2 text-xs">
                <span className="font-semibold text-indigo-600 bg-indigo-50 px-2 py-0.5 rounded">{ms.subject}</span>
                <span className="text-slate-400">by</span>
                <span className="text-slate-600">{ms.faculty || 'Unassigned'}</span>
              </div>
            ))
          ) : (
            <span className="text-sm text-slate-400 italic">No subjects mapped</span>
          )}
        </div>
      </td>}
      {!isFaculty && (
        <td className="p-3">
          {readOnly ? <span className="text-xs font-medium text-slate-400">View only</span> : <div className="flex flex-wrap items-center gap-2">
            {isEditing ? <>
              <button type="button" disabled={saving || (isAcademicClass && !edit.year_of_study)} onClick={saveChanges} className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-sm text-white hover:bg-emerald-700 disabled:opacity-50">
                {saving ? <Loader2 size={14} className="animate-spin" /> : <Save size={14} />} Save
              </button>
              <button type="button" disabled={saving} onClick={cancelEdit} className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-50">Cancel</button>
            </> : <button type="button" onClick={beginEdit} className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-sm font-medium text-indigo-700 hover:bg-indigo-100">
              <Pencil size={14} /> Edit
            </button>}
            {!isEditing && showSubjects && canManageSubjects && <button type="button" onClick={onManageSubjects} className="px-3 py-1.5 rounded-lg bg-blue-600 text-white hover:bg-blue-700 inline-flex items-center gap-1 text-sm">
              <BookOpen size={14} /> Subjects
            </button>}
            {!isEditing && <button type="button" onClick={() => onDelete(it.id)} className="px-3 py-1.5 rounded-lg border border-red-200 bg-red-50 text-red-700 hover:bg-red-100 inline-flex items-center gap-1 text-sm">
              <Trash2 size={14} /> Delete
            </button>}
          </div>}
        </td>
      )}
    </tr>
  );
};

const SearchableDropdown = ({ value, onChange, options, placeholder, icon: Icon, allowCustom = true }) => {
  const [isOpen, setIsOpen] = useState(false);
  const [search, setSearch] = useState('');
  const wrapperRef = useRef(null);

  useEffect(() => {
    const handleClickOutside = (event) => {
      if (wrapperRef.current && !wrapperRef.current.contains(event.target)) {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const safeOptions = (options || []).filter(opt => typeof opt === 'string' && opt.trim());
  const filtered = safeOptions.filter(opt =>
    opt.toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div className="relative" ref={wrapperRef}>
      <div className="relative">
        {Icon && <Icon className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" size={14} />}
        <input
          type="text"
          value={value}
          onChange={(e) => {
            onChange(e.target.value);
            setSearch(e.target.value);
            if (!isOpen) setIsOpen(true);
          }}
          onFocus={() => setIsOpen(true)}
          placeholder={placeholder}
          className={`w-full border border-slate-200 rounded-lg ${Icon ? 'pl-9' : 'px-3'} pr-3 py-2 text-sm focus:ring-2 focus:ring-indigo-500 outline-none transition-all`}
        />
        <ChevronDown size={14} className="absolute right-3 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none" />
      </div>

      {isOpen && (
        <div className="absolute z-[60] w-full mt-1 bg-white border border-slate-200 rounded-xl shadow-xl max-h-48 overflow-y-auto py-1 animate-in fade-in slide-in-from-top-2 duration-200">
          {filtered.length === 0 ? (
            allowCustom ? (
              <div className="px-3 py-2 text-xs text-slate-500 italic">
                Press Enter or click Add to use "{search}"
              </div>
            ) : (
              <div className="px-3 py-2 text-xs text-slate-400 italic">No matches found</div>
            )
          ) : (
            filtered.map((opt, i) => (
              <button
                key={i}
                type="button"
                onClick={() => {
                  onChange(opt);
                  setSearch('');
                  setIsOpen(false);
                }}
                className="w-full text-left px-3 py-2 text-sm hover:bg-slate-50 text-slate-700 transition-colors flex items-center gap-2"
              >
                <div className="w-1.5 h-1.5 rounded-full bg-slate-300 group-hover:bg-indigo-500" />
                {opt}
              </button>
            ))
          )}
        </div>
      )}
    </div>
  );
};

const ManageSubjectsModal = ({ cls, onClose, onUpdate, masterSubjects, facultyLogins }) => {
  const [subjects, setSubjects] = useState(cls.mapped_subjects || []);
  const [newSubj, setNewSubj] = useState({ subject: '', faculty: '' });

  const normalize = (value) => String(value || '').trim().toLowerCase();
  const classYear = normalize(cls.class_year);
  const classBranch = normalize(cls.branch);
  const subjectNames = Array.from(new Set(
    (masterSubjects || [])
      .map(s => String(s.subject_name || '').trim())
      .filter(Boolean)
  ));
  const matchingSubjectNames = new Set(
    (masterSubjects || [])
      .filter(s => {
        const subjectYear = normalize(s.class_year);
        const subjectBranch = normalize(s.branch);
        return (!subjectYear || subjectYear === classYear) && (!subjectBranch || subjectBranch === classBranch);
      })
      .map(s => String(s.subject_name || '').trim())
      .filter(Boolean)
  );
  const matchingSubjects = subjectNames.filter(name => matchingSubjectNames.has(name));
  const otherSubjects = subjectNames.filter(name => !matchingSubjectNames.has(name));

  const handleAdd = () => {
    if (!newSubj.subject.trim()) return;
    setSubjects([...subjects, { subject: newSubj.subject.trim(), faculty: newSubj.faculty.trim() }]);
    setNewSubj({ subject: '', faculty: '' });
  };

  const handleRemove = (index) => {
    setSubjects(subjects.filter((_, i) => i !== index));
  };

  return (
    <div className="fixed inset-0 bg-slate-900/50 backdrop-blur-sm z-50 flex items-center justify-center p-4">
      <div className="bg-white rounded-2xl w-full max-w-2xl shadow-2xl overflow-hidden flex flex-col max-h-[90vh]">
        <div className="flex items-center justify-between p-6 border-b border-slate-100 bg-slate-50/50">
          <div className="flex items-center gap-3">
            <div className="p-2.5 bg-indigo-50 text-indigo-600 rounded-xl">
              <BookOpen size={24} />
            </div>
            <div>
              <h3 className="font-bold text-slate-800 text-lg">Manage Subjects & Faculty</h3>
              <p className="text-sm text-slate-500">Configure mapping for <span className="font-semibold text-slate-700">{cls.label || cls.class_year}</span></p>
            </div>
          </div>
          <button onClick={onClose} className="p-2 hover:bg-slate-200 rounded-full transition-colors text-slate-500"><X size={20} /></button>
        </div>

        <div className="p-6 flex-1 overflow-y-auto space-y-6">
          <div className="bg-indigo-50/50 border border-indigo-100 p-4 rounded-xl flex flex-wrap lg:flex-nowrap gap-4 items-end">
            <div className="flex-1 min-w-[200px]">
              <label className="text-xs font-bold text-slate-600 mb-1.5 block uppercase tracking-tight">Subject *</label>
              <SearchableSelect
                value={newSubj.subject}
                onChange={e => setNewSubj(p => ({ ...p, subject: e.target.value }))}
                className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm bg-white focus:ring-2 focus:ring-indigo-500 outline-none transition-all"
              >
                <option value="">{subjectNames.length ? 'Select a subject...' : 'No subjects configured'}</option>
                {matchingSubjects.length > 0 && (
                  <optgroup label="Subjects for this class">
                    {matchingSubjects.map(subject => <option key={`matching-${subject}`} value={subject}>{subject}</option>)}
                  </optgroup>
                )}
                {otherSubjects.length > 0 && (
                  <optgroup label={matchingSubjects.length ? 'Other configured subjects' : 'All configured subjects'}>
                    {otherSubjects.map(subject => <option key={`other-${subject}`} value={subject}>{subject}</option>)}
                  </optgroup>
                )}
              </SearchableSelect>
              {subjectNames.length === 0 && (
                <p className="mt-1.5 text-xs text-amber-600">Add a subject in Subject Master, then reopen this window.</p>
              )}
            </div>
            <div className="flex-1 min-w-[200px]">
              <label className="text-xs font-bold text-slate-600 mb-1.5 block uppercase tracking-tight">Teacher / Faculty</label>
              <SearchableDropdown
                value={newSubj.faculty}
                onChange={val => setNewSubj(p => ({ ...p, faculty: val }))}
                options={facultyLogins}
                placeholder="Search faculty email..."
                icon={Search}
              />
            </div>
            <button
              onClick={handleAdd}
              disabled={!newSubj.subject.trim()}
              className="h-[38px] px-6 bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 disabled:opacity-50 disabled:bg-slate-300 inline-flex items-center gap-2 font-semibold text-sm transition-all shadow-sm hover:shadow-md"
            >
              <Plus size={18} /> Add
            </button>
          </div>

          <div className="space-y-3">
            <div className="flex items-center justify-between px-1">
              <h4 className="text-sm font-bold text-slate-700 uppercase tracking-wider">Current Mappings ({subjects.length})</h4>
              {subjects.length > 0 && (
                <button onClick={() => setSubjects([])} className="text-xs text-red-500 hover:underline font-medium">Clear All</button>
              )}
            </div>

            {subjects.length === 0 ? (
              <div className="py-12 border-2 border-dashed border-slate-200 rounded-2xl text-center bg-slate-50">
                <BookOpen size={40} className="mx-auto text-slate-300 mb-3" />
                <p className="text-slate-500 font-medium">No subjects mapped yet.</p>
                <p className="text-xs text-slate-400 mt-1">Add items using the form above.</p>
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-2">
                {subjects.map((item, i) => (
                  <div key={i} className="flex items-center justify-between p-4 border border-slate-200 rounded-xl bg-white hover:border-indigo-200 transition-all group">
                    <div className="flex items-center gap-4">
                      <div className="w-10 h-10 bg-slate-50 rounded-lg flex items-center justify-center text-indigo-600 font-bold group-hover:bg-indigo-50">
                        {item.subject.charAt(0).toUpperCase()}
                      </div>
                      <div>
                        <div className="font-bold text-slate-800">{item.subject}</div>
                        <div className="text-sm text-slate-500 flex items-center gap-1.5">
                          <span className="w-1.5 h-1.5 rounded-full bg-emerald-500"></span>
                          {item.faculty || 'Unassigned'}
                        </div>
                      </div>
                    </div>
                    <button onClick={() => handleRemove(i)} className="p-2 text-slate-300 hover:text-red-500 hover:bg-red-50 rounded-lg transition-all opacity-0 group-hover:opacity-100">
                      <Trash2 size={18} />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="p-6 border-t border-slate-100 bg-slate-50 flex justify-end gap-3">
          <button onClick={onClose} className="px-5 py-2 text-slate-600 hover:bg-slate-200 rounded-xl font-bold transition-all">Cancel</button>
          <button onClick={() => onUpdate(subjects)} className="px-6 py-2 bg-indigo-600 text-white rounded-xl hover:bg-indigo-700 font-bold transition-all inline-flex items-center gap-2 shadow-lg shadow-indigo-200">
            <Save size={18} /> Save Mappings
          </button>
        </div>
      </div>
    </div>
  );
};

export default Classes;
