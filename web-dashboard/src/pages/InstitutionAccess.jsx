import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { GraduationCap, Plus, ShieldCheck, Trash2, UserPlus, Users } from 'lucide-react';
import { useAuth } from '../context/AuthContext';

const API_URL = import.meta.env.VITE_API_URL || '/api';
const adminRoles = new Set(['super_admin', 'vendor_admin', 'admin', 'owner']);
const emptyScope = { academic_session_id: '', year_of_study: '' };
const emptyBranchScope = { academic_session_id: '', program_id: '' };

export default function InstitutionAccess() {
  const { user } = useAuth();
  const isInstitutionAdmin = adminRoles.has(user?.role);
  const isYearAdmin = user?.role === 'year_admin';
  const [data, setData] = useState({ scopes: [], branch_scopes: [], classes: [], faculty: [], assignments: [], timetable: [] });
  const [config, setConfig] = useState({ sessions: [], programs: [] });
  const [yearAdmin, setYearAdmin] = useState({ username: '', password: '', scopes: [{ ...emptyScope }] });
  const [editingUsername, setEditingUsername] = useState('');
  const [branchAdmin, setBranchAdmin] = useState({ username: '', password: '', scopes: [{ ...emptyBranchScope }] });
  const [editingBranchUsername, setEditingBranchUsername] = useState('');
  const [facultyLogin, setFacultyLogin] = useState({ username: '', password: '' });
  const [assignment, setAssignment] = useState({ faculty_username: '', class_id: '', subject_name: '' });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');

  const load = async () => {
    const requests = [axios.get(`${API_URL}/academic/access`)];
    if (isInstitutionAdmin) requests.push(axios.get(`${API_URL}/academic/config`));
    const [access, academic] = await Promise.all(requests);
    setData({
      scopes: access.data?.scopes || [], branch_scopes: access.data?.branch_scopes || [], classes: access.data?.classes || [],
      faculty: access.data?.faculty || [], assignments: access.data?.assignments || [], timetable: access.data?.timetable || [],
    });
    if (academic) setConfig({ sessions: academic.data?.sessions || [], programs: academic.data?.programs || [] });
  };

  useEffect(() => {
    load().catch(e => setMessage(e.response?.data?.error || 'Unable to load institution access.'));
  }, [user?.username, user?.role]);

  const yearAdmins = useMemo(() => {
    const grouped = new Map();
    data.scopes.forEach(scope => {
      const current = grouped.get(scope.username) || [];
      current.push(scope);
      grouped.set(scope.username, current);
    });
    return [...grouped.entries()];
  }, [data.scopes]);

  const branchAdmins = useMemo(() => {
    const grouped = new Map();
    data.branch_scopes.forEach(scope => grouped.set(scope.username, [...(grouped.get(scope.username) || []), scope]));
    return [...grouped.entries()];
  }, [data.branch_scopes]);

  const setScope = (index, field, value) => setYearAdmin(current => ({
    ...current,
    scopes: current.scopes.map((scope, i) => i === index ? { ...scope, [field]: value } : scope),
  }));

  const saveYearAdmin = async e => {
    e.preventDefault(); setBusy(true); setMessage('');
    try {
      const scopes = yearAdmin.scopes.map(scope => ({
          academic_session_id: Number(scope.academic_session_id),
          program_id: null,
          year_of_study: Number(scope.year_of_study),
      }));
      if (editingUsername) {
        await axios.put(`${API_URL}/academic/year-admins/${encodeURIComponent(editingUsername)}/scopes`, { scopes });
      } else {
        await axios.post(`${API_URL}/academic/year-admins`, { ...yearAdmin, scopes });
      }
      setYearAdmin({ username: '', password: '', scopes: [{ ...emptyScope }] });
      setEditingUsername('');
      setMessage(editingUsername ? 'Year Admin scopes updated successfully.' : 'Year Admin created and scoped successfully.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to create Year Admin.'); }
    finally { setBusy(false); }
  };

  const setBranchScope = (index, field, value) => setBranchAdmin(current => ({
    ...current,
    scopes: current.scopes.map((scope, i) => i === index ? { ...scope, [field]: value } : scope),
  }));

  const saveBranchAdmin = async e => {
    e.preventDefault(); setBusy(true); setMessage('');
    try {
      const scopes = branchAdmin.scopes.map(scope => ({
        academic_session_id: Number(scope.academic_session_id), program_id: Number(scope.program_id),
      }));
      if (editingBranchUsername) {
        await axios.put(`${API_URL}/academic/branch-admins/${encodeURIComponent(editingBranchUsername)}/scopes`, { scopes });
      } else {
        await axios.post(`${API_URL}/academic/branch-admins`, { ...branchAdmin, scopes });
      }
      setBranchAdmin({ username: '', password: '', scopes: [{ ...emptyBranchScope }] });
      setEditingBranchUsername('');
      setMessage(editingBranchUsername ? 'Branch Admin scopes updated.' : 'Branch Admin created successfully.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to save Branch Admin.'); }
    finally { setBusy(false); }
  };

  const createFaculty = async e => {
    e.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/auth/register`, { ...facultyLogin, role: 'faculty' });
      setFacultyLogin({ username: '', password: '' });
      setMessage('Faculty login created. You can now assign subjects.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to create faculty login.'); }
    finally { setBusy(false); }
  };

  const assign = async e => {
    e.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/faculty-assignments`, { ...assignment, class_id: Number(assignment.class_id) });
      setAssignment({ faculty_username: '', class_id: '', subject_name: '' });
      setMessage('Faculty assigned to the class and subject.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to assign faculty.'); }
    finally { setBusy(false); }
  };

  const removeAssignment = async id => {
    if (!window.confirm('Remove this faculty subject assignment?')) return;
    try { await axios.delete(`${API_URL}/academic/faculty-assignments/${id}`); await load(); }
    catch (e) { setMessage(e.response?.data?.error || 'Unable to remove assignment.'); }
  };

  const removeYearAdmin = async username => {
    if (!window.confirm(`Delete Year Admin ${username}?`)) return;
    try { await axios.delete(`${API_URL}/academic/year-admins/${encodeURIComponent(username)}`); await load(); }
    catch (e) { setMessage(e.response?.data?.error || 'Unable to delete Year Admin.'); }
  };

  const removeBranchAdmin = async username => {
    if (!window.confirm(`Delete Branch Admin ${username}?`)) return;
    try { await axios.delete(`${API_URL}/academic/branch-admins/${encodeURIComponent(username)}`); await load(); }
    catch (e) { setMessage(e.response?.data?.error || 'Unable to delete Branch Admin.'); }
  };

  const editBranchAdmin = (username, scopes) => {
    setEditingBranchUsername(username);
    setBranchAdmin({ username, password: '', scopes: scopes.map(scope => ({
      academic_session_id: String(scope.academic_session_id), program_id: String(scope.program_id),
    })) });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const editYearAdmin = (username, scopes) => {
    setEditingUsername(username);
    setYearAdmin({
      username, password: '',
      scopes: scopes.map(scope => ({
        academic_session_id: String(scope.academic_session_id),
        year_of_study: String(scope.year_of_study),
      })),
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const input = 'mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800';
  const card = 'rounded-xl border border-slate-200 bg-white p-5 shadow-sm';

  return <div className="space-y-6">
    <div>
      <h1 className="text-2xl font-bold text-slate-800">{isYearAdmin ? 'Year Administration' : 'Institution Access'}</h1>
      <p className="mt-1 text-sm text-slate-500">{isYearAdmin ? 'Monitor your assigned year across every branch and prepare promotion queues.' : 'Configure Year Admins across all branches and Branch Admins for specific programs.'}</p>
    </div>
    {message && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{message}</div>}

    {isYearAdmin && <section className={card}>
      <div className="mb-3 flex items-center gap-2"><GraduationCap size={20} className="text-indigo-600"/><h2 className="font-bold text-slate-800">Assigned years and branches</h2></div>
      <div className="flex flex-wrap gap-2">{data.scopes.map(scope => <span key={scope.id} className="rounded-full bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-700">{scope.session_code} · All branches · Year {scope.year_of_study}</span>)}</div>
      <div className="mt-4 grid gap-3 sm:grid-cols-3"><div className="rounded-lg bg-slate-50 p-3"><strong className="text-xl text-slate-800">{data.classes.length}</strong><p className="text-xs text-slate-500">Classes in scope</p></div><div className="rounded-lg bg-slate-50 p-3"><strong className="text-xl text-slate-800">{data.assignments.length}</strong><p className="text-xs text-slate-500">Faculty assignments</p></div><div className="rounded-lg bg-slate-50 p-3"><strong className="text-xl text-slate-800">{data.timetable?.length || 0}</strong><p className="text-xs text-slate-500">Timetable periods</p></div></div>
    </section>}

    {isInstitutionAdmin && <div className="grid gap-5 xl:grid-cols-2">
      <form onSubmit={saveYearAdmin} className={card}>
        <div className="mb-4 flex items-center gap-2"><ShieldCheck className="text-indigo-600" size={20}/><h2 className="font-bold text-slate-800">Create Year Admin</h2></div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-xs font-medium text-slate-600">Login email<input required disabled={Boolean(editingUsername)} type="email" className={input} value={yearAdmin.username} onChange={e => setYearAdmin(v => ({ ...v, username: e.target.value }))}/></label>
          {!editingUsername && <label className="text-xs font-medium text-slate-600">Temporary password<input required minLength={8} maxLength={128} type="password" className={input} value={yearAdmin.password} onChange={e => setYearAdmin(v => ({ ...v, password: e.target.value }))}/></label>}
        </div>
        <div className="mt-4 space-y-3">
          {yearAdmin.scopes.map((scope, index) => {
            const maximumYears = Math.max(1, ...config.programs.filter(p => p.is_active).map(p => Number(p.duration_years || 1)));
            const years = Array.from({ length: maximumYears }, (_, i) => i + 1);
            return <div key={index} className="grid gap-2 rounded-lg bg-slate-50 p-3 sm:grid-cols-[1fr_120px_auto]">
              <select required className={input} value={scope.academic_session_id} onChange={e => setScope(index, 'academic_session_id', e.target.value)}><option value="">Session</option>{config.sessions.map(s => <option key={s.id} value={s.id}>{s.code}</option>)}</select>
              <select required className={input} value={scope.year_of_study} onChange={e => setScope(index, 'year_of_study', e.target.value)}><option value="">Year</option>{years.map(y => <option key={y} value={y}>Year {y}</option>)}</select>
              {yearAdmin.scopes.length > 1 && <button type="button" aria-label="Remove scope" onClick={() => setYearAdmin(v => ({ ...v, scopes: v.scopes.filter((_, i) => i !== index) }))} className="mt-1 text-red-500"><Trash2 size={18}/></button>}
            </div>;
          })}
        </div>
        <div className="mt-3 flex flex-wrap gap-2"><button type="button" onClick={() => setYearAdmin(v => ({ ...v, scopes: [...v.scopes, { ...emptyScope }] }))} className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm"><Plus size={15}/>Add scope</button><button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{editingUsername ? 'Save scopes' : 'Create Year Admin'}</button>{editingUsername && <button type="button" onClick={() => { setEditingUsername(''); setYearAdmin({ username: '', password: '', scopes: [{ ...emptyScope }] }); }} className="rounded-lg border px-4 py-2 text-sm">Cancel</button>}</div>
      </form>

      <form onSubmit={saveBranchAdmin} className={card}>
        <div className="mb-4 flex items-center gap-2"><ShieldCheck className="text-violet-600" size={20}/><h2 className="font-bold text-slate-800">Create Branch Admin</h2></div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-xs font-medium text-slate-600">Login email<input required disabled={Boolean(editingBranchUsername)} type="email" className={input} value={branchAdmin.username} onChange={e => setBranchAdmin(v => ({ ...v, username: e.target.value }))}/></label>
          {!editingBranchUsername && <label className="text-xs font-medium text-slate-600">Temporary password<input required minLength={8} maxLength={128} type="password" className={input} value={branchAdmin.password} onChange={e => setBranchAdmin(v => ({ ...v, password: e.target.value }))}/></label>}
        </div>
        <div className="mt-4 space-y-3">{branchAdmin.scopes.map((scope, index) => <div key={index} className="grid gap-2 rounded-lg bg-slate-50 p-3 sm:grid-cols-[1fr_1fr_auto]">
          <select required className={input} value={scope.academic_session_id} onChange={e => setBranchScope(index, 'academic_session_id', e.target.value)}><option value="">Session</option>{config.sessions.map(s => <option key={s.id} value={s.id}>{s.code}</option>)}</select>
          <select required className={input} value={scope.program_id} onChange={e => setBranchScope(index, 'program_id', e.target.value)}><option value="">Branch / program</option>{config.programs.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.code} — {p.name}</option>)}</select>
          {branchAdmin.scopes.length > 1 && <button type="button" onClick={() => setBranchAdmin(v => ({ ...v, scopes: v.scopes.filter((_, i) => i !== index) }))} className="mt-1 text-red-500"><Trash2 size={18}/></button>}
        </div>)}</div>
        <div className="mt-3 flex flex-wrap gap-2"><button type="button" onClick={() => setBranchAdmin(v => ({ ...v, scopes: [...v.scopes, { ...emptyBranchScope }] }))} className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm"><Plus size={15}/>Add branch</button><button disabled={busy} className="rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white">{editingBranchUsername ? 'Save scopes' : 'Create Branch Admin'}</button>{editingBranchUsername && <button type="button" onClick={() => { setEditingBranchUsername(''); setBranchAdmin({ username: '', password: '', scopes: [{ ...emptyBranchScope }] }); }} className="rounded-lg border px-4 py-2 text-sm">Cancel</button>}</div>
      </form>

      <form onSubmit={createFaculty} className={card}>
        <div className="mb-4 flex items-center gap-2"><UserPlus className="text-emerald-600" size={20}/><h2 className="font-bold text-slate-800">Register Faculty Login</h2></div>
        <label className="block text-xs font-medium text-slate-600">Faculty email<input required type="email" className={input} value={facultyLogin.username} onChange={e => setFacultyLogin(v => ({ ...v, username: e.target.value }))}/></label>
        <label className="mt-3 block text-xs font-medium text-slate-600">Temporary password<input required minLength={8} maxLength={128} type="password" className={input} value={facultyLogin.password} onChange={e => setFacultyLogin(v => ({ ...v, password: e.target.value }))}/></label>
        <button disabled={busy} className="mt-4 rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Create Faculty</button>
      </form>
    </div>}

    {isInstitutionAdmin && <section className={card}>
      <div className="mb-3 flex items-center gap-2"><GraduationCap size={20} className="text-indigo-600"/><h2 className="font-bold text-slate-800">Year Admin scopes</h2></div>
      {yearAdmins.length === 0 ? <p className="text-sm text-slate-500">No Year Admins configured yet.</p> : <div className="grid gap-3 md:grid-cols-2">{yearAdmins.map(([username, scopes]) => <div key={username} className="rounded-lg border p-3"><div className="flex justify-between gap-3"><strong className="text-sm text-slate-800">{username}</strong><div className="flex items-center gap-3"><button onClick={() => editYearAdmin(username, scopes)} className="text-xs font-semibold text-indigo-600">Edit scopes</button><button onClick={() => removeYearAdmin(username)} className="text-red-500"><Trash2 size={16}/></button></div></div><div className="mt-2 flex flex-wrap gap-1">{scopes.map(s => <span key={s.id} className="rounded-full bg-indigo-50 px-2 py-1 text-xs text-indigo-700">{s.session_code} · {s.program_code || 'All programs'} · Year {s.year_of_study}</span>)}</div></div>)}</div>}
    </section>}

    {isInstitutionAdmin && <section className={card}>
      <div className="mb-3 flex items-center gap-2"><ShieldCheck size={20} className="text-violet-600"/><h2 className="font-bold text-slate-800">Branch Admin scopes</h2></div>
      {branchAdmins.length === 0 ? <p className="text-sm text-slate-500">No Branch Admins configured yet.</p> : <div className="grid gap-3 md:grid-cols-2">{branchAdmins.map(([username, scopes]) => <div key={username} className="rounded-lg border p-3"><div className="flex justify-between gap-3"><strong className="text-sm text-slate-800">{username}</strong><div className="flex items-center gap-3"><button onClick={() => editBranchAdmin(username, scopes)} className="text-xs font-semibold text-violet-600">Edit scopes</button><button onClick={() => removeBranchAdmin(username)} className="text-red-500"><Trash2 size={16}/></button></div></div><div className="mt-2 flex flex-wrap gap-1">{scopes.map(s => <span key={s.id} className="rounded-full bg-violet-50 px-2 py-1 text-xs text-violet-700">{s.session_code} · {s.program_code}</span>)}</div></div>)}</div>}
    </section>}

    {isInstitutionAdmin && <section className={card}>
      <div className="mb-4 flex items-center gap-2"><Users size={20} className="text-violet-600"/><h2 className="font-bold text-slate-800">Faculty class and subject assignment</h2></div>
      <form onSubmit={assign} className="grid gap-3 md:grid-cols-[1fr_1fr_1fr_auto]">
        <select required className={input} value={assignment.faculty_username} onChange={e => setAssignment(v => ({ ...v, faculty_username: e.target.value }))}><option value="">Select faculty</option>{data.faculty.map(f => <option key={f.username} value={f.username}>{f.name ? `${f.name} — ` : ''}{f.username}</option>)}</select>
        <select required className={input} value={assignment.class_id} onChange={e => setAssignment(v => ({ ...v, class_id: e.target.value }))}><option value="">Select class</option>{data.classes.map(c => <option key={c.id} value={c.id}>{c.session_code ? `${c.session_code} · ` : ''}{c.program_code ? `${c.program_code} · ` : ''}{c.year_of_study ? `Year ${c.year_of_study} · ` : ''}{c.label || `${c.class_year || ''} ${c.division || ''}`}</option>)}</select>
        <input required maxLength={150} className={input} placeholder="Subject, e.g. Data Structures" value={assignment.subject_name} onChange={e => setAssignment(v => ({ ...v, subject_name: e.target.value }))}/>
        <button disabled={busy} className="mt-1 rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Assign</button>
      </form>
      <div className="mt-5 divide-y rounded-lg border">{data.assignments.length === 0 ? <p className="p-4 text-sm text-slate-500">No faculty assignments yet.</p> : data.assignments.map(a => <div key={a.id} className="flex items-center justify-between gap-3 p-3 text-sm"><div><strong className="text-slate-800">{a.subject_name}</strong><p className="text-xs text-slate-500">{a.faculty_username} · {a.class_label || `${a.class_year || ''} ${a.division || ''}`}</p></div><button onClick={() => removeAssignment(a.id)} className="text-red-500"><Trash2 size={16}/></button></div>)}</div>
    </section>}
  </div>;
}
