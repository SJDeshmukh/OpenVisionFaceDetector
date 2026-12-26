import SearchableSelect from "../components/SearchableSelect";
import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { BookOpen, CalendarDays, CheckCircle2, ClipboardCheck, FlaskConical, GraduationCap, Images, Loader2, Search, Users, X, XCircle } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import { isTuitionVertical } from '../lib/businessTerminology';

const today = () => {
  const current = new Date();
  const offset = current.getTimezoneOffset() * 60000;
  return new Date(current.getTime() - offset).toISOString().slice(0, 10);
};
const unique = values => [...new Set(values.filter(value => value !== '' && value != null).map(String))];
const classValue = (item, key) => ({
  session: item.session_code || item.academic_session_id || '',
  branch: item.program_code || item.branch || '',
  year: item.year_of_study || item.class_year || '',
  semester: item.semester == null ? '' : item.semester,
  division: item.division || '',
}[key]);

const AcademicAttendance = () => {
  const { user } = useAuth();
  const isTuition = isTuitionVertical(user?.vertical);
  const [classes, setClasses] = useState([]);
  const [role, setRole] = useState('');
  const [attendanceMode, setAttendanceMode] = useState('class');
  const [examSessions, setExamSessions] = useState([]);
  const [selectedExamId, setSelectedExamId] = useState('');
  const [filters, setFilters] = useState({ session: '', branch: '', year: '', semester: '', division: '' });
  const [classId, setClassId] = useState('');
  const [subject, setSubject] = useState('');
  const [practicalId, setPracticalId] = useState('');
  const [date, setDate] = useState(today());
  const [lectureId, setLectureId] = useState('');
  const [data, setData] = useState(null);
  const [loadingScopes, setLoadingScopes] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [evidence, setEvidence] = useState([]);
  const [showEvidence, setShowEvidence] = useState(false);
  const [loadingEvidence, setLoadingEvidence] = useState(false);

  useEffect(() => {
    if (isTuition && attendanceMode !== 'class') setAttendanceMode('class');
  }, [isTuition, attendanceMode]);

  useEffect(() => {
    axios.get(`${API_URL}/bulk-attendance/academic/scopes`).then(response => {
      const rows = response.data?.classes || [];
      setClasses(rows);
      setRole(response.data?.role || '');
      if (rows.length) {
        setFilters({
          session: String(classValue(rows[0], 'session')),
          branch: String(classValue(rows[0], 'branch')),
          year: String(classValue(rows[0], 'year')),
          semester: '', division: '',
        });
      }
    }).catch(requestError => setError(requestError.response?.data?.error || 'Could not load academic attendance scopes.'))
      .finally(() => setLoadingScopes(false));
  }, []);

  const loadExamSessions = useCallback(async () => {
    if (isTuition) {
      setExamSessions([]);
      return;
    }
    try {
      const response = await axios.get(`${API_URL}/academic/exam-sessions`);
      setExamSessions(response.data?.exam_sessions || []);
    } catch {
      setExamSessions([]);
    }
  }, [isTuition]);

  useEffect(() => { loadExamSessions(); }, [loadExamSessions]);

  // Attendance may be marked from the Bulk Attendance page or another device.
  // Refresh the selected examination when this view becomes active so the
  // summary never keeps a stale pre-marking snapshot in browser history.
  useEffect(() => {
    if (attendanceMode !== 'exam' || !selectedExamId) return undefined;
    let cancelled = false;
    const refreshSelectedExam = async () => {
      try {
        const response = await axios.get(`${API_URL}/academic/exam-sessions/${selectedExamId}`);
        const updated = response.data?.exam_session;
        if (!cancelled && updated) {
          setExamSessions(current => current.map(item => (
            String(item.id) === String(updated.id) ? updated : item
          )));
        }
      } catch (requestError) {
        if (!cancelled) setError(requestError.response?.data?.error || 'Could not refresh examination attendance.');
      }
    };
    const refreshWhenVisible = () => {
      if (document.visibilityState === 'visible') refreshSelectedExam();
    };
    refreshSelectedExam();
    window.addEventListener('focus', refreshSelectedExam);
    document.addEventListener('visibilitychange', refreshWhenVisible);
    return () => {
      cancelled = true;
      window.removeEventListener('focus', refreshSelectedExam);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
    };
  }, [attendanceMode, selectedExamId]);

  const options = key => unique(classes.filter(item => {
    const order = ['session', 'branch', 'year', 'semester', 'division'];
    return order.slice(0, order.indexOf(key)).every(previous => !filters[previous] || String(classValue(item, previous)) === filters[previous]);
  }).map(item => classValue(item, key))).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  const matchingClasses = useMemo(() => classes.filter(item =>
    Object.entries(filters).every(([key, value]) => !value || String(classValue(item, key)) === value)
  ), [classes, filters]);
  const selectedClass = classes.find(item => String(item.id) === String(classId));
  const practicals = selectedClass?.practicals || [];
  const subjects = unique(selectedClass?.attendance_subjects
    || (selectedClass?.mapped_subjects || []).map(item => item.subject)).sort();
  const examsForDate = useMemo(() => {
    return examSessions.filter(item => (
      String(item.exam_date || '').slice(0, 10) === date
      && String(item.status || '').toUpperCase() !== 'CANCELLED'
    ));
  }, [examSessions, date]);
  const selectedExam = examSessions.find(item => String(item.id) === String(selectedExamId));

  useEffect(() => {
    if (matchingClasses.length === 1) setClassId(String(matchingClasses[0].id));
    else if (!matchingClasses.some(item => String(item.id) === String(classId))) setClassId('');
  }, [matchingClasses, classId]);
  useEffect(() => {
    if (subject && !subjects.includes(subject)) setSubject('');
    else if (!subject && subjects.length === 1) setSubject(subjects[0]);
  }, [classId, subject, subjects]);
  useEffect(() => {
    if (practicalId && !practicals.some(item => String(item.id) === String(practicalId))) setPracticalId('');
  }, [classId, practicalId, practicals]);

  const changeFilter = (key, value) => {
    const order = ['session', 'branch', 'year', 'semester', 'division'];
    setFilters(current => {
      const next = { ...current, [key]: value };
      order.slice(order.indexOf(key) + 1).forEach(child => { next[child] = ''; });
      return next;
    });
    setLectureId('');
  };
  const loadAttendance = async (requestedLecture = lectureId) => {
    if (attendanceMode === 'exam') return;
    if (!classId) { setData(null); return; }
    setLoading(true); setError('');
    try {
      const response = await axios.get(`${API_URL}/bulk-attendance/academic/records`, {
        params: {
          class_id: classId,
          date,
          attendance_type: attendanceMode === 'practical' ? 'PRACTICAL' : 'CLASS',
          ...(attendanceMode === 'class' && subject ? { subject } : {}),
          ...(attendanceMode === 'practical' && practicalId ? { practical_id: practicalId } : {}),
          ...(requestedLecture ? { lecture_id: requestedLecture } : {}),
        },
      });
      setData(response.data);
      setLectureId(String(response.data?.selected_lecture?.id || ''));
    } catch (requestError) {
      setData(null);
      setError(requestError.response?.data?.error || 'Could not load attendance.');
    } finally { setLoading(false); }
  };
  const openEvidence = async () => {
    const evidenceParams = attendanceMode === 'exam'
      ? (selectedExamId ? { exam_session_id: selectedExamId } : null)
      : (data?.selected_lecture?.id ? { lecture_id: data.selected_lecture.id } : null);
    if (!evidenceParams) return;
    setLoadingEvidence(true); setError('');
    try {
      const response = await axios.get(`${API_URL}/class-batch/evidence`, {
        params: evidenceParams,
      });
      setEvidence(response.data?.items || []);
      setShowEvidence(true);
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load classroom photos.');
    } finally { setLoadingEvidence(false); }
  };
  useEffect(() => { loadAttendance(''); }, [attendanceMode, classId, subject, practicalId, date]);

  useEffect(() => {
    if (attendanceMode !== 'exam') return;
    if (selectedExamId && !examsForDate.some(item => String(item.id) === String(selectedExamId))) setSelectedExamId('');
    if (!selectedExamId && examsForDate.length === 1) setSelectedExamId(String(examsForDate[0].id));
  }, [attendanceMode, examsForDate, selectedExamId]);

  const activeRecords = attendanceMode === 'exam' ? (selectedExam?.candidates || []) : (data?.records || []);
  const visibleRecords = activeRecords.filter(item => `${item.name || ''} ${item.display_id || ''} ${item.roll_number || ''}`.toLowerCase().includes(search.trim().toLowerCase()));
  const examPresent = activeRecords.filter(item => String(item.status || '').toLowerCase() === 'present').length;
  const activeSummary = attendanceMode === 'exam' ? {
    total: activeRecords.length,
    present: examPresent,
    absent: Math.max(0, activeRecords.length - examPresent),
    percentage: activeRecords.length ? Math.round((examPresent / activeRecords.length) * 1000) / 10 : 0,
  } : data?.summary;
  const title = role === 'faculty' ? 'My Academic Attendance' : role === 'branch_admin' ? 'Branch Attendance' : 'Institution Attendance';
  const scopeLabels = isTuition
    ? { session: 'academic year', branch: 'program / standard', year: 'level / year' }
    : { session: 'session', branch: 'branch', year: 'year' };
  const summaryCards = [
    ['total', 'Students', Users, 'text-blue-600 bg-blue-50'],
    ['present', 'Present', CheckCircle2, 'text-emerald-600 bg-emerald-50'],
    ['absent', 'Absent', XCircle, 'text-rose-600 bg-rose-50'],
    ['percentage', 'Attendance', GraduationCap, 'text-violet-600 bg-violet-50'],
  ];

  if (loadingScopes) return <div className="min-h-72 flex items-center justify-center text-slate-500"><Loader2 className="animate-spin mr-2" />Loading assigned academic scopes…</div>;
  return <div className="space-y-6">
    <div><h1 className="text-2xl font-bold text-slate-800">{title}</h1><p className="mt-1 text-sm text-slate-500">{isTuition ? 'Review batch and subject attendance within your assigned teaching scope.' : 'Review regular classes, practical groups, and examination rooms from one role-scoped attendance workspace.'}</p></div>
    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-2 font-semibold text-slate-800"><BookOpen size={18} className="text-violet-600" />Attendance section</div>
        <div className={`grid ${isTuition ? 'grid-cols-1' : 'grid-cols-3'} rounded-lg border border-slate-200 bg-slate-50 p-1`}>
          {(isTuition ? [['class', 'Batches', BookOpen]] : [['class', 'Classes', BookOpen], ['practical', 'Practicals', FlaskConical], ['exam', 'Exams', ClipboardCheck]]).map(([mode, label, Icon]) => <button key={mode} type="button" onClick={() => { setAttendanceMode(mode); setSubject(''); setPracticalId(''); setLectureId(''); setData(null); setSearch(''); setError(''); }} className={`inline-flex items-center justify-center gap-1.5 rounded-md px-3 py-2 text-xs font-semibold sm:text-sm ${attendanceMode === mode ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500'}`}><Icon size={15} />{label}</button>)}
        </div>
      </div>
      {attendanceMode === 'exam' ? <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <input type="date" value={date} onChange={event => { setDate(event.target.value); setSelectedExamId(''); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5" />
        <SearchableSelect value={selectedExamId} onChange={event => setSelectedExamId(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5">
          <option value="">Select assigned examination room</option>
          {examsForDate.map(item => <option key={item.id} value={item.id}>{item.start_time || 'Time not set'} · {item.exam_name} · {item.paper_name} · {item.room} · {item.status}</option>)}
        </SearchableSelect>
        {!examsForDate.length && <p className="text-sm text-slate-500 sm:col-span-2">No examination room is available to this login on the selected date.</p>}
      </div> : !classes.length ? <p className="text-sm text-slate-500">No academic class is assigned to this login yet.</p> : <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-6 gap-3">
        {['session', 'branch', 'year'].filter(key => key !== 'year' || options('year').length > 1).map(key => <SearchableSelect key={key} value={filters[key]} onChange={event => changeFilter(key, event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5 capitalize">
          <option value="">Select {scopeLabels[key]}</option>{options(key).map(value => <option key={value} value={value}>{key === 'year' ? `${isTuition ? 'Level' : 'Year'} ${value}` : value}</option>)}
        </SearchableSelect>)}
        {options('semester').length > 0 && <SearchableSelect value={filters.semester} onChange={event => changeFilter('semester', event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All semesters</option>{options('semester').map(value => <option key={value} value={value}>Semester {value}</option>)}</SearchableSelect>}
        {options('division').length > 0 && <SearchableSelect value={filters.division} onChange={event => changeFilter('division', event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">Select division</option>{options('division').map(value => <option key={value} value={value}>Division {value}</option>)}</SearchableSelect>}
        {matchingClasses.length > 1 && <SearchableSelect value={classId} onChange={event => setClassId(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">Select class</option>{matchingClasses.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</SearchableSelect>}
        <input type="date" value={date} onChange={event => { setDate(event.target.value); setLectureId(''); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5" />
      </div>}
      {attendanceMode !== 'exam' && classId && <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {attendanceMode === 'practical' ? <SearchableSelect value={practicalId} onChange={event => { setPracticalId(event.target.value); setLectureId(''); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All configured practicals</option>{practicals.map(item => <option key={item.id} value={item.id}>{item.name} · {item.subject_name}{item.session_type ? ` · ${item.session_type}` : ''}{item.room ? ` · ${item.room}` : ''}</option>)}</SearchableSelect>
          : <SearchableSelect value={subject} onChange={event => { setSubject(event.target.value); setLectureId(''); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All configured subjects</option>{subjects.map(value => <option key={value}>{value}</option>)}</SearchableSelect>}
        {data?.lectures?.length > 1 && <SearchableSelect value={lectureId} onChange={event => { setLectureId(event.target.value); loadAttendance(event.target.value); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">Select {attendanceMode === 'practical' ? 'practical session' : 'lecture'}</option>{data.lectures.map(item => <option key={item.id} value={item.id}>{item.start_time || 'Time not set'} · {item.attendance_title || item.subject} ({item.present_count || 0} present)</option>)}</SearchableSelect>}
      </div>}
    </section>
    {loading ? <div className="py-16 flex justify-center text-slate-500"><Loader2 className="animate-spin mr-2" />Loading validated attendance…</div> : ((attendanceMode === 'exam' && selectedExam) || (attendanceMode !== 'exam' && data)) && <>
      <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">{summaryCards.map(([key, label, Icon, color]) => <div key={key} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex items-center justify-between"><div><p className="text-xs text-slate-500">{label}</p><p className="mt-1 text-2xl font-bold text-slate-800">{activeSummary?.[key] || 0}{key === 'percentage' ? '%' : ''}</p></div><div className={`rounded-xl p-3 ${color}`}><Icon size={21} /></div></div>)}</div>
      <section className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="p-4 border-b border-slate-200 flex flex-col sm:flex-row sm:items-center justify-between gap-3"><div><h2 className="font-semibold text-slate-800">{attendanceMode === 'exam' ? `${selectedExam.exam_name} · ${selectedExam.paper_name}` : data.selected_lecture ? `${data.selected_lecture.attendance_title || data.selected_lecture.subject} attendance` : `No ${attendanceMode === 'practical' ? 'practical session' : 'lecture'} recorded`}</h2><p className="text-xs text-slate-500 mt-1"><CalendarDays size={13} className="inline mr-1" />{date}{attendanceMode === 'exam' ? ` · ${selectedExam.room || 'Room not set'}` : selectedClass?.label ? ` · ${selectedClass.label}` : ''}</p></div><div className="flex flex-col gap-2 sm:flex-row"><label className="relative"><Search size={16} className="absolute left-3 top-2.5 text-slate-400" /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search student or ID" className="w-full rounded-lg border border-slate-300 py-2 pl-9 pr-3 text-sm" /></label>{(attendanceMode === 'exam' || data.selected_lecture) && <button type="button" onClick={openEvidence} disabled={loadingEvidence} className="inline-flex items-center justify-center gap-2 rounded-lg border border-violet-200 bg-violet-50 px-3 py-2 text-sm font-semibold text-violet-700 disabled:opacity-60">{loadingEvidence ? <Loader2 size={16} className="animate-spin" /> : <Images size={16} />}{attendanceMode === 'exam' ? 'Exam-room photos' : 'Classroom photos'}</button>}</div></div>
        {attendanceMode !== 'exam' && !data.selected_lecture ? <p className="p-10 text-center text-sm text-slate-500">No {attendanceMode === 'practical' ? 'practical' : 'class'} attendance exists for this scope and date.</p> : <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-slate-50 text-left text-slate-500"><tr><th className="px-4 py-3">Student</th><th className="px-4 py-3">Student ID</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Validated at</th></tr></thead><tbody>{visibleRecords.map(item => <tr key={item.person_id} className="border-t border-slate-100"><td className="px-4 py-3 font-medium text-slate-800">{item.name}</td><td className="px-4 py-3 text-slate-500">{item.display_id || item.roll_number || item.person_id}</td><td className="px-4 py-3"><span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${String(item.status || '').toLowerCase() === 'present' ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'}`}>{String(item.status || '').toLowerCase() === 'present' ? 'Present' : 'Absent'}</span></td><td className="px-4 py-3 text-slate-500">{item.marked_at ? String(item.marked_at).replace('T', ' ').slice(0, 19) : '—'}</td></tr>)}</tbody></table></div>}
      </section>
    </>}
    {showEvidence && <div className="fixed inset-0 z-50 flex items-end justify-center bg-slate-950/60 p-0 sm:items-center sm:p-5" role="dialog" aria-modal="true" aria-label="Attendance evidence photos">
      <div className="max-h-[92vh] w-full overflow-hidden rounded-t-2xl bg-white shadow-2xl sm:max-w-5xl sm:rounded-2xl">
        <div className="flex items-center justify-between border-b border-slate-200 p-4"><div><h2 className="font-semibold text-slate-900">Photos taken in {attendanceMode === 'exam' ? 'the examination room' : attendanceMode === 'practical' ? 'the practical session' : 'the classroom'}</h2><p className="mt-1 text-xs text-slate-500">Final confirmed student labels for this attendance session.</p></div><button type="button" onClick={() => setShowEvidence(false)} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100" aria-label="Close photos"><X size={20} /></button></div>
        <div className="max-h-[calc(92vh-76px)] overflow-y-auto p-4">
          {!evidence.length ? <p className="py-12 text-center text-sm text-slate-500">No classroom photos were retained for this lecture.</p> : <div className="grid grid-cols-1 gap-4 md:grid-cols-2">{evidence.map(item => <article key={item.item_id} className="overflow-hidden rounded-xl border border-slate-200 bg-slate-50"><img src={`${API_URL}/class-batch/item-image/${item.item_id}?type=final`} alt={`Labelled classroom attendance photo ${item.sequence || ''}`} className="aspect-video w-full bg-slate-900 object-contain" loading="lazy" /><div className="space-y-1 p-3 text-xs text-slate-600"><p><span className="font-semibold text-slate-800">{item.recognized_count}</span> labelled · {item.detected_count} detected</p><p className="break-words">{item.student_names?.length ? item.student_names.join(', ') : 'No students confirmed in this photo'}</p><p>Submitted by {item.submitted_by || 'assigned faculty'} · {item.submitted_at ? String(item.submitted_at).replace('T', ' ').slice(0, 19) : 'time unavailable'}</p></div></article>)}</div>}
        </div>
      </div>
    </div>}
  </div>;
};

export default AcademicAttendance;
