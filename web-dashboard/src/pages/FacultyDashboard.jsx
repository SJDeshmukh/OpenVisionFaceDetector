import { useEffect, useState } from 'react';
import axios from 'axios';
import { BookOpen, CheckCircle2, GraduationCap, Loader2, ScanFace, Users } from 'lucide-react';
import { API_URL } from '../config';

const cards = [
  ['students', 'Assigned students', Users, 'text-blue-600 bg-blue-50'],
  ['assigned_classes', 'Class scopes', GraduationCap, 'text-violet-600 bg-violet-50'],
  ['assigned_subjects', 'Subjects', BookOpen, 'text-cyan-600 bg-cyan-50'],
  ['present_today', 'Present today', CheckCircle2, 'text-emerald-600 bg-emerald-50'],
  ['validated_records', 'Validated records', CheckCircle2, 'text-amber-600 bg-amber-50'],
  ['model_corrections', 'Model corrections', ScanFace, 'text-fuchsia-600 bg-fuchsia-50'],
];

const FacultyDashboard = () => {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');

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
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
          {cards.map(([key, label, Icon, color]) => (
            <div key={key} className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm flex items-center justify-between">
              <div><p className="text-sm text-slate-500">{label}</p><p className="text-3xl font-bold text-slate-800 mt-1">{data.summary?.[key] || 0}</p></div>
              <div className={`p-3 rounded-xl ${color}`}><Icon size={23} /></div>
            </div>
          ))}
        </div>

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
