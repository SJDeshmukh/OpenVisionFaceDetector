import SearchableSelect from "../components/SearchableSelect";
import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { CalendarDays, GraduationCap, Plus, ShieldCheck, Trash2 } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import Classes from './Classes';

const API_URL = import.meta.env.VITE_API_URL || '/api';
const adminRoles = new Set(['super_admin', 'vendor_admin', 'admin', 'owner']);
const emptyScope = { academic_session_id: '', program_id: '', year_of_study: '' };
const emptyBranchScope = { academic_session_id: '', program_id: '' };

function FacultyDirectory({ faculty = [] }) {
  if (faculty.length === 0) return <p className="text-xs text-slate-500">No faculty assignments are configured for this scope.</p>;
  return <div className="grid gap-2 lg:grid-cols-2">
    {faculty.map(item => <article key={item.username} className="rounded-lg border border-slate-200 bg-white p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <strong className="block break-words text-sm text-slate-800">{item.name || item.username}</strong>
          {item.name && <span className="block break-all text-[11px] text-slate-500">{item.username}</span>}
        </div>
        {item.designation && <span className="rounded-full bg-sky-50 px-2 py-1 text-[10px] font-semibold text-sky-700">{item.designation}</span>}
      </div>
      {item.phone && <p className="mt-2 text-xs text-slate-600">Phone: {item.phone}</p>}
      <div className="mt-2 flex flex-wrap gap-1.5">
        {(item.assignments || []).map((assignment, index) => <span key={`${assignment.subject_name}-${assignment.year_of_study}-${assignment.semester}-${index}`} className="rounded-full bg-indigo-50 px-2 py-1 text-[10px] font-medium text-indigo-700">
          {assignment.subject_name || 'Assigned subject'}{assignment.year_of_study ? ` · Year ${assignment.year_of_study}` : ''}{assignment.semester ? ` · Sem ${assignment.semester}` : ''}
        </span>)}
        {(item.assignments || []).length === 0 && <span className="text-[11px] text-amber-700">Not assigned to an academic scope</span>}
      </div>
    </article>)}
  </div>;
}

function AcademicOversight({ oversight, institutionWide = false }) {
  const branches = oversight?.branches || [];
  const facultyDirectory = oversight?.faculty_directory || [];
  return <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="font-bold text-slate-800">{institutionWide ? 'Branch-wise administration and faculty' : 'Year Administrator information'}</h2>
        <p className="mt-1 text-xs text-slate-500">{institutionWide ? 'Review each branch, its administrators, Year Admin workload, classes, subjects and assigned faculty.' : 'Review every Year Admin, class, subject, faculty assignment and timetable workload inside your branch.'}</p>
      </div>
      <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-600">{branches.length} branch scope{branches.length === 1 ? '' : 's'}</span>
    </div>

    {branches.length === 0 ? <p className="mt-4 rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No assigned academic branches are available.</p> : <div className="mt-4 space-y-3">
      {branches.map(branch => <details key={`${branch.academic_session_id}-${branch.program_id}`} className="group overflow-hidden rounded-xl border border-slate-200 bg-slate-50/60" open={branches.length === 1}>
        <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-3 p-4 marker:hidden">
          <div>
            <h3 className="font-bold text-slate-800">{branch.program_code || 'Program'} — {branch.program_name || 'Academic branch'}</h3>
            <p className="mt-0.5 text-xs text-slate-500">Academic session: {branch.session_code || 'Not specified'}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-[10px] font-semibold text-slate-600">
            <span className="rounded-full bg-white px-2.5 py-1">{branch.counts?.branch_admins || 0} Branch Admin</span>
            <span className="rounded-full bg-white px-2.5 py-1">{branch.counts?.year_admins || 0} Year Admin</span>
            <span className="rounded-full bg-white px-2.5 py-1">{branch.counts?.faculty || 0} Faculty</span>
            <span className="rounded-full bg-white px-2.5 py-1">{branch.counts?.classes || 0} Classes</span>
            <span className="ml-1 text-base text-indigo-600 transition-transform group-open:rotate-180">⌄</span>
          </div>
        </summary>
        <div className="border-t border-slate-200 bg-white p-4">
          <div>
            <h4 className="text-xs font-bold uppercase tracking-wide text-slate-500">Branch Administrators</h4>
            <div className="mt-2 flex flex-wrap gap-2">
              {(branch.branch_admins || []).map(admin => <div key={admin.username} className="rounded-lg border border-violet-100 bg-violet-50 px-3 py-2">
                <strong className="block break-all text-xs text-violet-900">{admin.name || admin.username}</strong>
                {admin.name && <span className="block break-all text-[10px] text-violet-700">{admin.username}</span>}
                {admin.phone && <span className="block text-[10px] text-violet-700">{admin.phone}</span>}
              </div>)}
              {(branch.branch_admins || []).length === 0 && <span className="text-xs text-amber-700">No Branch Admin assigned.</span>}
            </div>
          </div>

          <div className="mt-5">
            <h4 className="text-xs font-bold uppercase tracking-wide text-slate-500">Year Administrators and workload</h4>
            {(branch.year_admins || []).length === 0 ? <p className="mt-2 text-xs text-amber-700">No Year Admin assigned.</p> : <div className="mt-2 grid gap-3 xl:grid-cols-2">
              {branch.year_admins.map(admin => <article key={admin.username} className="rounded-xl border border-indigo-100 bg-indigo-50/40 p-4">
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div>
                    <strong className="block break-words text-sm text-slate-800">{admin.name || admin.username}</strong>
                    {admin.name && <span className="block break-all text-[11px] text-slate-500">{admin.username}</span>}
                    {admin.phone && <span className="mt-1 block text-[11px] text-slate-600">Phone: {admin.phone}</span>}
                  </div>
                  {admin.designation && <span className="rounded-full bg-white px-2 py-1 text-[10px] font-semibold text-indigo-700">{admin.designation}</span>}
                </div>
                <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
                  {[
                    ['Years', admin.counts?.years], ['Classes', admin.counts?.classes], ['Subjects', admin.counts?.subjects],
                    ['Faculty', admin.counts?.faculty], ['Assignments', admin.counts?.faculty_assignments], ['Periods', admin.counts?.timetable_periods],
                  ].map(([label, value]) => <div key={label} className="rounded-lg bg-white px-2.5 py-2"><strong className="block text-sm text-slate-800">{value || 0}</strong><span className="text-[10px] text-slate-500">{label}</span></div>)}
                </div>
                <div className="mt-3 flex flex-wrap gap-1.5">{(admin.scopes || []).map(scope => <span key={scope.id} className="rounded-full bg-indigo-100 px-2 py-1 text-[10px] font-semibold text-indigo-700">{scope.session_code} · {scope.program_code} · Year {scope.year_of_study}</span>)}</div>
                <div className="mt-3">
                  <p className="text-[10px] font-bold uppercase tracking-wide text-slate-500">Classes</p>
                  <p className="mt-1 text-xs text-slate-700">{(admin.classes || []).map(item => item.label).filter(Boolean).join(', ') || 'No classes configured'}</p>
                </div>
                <div className="mt-3">
                  <p className="text-[10px] font-bold uppercase tracking-wide text-slate-500">Subjects</p>
                  <p className="mt-1 text-xs text-slate-700">{[...new Set((admin.subjects || []).map(item => item.name).filter(Boolean))].join(', ') || 'No subjects configured'}</p>
                </div>
                <div className="mt-3"><FacultyDirectory faculty={admin.faculty || []}/></div>
              </article>)}
            </div>}
          </div>
        </div>
      </details>)}
    </div>}

    {institutionWide && <details className="mt-4 rounded-xl border border-slate-200">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 p-4 text-sm font-bold text-slate-800 marker:hidden">Complete faculty directory <span className="text-xs font-medium text-slate-500">{facultyDirectory.length} faculty</span></summary>
      <div className="border-t border-slate-200 p-4"><FacultyDirectory faculty={facultyDirectory}/></div>
    </details>}
  </section>;
}

export default function InstitutionAccess({ section = 'overview' }) {
  const { user } = useAuth();
  const isInstitutionAdmin = adminRoles.has(user?.role);
  const isYearAdmin = user?.role === 'year_admin';
  const isBranchAdmin = user?.role === 'branch_admin';
  const activeSection = isYearAdmin ? 'overview' : section;
  const [data, setData] = useState({ scopes: [], branch_scopes: [], classes: [], faculty: [], assignments: [], timetable: [], institution_holidays: [], admin_contacts: {}, oversight: { branches: [], faculty_directory: [] } });
  const [config, setConfig] = useState({ sessions: [], programs: [] });
  const [yearAdmin, setYearAdmin] = useState({ username: '', contact_phone: '', scopes: [{ ...emptyScope }] });
  const [editingUsername, setEditingUsername] = useState('');
  const [branchAdmin, setBranchAdmin] = useState({ username: '', contact_phone: '', scopes: [{ ...emptyBranchScope }] });
  const [editingBranchUsername, setEditingBranchUsername] = useState('');
  const [holiday, setHoliday] = useState({ academic_session_id: '', name: '', holiday_date: '', notes: '' });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [overviewDetail, setOverviewDetail] = useState('');

  const load = async () => {
    const requests = [axios.get(`${API_URL}/academic/access`)];
    if (isInstitutionAdmin || isBranchAdmin) requests.push(axios.get(`${API_URL}/academic/config`));
    const [access, academic] = await Promise.all(requests);
    setData({
      scopes: access.data?.scopes || [], branch_scopes: access.data?.branch_scopes || [], classes: access.data?.classes || [],
      faculty: access.data?.faculty || [], assignments: access.data?.assignments || [], timetable: access.data?.timetable || [],
      institution_holidays: access.data?.institution_holidays || [],
      admin_contacts: access.data?.admin_contacts || {},
      oversight: access.data?.oversight || { branches: [], faculty_directory: [] },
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
          program_id: Number(scope.program_id),
          year_of_study: Number(scope.year_of_study),
      }));
      if (editingUsername) {
        await axios.put(`${API_URL}/academic/year-admins/${encodeURIComponent(editingUsername)}/scopes`, { username: yearAdmin.username, contact_phone: yearAdmin.contact_phone, scopes });
      } else {
        await axios.post(`${API_URL}/academic/year-admins`, { ...yearAdmin, scopes });
      }
      setYearAdmin({ username: '', contact_phone: '', scopes: [{ ...emptyScope }] });
      setEditingUsername('');
      setMessage(editingUsername ? 'Year Admin email and scopes updated. The administrator must sign in again.' : 'Year Admin created and scoped successfully.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to save Year Admin.'); }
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
        await axios.put(`${API_URL}/academic/branch-admins/${encodeURIComponent(editingBranchUsername)}/scopes`, { username: branchAdmin.username, contact_phone: branchAdmin.contact_phone, scopes });
      } else {
        await axios.post(`${API_URL}/academic/branch-admins`, { ...branchAdmin, scopes });
      }
      setBranchAdmin({ username: '', contact_phone: '', scopes: [{ ...emptyBranchScope }] });
      setEditingBranchUsername('');
      setMessage(editingBranchUsername ? 'Branch Admin email and scopes updated. The administrator must sign in again.' : 'Branch Admin created successfully.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to save Branch Admin.'); }
    finally { setBusy(false); }
  };

  const saveHoliday = async e => {
    e.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/institution-holidays`, { ...holiday, academic_session_id: Number(holiday.academic_session_id) });
      setHoliday({ academic_session_id: '', name: '', holiday_date: '', notes: '' });
      setMessage('College holiday saved and applied across every branch and year timetable in the session.');
      await load();
    } catch (e) { setMessage(e.response?.data?.error || 'Unable to save college holiday.'); }
    finally { setBusy(false); }
  };

  const removeHoliday = async id => {
    if (!window.confirm('Delete this college-wide holiday?')) return;
    try { await axios.delete(`${API_URL}/academic/institution-holidays/${id}`); await load(); }
    catch (e) { setMessage(e.response?.data?.error || 'Unable to delete holiday.'); }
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
    setBranchAdmin({ username, contact_phone: data.admin_contacts?.[username.toLowerCase()] || '', scopes: scopes.map(scope => ({
      academic_session_id: String(scope.academic_session_id), program_id: String(scope.program_id),
    })) });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const editYearAdmin = (username, scopes) => {
    setEditingUsername(username);
    setYearAdmin({
      username,
      contact_phone: data.admin_contacts?.[username.toLowerCase()] || '',
      scopes: scopes.map(scope => ({
        academic_session_id: String(scope.academic_session_id),
        program_id: String(scope.program_id),
        year_of_study: String(scope.year_of_study),
      })),
    });
    window.scrollTo({ top: 0, behavior: 'smooth' });
  };

  const input = 'mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800';
  const card = 'rounded-xl border border-slate-200 bg-white p-5 shadow-sm';
  const sectionCopy = {
    overview: {
      title: isYearAdmin ? 'Year Administration' : 'Institution Overview',
      description: isYearAdmin
        ? 'Monitor your assigned year inside its branch and prepare promotion queues for Branch Admin review.'
        : 'Monitor the institution structure and delegated academic administration.',
    },
    structure: {
      title: 'Academic Structure',
      description: 'Configure institution-wide academic years and programs. Branch Administrators configure classes and divisions.',
    },
    admins: {
      title: 'Administrator Access',
      description: isBranchAdmin
        ? 'Create Year Administrators only for the academic years inside your assigned branch.'
        : 'Create Branch Administrators and assign the branches they manage.',
    },
    holidays: {
      title: 'College Holidays',
      description: 'Configure institution-wide closures that override every branch timetable and attendance schedule.',
    },
  };
  const heading = sectionCopy[activeSection] || sectionCopy.overview;

  return <div className="space-y-6">
    <div>
      <h1 className="text-2xl font-bold text-slate-800">{heading.title}</h1>
      <p className="mt-1 text-sm text-slate-500">{heading.description}</p>
    </div>
    {message && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{message}</div>}

    {isInstitutionAdmin && activeSection === 'overview' && <>
      <section className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {[
          { key: 'sessions', count: config.sessions.length, label: 'Academic sessions', hint: 'View academic years' },
          { key: 'programs', count: config.programs.filter(program => program.is_active).length, label: 'Active branches', hint: 'View programs and structure' },
          { key: 'year_admins', count: yearAdmins.length, label: 'Year Administrators', hint: 'View assigned years' },
          { key: 'branch_admins', count: branchAdmins.length, label: 'Branch Administrators', hint: 'View assigned branches' },
        ].map(item => <button
          key={item.key}
          type="button"
          aria-pressed={overviewDetail === item.key}
          onClick={() => setOverviewDetail(item.key)}
          className={`${card} group text-left transition-all hover:-translate-y-0.5 hover:border-indigo-300 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-indigo-500/30 ${overviewDetail === item.key ? 'border-indigo-400 ring-2 ring-indigo-500/15' : ''}`}
        >
          <div className="flex items-start justify-between gap-3"><div><strong className="text-2xl text-slate-800">{item.count}</strong><p className="mt-1 text-xs font-semibold text-slate-600">{item.label}</p></div><span className={`mt-1 text-lg transition-transform group-hover:translate-x-0.5 ${overviewDetail === item.key ? 'text-indigo-600' : 'text-slate-300'}`} aria-hidden="true">→</span></div>
          <p className="mt-3 text-[11px] font-medium text-indigo-600">{overviewDetail === item.key ? 'Showing details below' : item.hint}</p>
        </button>)}
      </section>

      {overviewDetail && <section className={`${card} border-indigo-200`}>
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="font-bold text-slate-800">{overviewDetail === 'sessions' ? 'Academic session details' : overviewDetail === 'programs' ? 'Active branch and program details' : overviewDetail === 'year_admins' ? 'Year Administrator assignments' : 'Branch Administrator assignments'}</h2>
            <p className="mt-1 text-xs text-slate-500">The information below reflects the selected summary card.</p>
          </div>
          <button type="button" onClick={() => setOverviewDetail('')} className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-600 hover:bg-slate-50">Close details</button>
        </div>

        {overviewDetail === 'sessions' && (config.sessions.length === 0 ? <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No academic sessions configured.</p> : <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{config.sessions.map(session => <article key={session.id} className="rounded-xl border border-slate-200 bg-slate-50/60 p-4"><div className="flex items-start justify-between gap-3"><div><h3 className="font-bold text-slate-800">{session.code}</h3><p className="mt-0.5 text-xs text-slate-500">{session.name}</p></div><span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${session.status === 'ACTIVE' ? 'bg-emerald-100 text-emerald-700' : session.status === 'PLANNED' ? 'bg-indigo-100 text-indigo-700' : 'bg-slate-200 text-slate-600'}`}>{session.status}</span></div><p className="mt-3 text-xs text-slate-600">{String(session.start_date || '').slice(0, 10)} to {String(session.end_date || '').slice(0, 10)}</p></article>)}</div>)}

        {overviewDetail === 'programs' && (config.programs.filter(program => program.is_active).length === 0 ? <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No active branches or programs configured.</p> : <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{config.programs.filter(program => program.is_active).map(program => <article key={program.id} className="rounded-xl border border-slate-200 bg-slate-50/60 p-4"><h3 className="font-bold text-slate-800">{program.code}</h3><p className="mt-0.5 text-xs text-slate-500">{program.name}</p><div className="mt-3 flex flex-wrap gap-2 text-[11px] font-medium text-slate-600"><span className="rounded-full bg-white px-2 py-1">{program.duration_years} year{Number(program.duration_years) === 1 ? '' : 's'}</span><span className="rounded-full bg-white px-2 py-1">{program.structure === 'SEMESTER' ? `${program.semesters_per_year} semesters/year` : 'Annual'}</span></div></article>)}</div>)}

        {overviewDetail === 'year_admins' && (yearAdmins.length === 0 ? <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No Year Administrators configured.</p> : <div className="grid gap-3 md:grid-cols-2">{yearAdmins.map(([username, scopes]) => <article key={username} className="rounded-xl border border-slate-200 bg-slate-50/60 p-4"><h3 className="break-all text-sm font-bold text-slate-800">{username}</h3><div className="mt-3 flex flex-wrap gap-2">{scopes.map(scope => <span key={scope.id} className="rounded-full bg-indigo-100 px-2.5 py-1 text-xs font-medium text-indigo-700">{scope.session_code} · Year {scope.year_of_study}</span>)}</div></article>)}</div>)}

        {overviewDetail === 'branch_admins' && (branchAdmins.length === 0 ? <p className="rounded-lg bg-slate-50 p-4 text-sm text-slate-500">No Branch Administrators configured.</p> : <div className="grid gap-3 md:grid-cols-2">{branchAdmins.map(([username, scopes]) => <article key={username} className="rounded-xl border border-slate-200 bg-slate-50/60 p-4"><h3 className="break-all text-sm font-bold text-slate-800">{username}</h3><div className="mt-3 flex flex-wrap gap-2">{scopes.map(scope => <span key={scope.id} className="rounded-full bg-violet-100 px-2.5 py-1 text-xs font-medium text-violet-700">{scope.session_code} · {scope.program_code || 'Assigned program'}</span>)}</div></article>)}</div>)}
      </section>}

      <AcademicOversight oversight={data.oversight} institutionWide/>

      <section className={card}>
        <h2 className="font-bold text-slate-800">Responsibility boundaries</h2>
        <div className="mt-4 grid gap-3 md:grid-cols-3">
          <div className="rounded-lg border border-indigo-100 bg-indigo-50 p-4"><strong className="text-sm text-indigo-900">College Admin</strong><p className="mt-1 text-xs leading-5 text-indigo-800">Creates Branch Admins, monitors the institution and performs final promotion approval.</p></div>
          <div className="rounded-lg border border-violet-100 bg-violet-50 p-4"><strong className="text-sm text-violet-900">Branch Admin</strong><p className="mt-1 text-xs leading-5 text-violet-800">Creates Year Admins for the assigned branch and reviews year-level submissions before sending them to College Admin.</p></div>
          <div className="rounded-lg border border-sky-100 bg-sky-50 p-4"><strong className="text-sm text-sky-900">Year Admin</strong><p className="mt-1 text-xs leading-5 text-sky-800">Works only within the assigned branch and year, then submits year-level data to Branch Admin.</p></div>
        </div>
      </section>
    </>}

    {isInstitutionAdmin && activeSection === 'structure' && <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4">
        <h2 className="font-bold text-slate-800">Institution configuration</h2>
        <p className="mt-1 text-xs text-slate-500">College Admin defines academic years and available programs here and can review every class. Class, semester and division setup is completed by the assigned Year Admin under Branch Admin oversight.</p>
      </div>
      <Classes embedded lifecycleOnly onConfigurationChanged={load}/>
    </section>}

    {isYearAdmin && <section className={card}>
      <div className="mb-3 flex items-center gap-2"><GraduationCap size={20} className="text-indigo-600"/><h2 className="font-bold text-slate-800">Assigned years and branches</h2></div>
      <div className="flex flex-wrap gap-2">{data.scopes.map(scope => <span key={scope.id} className="rounded-full bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-700">{scope.session_code} · {scope.program_code} · Year {scope.year_of_study}</span>)}</div>
      <div className="mt-4 grid gap-3 sm:grid-cols-3"><div className="rounded-lg bg-slate-50 p-3"><strong className="text-xl text-slate-800">{data.classes.length}</strong><p className="text-xs text-slate-500">Classes in scope</p></div><div className="rounded-lg bg-slate-50 p-3"><strong className="text-xl text-slate-800">{data.assignments.length}</strong><p className="text-xs text-slate-500">Faculty assignments</p></div><div className="rounded-lg bg-slate-50 p-3"><strong className="text-xl text-slate-800">{data.timetable?.length || 0}</strong><p className="text-xs text-slate-500">Timetable periods</p></div></div>
    </section>}

    {(isInstitutionAdmin || isBranchAdmin) && activeSection === 'admins' && <div className="grid gap-5">
      {isBranchAdmin && <form onSubmit={saveYearAdmin} className={card}>
        <div className="mb-4 flex items-center gap-2"><ShieldCheck className="text-indigo-600" size={20}/><h2 className="font-bold text-slate-800">{editingUsername ? 'Edit Year Admin' : 'Create Year Admin'}</h2></div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-xs font-medium text-slate-600">Login email<input required type="email" className={input} value={yearAdmin.username} onChange={e => setYearAdmin(v => ({ ...v, username: e.target.value }))}/>{editingUsername && <span className="mt-1 block text-[11px] font-normal text-slate-500">Changing this email signs the administrator out of existing sessions.</span>}</label>
          <label className="text-xs font-medium text-slate-600">Official WhatsApp number (optional)<input inputMode="tel" maxLength={18} className={input} placeholder="Example: +91 98765 43210" value={yearAdmin.contact_phone} onChange={e => setYearAdmin(v => ({ ...v, contact_phone: e.target.value }))}/><span className="mt-1 block text-[11px] font-normal text-slate-500">Used only for configured administrative workflow alerts.</span></label>
        </div>
        <div className="mt-4 space-y-3">
          {yearAdmin.scopes.map((scope, index) => {
            const selectedProgram = config.programs.find(program => String(program.id) === String(scope.program_id));
            const maximumYears = Number(selectedProgram?.duration_years || 1);
            const years = Array.from({ length: maximumYears }, (_, i) => i + 1);
            return <div key={index} className="grid gap-2 rounded-lg bg-slate-50 p-3 sm:grid-cols-[1fr_1fr_120px_auto]">
              <SearchableSelect required className={input} value={scope.academic_session_id} onChange={e => setScope(index, 'academic_session_id', e.target.value)}><option value="">Academic session</option>{config.sessions.map(s => <option key={s.id} value={s.id}>{s.code}</option>)}</SearchableSelect>
              <SearchableSelect required className={input} value={scope.program_id} onChange={e => setScope(index, 'program_id', e.target.value)}><option value="">Branch / program</option>{config.programs.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.code} — {p.name}</option>)}</SearchableSelect>
              <SearchableSelect required className={input} value={scope.year_of_study} onChange={e => setScope(index, 'year_of_study', e.target.value)}><option value="">Year</option>{years.map(y => <option key={y} value={y}>Year {y}</option>)}</SearchableSelect>
              {yearAdmin.scopes.length > 1 && <button type="button" aria-label="Remove scope" onClick={() => setYearAdmin(v => ({ ...v, scopes: v.scopes.filter((_, i) => i !== index) }))} className="mt-1 text-red-500"><Trash2 size={18}/></button>}
            </div>;
          })}
        </div>
        <div className="mt-3 flex flex-wrap gap-2"><button type="button" onClick={() => setYearAdmin(v => ({ ...v, scopes: [...v.scopes, { ...emptyScope }] }))} className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm"><Plus size={15}/>Add scope</button><button disabled={busy} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{editingUsername ? 'Save administrator' : 'Create Year Admin'}</button>{editingUsername && <button type="button" onClick={() => { setEditingUsername(''); setYearAdmin({ username: '', contact_phone: '', scopes: [{ ...emptyScope }] }); }} className="rounded-lg border px-4 py-2 text-sm">Cancel</button>}</div>
      </form>}

      {isInstitutionAdmin && <form onSubmit={saveBranchAdmin} className={card}>
        <div className="mb-4 flex items-center gap-2"><ShieldCheck className="text-violet-600" size={20}/><h2 className="font-bold text-slate-800">{editingBranchUsername ? 'Edit Branch Admin' : 'Create Branch Admin'}</h2></div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="text-xs font-medium text-slate-600">Login email<input required type="email" className={input} value={branchAdmin.username} onChange={e => setBranchAdmin(v => ({ ...v, username: e.target.value }))}/>{editingBranchUsername && <span className="mt-1 block text-[11px] font-normal text-slate-500">Changing this email signs the administrator out of existing sessions.</span>}</label>
          <label className="text-xs font-medium text-slate-600">Official WhatsApp number (optional)<input inputMode="tel" maxLength={18} className={input} placeholder="Example: +91 98765 43210" value={branchAdmin.contact_phone} onChange={e => setBranchAdmin(v => ({ ...v, contact_phone: e.target.value }))}/><span className="mt-1 block text-[11px] font-normal text-slate-500">Used only for configured administrative workflow alerts.</span></label>
        </div>
        <div className="mt-4 space-y-3">{branchAdmin.scopes.map((scope, index) => <div key={index} className="grid gap-2 rounded-lg bg-slate-50 p-3 sm:grid-cols-[1fr_1fr_auto]">
          <SearchableSelect required className={input} value={scope.academic_session_id} onChange={e => setBranchScope(index, 'academic_session_id', e.target.value)}><option value="">Session</option>{config.sessions.map(s => <option key={s.id} value={s.id}>{s.code}</option>)}</SearchableSelect>
          <SearchableSelect required className={input} value={scope.program_id} onChange={e => setBranchScope(index, 'program_id', e.target.value)}><option value="">Branch / program</option>{config.programs.filter(p => p.is_active).map(p => <option key={p.id} value={p.id}>{p.code} — {p.name}</option>)}</SearchableSelect>
          {branchAdmin.scopes.length > 1 && <button type="button" onClick={() => setBranchAdmin(v => ({ ...v, scopes: v.scopes.filter((_, i) => i !== index) }))} className="mt-1 text-red-500"><Trash2 size={18}/></button>}
        </div>)}</div>
        <div className="mt-3 flex flex-wrap gap-2"><button type="button" onClick={() => setBranchAdmin(v => ({ ...v, scopes: [...v.scopes, { ...emptyBranchScope }] }))} className="inline-flex items-center gap-1 rounded-lg border px-3 py-2 text-sm"><Plus size={15}/>Add branch</button><button disabled={busy} className="rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white">{editingBranchUsername ? 'Save administrator' : 'Create Branch Admin'}</button>{editingBranchUsername && <button type="button" onClick={() => { setEditingBranchUsername(''); setBranchAdmin({ username: '', contact_phone: '', scopes: [{ ...emptyBranchScope }] }); }} className="rounded-lg border px-4 py-2 text-sm">Cancel</button>}</div>
      </form>}

    </div>}

    {isBranchAdmin && activeSection === 'admins' && <AcademicOversight oversight={data.oversight}/>}

    {isBranchAdmin && activeSection === 'admins' && <section className={card}>
      <div className="mb-3 flex items-center gap-2"><GraduationCap size={20} className="text-indigo-600"/><h2 className="font-bold text-slate-800">Year Admin scopes</h2></div>
      {yearAdmins.length === 0 ? <p className="text-sm text-slate-500">No Year Admins configured yet.</p> : <div className="grid gap-3 md:grid-cols-2">{yearAdmins.map(([username, scopes]) => <div key={username} className="rounded-lg border p-3"><div className="flex justify-between gap-3"><strong className="text-sm text-slate-800">{username}</strong><div className="flex items-center gap-3"><button onClick={() => editYearAdmin(username, scopes)} className="text-xs font-semibold text-indigo-600">Edit email &amp; scopes</button><button onClick={() => removeYearAdmin(username)} className="text-red-500"><Trash2 size={16}/></button></div></div><div className="mt-2 flex flex-wrap gap-1">{scopes.map(s => <span key={s.id} className="rounded-full bg-indigo-50 px-2 py-1 text-xs text-indigo-700">{s.session_code} · {s.program_code || 'All programs'} · Year {s.year_of_study}</span>)}</div></div>)}</div>}
    </section>}

    {isInstitutionAdmin && activeSection === 'admins' && <section className={card}>
      <div className="mb-3 flex items-center gap-2"><ShieldCheck size={20} className="text-violet-600"/><h2 className="font-bold text-slate-800">Branch Admin scopes</h2></div>
      {branchAdmins.length === 0 ? <p className="text-sm text-slate-500">No Branch Admins configured yet.</p> : <div className="grid gap-3 md:grid-cols-2">{branchAdmins.map(([username, scopes]) => <div key={username} className="rounded-lg border p-3"><div className="flex justify-between gap-3"><strong className="text-sm text-slate-800">{username}</strong><div className="flex items-center gap-3"><button onClick={() => editBranchAdmin(username, scopes)} className="text-xs font-semibold text-violet-600">Edit email &amp; scopes</button><button onClick={() => removeBranchAdmin(username)} className="text-red-500"><Trash2 size={16}/></button></div></div><div className="mt-2 flex flex-wrap gap-1">{scopes.map(s => <span key={s.id} className="rounded-full bg-violet-50 px-2 py-1 text-xs text-violet-700">{s.session_code} · {s.program_code}</span>)}</div></div>)}</div>}
    </section>}

    {isInstitutionAdmin && activeSection === 'holidays' && <form onSubmit={saveHoliday} className={card}>
      <div className="mb-4 flex items-center gap-2"><CalendarDays className="text-red-600" size={20}/><h2 className="font-bold text-slate-800">Add college-wide holiday</h2></div>
      <p className="mb-3 text-xs text-slate-500">A holiday configured here overrides every branch, year and division timetable and disables attendance for that date.</p>
      <div className="grid gap-3 md:grid-cols-2">
        <SearchableSelect required className={input} value={holiday.academic_session_id} onChange={e => setHoliday(v => ({ ...v, academic_session_id: e.target.value }))}><option value="">Academic session</option>{config.sessions.map(s => <option key={s.id} value={s.id}>{s.code}</option>)}</SearchableSelect>
        <input required maxLength={150} className={input} placeholder="Holiday name" value={holiday.name} onChange={e => setHoliday(v => ({ ...v, name: e.target.value }))}/>
        <input required type="date" className={input} value={holiday.holiday_date} onChange={e => setHoliday(v => ({ ...v, holiday_date: e.target.value }))}/>
        <input maxLength={500} className={input} placeholder="Notes (optional)" value={holiday.notes} onChange={e => setHoliday(v => ({ ...v, notes: e.target.value }))}/>
      </div>
      <button disabled={busy} className="mt-4 rounded-lg bg-red-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Save college holiday</button>
    </form>}

    {isInstitutionAdmin && activeSection === 'holidays' && <section className={card}>
      <div className="mb-4 flex items-center gap-2"><CalendarDays size={20} className="text-red-600"/><h2 className="font-bold text-slate-800">Configured college holidays</h2></div>
      <div className="divide-y rounded-lg border">{data.institution_holidays.length === 0 ? <p className="p-4 text-sm text-slate-500">No college-wide holidays configured.</p> : data.institution_holidays.map(item => <div key={item.id} className="flex items-center justify-between gap-3 p-3 text-sm"><div><strong className="text-slate-800">{String(item.holiday_date).slice(0, 10)} · {item.name}</strong><p className="text-xs text-slate-500">{item.session_code}{item.notes ? ` · ${item.notes}` : ''}</p></div><button type="button" onClick={() => removeHoliday(item.id)} className="text-red-500"><Trash2 size={16}/></button></div>)}</div>
    </section>}
  </div>;
}
