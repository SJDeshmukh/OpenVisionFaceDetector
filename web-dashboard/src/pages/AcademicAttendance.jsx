import SearchableSelect from "../components/SearchableSelect";
import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { BookOpen, CalendarDays, CheckCircle2, GraduationCap, Loader2, Search, Users, XCircle } from 'lucide-react';
import { API_URL } from '../config';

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
  const [classes, setClasses] = useState([]);
  const [role, setRole] = useState('');
  const [filters, setFilters] = useState({ session: '', branch: '', year: '', semester: '', division: '' });
  const [classId, setClassId] = useState('');
  const [subject, setSubject] = useState('');
  const [date, setDate] = useState(today());
  const [lectureId, setLectureId] = useState('');
  const [data, setData] = useState(null);
  const [loadingScopes, setLoadingScopes] = useState(true);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');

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

  const options = key => unique(classes.filter(item => {
    const order = ['session', 'branch', 'year', 'semester', 'division'];
    return order.slice(0, order.indexOf(key)).every(previous => !filters[previous] || String(classValue(item, previous)) === filters[previous]);
  }).map(item => classValue(item, key))).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  const matchingClasses = useMemo(() => classes.filter(item =>
    Object.entries(filters).every(([key, value]) => !value || String(classValue(item, key)) === value)
  ), [classes, filters]);
  const selectedClass = classes.find(item => String(item.id) === String(classId));
  const subjects = unique(selectedClass?.attendance_subjects || (selectedClass?.mapped_subjects || []).map(item => item.subject)).sort();

  useEffect(() => {
    if (matchingClasses.length === 1) setClassId(String(matchingClasses[0].id));
    else if (!matchingClasses.some(item => String(item.id) === String(classId))) setClassId('');
  }, [matchingClasses, classId]);
  useEffect(() => {
    if (subject && !subjects.includes(subject)) setSubject('');
  }, [classId, subject, subjects]);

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
    if (!classId) { setData(null); return; }
    setLoading(true); setError('');
    try {
      const response = await axios.get(`${API_URL}/bulk-attendance/academic/records`, {
        params: { class_id: classId, date, ...(subject ? { subject } : {}), ...(requestedLecture ? { lecture_id: requestedLecture } : {}) },
      });
      setData(response.data);
      setLectureId(String(response.data?.selected_lecture?.id || ''));
    } catch (requestError) {
      setData(null);
      setError(requestError.response?.data?.error || 'Could not load attendance.');
    } finally { setLoading(false); }
  };
  useEffect(() => { loadAttendance(''); }, [classId, subject, date]);

  const visibleRecords = (data?.records || []).filter(item => `${item.name || ''} ${item.display_id || ''}`.toLowerCase().includes(search.trim().toLowerCase()));
  const title = role === 'faculty' ? 'My Academic Attendance' : role === 'branch_admin' ? 'Branch Attendance' : 'Institution Attendance';
  const summaryCards = [
    ['total', 'Students', Users, 'text-blue-600 bg-blue-50'],
    ['present', 'Present', CheckCircle2, 'text-emerald-600 bg-emerald-50'],
    ['absent', 'Absent', XCircle, 'text-rose-600 bg-rose-50'],
    ['percentage', 'Attendance', GraduationCap, 'text-violet-600 bg-violet-50'],
  ];

  if (loadingScopes) return <div className="min-h-72 flex items-center justify-center text-slate-500"><Loader2 className="animate-spin mr-2" />Loading assigned academic scopes…</div>;
  return <div className="space-y-6">
    <div><h1 className="text-2xl font-bold text-slate-800">{title}</h1><p className="mt-1 text-sm text-slate-500">Choose the academic scope from left to right. Semester and division appear only when configured.</p></div>
    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
    <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4">
      <div className="flex items-center gap-2 font-semibold text-slate-800"><BookOpen size={18} className="text-violet-600" />Attendance scope</div>
      {!classes.length ? <p className="text-sm text-slate-500">No academic class is assigned to this login yet.</p> : <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-6 gap-3">
        {['session', 'branch', 'year'].map(key => <SearchableSelect key={key} value={filters[key]} onChange={event => changeFilter(key, event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5 capitalize">
          <option value="">Select {key}</option>{options(key).map(value => <option key={value} value={value}>{key === 'year' ? `Year ${value}` : value}</option>)}
        </SearchableSelect>)}
        {options('semester').length > 0 && <SearchableSelect value={filters.semester} onChange={event => changeFilter('semester', event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All semesters</option>{options('semester').map(value => <option key={value} value={value}>Semester {value}</option>)}</SearchableSelect>}
        {options('division').length > 0 && <SearchableSelect value={filters.division} onChange={event => changeFilter('division', event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">Select division</option>{options('division').map(value => <option key={value} value={value}>Division {value}</option>)}</SearchableSelect>}
        {matchingClasses.length > 1 && <SearchableSelect value={classId} onChange={event => setClassId(event.target.value)} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">Select class</option>{matchingClasses.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</SearchableSelect>}
        <input type="date" value={date} onChange={event => { setDate(event.target.value); setLectureId(''); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5" />
      </div>}
      {classId && <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <SearchableSelect value={subject} onChange={event => { setSubject(event.target.value); setLectureId(''); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">All configured subjects</option>{subjects.map(value => <option key={value}>{value}</option>)}</SearchableSelect>
        {data?.lectures?.length > 1 && <SearchableSelect value={lectureId} onChange={event => { setLectureId(event.target.value); loadAttendance(event.target.value); }} className="rounded-lg border border-slate-300 bg-white px-3 py-2.5"><option value="">Select lecture</option>{data.lectures.map(item => <option key={item.id} value={item.id}>{item.start_time || 'Time not set'} · {item.subject}</option>)}</SearchableSelect>}
      </div>}
    </section>
    {loading ? <div className="py-16 flex justify-center text-slate-500"><Loader2 className="animate-spin mr-2" />Loading validated attendance…</div> : data && <>
      <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">{summaryCards.map(([key, label, Icon, color]) => <div key={key} className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm flex items-center justify-between"><div><p className="text-xs text-slate-500">{label}</p><p className="mt-1 text-2xl font-bold text-slate-800">{data.summary?.[key] || 0}{key === 'percentage' ? '%' : ''}</p></div><div className={`rounded-xl p-3 ${color}`}><Icon size={21} /></div></div>)}</div>
      <section className="rounded-xl border border-slate-200 bg-white shadow-sm overflow-hidden">
        <div className="p-4 border-b border-slate-200 flex flex-col sm:flex-row sm:items-center justify-between gap-3"><div><h2 className="font-semibold text-slate-800">{data.selected_lecture ? `${data.selected_lecture.subject} attendance` : 'No lecture recorded'}</h2><p className="text-xs text-slate-500 mt-1"><CalendarDays size={13} className="inline mr-1" />{date}{selectedClass?.label ? ` · ${selectedClass.label}` : ''}</p></div><label className="relative"><Search size={16} className="absolute left-3 top-2.5 text-slate-400" /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search student or ID" className="rounded-lg border border-slate-300 py-2 pl-9 pr-3 text-sm" /></label></div>
        {!data.selected_lecture ? <p className="p-10 text-center text-sm text-slate-500">No lecture attendance exists for this scope and date.</p> : <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-slate-50 text-left text-slate-500"><tr><th className="px-4 py-3">Student</th><th className="px-4 py-3">Student ID</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Validated at</th></tr></thead><tbody>{visibleRecords.map(item => <tr key={item.person_id} className="border-t border-slate-100"><td className="px-4 py-3 font-medium text-slate-800">{item.name}</td><td className="px-4 py-3 text-slate-500">{item.display_id || item.person_id}</td><td className="px-4 py-3"><span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${item.status === 'present' ? 'bg-emerald-100 text-emerald-700' : 'bg-rose-100 text-rose-700'}`}>{item.status === 'present' ? 'Present' : 'Absent'}</span></td><td className="px-4 py-3 text-slate-500">{item.marked_at ? String(item.marked_at).replace('T', ' ').slice(0, 19) : '—'}</td></tr>)}</tbody></table></div>}
      </section>
    </>}
  </div>;
};

export default AcademicAttendance;
