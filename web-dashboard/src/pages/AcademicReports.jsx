import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import {
  BarChart3, BookOpen, CheckCircle2, ClipboardCheck, Download, FlaskConical, GraduationCap,
  Loader2, Search, ShieldCheck, UserCheck, Users, XCircle,
} from 'lucide-react';
import SearchableSelect from '../components/SearchableSelect';
import { useAuth } from '../context/AuthContext';
import { API_URL } from '../config';
import { isTuitionVertical } from '../lib/businessTerminology';
import { reportDownloadError, saveReportResponse } from '../lib/reportDownload';
import { useRealtimeRefresh } from '../hooks/useRealtimeRefresh';

const localDay = (offset = 0) => {
  const value = new Date();
  value.setDate(value.getDate() + offset);
  value.setMinutes(value.getMinutes() - value.getTimezoneOffset());
  return value.toISOString().slice(0, 10);
};
const unique = values => [...new Set(values.filter(value => value !== '' && value != null).map(String))]
  .sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
const classValue = (item, key) => ({
  session: item.session_code || item.academic_session_id || '',
  branch: item.program_code || item.branch || '',
  year: item.year_of_study || item.class_year || '',
  semester: item.semester == null ? '' : item.semester,
  division: item.division || '',
}[key]);
const classOptionLabel = item => {
  const label = item.label || `${classValue(item, 'branch')} · Year ${classValue(item, 'year')}`;
  const session = item.session_code
    ? `${item.session_code} · ${item.session_status || item.class_status || 'CONFIGURED'}`
    : 'Legacy / unmapped';
  return `${label} · ${session}`;
};
const initialFilters = { attendance_type: 'ALL', session: '', branch: '', year: '', semester: '', division: '', class_id: '', subject: '', faculty: '' };
const iconColors = {
  blue: 'text-blue-600', violet: 'text-violet-600', emerald: 'text-emerald-600',
  rose: 'text-rose-600', cyan: 'text-cyan-600', amber: 'text-amber-600', indigo: 'text-indigo-600',
};
const SummaryCard = ({ item, value, onClick }) => {
  const [key, label, icon, color] = item;
  const Icon = icon;
  return <button onClick={onClick} className="rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-violet-300 hover:shadow-md"><div className="flex items-center justify-between gap-2"><span className="text-xs text-slate-500">{label}</span><Icon size={18} className={iconColors[color]} /></div><p className="mt-2 text-2xl font-bold text-slate-800">{value || 0}{key === 'percentage' ? '%' : ''}</p></button>;
};

const AcademicReports = () => {
  const { user } = useAuth();
  const isTuition = isTuitionVertical(user?.vertical);
  const storageKey = `academic-reports:${user?.email || user?.username || user?.role || 'user'}`;
  const [classes, setClasses] = useState([]);
  const [role, setRole] = useState('');
  const [filters, setFilters] = useState(() => ({ ...initialFilters, attendance_type: isTuition ? 'CLASS' : 'ALL' }));
  const [startDate, setStartDate] = useState(localDay(-6));
  const [endDate, setEndDate] = useState(localDay());
  const [report, setReport] = useState(null);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  const [view, setView] = useState('branch');
  const [search, setSearch] = useState('');

  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || '{}');
      if (saved.filters) setFilters({ ...initialFilters, ...saved.filters, ...(isTuition ? { attendance_type: 'CLASS' } : {}) });
      if (saved.startDate) setStartDate(saved.startDate);
      if (saved.endDate) setEndDate(saved.endDate);
      if (saved.view) setView(saved.view);
    } catch { /* Ignore stale browser state. */ }
    axios.get(`${API_URL}/bulk-attendance/academic/scopes`).then(response => {
      setClasses(response.data?.classes || []);
      const nextRole = response.data?.role || '';
      setRole(nextRole);
      if (nextRole === 'faculty') setView(current => current === 'branch' || current === 'faculty' ? 'subject' : current);
      if (nextRole === 'branch_admin') setView(current => current === 'branch' ? 'faculty' : current);
    }).catch(requestError => setError(requestError.response?.data?.error || 'Could not load your academic reporting scope.'));
  }, [storageKey, isTuition]);

  useEffect(() => {
    localStorage.setItem(storageKey, JSON.stringify({ filters, startDate, endDate, view }));
  }, [storageKey, filters, startDate, endDate, view]);

  const options = key => unique(classes.filter(item => {
    const order = ['session', 'branch', 'year', 'semester', 'division'];
    return order.slice(0, order.indexOf(key)).every(previous => !filters[previous] || String(classValue(item, previous)) === filters[previous]);
  }).map(item => classValue(item, key)));
  const scopedClasses = useMemo(() => classes.filter(item => ['session', 'branch', 'year', 'semester', 'division']
    .every(key => !filters[key] || String(classValue(item, key)) === filters[key])), [classes, filters]);
  const subjects = unique([
    ...scopedClasses.flatMap(item => item.attendance_subjects || (item.mapped_subjects || []).map(mapping => mapping.subject)),
    ...scopedClasses.flatMap(item => (item.practicals || []).map(practical => practical.subject_name)),
    ...(report?.lectures || []).map(item => item.subject),
  ]);
  const facultyOptions = unique([
    filters.faculty,
    ...(report?.breakdowns?.faculty || []).map(item => item.name),
    ...(report?.lectures || []).map(item => item.faculty),
  ]);
  const maximumEnd = useMemo(() => {
    const value = new Date(`${startDate}T00:00:00`);
    value.setDate(value.getDate() + 30);
    return value.toISOString().slice(0, 10);
  }, [startDate]);

  const reportParams = (requestedPage = page, activeFilters = filters, activeStart = startDate, activeEnd = endDate) => ({
    start_date: activeStart, end_date: activeEnd, page: requestedPage, page_size: 25,
    ...Object.fromEntries(Object.entries(activeFilters).filter(([, value]) => value !== '')),
    ...(isTuition ? { attendance_type: 'CLASS' } : {}),
  });
  const loadReport = async (requestedPage = 1, activeFilters = filters, activeStart = startDate, activeEnd = endDate) => {
    if (!activeStart || !activeEnd) return;
    const activeMaximumDate = new Date(`${activeStart}T00:00:00`);
    activeMaximumDate.setDate(activeMaximumDate.getDate() + 30);
    const activeMaximum = activeMaximumDate.toISOString().slice(0, 10);
    if (activeStart > activeEnd || activeEnd > activeMaximum) {
      setError('Choose an inclusive date range of no more than 31 days.');
      return;
    }
    setLoading(true); setError('');
    try {
      const response = await axios.get(`${API_URL}/bulk-attendance/academic/reports`, { params: reportParams(requestedPage, activeFilters, activeStart, activeEnd) });
      setReport(response.data);
      setPage(requestedPage);
    } catch (requestError) {
      setReport(null);
      setError(requestError.response?.data?.error || 'Could not generate the academic report.');
    } finally { setLoading(false); }
  };
  // Scope loading is the single intended trigger; later filter edits require Generate report.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { if (classes.length) loadReport(1); }, [classes]);

  useRealtimeRefresh(() => {
    if (classes.length) loadReport(page);
  }, ['bulk-attendance', 'attendance', 'manual-attendance', 'exam-rooms', 'class-batch']);

  const changeFilter = (key, value) => {
    const order = ['session', 'branch', 'year', 'semester', 'division'];
    setFilters(current => {
      const next = { ...current, [key]: value };
      if (order.includes(key)) order.slice(order.indexOf(key) + 1).forEach(child => { next[child] = ''; });
      if (['session', 'branch', 'year', 'semester', 'division'].includes(key)) { next.subject = ''; next.class_id = ''; }
      if (key === 'attendance_type') next.subject = '';
      return next;
    });
  };
  const drillDown = (key, value) => {
    const next = { ...filters, [key]: value };
    setFilters(next);
    setView('lectures');
    loadReport(1, next);
  };
  const drillIntoDate = (selectedDate) => {
    setStartDate(selectedDate); setEndDate(selectedDate); setView('lectures');
    loadReport(1, filters, selectedDate, selectedDate);
  };
  const downloadCsv = async () => {
    setExporting(true); setError('');
    try {
      const response = await axios.get(`${API_URL}/bulk-attendance/academic/reports/export.csv`, {
        params: reportParams(1), responseType: 'blob',
      });
      saveReportResponse(response, `academic-attendance-${startDate}-to-${endDate}.csv`);
    } catch (requestError) {
      setError(await reportDownloadError(requestError, 'Could not export the academic report.'));
    } finally { setExporting(false); }
  };

  const title = role === 'faculty' ? 'My Academic Reports' : role === 'branch_admin' ? 'Branch Academic Reports' : 'Institution Academic Reports';
  const scopeFilterDefinitions = isTuition
    ? [['session', 'Academic year'], ['branch', 'Program / standard'], ['year', 'Level / year']]
    : [['session', 'Academic session'], ['branch', 'Branch / program'], ['year', 'Year of study']];
  const summary = report?.summary || {};
  const cards = [
    ['students', 'Students in scope', Users, 'blue'], ['lectures', 'Sessions conducted', BookOpen, 'violet'],
    ['present', 'Present records', CheckCircle2, 'emerald'], ['absent', 'Absent records', XCircle, 'rose'],
    ['validated', 'Validated records', ShieldCheck, 'cyan'], ['pending', 'Pending validation', UserCheck, 'amber'],
    ['percentage', 'Overall attendance', GraduationCap, 'indigo'],
  ];
  const tabs = role === 'faculty'
    ? [['subject', 'Subjects'], ['class', isTuition ? 'Batches' : 'Classes'], ['lectures', 'Session details']]
    : role === 'branch_admin'
      ? [['faculty', 'Faculty'], ['subject', 'Subjects'], ['class', isTuition ? 'Batches' : 'Classes'], ['lectures', 'Session details']]
      : [['branch', isTuition ? 'Programs / standards' : 'Branches'], ['faculty', 'Faculty'], ['subject', 'Subjects'], ['class', isTuition ? 'Batches' : 'Classes'], ['lectures', 'Session details']];
  const breakdown = report?.breakdowns?.[view] || [];
  const visibleLectures = (report?.lectures || []).filter(item => `${item.attendance_type} ${item.session_title} ${item.subject} ${item.faculty} ${item.class_label} ${item.branch}`.toLowerCase().includes(search.trim().toLowerCase()));

  return <div className="space-y-6">
    <header className="flex flex-col gap-3 xl:flex-row xl:items-end xl:justify-between">
      <div><h1 className="text-2xl font-bold text-slate-800">{title}</h1><p className="mt-1 text-sm text-slate-500">{isTuition ? 'Validated batch and subject attendance within your assigned teaching scope.' : 'Validated attendance analytics within your assigned academic access.'} Reports are limited to 31 days per query.</p></div>
      <button onClick={downloadCsv} disabled={!report || exporting} className="rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-700 shadow-sm disabled:opacity-50"><Download size={16} className="mr-2 inline" />{exporting ? 'Preparing…' : 'Export filtered CSV'}</button>
    </header>
    {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}

    <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4 flex items-center gap-2 font-semibold text-slate-800"><BarChart3 size={18} className="text-violet-600" />Report filters</div>
      {!isTuition && <div className="mb-4 grid grid-cols-2 gap-2 rounded-xl border border-slate-200 bg-slate-50 p-1 sm:grid-cols-4">
        {[
          ['ALL', 'All attendance', BarChart3],
          ['CLASS', 'Classes', BookOpen],
          ['PRACTICAL', 'Practicals', FlaskConical],
          ['EXAM', 'Exams', ClipboardCheck],
        ].map(([value, label, Icon]) => <button key={value} type="button" onClick={() => changeFilter('attendance_type', value)} className={`inline-flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold ${filters.attendance_type === value ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500'}`}><Icon size={15} />{label}</button>)}
      </div>}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
        {scopeFilterDefinitions.map(([key, label]) => <label key={key} className="space-y-1.5 text-xs font-medium text-slate-600"><span>{label}</span><SearchableSelect value={filters[key]} onChange={event => changeFilter(key, event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm"><option value="">All {label.toLowerCase()}s</option>{options(key).map(value => <option key={value} value={value}>{key === 'year' ? `${isTuition ? 'Level' : 'Year'} ${value}` : value}</option>)}</SearchableSelect></label>)}
        {options('semester').length > 0 && <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>Semester</span><SearchableSelect value={filters.semester} onChange={event => changeFilter('semester', event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm"><option value="">All semesters</option>{options('semester').map(value => <option key={value} value={value}>Semester {value}</option>)}</SearchableSelect></label>}
        {options('division').length > 0 && <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>{isTuition ? 'Group' : 'Division / section'}</span><SearchableSelect value={filters.division} onChange={event => changeFilter('division', event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm"><option value="">All {isTuition ? 'groups' : 'divisions'}</option>{options('division').map(value => <option key={value} value={value}>{isTuition ? 'Group' : 'Division'} {value}</option>)}</SearchableSelect></label>}
        <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>{isTuition ? 'Batch' : 'Class / cohort'}</span><SearchableSelect value={filters.class_id} onChange={event => changeFilter('class_id', event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm"><option value="">All {isTuition ? 'batches' : 'classes'}</option>{scopedClasses.map(item => <option key={item.id} value={item.id}>{classOptionLabel(item)}</option>)}</SearchableSelect></label>
        <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>Subject</span><SearchableSelect value={filters.subject} onChange={event => changeFilter('subject', event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm"><option value="">All subjects</option>{subjects.map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>
        {role !== 'faculty' && <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>Faculty</span><SearchableSelect aria-label="Filter reports by faculty" value={filters.faculty} onChange={event => changeFilter('faculty', event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm"><option value="">All faculty</option>{facultyOptions.map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>}
        <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>Start date</span><input type="date" value={startDate} max={endDate} onChange={event => { const nextStart = event.target.value; setStartDate(nextStart); const nextMaximum = new Date(`${nextStart}T00:00:00`); nextMaximum.setDate(nextMaximum.getDate() + 30); const nextMaximumText = nextMaximum.toISOString().slice(0, 10); if (endDate > nextMaximumText) setEndDate(nextMaximumText); }} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm" /></label>
        <label className="space-y-1.5 text-xs font-medium text-slate-600"><span>End date</span><input type="date" value={endDate} min={startDate} max={maximumEnd} onChange={event => setEndDate(event.target.value)} className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-sm" /></label>
      </div>
      <div className="mt-4 flex justify-end"><button onClick={() => loadReport(1)} className="rounded-xl bg-violet-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-violet-700">Generate report</button></div>
    </section>

    {loading ? <div className="flex min-h-56 items-center justify-center text-slate-500"><Loader2 className="mr-2 animate-spin" />Generating role-scoped report…</div> : report && <>
      <section className="grid grid-cols-2 gap-4 lg:grid-cols-4 xl:grid-cols-7">{cards.map(item => <SummaryCard key={item[0]} item={item} value={summary[item[0]]} onClick={() => setView('lectures')} />)}</section>

      <section className="rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="border-b border-slate-200 p-4"><h2 className="font-semibold text-slate-800">Daily attendance trend</h2><p className="text-xs text-slate-500">{isTuition ? 'Batch attendance across the selected period' : 'Class, practical and examination attendance across the selected period'}</p></div>
        <div className="flex min-h-44 items-end gap-2 overflow-x-auto p-5">{(report.trend || []).map(item => <button key={item.date} onClick={() => drillIntoDate(item.date)} title={`${item.date}: ${item.percentage}%`} className="group flex min-w-10 flex-1 flex-col items-center justify-end gap-2"><span className="text-[11px] font-semibold text-slate-600">{item.percentage}%</span><span className="w-full max-w-12 rounded-t bg-violet-500 transition group-hover:bg-violet-600" style={{ height: `${Math.max(4, item.percentage)}px` }} /><span className="text-[10px] text-slate-400">{item.date.slice(5)}</span></button>)}</div>
      </section>

      <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap gap-2 border-b border-slate-200 p-4">{tabs.map(([key, label]) => <button key={key} onClick={() => setView(key)} className={`rounded-lg px-3 py-2 text-sm font-semibold ${view === key ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'}`}>{label}</button>)}</div>
        {view === 'lectures' ? <>
          <div className="flex flex-col gap-3 border-b border-slate-200 p-4 sm:flex-row sm:items-center sm:justify-between"><div><h2 className="font-semibold text-slate-800">Attendance session details</h2><p className="text-xs text-slate-500">{isTuition ? 'Batch sessions remain restricted to the logged-in teaching scope.' : 'Classes, practicals and exams remain restricted to the logged-in academic scope.'}</p></div><label className="relative"><Search size={15} className="absolute left-3 top-2.5 text-slate-400" /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search attendance details" className="rounded-lg border border-slate-300 py-2 pl-9 pr-3 text-sm" /></label></div>
          <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500"><tr><th className="px-4 py-3">Type</th><th className="px-4 py-3">Date & time</th><th className="px-4 py-3">Scope</th><th className="px-4 py-3">Activity / subject</th><th className="px-4 py-3">Faculty</th><th className="px-4 py-3">Present</th><th className="px-4 py-3">Absent</th><th className="px-4 py-3">Pending</th><th className="px-4 py-3">Attendance</th></tr></thead><tbody>{visibleLectures.map(item => <tr key={item.id} className="border-t border-slate-100"><td className="px-4 py-3"><span className="rounded-full bg-violet-50 px-2 py-1 text-[11px] font-semibold text-violet-700">{item.attendance_type}</span></td><td className="whitespace-nowrap px-4 py-3">{item.date}<div className="text-xs text-slate-400">{item.start_time || 'Time not set'}</div></td><td className="px-4 py-3">{item.branch} · Year {item.year}<div className="text-xs text-slate-400">{item.semester ? `Semester ${item.semester} · ` : ''}{item.division ? `Division ${item.division}` : item.class_label}</div></td><td className="px-4 py-3 font-medium text-slate-800">{item.session_title || item.subject}<div className="text-xs font-normal text-slate-400">{item.subject}</div></td><td className="px-4 py-3 text-slate-600">{item.faculty}</td><td className="px-4 py-3 text-emerald-600">{item.present}</td><td className="px-4 py-3 text-rose-600">{item.absent}</td><td className="px-4 py-3 text-amber-600">{item.pending}</td><td className="px-4 py-3 font-semibold">{item.percentage}%</td></tr>)}</tbody></table>{!visibleLectures.length && <p className="p-10 text-center text-sm text-slate-500">No attendance sessions match these filters.</p>}</div>
          <div className="flex items-center justify-between border-t border-slate-200 p-4 text-sm text-slate-500"><span>Showing {report.pagination?.total || 0} attendance sessions</span><div className="flex items-center gap-3"><button disabled={page <= 1} onClick={() => loadReport(page - 1)} className="rounded-lg border px-3 py-2 disabled:opacity-40">Previous</button><span>Page {page} of {report.pagination?.pages || 1}</span><button disabled={page >= (report.pagination?.pages || 1)} onClick={() => loadReport(page + 1)} className="rounded-lg border px-3 py-2 disabled:opacity-40">Next</button></div></div>
        </> : <div className="overflow-x-auto"><table className="w-full text-sm"><thead className="bg-slate-50 text-left text-xs uppercase tracking-wide text-slate-500"><tr><th className="px-4 py-3">{view === 'branch' ? 'Branch' : view === 'faculty' ? 'Faculty' : view === 'subject' ? 'Subject' : 'Class'}</th><th className="px-4 py-3">Sessions</th><th className="px-4 py-3">Student records</th><th className="px-4 py-3">Present</th><th className="px-4 py-3">Absent</th><th className="px-4 py-3">Pending</th><th className="px-4 py-3">Attendance</th></tr></thead><tbody>{breakdown.map(item => <tr key={item.name} className="cursor-pointer border-t border-slate-100 hover:bg-violet-50/50" onClick={() => { if (view === 'branch') drillDown('branch', item.name); else if (view === 'subject') drillDown('subject', item.name); else if (view === 'faculty') drillDown('faculty', item.name); else if (view === 'class') drillDown('class_id', String(scopedClasses.find(entry => entry.label === item.name)?.id || '')); }}><td className="px-4 py-3 font-semibold text-slate-800">{item.name}</td><td className="px-4 py-3">{item.lectures}</td><td className="px-4 py-3">{item.students}</td><td className="px-4 py-3 text-emerald-600">{item.present}</td><td className="px-4 py-3 text-rose-600">{item.absent}</td><td className="px-4 py-3 text-amber-600">{item.pending}</td><td className="px-4 py-3 font-semibold">{item.percentage}%</td></tr>)}</tbody></table>{!breakdown.length && <p className="p-10 text-center text-sm text-slate-500">No reporting data is available for this period.</p>}</div>}
      </section>
    </>}
  </div>;
};

export default AcademicReports;
