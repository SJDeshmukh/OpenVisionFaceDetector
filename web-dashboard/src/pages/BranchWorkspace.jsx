import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { CalendarClock, Trash2, UserPlus, Users } from 'lucide-react';
import { API_URL } from '../config';

const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

export default function BranchWorkspace() {
  const [data, setData] = useState({ branch_scopes: [], classes: [], faculty: [], assignments: [], timetable: [] });
  const [facultyLogin, setFacultyLogin] = useState({ username: '', password: '' });
  const [assignment, setAssignment] = useState({ faculty_username: '', class_id: '', subject_name: '' });
  const [entry, setEntry] = useState({ class_id: '', faculty_username: '', subject_name: '', weekday: '1', period_number: '1', start_time: '', end_time: '', room: '' });
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  const load = async () => {
    const { data: response } = await axios.get(`${API_URL}/academic/access`);
    setData({
      branch_scopes: response.branch_scopes || [], classes: response.classes || [],
      faculty: response.faculty || [], assignments: response.assignments || [], timetable: response.timetable || [],
    });
  };
  useEffect(() => { load().catch(error => setMessage(error.response?.data?.error || 'Unable to load branch workspace.')); }, []);

  const selectedAssignments = useMemo(
    () => data.assignments.filter(item => String(item.class_id) === String(entry.class_id)),
    [data.assignments, entry.class_id],
  );
  const classLabel = item => `${item.session_code || ''} · ${item.program_code || ''} · Year ${item.year_of_study || item.class_year || ''} · ${item.label || item.division || ''}`;
  const input = 'mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800';
  const card = 'rounded-xl border border-slate-200 bg-white p-5 shadow-sm';

  const createFaculty = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/auth/register`, { ...facultyLogin, role: 'faculty' });
      setFacultyLogin({ username: '', password: '' });
      setMessage('Faculty login created. Assign the faculty member to a class and subject.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to create faculty login.'); }
    finally { setBusy(false); }
  };

  const assignFaculty = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/faculty-assignments`, { ...assignment, class_id: Number(assignment.class_id) });
      setAssignment({ faculty_username: '', class_id: '', subject_name: '' });
      setMessage('Faculty, branch, year and subject association saved.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to assign faculty.'); }
    finally { setBusy(false); }
  };

  const saveTimetable = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/timetable`, {
        ...entry, class_id: Number(entry.class_id), weekday: Number(entry.weekday), period_number: Number(entry.period_number),
      });
      setEntry({ class_id: '', faculty_username: '', subject_name: '', weekday: '1', period_number: '1', start_time: '', end_time: '', room: '' });
      setMessage('Academic timetable period saved.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to save timetable period.'); }
    finally { setBusy(false); }
  };

  const remove = async (url, prompt) => {
    if (!window.confirm(prompt)) return;
    try { await axios.delete(`${API_URL}${url}`); await load(); }
    catch (error) { setMessage(error.response?.data?.error || 'Unable to remove this record.'); }
  };

  return <div className="space-y-6">
    <div><h1 className="text-2xl font-bold text-slate-800">Branch Administration</h1><p className="mt-1 text-sm text-slate-500">Manage faculty, subject ownership and academic timetable only for your assigned branches.</p></div>
    {message && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{message}</div>}
    <div className="flex flex-wrap gap-2">{data.branch_scopes.map(scope => <span key={scope.id} className="rounded-full bg-violet-50 px-3 py-1 text-xs font-semibold text-violet-700">{scope.session_code} · {scope.program_code}</span>)}</div>

    <div className="grid gap-5 xl:grid-cols-2">
      <form onSubmit={createFaculty} className={card}>
        <div className="mb-4 flex items-center gap-2"><UserPlus size={20} className="text-emerald-600"/><h2 className="font-bold text-slate-800">Register faculty login</h2></div>
        <label className="text-xs font-medium text-slate-600">Faculty email<input required type="email" className={input} value={facultyLogin.username} onChange={e => setFacultyLogin(v => ({ ...v, username: e.target.value }))}/></label>
        <label className="mt-3 block text-xs font-medium text-slate-600">Temporary password<input required minLength={8} maxLength={128} type="password" className={input} value={facultyLogin.password} onChange={e => setFacultyLogin(v => ({ ...v, password: e.target.value }))}/></label>
        <button disabled={busy} className="mt-4 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Create faculty</button>
      </form>

      <form onSubmit={assignFaculty} className={card}>
        <div className="mb-4 flex items-center gap-2"><Users size={20} className="text-violet-600"/><h2 className="font-bold text-slate-800">Assign faculty to subject and year</h2></div>
        <select required className={input} value={assignment.faculty_username} onChange={e => setAssignment(v => ({ ...v, faculty_username: e.target.value }))}><option value="">Select faculty</option>{data.faculty.map(item => <option key={item.username} value={item.username}>{item.name ? `${item.name} — ` : ''}{item.username}</option>)}</select>
        <select required className={input} value={assignment.class_id} onChange={e => setAssignment(v => ({ ...v, class_id: e.target.value }))}><option value="">Select branch, year and class</option>{data.classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</select>
        <input required maxLength={150} className={input} placeholder="Subject name" value={assignment.subject_name} onChange={e => setAssignment(v => ({ ...v, subject_name: e.target.value }))}/>
        <button disabled={busy} className="mt-4 rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Save assignment</button>
      </form>
    </div>

    <section className={card}>
      <h2 className="mb-3 font-bold text-slate-800">Faculty assignments</h2>
      <div className="divide-y rounded-lg border">{data.assignments.length === 0 ? <p className="p-4 text-sm text-slate-500">No faculty assignments configured.</p> : data.assignments.map(item => <div key={item.id} className="flex items-center justify-between gap-3 p-3"><div><strong className="text-sm text-slate-800">{item.subject_name}</strong><p className="text-xs text-slate-500">{item.faculty_username} · {item.class_label}</p></div><button onClick={() => remove(`/academic/faculty-assignments/${item.id}`, 'Remove this faculty assignment?')} className="text-red-500"><Trash2 size={16}/></button></div>)}</div>
    </section>

    <section className={card}>
      <div className="mb-4 flex items-center gap-2"><CalendarClock size={20} className="text-blue-600"/><h2 className="font-bold text-slate-800">Academic timetable</h2></div>
      <form onSubmit={saveTimetable} className="grid gap-3 md:grid-cols-4">
        <select required className={input} value={entry.class_id} onChange={e => setEntry(v => ({ ...v, class_id: e.target.value, faculty_username: '', subject_name: '' }))}><option value="">Class</option>{data.classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</select>
        <select required className={input} value={`${entry.faculty_username}|${entry.subject_name}`} onChange={e => { const [faculty_username, subject_name] = e.target.value.split('|'); setEntry(v => ({ ...v, faculty_username, subject_name })); }}><option value="|">Assigned faculty and subject</option>{selectedAssignments.map(item => <option key={item.id} value={`${item.faculty_username}|${item.subject_name}`}>{item.subject_name} — {item.faculty_username}</option>)}</select>
        <select required className={input} value={entry.weekday} onChange={e => setEntry(v => ({ ...v, weekday: e.target.value }))}>{weekdays.map((day, index) => <option key={day} value={index + 1}>{day}</option>)}</select>
        <input required type="number" min="1" max="20" className={input} placeholder="Period" value={entry.period_number} onChange={e => setEntry(v => ({ ...v, period_number: e.target.value }))}/>
        <input type="time" className={input} value={entry.start_time} onChange={e => setEntry(v => ({ ...v, start_time: e.target.value }))}/>
        <input type="time" className={input} value={entry.end_time} onChange={e => setEntry(v => ({ ...v, end_time: e.target.value }))}/>
        <input maxLength={80} className={input} placeholder="Room" value={entry.room} onChange={e => setEntry(v => ({ ...v, room: e.target.value }))}/>
        <button disabled={busy || !entry.faculty_username} className="mt-1 rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Add period</button>
      </form>
      <div className="mt-5 divide-y rounded-lg border">{data.timetable.length === 0 ? <p className="p-4 text-sm text-slate-500">No timetable periods configured.</p> : data.timetable.map(item => <div key={item.id} className="flex items-center justify-between gap-3 p-3"><div><strong className="text-sm text-slate-800">{weekdays[Number(item.weekday) - 1]} · Period {item.period_number} · {item.subject_name}</strong><p className="text-xs text-slate-500">{item.class_label} · {item.faculty_username}{item.start_time ? ` · ${item.start_time}-${item.end_time || ''}` : ''}{item.room ? ` · ${item.room}` : ''}</p></div><button onClick={() => remove(`/academic/timetable/${item.id}`, 'Delete this timetable period?')} className="text-red-500"><Trash2 size={16}/></button></div>)}</div>
    </section>
  </div>;
}
