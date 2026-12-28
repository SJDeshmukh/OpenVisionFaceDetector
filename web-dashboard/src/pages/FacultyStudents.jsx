import SearchableSelect from "../components/SearchableSelect";
import { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { Camera, CheckCircle2, Loader2, Search, ScanFace, UserRound } from 'lucide-react';
import { API_URL, BASE_URL } from '../config';
import { confirmDialog } from '../lib/dialogService';

const fileAsDataUrl = file => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result);
  reader.onerror = reject;
  reader.readAsDataURL(file);
});

const studentImageSource = value => {
  if (!value) return '';
  if (/^(?:https?:|data:|blob:)/i.test(value)) return value;
  return `${BASE_URL}${value.startsWith('/') ? '' : '/'}${value}`;
};

const FacultyStudents = () => {
  const [classes, setClasses] = useState([]);
  const [classId, setClassId] = useState('');
  const [students, setStudents] = useState([]);
  const [search, setSearch] = useState('');
  const [faceFilter, setFaceFilter] = useState('all');
  const [scopeFilters, setScopeFilters] = useState({ branch: 'all', year: 'all', semester: 'all', division: 'all', subject: 'all' });
  const [loading, setLoading] = useState(true);
  const [training, setTraining] = useState({});
  const [message, setMessage] = useState('');

  const scopeValue = (item, key) => {
    if (key === 'branch') return item.program_code || item.branch || '';
    if (key === 'year') return String(item.year_of_study || item.class_year || '');
    if (key === 'semester') return item.semester == null ? 'none' : String(item.semester);
    if (key === 'division') return item.division || 'none';
    return '';
  };
  const scopeOrder = ['branch', 'year', 'semester', 'division'];
  const optionValues = key => [...new Set(classes.filter(item => scopeOrder
    .slice(0, scopeOrder.indexOf(key))
    .every(previous => scopeFilters[previous] === 'all' || scopeValue(item, previous) === scopeFilters[previous]))
    .map(item => scopeValue(item, key)).filter(Boolean))].sort((left, right) => left.localeCompare(right, undefined, { numeric: true }));
  const classOptions = useMemo(() => classes.filter(item => {
    const values = {
      branch: item.program_code || item.branch || '',
      year: String(item.year_of_study || item.class_year || ''),
      semester: item.semester == null ? 'none' : String(item.semester),
      division: item.division || 'none',
    };
    const subjectMatch = scopeFilters.subject === 'all' || (item.mapped_subjects || []).some(mapping => mapping.subject === scopeFilters.subject);
    return ['branch', 'year', 'semester', 'division'].every(key => scopeFilters[key] === 'all' || scopeFilters[key] === values[key]) && subjectMatch;
  }), [classes, scopeFilters]);
  const scopeMatchedClasses = classes.filter(item => scopeOrder.every(key => scopeFilters[key] === 'all' || scopeValue(item, key) === scopeFilters[key]));
  const subjects = [...new Set(scopeMatchedClasses.flatMap(item => (item.mapped_subjects || []).map(mapping => mapping.subject)).filter(Boolean))].sort();
  const selectedClass = classes.find(item => String(item.id) === String(classId));
  const filtered = useMemo(() => students.filter(student => {
    const matchesSearch = `${student.name} ${student.display_id || ''}`.toLowerCase().includes(search.trim().toLowerCase());
    const matchesFace = faceFilter === 'all' || (faceFilter === 'trained' ? student.embedding_count > 0 : student.embedding_count === 0);
    return matchesSearch && matchesFace;
  }), [students, search, faceFilter]);

  useEffect(() => {
    axios.get(`${API_URL}/classes`).then(response => {
      const rows = response.data?.classes || [];
      setClasses(rows);
      if (rows.length) setClassId(String(rows[0].id));
    }).catch(() => setMessage('Could not load your assigned classes.'));
  }, []);

  const loadStudents = async () => {
    if (!classId) { setStudents([]); setLoading(false); return; }
    setLoading(true);
    try {
      const response = await axios.get(`${API_URL}/bulk-attendance/faculty/class-students`, { params: { class_id: classId } });
      setStudents(response.data?.students || []);
      setMessage('');
    } catch (error) {
      setStudents([]);
      setMessage(error.response?.data?.error || 'Could not load students.');
    } finally { setLoading(false); }
  };

  useEffect(() => { loadStudents(); }, [classId]);
  useEffect(() => {
    if (classOptions.length && !classOptions.some(item => String(item.id) === String(classId))) {
      setClassId(String(classOptions[0].id));
    } else if (!classOptions.length && classId) {
      setClassId('');
    }
  }, [classOptions, classId]);

  const changeScopeFilter = (key, value) => {
    setScopeFilters(current => {
      const next = { ...current, [key]: value };
      if (scopeOrder.includes(key)) {
        scopeOrder.slice(scopeOrder.indexOf(key) + 1).forEach(child => { next[child] = 'all'; });
        next.subject = 'all';
      }
      return next;
    });
  };

  const pollScan = async jobId => {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      const response = await axios.get(`${API_URL}/bulk-attendance/faculty/scan/status/${jobId}`);
      if (response.data?.status === 'done') return response.data;
      await new Promise(resolve => window.setTimeout(resolve, 750));
    }
    throw new Error('Face processing timed out. Please try again.');
  };

  const trainStudent = async (student, file) => {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) { setMessage('Use an image smaller than 10 MB.'); return; }
    if (!(await confirmDialog(
      `Use this photo as a trusted face correction for ${student.name}? It will be submitted for administrator review.`,
      { title: 'Confirm student identity', confirmLabel: 'Submit correction' },
    ))) return;
    setTraining(current => ({ ...current, [student.id]: true }));
    setMessage('');
    try {
      const image = await fileAsDataUrl(file);
      const scan = await axios.post(`${API_URL}/bulk-attendance/faculty/scan`, { image, class_id: classId });
      const result = await pollScan(scan.data.job_id);
      if (result.count !== 1 || !result.faces?.[0]?.emb_vec) {
        throw new Error(result.count > 1 ? 'Use a photo containing exactly one face.' : 'No clear face was detected.');
      }
      await axios.post(`${API_URL}/bulk-attendance/faculty/save-embedding`, {
        person_id: student.id,
        emb_vec: result.faces[0].emb_vec,
        face_image: result.faces[0].thumbs?.face || result.faces[0].thumb || null,
        class_id: classId,
      });
      setMessage(`${student.name}'s correction was submitted for administrator review.`);
      await loadStudents();
    } catch (error) {
      setMessage(error.response?.data?.error || error.message || 'Could not train this face.');
    } finally {
      setTraining(current => ({ ...current, [student.id]: false }));
    }
  };

  return <div className="space-y-6">
    <div><h1 className="text-2xl font-bold text-slate-800">My Students</h1><p className="text-sm text-slate-500 mt-1">View and correct identities only within your assigned branch, year, semester and division.</p></div>
    <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm space-y-3">
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {scopeOrder.map(key => <label key={key} className="text-xs font-medium capitalize text-slate-600">{key === 'branch' ? 'Branch / program' : key === 'division' ? 'Division / section' : key}<SearchableSelect aria-label={`Filter students by ${key}`} value={scopeFilters[key]} onChange={event => changeScopeFilter(key, event.target.value)} className="mt-1 rounded-lg border border-slate-300 bg-white px-3 py-2">
          <option value="all">All {key}s</option>{optionValues(key).map(value => <option key={value} value={value}>{value === 'none' ? `No ${key}` : `${key === 'year' ? 'Year ' : key === 'semester' ? 'Semester ' : ''}${value}`}</option>)}
        </SearchableSelect></label>)}
        <label className="text-xs font-medium text-slate-600">Subject<SearchableSelect aria-label="Filter students by subject" value={scopeFilters.subject} onChange={event => changeScopeFilter('subject', event.target.value)} className="mt-1 rounded-lg border border-slate-300 bg-white px-3 py-2"><option value="all">All subjects</option>{subjects.map(subject => <option key={subject}>{subject}</option>)}</SearchableSelect></label>
      </div>
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
      <label className="text-xs font-medium text-slate-600">Assigned class<SearchableSelect aria-label="Assigned class" value={classId} onChange={event => setClassId(event.target.value)} className="mt-1 rounded-lg border border-slate-300 bg-white px-3 py-2">
        {!classOptions.length && <option value="">No matching assigned class</option>}
        {classOptions.map(item => <option key={item.id} value={item.id}>{item.label || `${item.branch} · Year ${item.class_year}${item.division ? ` · ${item.division}` : ''}`}</option>)}
      </SearchableSelect></label>
      <label className="text-xs font-medium text-slate-600">Student search<span className="relative mt-1 block"><Search size={17} className="absolute left-3 top-3 text-slate-400" /><input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search student or ID" className="w-full rounded-lg border border-slate-300 bg-white py-2 pl-10 pr-3" /></span></label>
      <label className="text-xs font-medium text-slate-600">Face status<SearchableSelect aria-label="Filter students by face status" value={faceFilter} onChange={event => setFaceFilter(event.target.value)} className="mt-1 rounded-lg border border-slate-300 bg-white px-3 py-2"><option value="all">All face statuses</option><option value="trained">Face registered</option><option value="missing">Needs registration</option></SearchableSelect></label>
      </div>
    </section>
    {selectedClass && <div className="text-sm text-slate-500">Showing {selectedClass.label} · {selectedClass.mapped_subjects?.map(item => item.subject).join(', ')}</div>}
    {message && <div className="rounded-xl border border-blue-200 bg-blue-50 p-3 text-sm text-blue-700">{message}</div>}
    {loading ? <div className="py-16 flex justify-center text-slate-500"><Loader2 className="animate-spin mr-2" />Loading students…</div> :
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">{filtered.map(student => <article key={student.id} className="flex items-start gap-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="h-20 w-20 shrink-0 overflow-hidden rounded-xl border border-slate-200 bg-slate-100" aria-label={`${student.name} profile image`}>
          {student.image_url ? <img src={studentImageSource(student.image_url)} alt={student.name} loading="lazy" className="h-full w-full object-cover" /> : <div className="flex h-full w-full items-center justify-center text-slate-400"><UserRound /></div>}
        </div>
        <div className="min-w-0 flex-1"><h3 className="font-semibold text-slate-800 truncate">{student.name}</h3><p className="text-xs text-slate-500 mt-0.5">Student ID: {student.display_id || student.id}</p>
          <div className="mt-2 flex items-center gap-1.5 text-xs">{student.embedding_count > 0 ? <><CheckCircle2 size={14} className="text-emerald-500" /><span className="text-emerald-700">{student.embedding_count} trusted face sample{student.embedding_count === 1 ? '' : 's'}</span></> : <><ScanFace size={14} className="text-amber-500" /><span className="text-amber-700">Needs face training</span></>}</div>
          <label className={`mt-3 inline-flex items-center gap-2 rounded-lg px-3 py-2 text-xs font-semibold ${training[student.id] ? 'bg-slate-100 text-slate-400' : 'bg-violet-600 text-white cursor-pointer hover:bg-violet-700'}`}><Camera size={14} />{training[student.id] ? 'Training…' : 'Correct / train face'}<input type="file" accept="image/jpeg,image/png,image/webp" disabled={training[student.id]} className="hidden" onChange={event => { trainStudent(student, event.target.files?.[0]); event.target.value = ''; }} /></label>
        </div>
      </article>)}</div>}
    {!loading && filtered.length === 0 && <div className="rounded-xl border border-dashed border-slate-300 py-16 text-center text-slate-500">No students match this assigned scope and filter.</div>}
  </div>;
};

export default FacultyStudents;
