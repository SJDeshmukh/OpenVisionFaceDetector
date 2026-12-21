import { useEffect, useState } from 'react';
import axios from 'axios';
import { BookOpen, CheckCircle2, ChevronRight, GraduationCap, Loader2, ScanFace, Users } from 'lucide-react';
import { API_URL } from '../config';

const cards = [
  ['students', 'Assigned students', Users, 'text-blue-600 bg-blue-50'],
  ['assigned_classes', 'Class scopes', GraduationCap, 'text-violet-600 bg-violet-50'],
  ['assigned_subjects', 'Subjects', BookOpen, 'text-cyan-600 bg-cyan-50'],
  ['present_today', 'Present today', CheckCircle2, 'text-emerald-600 bg-emerald-50'],
  ['validated_records', 'Validated records', CheckCircle2, 'text-amber-600 bg-amber-50'],
  ['model_corrections', 'Model corrections', ScanFace, 'text-fuchsia-600 bg-fuchsia-50'],
];

const cardNames = Object.fromEntries(cards.map(([key, label]) => [key, label]));
const scopeLabel = item => [
  item.branch,
  item.class_year ? `Year ${item.class_year}` : '',
  item.semester != null && item.semester !== '' ? `Semester ${item.semester}` : '',
  item.division ? `Division ${item.division}` : '',
].filter(Boolean).join(' · ') || 'Scope not specified';
const formatTimestamp = value => value ? String(value).replace('T', ' ').slice(0, 19) : '—';

const EmptyState = ({ children }) => (
  <div className="py-10 text-center text-sm text-slate-500">{children}</div>
);

const DetailTable = ({ headings, children }) => (
  <div className="overflow-x-auto">
    <table className="w-full text-sm">
      <thead className="bg-slate-50 text-left text-xs font-medium uppercase tracking-wide text-slate-500">
        <tr>{headings.map((heading, index) => <th key={`${heading}-${index}`} className="px-4 py-3">{heading}</th>)}</tr>
      </thead>
      <tbody>{children}</tbody>
    </table>
  </div>
);

const FacultyDashboardDetails = ({ section, details }) => {
  const rows = details?.[section] || [];
  if (!rows.length) return <EmptyState>No {cardNames[section]?.toLowerCase()} data is available yet.</EmptyState>;

  if (section === 'students') return <DetailTable headings={['Student', 'Student ID', 'Academic scope']}>
    {rows.map(item => <tr key={item.id} className="border-t border-slate-100">
      <td className="px-4 py-3 font-medium text-slate-800">{item.name || 'Unnamed student'}</td>
      <td className="px-4 py-3 text-slate-600">{item.display_id || item.id}</td>
      <td className="px-4 py-3 text-slate-600">{scopeLabel(item)}</td>
    </tr>)}
  </DetailTable>;

  if (section === 'assigned_classes') return <DetailTable headings={['Session', 'Class scope', 'Subjects']}>
    {rows.map(item => <tr key={item.id} className="border-t border-slate-100">
      <td className="px-4 py-3 text-slate-600">{item.session || '—'}</td>
      <td className="px-4 py-3"><p className="font-medium text-slate-800">{scopeLabel(item)}</p>{item.program && <p className="mt-0.5 text-xs text-slate-500">{item.program}</p>}</td>
      <td className="px-4 py-3 text-slate-600">{item.subjects?.join(', ') || 'No subject assigned'}</td>
    </tr>)}
  </DetailTable>;

  if (section === 'assigned_subjects') return <DetailTable headings={['Subject', 'Assigned scopes', 'Classes']}>
    {rows.map(item => <tr key={item.name} className="border-t border-slate-100">
      <td className="px-4 py-3 font-medium text-slate-800">{item.name}</td>
      <td className="px-4 py-3 text-slate-600">{item.scope_count}</td>
      <td className="px-4 py-3 text-slate-600">{item.scopes?.join(', ') || '—'}</td>
    </tr>)}
  </DetailTable>;

  if (section === 'present_today') return <DetailTable headings={['Student', 'Student ID', 'Subject', 'Class', 'Marked at']}>
    {rows.map((item, index) => <tr key={`${item.lecture_id}-${item.person_id}-${index}`} className="border-t border-slate-100">
      <td className="px-4 py-3 font-medium text-slate-800">{item.student}</td>
      <td className="px-4 py-3 text-slate-600">{item.display_id || item.person_id}</td>
      <td className="px-4 py-3 text-slate-700">{item.subject}</td>
      <td className="px-4 py-3 text-slate-600">{scopeLabel(item)}</td>
      <td className="px-4 py-3 text-slate-600">{formatTimestamp(item.marked_at)}</td>
    </tr>)}
  </DetailTable>;

  if (section === 'validated_records') return <DetailTable headings={['Student', 'Subject', 'Lecture', 'Status', 'Validated at']}>
    {rows.map((item, index) => <tr key={`${item.lecture_id}-${item.person_id}-${index}`} className="border-t border-slate-100">
      <td className="px-4 py-3"><p className="font-medium text-slate-800">{item.student}</p><p className="text-xs text-slate-500">{item.display_id || item.person_id}</p></td>
      <td className="px-4 py-3 text-slate-700">{item.subject}</td>
      <td className="px-4 py-3 text-slate-600">{item.lecture_date}{item.start_time ? ` · ${item.start_time}` : ''}</td>
      <td className="px-4 py-3"><span className={`rounded-full px-2.5 py-1 text-xs font-medium ${item.status === 'present' ? 'bg-emerald-50 text-emerald-700' : 'bg-rose-50 text-rose-700'}`}>{item.status === 'present' ? 'Present' : 'Absent'}</span></td>
      <td className="px-4 py-3 text-slate-600">{formatTimestamp(item.marked_at)}</td>
    </tr>)}
  </DetailTable>;

  return <DetailTable headings={['Student', 'Student ID', 'Academic scope', 'Corrected at']}>
    {rows.map(item => <tr key={item.id} className="border-t border-slate-100">
      <td className="px-4 py-3 font-medium text-slate-800">{item.student}</td>
      <td className="px-4 py-3 text-slate-600">{item.display_id || item.person_id}</td>
      <td className="px-4 py-3 text-slate-600">{scopeLabel(item)}</td>
      <td className="px-4 py-3 text-slate-600">{formatTimestamp(item.corrected_at)}</td>
    </tr>)}
  </DetailTable>;
};

const FacultyDashboard = () => {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [activeCard, setActiveCard] = useState('students');

  useEffect(() => {
    let active = true;
    axios.get(`${API_URL}/bulk-attendance/faculty/dashboard`)
      .then(response => { if (active) setData(response.data); })
      .catch(err => { if (active) setError(err.response?.data?.error || 'Could not load your dashboard'); });
    return () => { active = false; };
  }, []);

  if (!data && !error) {
    return <div className="min-h-72 flex items-center justify-center text-slate-500"><Loader2 className="animate-spin mr-2" /> Loading your assigned data…</div>;
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-slate-800">Faculty Dashboard</h1>
        <p className="text-sm text-slate-500 mt-1">Only validated attendance and students from your assigned academic scopes are shown.</p>
      </div>
      {error && <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-rose-700">{error}</div>}
      {data && <>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {cards.map(([key, label, Icon, color]) => {
            const selected = activeCard === key;
            return <button
              key={key}
              type="button"
              aria-pressed={selected}
              aria-controls="faculty-dashboard-details"
              onClick={() => setActiveCard(key)}
              className={`group flex items-center justify-between rounded-xl border bg-white p-5 text-left shadow-sm transition focus:outline-none focus:ring-2 focus:ring-violet-500 focus:ring-offset-2 ${selected ? 'border-violet-400 ring-1 ring-violet-200' : 'border-slate-200 hover:border-violet-300 hover:shadow-md'}`}
            >
              <div><p className="text-sm text-slate-500">{label}</p><p className="mt-1 text-3xl font-bold text-slate-800">{data.summary?.[key] || 0}</p></div>
              <div className="flex items-center gap-3">
                <div className={`rounded-xl p-3 ${color}`}><Icon size={23} /></div>
                <ChevronRight size={18} className={`transition-transform ${selected ? 'translate-x-0 text-violet-600' : '-translate-x-1 text-slate-300 group-hover:translate-x-0 group-hover:text-violet-500'}`} />
              </div>
            </button>;
          })}
        </div>

        <section id="faculty-dashboard-details" className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm" aria-live="polite">
          <div className="flex items-center justify-between border-b border-slate-200 px-5 py-4">
            <div>
              <h2 className="font-semibold text-slate-800">{cardNames[activeCard]}</h2>
              <p className="mt-0.5 text-xs text-slate-500">Showing data from your assigned academic scopes only.</p>
            </div>
            <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-medium text-slate-600">{data.details?.[activeCard]?.length || 0} shown</span>
          </div>
          <FacultyDashboardDetails section={activeCard} details={data.details} />
        </section>

        <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
          <section className="xl:col-span-2 rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            <h2 className="font-bold text-slate-800 mb-4">Recent validated lectures</h2>
            {data.recent_lectures?.length ? (
              <div className="overflow-x-auto"><table className="w-full text-sm">
                <thead><tr className="border-b text-left text-slate-500"><th className="py-3">Date</th><th>Class</th><th>Subject</th><th className="text-right">Present</th><th className="text-right">Validated</th></tr></thead>
                <tbody>{data.recent_lectures.map(item => <tr key={item.id} className="border-b border-slate-100 last:border-0">
                  <td className="py-3 text-slate-600">{item.lecture_date}</td>
                  <td className="text-slate-700">{[item.branch, `Year ${item.class_year}`, item.division].filter(Boolean).join(' · ')}</td>
                  <td className="font-medium text-slate-800">{item.subject}</td>
                  <td className="text-right text-emerald-600 font-semibold">{item.present}</td>
                  <td className="text-right text-slate-700">{item.validated}</td>
                </tr>)}</tbody>
              </table></div>
            ) : <p className="text-sm text-slate-500 py-8 text-center">No validated lectures yet.</p>}
          </section>
          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            <h2 className="font-bold text-slate-800 mb-4">My subjects</h2>
            <div className="flex flex-wrap gap-2">{data.subjects?.length
              ? data.subjects.map(subject => <span key={subject} className="rounded-full bg-violet-50 px-3 py-1.5 text-sm font-medium text-violet-700 border border-violet-100">{subject}</span>)
              : <p className="text-sm text-slate-500">No subjects assigned.</p>}
            </div>
          </section>
        </div>
      </>}
    </div>
  );
};

export default FacultyDashboard;
