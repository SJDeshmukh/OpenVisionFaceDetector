import SearchableSelect from "../components/SearchableSelect";
import AcademicDayClock, { formatTime, toMinutes } from '../components/AcademicDayClock';
import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { BookOpen, CalendarClock, CalendarDays, Pencil, Plus, Settings2, Trash2, UserPlus, Users, X } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';

const weekdays = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

const pageDetails = {
  faculty: ['Faculty Management', 'Register and review faculty logins available to your assigned branches.'],
  subjects: ['Subjects', 'Create subjects separately for every assigned session, branch, year and semester.'],
  assignments: ['Faculty Assignments', 'Map faculty to the correct branch, year, semester and subject before building division timetables.'],
  timetable: ['Branch Timetable', 'Configure recurring periods using the approved faculty assignments.'],
  calendar: ['Academic Calendar', 'Configure event types, examinations, preparatory leave and branch events.'],
};

const readFilterCache = key => {
  if (!key) return {};
  try {
    const value = JSON.parse(localStorage.getItem(key) || '{}');
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  } catch {
    return {};
  }
};

const safeFilterValue = value => (
  ['string', 'number'].includes(typeof value) ? String(value) : ''
);

const uniqueSorted = values => [...new Set(values.filter(value => value !== '' && value != null).map(String))]
  .sort((left, right) => left.localeCompare(right, undefined, { numeric: true }));

const academicBranchKey = item => `${item?.academic_session_id || ''}|${item?.program_id || ''}`;
const academicSemesterValue = item => (item?.semester == null || item.semester === '' ? 'none' : String(item.semester));
const emptySubjectListFilters = { branch_key: '', year_of_study: '', semester: '', subject_name: '' };
const emptyAssignmentListFilters = { faculty_username: '', branch_key: '', year_of_study: '', semester: '', subject_name: '' };

export default function BranchWorkspace({ section = 'faculty' }) {
  const { user } = useAuth();
  const canManageYearOperations = user?.role === 'year_admin';
  const filterCacheKey = useMemo(() => {
    if (!user?.vendor_id || !user?.username) return '';
    return `tapinx:academic-filters:v1:${encodeURIComponent(String(user.vendor_id))}:${encodeURIComponent(String(user.username).toLowerCase())}`;
  }, [user?.vendor_id, user?.username]);
  const [data, setData] = useState({ scopes: [], branch_scopes: [], classes: [], faculty: [], assignments: [], scope_assignments: [], practicals: [], timetable: [], timetable_settings: [], event_types: [], calendar_events: [], subjects: [] });
  const [dataLoaded, setDataLoaded] = useState(false);
  const [filtersHydrated, setFiltersHydrated] = useState(false);
  const [facultyLogin, setFacultyLogin] = useState({ username: '' });
  const [editingFacultyUsername, setEditingFacultyUsername] = useState(null);
  const [editingSubjectId, setEditingSubjectId] = useState(null);
  const [editingAssignmentId, setEditingAssignmentId] = useState(null);
  const [subjectFilter, setSubjectFilter] = useState('');
  const [assignmentFilter, setAssignmentFilter] = useState('');
  const [subjectListFilters, setSubjectListFilters] = useState(emptySubjectListFilters);
  const [assignmentListFilters, setAssignmentListFilters] = useState(emptyAssignmentListFilters);
  const [assignment, setAssignment] = useState({ faculty_username: '', branch_key: '', year_of_study: '', semester: '', subject_name: '' });
  const [subject, setSubject] = useState({ branch_key: '', year_of_study: '', semester: '', name: '' });
  const [entry, setEntry] = useState({ id: '', class_id: '', faculty_username: '', subject_name: '', practical_id: '', source_key: '', weekday: '1', period_number: '1', start_time: '', end_time: '', room: '' });
  const [academicDay, setAcademicDay] = useState({ day_start_time: '07:00', day_end_time: '19:00', teaching_weekdays: [1, 2, 3, 4, 5, 6, 7] });
  const [eventType, setEventType] = useState({ program_id: '', name: '', category: 'EXAM', attendance_mode: 'REQUIRED', color: '#7c3aed' });
  const [calendarEvent, setCalendarEvent] = useState({ class_id: '', event_type_id: '', event_date: '', period_number: '', start_time: '', end_time: '', faculty_username: '', subject_name: '', title: '', room: '', notes: '' });
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);

  const load = async () => {
    const { data: response } = await axios.get(`${API_URL}/academic/access`);
    setData({
      scopes: response.scopes || [],
      branch_scopes: response.branch_scopes || [], classes: response.classes || [],
      faculty: response.faculty || [], assignments: response.assignments || [], scope_assignments: response.scope_assignments || [], practicals: response.practicals || [], timetable: response.timetable || [],
      timetable_settings: response.timetable_settings || [], event_types: response.event_types || [], calendar_events: response.calendar_events || [], subjects: response.subjects || [],
    });
    setDataLoaded(true);
  };
  useEffect(() => { load().catch(error => setMessage(error.response?.data?.error || 'Unable to load branch workspace.')); }, []);

  useEffect(() => {
    if (!filterCacheKey) return;
    setFiltersHydrated(false);
    const cached = readFilterCache(filterCacheKey);
    setSubject(current => ({
      ...current,
      branch_key: safeFilterValue(cached.subject?.branch_key),
      year_of_study: safeFilterValue(cached.subject?.year_of_study),
      semester: safeFilterValue(cached.subject?.semester),
    }));
    setAssignment(current => ({
      ...current,
      faculty_username: safeFilterValue(cached.assignment?.faculty_username),
      branch_key: safeFilterValue(cached.assignment?.branch_key),
      year_of_study: safeFilterValue(cached.assignment?.year_of_study),
      semester: safeFilterValue(cached.assignment?.semester),
      subject_name: safeFilterValue(cached.assignment?.subject_name),
    }));
    setSubjectListFilters({
      branch_key: safeFilterValue(cached.subject_list?.branch_key),
      year_of_study: safeFilterValue(cached.subject_list?.year_of_study),
      semester: safeFilterValue(cached.subject_list?.semester),
      subject_name: safeFilterValue(cached.subject_list?.subject_name),
    });
    setAssignmentListFilters({
      faculty_username: safeFilterValue(cached.assignment_list?.faculty_username),
      branch_key: safeFilterValue(cached.assignment_list?.branch_key),
      year_of_study: safeFilterValue(cached.assignment_list?.year_of_study),
      semester: safeFilterValue(cached.assignment_list?.semester),
      subject_name: safeFilterValue(cached.assignment_list?.subject_name),
    });
    setEntry(current => ({
      ...current,
      class_id: safeFilterValue(cached.timetable?.class_id),
      faculty_username: safeFilterValue(cached.timetable?.faculty_username),
      subject_name: safeFilterValue(cached.timetable?.subject_name),
      weekday: safeFilterValue(cached.timetable?.weekday) || '1',
    }));
    setEventType(current => ({ ...current, program_id: safeFilterValue(cached.event_type?.program_id) }));
    setCalendarEvent(current => ({
      ...current,
      class_id: safeFilterValue(cached.calendar?.class_id),
      event_type_id: safeFilterValue(cached.calendar?.event_type_id),
      faculty_username: safeFilterValue(cached.calendar?.faculty_username),
      subject_name: safeFilterValue(cached.calendar?.subject_name),
    }));
    setFiltersHydrated(true);
  }, [filterCacheKey]);

  useEffect(() => {
    if (!filterCacheKey || !filtersHydrated) return;
    const cached = {
      subject: { branch_key: subject.branch_key, year_of_study: subject.year_of_study, semester: subject.semester },
      assignment: {
        faculty_username: assignment.faculty_username, branch_key: assignment.branch_key,
        year_of_study: assignment.year_of_study, semester: assignment.semester,
        subject_name: assignment.subject_name,
      },
      subject_list: subjectListFilters,
      assignment_list: assignmentListFilters,
      timetable: { class_id: entry.class_id, faculty_username: entry.faculty_username, subject_name: entry.subject_name, weekday: entry.weekday },
      event_type: { program_id: eventType.program_id },
      calendar: {
        class_id: calendarEvent.class_id, event_type_id: calendarEvent.event_type_id,
        faculty_username: calendarEvent.faculty_username, subject_name: calendarEvent.subject_name,
      },
    };
    try { localStorage.setItem(filterCacheKey, JSON.stringify(cached)); } catch { /* Browser storage may be unavailable. */ }
  }, [
    filterCacheKey, filtersHydrated,
    subject.branch_key, subject.year_of_study, subject.semester,
    assignment.faculty_username, assignment.branch_key, assignment.year_of_study, assignment.semester, assignment.subject_name,
    subjectListFilters, assignmentListFilters,
    entry.class_id, entry.faculty_username, entry.subject_name, entry.weekday,
    eventType.program_id,
    calendarEvent.class_id, calendarEvent.event_type_id, calendarEvent.faculty_username, calendarEvent.subject_name,
  ]);

  const selectedTimetableClass = useMemo(() => data.classes.find(item => String(item.id) === String(entry.class_id)), [data.classes, entry.class_id]);
  const selectedAssignments = useMemo(
    () => data.scope_assignments.filter(item => selectedTimetableClass && String(item.academic_session_id) === String(selectedTimetableClass.academic_session_id) && String(item.program_id) === String(selectedTimetableClass.program_id) && String(item.year_of_study) === String(selectedTimetableClass.year_of_study) && (item.semester == null || String(item.semester) === String(selectedTimetableClass.semester))),
    [data.scope_assignments, selectedTimetableClass],
  );
  const selectedPracticals = useMemo(
    () => data.practicals.filter(item => String(item.class_id) === String(entry.class_id)),
    [data.practicals, entry.class_id],
  );
  const selectedClassTimetable = useMemo(
    () => data.timetable
      .filter(item => String(item.class_id) === String(entry.class_id))
      .sort((left, right) => Number(left.weekday) - Number(right.weekday)
        || (toMinutes(left.start_time) ?? Number.MAX_SAFE_INTEGER) - (toMinutes(right.start_time) ?? Number.MAX_SAFE_INTEGER)
        || Number(left.period_number) - Number(right.period_number)),
    [data.timetable, entry.class_id],
  );
  const selectedDayTimetable = useMemo(
    () => selectedClassTimetable.filter(item => String(item.weekday) === String(entry.weekday)),
    [selectedClassTimetable, entry.weekday],
  );
  const selectedTimetableSettings = useMemo(
    () => data.timetable_settings.find(item => String(item.class_id) === String(entry.class_id)) || {
      class_id: entry.class_id,
      day_start_time: '07:00',
      day_end_time: '19:00',
      teaching_weekdays: [1, 2, 3, 4, 5, 6, 7],
    },
    [data.timetable_settings, entry.class_id],
  );
  const subjectBranchOptions = useMemo(
    () => data.branch_scopes.map(scope => ({
      ...scope,
      key: `${scope.academic_session_id}|${scope.program_id}`,
      label: `${scope.session_code} · ${scope.program_code}`,
    })),
    [data.branch_scopes],
  );
  const selectedSubjectBranch = useMemo(
    () => subjectBranchOptions.find(item => item.key === subject.branch_key),
    [subjectBranchOptions, subject.branch_key],
  );
  const yearsForBranch = useCallback(branch => {
    if (!branch) return [];
    if (user?.role === 'year_admin') {
      return uniqueSorted(data.scopes
        .filter(scope => String(scope.academic_session_id) === String(branch.academic_session_id)
          && String(scope.program_id) === String(branch.program_id))
        .map(scope => scope.year_of_study))
        .map(Number);
    }
    return Array.from(
      { length: Math.max(0, Number(branch.duration_years || 0)) },
      (_, index) => index + 1,
    );
  }, [data.scopes, user?.role]);
  const subjectYearOptions = useMemo(
    () => yearsForBranch(selectedSubjectBranch),
    [selectedSubjectBranch, yearsForBranch],
  );
  const subjectSemesterOptions = useMemo(
    () => String(selectedSubjectBranch?.structure || '').toUpperCase() !== 'SEMESTER' || !subject.year_of_study ? [] : Array.from(
      { length: Math.max(1, Number(selectedSubjectBranch?.semesters_per_year || 2)) },
      (_, index) => ((Number(subject.year_of_study) - 1) * Number(selectedSubjectBranch?.semesters_per_year || 2)) + index + 1,
    ),
    [selectedSubjectBranch, subject.year_of_study],
  );
  const selectedAssignmentBranch = useMemo(() => subjectBranchOptions.find(item => item.key === assignment.branch_key), [subjectBranchOptions, assignment.branch_key]);
  const assignmentYearOptions = useMemo(
    () => yearsForBranch(selectedAssignmentBranch),
    [selectedAssignmentBranch, yearsForBranch],
  );
  const assignmentSemesterOptions = useMemo(
    () => String(selectedAssignmentBranch?.structure || '').toUpperCase() !== 'SEMESTER' || !assignment.year_of_study ? [] : Array.from(
      { length: Math.max(1, Number(selectedAssignmentBranch?.semesters_per_year || 2)) },
      (_, index) => ((Number(assignment.year_of_study) - 1) * Number(selectedAssignmentBranch?.semesters_per_year || 2)) + index + 1,
    ),
    [selectedAssignmentBranch, assignment.year_of_study],
  );
  const availableSubjects = useMemo(
    () => data.subjects.filter(item => selectedAssignmentBranch && String(item.academic_session_id) === String(selectedAssignmentBranch.academic_session_id) && String(item.program_id) === String(selectedAssignmentBranch.program_id) && String(item.year_of_study) === String(assignment.year_of_study) && (item.semester == null || String(item.semester) === String(assignment.semester))),
    [data.subjects, selectedAssignmentBranch, assignment.year_of_study, assignment.semester],
  );
  const subjectListBranchOptions = useMemo(
    () => subjectBranchOptions.filter(scope => data.subjects.some(item => academicBranchKey(item) === scope.key)),
    [subjectBranchOptions, data.subjects],
  );
  const subjectListYearOptions = useMemo(() => uniqueSorted(data.subjects
    .filter(item => !subjectListFilters.branch_key || academicBranchKey(item) === subjectListFilters.branch_key)
    .map(item => item.year_of_study)), [data.subjects, subjectListFilters.branch_key]);
  const subjectListSemesterOptions = useMemo(() => uniqueSorted(data.subjects
    .filter(item => (!subjectListFilters.branch_key || academicBranchKey(item) === subjectListFilters.branch_key)
      && (!subjectListFilters.year_of_study || String(item.year_of_study) === subjectListFilters.year_of_study))
    .map(academicSemesterValue)), [data.subjects, subjectListFilters.branch_key, subjectListFilters.year_of_study]);
  const subjectListNameOptions = useMemo(() => uniqueSorted(data.subjects
    .filter(item => (!subjectListFilters.branch_key || academicBranchKey(item) === subjectListFilters.branch_key)
      && (!subjectListFilters.year_of_study || String(item.year_of_study) === subjectListFilters.year_of_study)
      && (!subjectListFilters.semester || academicSemesterValue(item) === subjectListFilters.semester))
    .map(item => item.name)), [data.subjects, subjectListFilters.branch_key, subjectListFilters.year_of_study, subjectListFilters.semester]);
  const visibleSubjects = useMemo(() => data.subjects.filter(item => (
    (!subjectListFilters.branch_key || academicBranchKey(item) === subjectListFilters.branch_key)
    && (!subjectListFilters.year_of_study || String(item.year_of_study) === subjectListFilters.year_of_study)
    && (!subjectListFilters.semester || academicSemesterValue(item) === subjectListFilters.semester)
    && (!subjectListFilters.subject_name || item.name === subjectListFilters.subject_name)
    && (!subjectFilter.trim() || `${item.name} ${item.session_code || ''} ${item.program_code} Year ${item.year_of_study}`.toLowerCase().includes(subjectFilter.trim().toLowerCase()))
  )), [data.subjects, subjectListFilters, subjectFilter]);
  const assignmentFacultyOptions = useMemo(() => uniqueSorted(data.scope_assignments.map(item => item.faculty_username)), [data.scope_assignments]);
  const assignmentListBranchOptions = useMemo(() => subjectBranchOptions.filter(scope => data.scope_assignments.some(item => (
    academicBranchKey(item) === scope.key
    && (!assignmentListFilters.faculty_username || item.faculty_username === assignmentListFilters.faculty_username)
  ))), [subjectBranchOptions, data.scope_assignments, assignmentListFilters.faculty_username]);
  const assignmentListYearOptions = useMemo(() => uniqueSorted(data.scope_assignments
    .filter(item => (!assignmentListFilters.faculty_username || item.faculty_username === assignmentListFilters.faculty_username)
      && (!assignmentListFilters.branch_key || academicBranchKey(item) === assignmentListFilters.branch_key))
    .map(item => item.year_of_study)), [data.scope_assignments, assignmentListFilters.faculty_username, assignmentListFilters.branch_key]);
  const assignmentListSemesterOptions = useMemo(() => uniqueSorted(data.scope_assignments
    .filter(item => (!assignmentListFilters.faculty_username || item.faculty_username === assignmentListFilters.faculty_username)
      && (!assignmentListFilters.branch_key || academicBranchKey(item) === assignmentListFilters.branch_key)
      && (!assignmentListFilters.year_of_study || String(item.year_of_study) === assignmentListFilters.year_of_study))
    .map(academicSemesterValue)), [data.scope_assignments, assignmentListFilters.faculty_username, assignmentListFilters.branch_key, assignmentListFilters.year_of_study]);
  const assignmentListSubjectOptions = useMemo(() => uniqueSorted(data.scope_assignments
    .filter(item => (!assignmentListFilters.faculty_username || item.faculty_username === assignmentListFilters.faculty_username)
      && (!assignmentListFilters.branch_key || academicBranchKey(item) === assignmentListFilters.branch_key)
      && (!assignmentListFilters.year_of_study || String(item.year_of_study) === assignmentListFilters.year_of_study)
      && (!assignmentListFilters.semester || academicSemesterValue(item) === assignmentListFilters.semester))
    .map(item => item.subject_name)), [data.scope_assignments, assignmentListFilters.faculty_username, assignmentListFilters.branch_key, assignmentListFilters.year_of_study, assignmentListFilters.semester]);
  const visibleAssignments = useMemo(() => data.scope_assignments.filter(item => (
    (!assignmentListFilters.faculty_username || item.faculty_username === assignmentListFilters.faculty_username)
    && (!assignmentListFilters.branch_key || academicBranchKey(item) === assignmentListFilters.branch_key)
    && (!assignmentListFilters.year_of_study || String(item.year_of_study) === assignmentListFilters.year_of_study)
    && (!assignmentListFilters.semester || academicSemesterValue(item) === assignmentListFilters.semester)
    && (!assignmentListFilters.subject_name || item.subject_name === assignmentListFilters.subject_name)
    && (!assignmentFilter.trim() || `${item.subject_name} ${item.faculty_username} ${item.session_code || ''} ${item.program_code} Year ${item.year_of_study}`.toLowerCase().includes(assignmentFilter.trim().toLowerCase()))
  )), [data.scope_assignments, assignmentListFilters, assignmentFilter]);
  const selectedCalendarClass = useMemo(
    () => data.classes.find(item => String(item.id) === String(calendarEvent.class_id)),
    [data.classes, calendarEvent.class_id],
  );
  const calendarAssignments = useMemo(
    () => data.scope_assignments.filter(item => selectedCalendarClass && String(item.academic_session_id) === String(selectedCalendarClass.academic_session_id) && String(item.program_id) === String(selectedCalendarClass.program_id) && String(item.year_of_study) === String(selectedCalendarClass.year_of_study) && (item.semester == null || String(item.semester) === String(selectedCalendarClass.semester))),
    [data.scope_assignments, selectedCalendarClass],
  );
  const availableEventTypes = useMemo(
    () => data.event_types.filter(item => !selectedCalendarClass || String(item.program_id) === String(selectedCalendarClass.program_id)),
    [data.event_types, selectedCalendarClass],
  );
  const selectedEventType = useMemo(
    () => data.event_types.find(item => String(item.id) === String(calendarEvent.event_type_id)),
    [data.event_types, calendarEvent.event_type_id],
  );

  useEffect(() => {
    if (!dataLoaded || !filtersHydrated) return;

    setSubject(current => {
      const branch = subjectBranchOptions.find(item => item.key === current.branch_key);
      if (!branch) return current.branch_key || current.year_of_study || current.semester
        ? { ...current, branch_key: '', year_of_study: '', semester: '' }
        : current;
      const validYears = yearsForBranch(branch).map(String);
      if (!validYears.includes(String(current.year_of_study))) {
        return current.year_of_study || current.semester ? { ...current, year_of_study: '', semester: '' } : current;
      }
      const terms = Math.max(1, Number(branch.semesters_per_year || 2));
      const validSemesters = String(branch.structure || '').toUpperCase() === 'SEMESTER'
        ? Array.from({ length: terms }, (_, index) => String(((Number(current.year_of_study) - 1) * terms) + index + 1))
        : [];
      return current.semester && !validSemesters.includes(String(current.semester)) ? { ...current, semester: '' } : current;
    });

    setAssignment(current => {
      const facultyValid = !current.faculty_username || data.faculty.some(item => item.username === current.faculty_username);
      const branch = subjectBranchOptions.find(item => item.key === current.branch_key);
      if (!branch) return {
        ...current, faculty_username: facultyValid ? current.faculty_username : '',
        branch_key: '', year_of_study: '', semester: '', subject_name: '',
      };
      const validYears = yearsForBranch(branch).map(String);
      if (!validYears.includes(String(current.year_of_study))) return {
        ...current, faculty_username: facultyValid ? current.faculty_username : '',
        year_of_study: '', semester: '', subject_name: '',
      };
      const terms = Math.max(1, Number(branch.semesters_per_year || 2));
      const validSemesters = String(branch.structure || '').toUpperCase() === 'SEMESTER'
        ? Array.from({ length: terms }, (_, index) => String(((Number(current.year_of_study) - 1) * terms) + index + 1))
        : [];
      const semester = current.semester && !validSemesters.includes(String(current.semester)) ? '' : current.semester;
      const subjectValid = !current.subject_name || data.subjects.some(item => (
        item.name === current.subject_name
        && String(item.academic_session_id) === String(branch.academic_session_id)
        && String(item.program_id) === String(branch.program_id)
        && String(item.year_of_study) === String(current.year_of_study)
        && (item.semester == null || String(item.semester) === String(semester))
      ));
      return facultyValid && semester === current.semester && subjectValid ? current : {
        ...current,
        faculty_username: facultyValid ? current.faculty_username : '',
        semester,
        subject_name: subjectValid ? current.subject_name : '',
      };
    });

    setEntry(current => {
      const selectedClass = data.classes.find(item => String(item.id) === String(current.class_id));
      if (current.class_id && !selectedClass) return { ...current, class_id: '', faculty_username: '', subject_name: '', practical_id: '', source_key: '' };
      const practicalValid = current.practical_id && data.practicals.some(item => (
        String(item.id) === String(current.practical_id)
        && String(item.class_id) === String(current.class_id)
        && item.status === 'ACTIVE'
      ));
      const pairValid = practicalValid || !current.faculty_username || data.scope_assignments.some(item => (
        selectedClass
        && item.faculty_username === current.faculty_username
        && item.subject_name === current.subject_name
        && String(item.academic_session_id) === String(selectedClass.academic_session_id)
        && String(item.program_id) === String(selectedClass.program_id)
        && String(item.year_of_study) === String(selectedClass.year_of_study)
        && (item.semester == null || String(item.semester) === String(selectedClass.semester))
      ));
      return pairValid ? current : { ...current, faculty_username: '', subject_name: '', practical_id: '', source_key: '' };
    });

    setEventType(current => (
      current.program_id && !data.branch_scopes.some(scope => String(scope.program_id) === String(current.program_id))
        ? { ...current, program_id: '' }
        : current
    ));

    setCalendarEvent(current => {
      const selectedClass = data.classes.find(item => String(item.id) === String(current.class_id));
      if (!selectedClass) return current.class_id || current.event_type_id || current.faculty_username || current.subject_name
        ? { ...current, class_id: '', event_type_id: '', faculty_username: '', subject_name: '' }
        : current;
      const typeValid = !current.event_type_id || data.event_types.some(item => (
        String(item.id) === String(current.event_type_id)
        && String(item.program_id) === String(selectedClass.program_id)
      ));
      const assignmentValid = !current.faculty_username || data.scope_assignments.some(item => (
        item.faculty_username === current.faculty_username
        && item.subject_name === current.subject_name
        && String(item.academic_session_id) === String(selectedClass.academic_session_id)
        && String(item.program_id) === String(selectedClass.program_id)
        && String(item.year_of_study) === String(selectedClass.year_of_study)
      ));
      return typeValid && assignmentValid ? current : {
        ...current,
        event_type_id: typeValid ? current.event_type_id : '',
        faculty_username: assignmentValid ? current.faculty_username : '',
        subject_name: assignmentValid ? current.subject_name : '',
      };
    });
  }, [dataLoaded, filtersHydrated, data, subjectBranchOptions, yearsForBranch]);

  useEffect(() => {
    if (subjectBranchOptions.length === 1) {
      const onlyKey = subjectBranchOptions[0].key;
      const assignedYears = yearsForBranch(subjectBranchOptions[0]);
      const onlyYear = assignedYears.length === 1 ? String(assignedYears[0]) : '';
      setSubject(current => ({
        ...current,
        branch_key: current.branch_key || onlyKey,
        year_of_study: current.year_of_study || onlyYear,
      }));
      setAssignment(current => ({
        ...current,
        branch_key: current.branch_key || onlyKey,
        year_of_study: current.year_of_study || onlyYear,
      }));
    }
  }, [subjectBranchOptions, yearsForBranch]);

  useEffect(() => {
    const teachingDays = Array.isArray(selectedTimetableSettings.teaching_weekdays)
      ? selectedTimetableSettings.teaching_weekdays.map(Number).filter(day => day >= 1 && day <= 7)
      : [1, 2, 3, 4, 5, 6, 7];
    const normalizedDays = teachingDays.length ? teachingDays : [1, 2, 3, 4, 5, 6, 7];
    setAcademicDay({
      day_start_time: String(selectedTimetableSettings.day_start_time || '07:00').slice(0, 5),
      day_end_time: String(selectedTimetableSettings.day_end_time || '19:00').slice(0, 5),
      teaching_weekdays: normalizedDays,
    });
    setEntry(current => (
      current.class_id && !normalizedDays.includes(Number(current.weekday))
        ? { ...current, id: '', weekday: String(normalizedDays[0]), start_time: '', end_time: '', room: '' }
        : current
    ));
  }, [entry.class_id, selectedTimetableSettings]);
  const changeSubjectListFilter = (key, value) => {
    const order = ['branch_key', 'year_of_study', 'semester', 'subject_name'];
    setSubjectListFilters(current => {
      const next = { ...current, [key]: value };
      order.slice(order.indexOf(key) + 1).forEach(child => { next[child] = ''; });
      return next;
    });
  };
  const changeAssignmentListFilter = (key, value) => {
    const order = ['faculty_username', 'branch_key', 'year_of_study', 'semester', 'subject_name'];
    setAssignmentListFilters(current => {
      const next = { ...current, [key]: value };
      order.slice(order.indexOf(key) + 1).forEach(child => { next[child] = ''; });
      return next;
    });
  };
  const classLabel = item => `${item.session_code || ''} · ${item.program_code || ''} · Year ${item.year_of_study || item.class_year || ''} · ${item.label || item.division || ''}`;
  const input = 'mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-800';
  const fieldLabel = 'block text-xs font-medium text-slate-600';
  const card = 'rounded-xl border border-slate-200 bg-white p-5 shadow-sm';
  const [defaultPageTitle, defaultPageDescription] = pageDetails[section] || pageDetails.faculty;
  const pageTitle = section === 'faculty' && !canManageYearOperations ? 'Faculty Oversight' : defaultPageTitle;
  const pageDescription = section === 'faculty' && !canManageYearOperations
    ? 'Review faculty accounts created by the Year Administrators in your assigned branch.'
    : defaultPageDescription;

  const createFaculty = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      if (!canManageYearOperations) throw new Error('Only a Year Admin can create or edit faculty accounts.');
      if (editingFacultyUsername) {
        await axios.patch(`${API_URL}/academic/faculty-logins/${encodeURIComponent(editingFacultyUsername)}`, facultyLogin);
        setMessage('Faculty login updated.');
      } else {
        await axios.post(`${API_URL}/auth/register`, { ...facultyLogin, role: 'faculty' });
        setMessage('Faculty login created. Map the faculty member to a year, semester and subject from Faculty Assignments.');
      }
      setEditingFacultyUsername(null);
      setFacultyLogin({ username: '' });
      await load();
    } catch (error) { setMessage(error.response?.data?.error || `Unable to ${editingFacultyUsername ? 'update' : 'create'} faculty login.`); }
    finally { setBusy(false); }
  };

  const assignFaculty = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      if (!selectedAssignmentBranch) throw new Error('Select an assigned session and branch.');
      const payload = {
        faculty_username: assignment.faculty_username,
        academic_session_id: Number(selectedAssignmentBranch.academic_session_id),
        program_id: Number(selectedAssignmentBranch.program_id),
        year_of_study: Number(assignment.year_of_study),
        semester: assignment.semester ? Number(assignment.semester) : null,
        subject_name: assignment.subject_name,
      };
      if (editingAssignmentId) {
        await axios.patch(`${API_URL}/academic/faculty-scope-assignments/${editingAssignmentId}`, payload);
        setMessage('Faculty assignment updated.');
      } else {
        await axios.post(`${API_URL}/academic/faculty-assignments`, payload);
        setMessage('Faculty assigned to the selected branch, year, semester and subject.');
      }
      setEditingAssignmentId(null);
      setAssignment(current => ({ ...current, subject_name: '' }));
      await load();
    } catch (error) { setMessage(error.response?.data?.error || error.message || 'Unable to assign faculty.'); }
    finally { setBusy(false); }
  };

  const saveSubject = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      if (editingSubjectId) {
        await axios.patch(`${API_URL}/academic/subjects/${editingSubjectId}`, { name: subject.name });
        setEditingSubjectId(null);
        setSubject(current => ({ ...current, name: '' }));
        setMessage('Subject updated.');
        await load();
        return;
      }
      if (!selectedSubjectBranch) throw new Error('Select an assigned session and branch.');
      const selectedYear = Number(subject.year_of_study);
      if (!subjectYearOptions.includes(selectedYear)) throw new Error('Select a valid year of study.');
      if (subject.semester && String(selectedSubjectBranch.structure || '').toUpperCase() === 'SEMESTER' && !subjectSemesterOptions.includes(Number(subject.semester))) throw new Error('Select a valid semester.');
      await axios.post(`${API_URL}/academic/subjects`, {
        academic_session_id: Number(selectedSubjectBranch.academic_session_id),
        program_id: Number(selectedSubjectBranch.program_id),
        year_of_study: selectedYear,
        semester: subject.semester ? Number(subject.semester) : null,
        name: subject.name,
      });
      setSubject(current => ({ ...current, name: '' }));
      setMessage('Subject created for the selected branch, year and semester.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || error.message || 'Unable to create subject.'); }
    finally { setBusy(false); }
  };

  const saveTimetable = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      if (!entry.start_time || !entry.end_time) throw new Error('Choose both a start time and an end time.');
      if ((toMinutes(entry.end_time) ?? 0) <= (toMinutes(entry.start_time) ?? 0)) throw new Error('End time must be later than start time.');
      await axios.post(`${API_URL}/academic/timetable`, {
        ...entry, class_id: Number(entry.class_id), practical_id: entry.practical_id ? Number(entry.practical_id) : null,
        weekday: Number(entry.weekday), period_number: Number(entry.period_number),
      });
      setEntry(current => ({ ...current, id: '', practical_id: '', source_key: '', start_time: '', end_time: '', room: '' }));
      setMessage(entry.id ? 'Academic timetable lecture updated.' : 'Academic timetable lecture added.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || error.message || 'Unable to save timetable lecture.'); }
    finally { setBusy(false); }
  };

  const saveAcademicDay = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      if (!entry.class_id) throw new Error('Select a class before configuring its academic day.');
      if ((toMinutes(academicDay.day_end_time) ?? 0) <= (toMinutes(academicDay.day_start_time) ?? 0)) {
        throw new Error('Academic day end time must be later than its start time.');
      }
      if (!academicDay.teaching_weekdays.length) throw new Error('Select at least one teaching day.');
      await axios.post(`${API_URL}/academic/timetable-settings`, {
        class_id: Number(entry.class_id),
        day_start_time: academicDay.day_start_time,
        day_end_time: academicDay.day_end_time,
        teaching_weekdays: academicDay.teaching_weekdays,
      });
      setMessage('Academic day and teaching weekdays saved for this class.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || error.message || 'Unable to save the academic day.'); }
    finally { setBusy(false); }
  };

  const prepareTimetableSlot = (startTime, endTime) => {
    if (!entry.class_id) {
      setMessage('Select a class before choosing a free time on the clock.');
      return;
    }
    const usedPeriods = new Set(selectedDayTimetable.map(item => Number(item.period_number)));
    const nextPeriod = Array.from({ length: 20 }, (_, index) => index + 1).find(period => !usedPeriods.has(period)) || 20;
    setEntry(current => ({ ...current, id: '', start_time: startTime, end_time: endTime, period_number: String(nextPeriod) }));
    setMessage(`Open time selected: ${formatTime(startTime)} to ${formatTime(endTime)}. Choose the faculty and subject, then save.`);
  };

  const editTimetableEntry = (item) => {
    const practical = data.practicals.find(candidate => (
      String(candidate.class_id) === String(item.class_id)
      && String(candidate.faculty_username || '').toLowerCase() === String(item.faculty_username || '').toLowerCase()
      && String(candidate.subject_name || '').toLowerCase() === String(item.subject_name || '').toLowerCase()
    ));
    const assignment = selectedAssignments.find(candidate => (
      String(candidate.faculty_username || '').toLowerCase() === String(item.faculty_username || '').toLowerCase()
      && String(candidate.subject_name || '').toLowerCase() === String(item.subject_name || '').toLowerCase()
    ));
    setEntry({
      id: String(item.id), class_id: String(item.class_id), faculty_username: item.faculty_username || '',
      subject_name: item.subject_name || '', practical_id: practical ? String(practical.id) : '',
      source_key: practical ? `practical:${practical.id}` : assignment ? `assignment:${assignment.id}` : '',
      weekday: String(item.weekday), period_number: String(item.period_number),
      start_time: String(item.start_time || '').slice(0, 5), end_time: String(item.end_time || '').slice(0, 5), room: item.room || '',
    });
    setMessage(`Editing ${item.subject_name} on ${weekdays[Number(item.weekday) - 1]}.`);
  };

  const cancelTimetableEdit = () => {
    setEntry(current => ({ ...current, id: '', practical_id: '', source_key: '', start_time: '', end_time: '', room: '' }));
    setMessage('Edit cancelled. Select a free slot to add another lecture.');
  };

  const removeTimetableEntry = async (item) => {
    if (!window.confirm(`Delete ${item.subject_name} from ${weekdays[Number(item.weekday) - 1]}?`)) return;
    setBusy(true); setMessage('');
    try {
      await axios.delete(`${API_URL}/academic/timetable/${item.id}`);
      if (String(entry.id) === String(item.id)) cancelTimetableEdit();
      setMessage('Timetable lecture deleted.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to delete this timetable lecture.'); }
    finally { setBusy(false); }
  };

  const saveEventType = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/event-types`, { ...eventType, program_id: Number(eventType.program_id) });
      setEventType(value => ({ ...value, name: '' }));
      setMessage('Academic event type saved for the selected branch.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to save event type.'); }
    finally { setBusy(false); }
  };

  const saveCalendarEvent = async event => {
    event.preventDefault(); setBusy(true); setMessage('');
    try {
      await axios.post(`${API_URL}/academic/calendar-events`, {
        ...calendarEvent,
        class_id: Number(calendarEvent.class_id),
        event_type_id: Number(calendarEvent.event_type_id),
        period_number: calendarEvent.period_number ? Number(calendarEvent.period_number) : null,
      });
      setCalendarEvent(current => ({ ...current, event_date: '', period_number: '', start_time: '', end_time: '', title: '', room: '', notes: '' }));
      setMessage('Academic calendar event scheduled. Attendance will follow its configured mode.');
      await load();
    } catch (error) { setMessage(error.response?.data?.error || 'Unable to schedule academic calendar event.'); }
    finally { setBusy(false); }
  };

  const remove = async (url, prompt) => {
    if (!window.confirm(prompt)) return;
    try { await axios.delete(`${API_URL}${url}`); await load(); }
    catch (error) { setMessage(error.response?.data?.error || 'Unable to remove this record.'); }
  };

  return <div className="space-y-6">
    <div><h1 className="text-2xl font-bold text-slate-800">{pageTitle}</h1><p className="mt-1 text-sm text-slate-500">{pageDescription}</p></div>
    {message && <div className="rounded-lg border border-indigo-200 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{message}</div>}
    {!canManageYearOperations && <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800"><strong>Branch oversight:</strong> this page combines all assigned Year Admin data. Year-level changes are completed by the responsible Year Admin.</div>}
    <div className="flex flex-wrap gap-2">{data.branch_scopes.map(scope => <span key={scope.id} className="rounded-full bg-violet-50 px-3 py-1 text-xs font-semibold text-violet-700">{scope.session_code} · {scope.program_code}</span>)}</div>

    {section === 'faculty' && <div className={`grid gap-5 ${canManageYearOperations ? 'xl:grid-cols-2' : ''}`}>
      {canManageYearOperations && <form onSubmit={createFaculty} className={card}>
        <div className="mb-4 flex items-center gap-2"><UserPlus size={20} className="text-emerald-600"/><h2 className="font-bold text-slate-800">Register faculty login</h2></div>
        <label className="text-xs font-medium text-slate-600">Faculty email<input required type="email" className={input} value={facultyLogin.username} onChange={e => setFacultyLogin(v => ({ ...v, username: e.target.value }))}/></label>
        {!editingFacultyUsername && <p className="mt-3 text-xs text-slate-500">The faculty member signs in with Google. If Google is unavailable, they can request a single-use email code valid for five minutes.</p>}
        <div className="mt-4 flex items-center gap-2">
          <button disabled={busy} className="rounded-lg bg-emerald-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{editingFacultyUsername ? 'Save faculty' : 'Create faculty'}</button>
          {editingFacultyUsername && <button type="button" onClick={() => { setEditingFacultyUsername(null); setFacultyLogin({ username: '' }); }} className="rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600">Cancel</button>}
        </div>
      </form>}

      <section className={card}>
        <div className="mb-4 flex items-center gap-2"><Users size={20} className="text-emerald-600"/><h2 className="font-bold text-slate-800">Registered faculty</h2></div>
        <div className="divide-y rounded-lg border">{data.faculty.length === 0 ? <p className="p-4 text-sm text-slate-500">No faculty logins registered.</p> : data.faculty.map(item => <div key={item.username} className="flex items-center justify-between gap-3 p-3"><div><strong className="text-sm text-slate-800">{item.name || item.username}</strong>{item.name && <p className="text-xs text-slate-500">{item.username}</p>}</div>{canManageYearOperations && <div className="flex items-center gap-2"><button type="button" onClick={() => { setEditingFacultyUsername(item.username); setFacultyLogin({ username: item.username }); }} title="Edit faculty" className="text-slate-500 hover:text-emerald-600"><Pencil size={15}/></button><button type="button" onClick={() => remove(`/academic/faculty-logins/${encodeURIComponent(item.username)}`, `Delete faculty ${item.username}?`)} title="Delete faculty" className="text-red-500"><Trash2 size={16}/></button></div>}</div>)}</div>
      </section>
    </div>}

    {section === 'subjects' && <>
      {canManageYearOperations && <form onSubmit={saveSubject} className={card}>
        <div className="mb-4 flex items-center gap-2"><BookOpen size={20} className="text-blue-600"/><h2 className="font-bold text-slate-800">Create branch and year subject</h2></div>
        <p className="mb-3 text-xs text-slate-500">First choose the assigned academic session and branch, then choose the exact year for the subject.</p>
        <div className="grid gap-3 md:grid-cols-3">
          <label className="text-xs font-medium text-slate-600">Academic session and branch<SearchableSelect required className={input} value={subject.branch_key} onChange={e => setSubject(v => ({ ...v, branch_key: e.target.value, year_of_study: '', semester: '' }))}><option value="">Select session and branch</option>{subjectBranchOptions.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}</SearchableSelect></label>
          <label className="text-xs font-medium text-slate-600">Year of study<SearchableSelect required disabled={!selectedSubjectBranch} className={input} value={subject.year_of_study} onChange={e => setSubject(v => ({ ...v, year_of_study: e.target.value, semester: '' }))}><option value="">{selectedSubjectBranch ? 'Select year' : 'Choose a branch first'}</option>{subjectYearOptions.map(year => <option key={year} value={year}>Year {year}</option>)}</SearchableSelect></label>
          {String(selectedSubjectBranch?.structure || '').toUpperCase() === 'SEMESTER' && <label className="text-xs font-medium text-slate-600">Semester (optional)<SearchableSelect disabled={!subject.year_of_study} className={input} value={subject.semester} onChange={e => setSubject(v => ({ ...v, semester: e.target.value }))}><option value="">No semester / all semesters</option>{subjectSemesterOptions.map(semester => <option key={semester} value={semester}>Semester {semester}</option>)}</SearchableSelect></label>}
        </div>
        {subjectBranchOptions.length === 0 && <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">No branch scope is assigned to this login. The College Admin must assign an academic session and branch in Institution Access.</p>}
        {selectedSubjectBranch && subjectYearOptions.length === 0 && <p className="mt-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800">This branch has no course duration configured. The College Admin must set the number of academic years before subjects can be created.</p>}
        <label className="mt-3 block text-xs font-medium text-slate-600">Subject name<input required maxLength={150} className={input} placeholder="Example: Data Structures" value={subject.name} onChange={e => setSubject(v => ({ ...v, name: e.target.value }))}/></label>
        <div className="mt-4 flex items-center gap-2">
          <button disabled={busy} className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{editingSubjectId ? 'Save subject' : 'Create subject'}</button>
          {editingSubjectId && <button type="button" onClick={() => { setEditingSubjectId(null); setSubject(v => ({ ...v, name: '' })); }} className="rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600">Cancel</button>}
        </div>
      </form>}
      <section className={card}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-bold text-slate-800">Configured subjects by branch and year</h2>
          <input type="search" value={subjectFilter} onChange={e => setSubjectFilter(e.target.value)} placeholder="Filter subjects..." className="w-full sm:w-56 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-700" />
        </div>
        <div className="mb-4 grid gap-3 md:grid-cols-2 xl:grid-cols-5">
          <label className={fieldLabel}>Session and branch<SearchableSelect aria-label="Filter subjects by session and branch" className={input} value={subjectListFilters.branch_key} onChange={e => changeSubjectListFilter('branch_key', e.target.value)}><option value="">All sessions and branches</option>{subjectListBranchOptions.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Year<SearchableSelect aria-label="Filter subjects by year" className={input} value={subjectListFilters.year_of_study} onChange={e => changeSubjectListFilter('year_of_study', e.target.value)}><option value="">All years</option>{subjectListYearOptions.map(value => <option key={value} value={value}>Year {value}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Semester<SearchableSelect aria-label="Filter subjects by semester" className={input} value={subjectListFilters.semester} onChange={e => changeSubjectListFilter('semester', e.target.value)}><option value="">All semesters</option>{subjectListSemesterOptions.map(value => <option key={value} value={value}>{value === 'none' ? 'No semester' : `Semester ${value}`}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Subject<SearchableSelect aria-label="Filter by subject" className={input} value={subjectListFilters.subject_name} onChange={e => changeSubjectListFilter('subject_name', e.target.value)}><option value="">All subjects</option>{subjectListNameOptions.map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>
          <div className="flex items-end"><button type="button" onClick={() => { setSubjectListFilters(emptySubjectListFilters); setSubjectFilter(''); }} className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50">Clear filters</button></div>
        </div>
        <p className="mb-2 text-xs text-slate-500">Showing {visibleSubjects.length} of {data.subjects.length} subjects</p>
        <div className="divide-y rounded-lg border">{visibleSubjects.length === 0 ? <p className="p-4 text-sm text-slate-500">No subjects match the selected filters.</p> : visibleSubjects.map(item => <div key={item.id} className="flex items-center justify-between gap-3 p-3"><div><strong className="text-sm text-slate-800">{item.name}</strong><p className="text-xs text-slate-500">{item.session_code ? `${item.session_code} · ` : ''}{item.program_code} · Year {item.year_of_study}{item.semester ? ` · Semester ${item.semester}` : ''}</p></div>{canManageYearOperations && <div className="flex items-center gap-2"><button type="button" onClick={() => { setEditingSubjectId(item.id); setSubject(v => ({ ...v, branch_key: `${item.academic_session_id}|${item.program_id}`, year_of_study: String(item.year_of_study || ''), semester: item.semester ? String(item.semester) : '', name: item.name || '' })); }} title="Edit subject" className="text-slate-500 hover:text-blue-600"><Pencil size={15}/></button><button type="button" onClick={() => remove(`/academic/subjects/${item.id}`, `Delete ${item.name}?`)} className="text-red-500"><Trash2 size={16}/></button></div>}</div>)}</div>
      </section>
    </>}

    {section === 'assignments' && <>
      {canManageYearOperations && <form onSubmit={assignFaculty} className={card}>
        <div className="mb-4 flex items-center gap-2"><Users size={20} className="text-violet-600"/><h2 className="font-bold text-slate-800">Assign faculty to year, semester and subject</h2></div>
        <div className="grid gap-3 md:grid-cols-2">
          <label className={fieldLabel}>Faculty member<SearchableSelect required className={input} value={assignment.faculty_username} onChange={e => setAssignment(v => ({ ...v, faculty_username: e.target.value }))}><option value="">Select faculty member</option>{data.faculty.map(item => <option key={item.username} value={item.username}>{item.name ? `${item.name} — ` : ''}{item.username}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Academic session and branch<SearchableSelect required className={input} value={assignment.branch_key} onChange={e => setAssignment(v => ({ ...v, branch_key: e.target.value, year_of_study: '', semester: '', subject_name: '' }))}><option value="">Select session and branch</option>{subjectBranchOptions.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Year of study<SearchableSelect required disabled={!selectedAssignmentBranch} className={input} value={assignment.year_of_study} onChange={e => setAssignment(v => ({ ...v, year_of_study: e.target.value, semester: '', subject_name: '' }))}><option value="">Select year</option>{assignmentYearOptions.map(year => <option key={year} value={year}>Year {year}</option>)}</SearchableSelect></label>
          {String(selectedAssignmentBranch?.structure || '').toUpperCase() === 'SEMESTER' && <label className={fieldLabel}>Semester (optional)<SearchableSelect disabled={!assignment.year_of_study} className={input} value={assignment.semester} onChange={e => setAssignment(v => ({ ...v, semester: e.target.value, subject_name: '' }))}><option value="">All semesters in this year</option>{assignmentSemesterOptions.map(semester => <option key={semester} value={semester}>Semester {semester}</option>)}</SearchableSelect></label>}
          <label className={fieldLabel}>Subject<SearchableSelect required disabled={!assignment.year_of_study} className={input} value={assignment.subject_name} onChange={e => setAssignment(v => ({ ...v, subject_name: e.target.value }))}><option value="">Select configured subject</option>{availableSubjects.map(item => <option key={item.id} value={item.name}>{item.name}</option>)}</SearchableSelect></label>
        </div>
        {assignment.year_of_study && availableSubjects.length === 0 && <p className="mt-2 text-xs text-amber-700">No subject is configured for this year{assignment.semester ? ` and Semester ${assignment.semester}` : ''}. Create it from the Subjects page first.</p>}
        <div className="mt-4 flex items-center gap-2">
          <button disabled={busy} className="rounded-lg bg-violet-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{editingAssignmentId ? 'Update assignment' : 'Save assignment'}</button>
          {editingAssignmentId && <button type="button" onClick={() => { setEditingAssignmentId(null); setAssignment(v => ({ ...v, subject_name: '' })); }} className="rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600">Cancel</button>}
        </div>
      </form>}
      <section className={card}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-bold text-slate-800">Faculty assignments</h2>
          <input type="search" value={assignmentFilter} onChange={e => setAssignmentFilter(e.target.value)} placeholder="Filter assignments..." className="w-full sm:w-56 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-700" />
        </div>
        <div className="mb-4 grid gap-3 md:grid-cols-2 xl:grid-cols-6">
          <label className={fieldLabel}>Faculty<SearchableSelect aria-label="Filter assignments by faculty" className={input} value={assignmentListFilters.faculty_username} onChange={e => changeAssignmentListFilter('faculty_username', e.target.value)}><option value="">All faculty</option>{assignmentFacultyOptions.map(username => { const member = data.faculty.find(item => item.username === username); return <option key={username} value={username}>{member?.name ? `${member.name} — ${username}` : username}</option>; })}</SearchableSelect></label>
          <label className={fieldLabel}>Session and branch<SearchableSelect aria-label="Filter assignments by session and branch" className={input} value={assignmentListFilters.branch_key} onChange={e => changeAssignmentListFilter('branch_key', e.target.value)}><option value="">All sessions and branches</option>{assignmentListBranchOptions.map(item => <option key={item.key} value={item.key}>{item.label}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Year<SearchableSelect aria-label="Filter assignments by year" className={input} value={assignmentListFilters.year_of_study} onChange={e => changeAssignmentListFilter('year_of_study', e.target.value)}><option value="">All years</option>{assignmentListYearOptions.map(value => <option key={value} value={value}>Year {value}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Semester<SearchableSelect aria-label="Filter assignments by semester" className={input} value={assignmentListFilters.semester} onChange={e => changeAssignmentListFilter('semester', e.target.value)}><option value="">All semesters</option>{assignmentListSemesterOptions.map(value => <option key={value} value={value}>{value === 'none' ? 'No semester' : `Semester ${value}`}</option>)}</SearchableSelect></label>
          <label className={fieldLabel}>Subject<SearchableSelect aria-label="Filter assignments by subject" className={input} value={assignmentListFilters.subject_name} onChange={e => changeAssignmentListFilter('subject_name', e.target.value)}><option value="">All subjects</option>{assignmentListSubjectOptions.map(value => <option key={value} value={value}>{value}</option>)}</SearchableSelect></label>
          <div className="flex items-end"><button type="button" onClick={() => { setAssignmentListFilters(emptyAssignmentListFilters); setAssignmentFilter(''); }} className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50">Clear filters</button></div>
        </div>
        <p className="mb-2 text-xs text-slate-500">Showing {visibleAssignments.length} of {data.scope_assignments.length} assignments</p>
        <div className="divide-y rounded-lg border">{visibleAssignments.length === 0 ? <p className="p-4 text-sm text-slate-500">No faculty assignments match the selected filters.</p> : visibleAssignments.map(item => <div key={item.id} className="flex items-center justify-between gap-3 p-3"><div><strong className="text-sm text-slate-800">{item.subject_name}</strong><p className="text-xs text-slate-500">{item.faculty_username} · {item.session_code} · {item.program_code} · Year {item.year_of_study}{item.semester ? ` · Semester ${item.semester}` : ''}</p></div>{canManageYearOperations && <div className="flex items-center gap-2"><button type="button" onClick={() => { setEditingAssignmentId(item.id); setAssignment({ faculty_username: item.faculty_username || '', branch_key: `${item.academic_session_id}|${item.program_id}`, year_of_study: String(item.year_of_study || ''), semester: item.semester ? String(item.semester) : '', subject_name: item.subject_name || '' }); }} title="Edit assignment" className="text-slate-500 hover:text-violet-600"><Pencil size={15}/></button><button type="button" onClick={() => remove(`/academic/faculty-scope-assignments/${item.id}`, 'Remove this faculty assignment?')} className="text-red-500"><Trash2 size={16}/></button></div>}</div>)}</div>
      </section>
    </>}

    {section === 'timetable' && <div className="space-y-5">
      <section className={card}>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-start gap-3">
            <span className="rounded-xl bg-blue-50 p-2 text-blue-600"><CalendarClock size={21}/></span>
            <div>
              <h2 className="font-bold text-slate-800">Visual timetable planner</h2>
              <p className="mt-1 text-xs leading-5 text-slate-500">Choose a class and day. The clock shows lecture duration and free space so the next lecture can be placed without guessing.</p>
            </div>
          </div>
          {selectedTimetableClass && <span className="rounded-full border border-blue-200 bg-blue-50 px-3 py-1.5 text-xs font-semibold text-blue-700">{selectedClassTimetable.length} weekly lectures</span>}
        </div>

        <div className="mt-5 grid gap-4 lg:grid-cols-[minmax(280px,1fr)_2fr]">
          <label className={fieldLabel}>Class, year and division
            <SearchableSelect required className={input} value={entry.class_id} onChange={e => setEntry(v => ({ ...v, id: '', class_id: e.target.value, faculty_username: '', subject_name: '', practical_id: '', source_key: '', start_time: '', end_time: '', room: '' }))}>
              <option value="">Select the class to plan</option>
              {data.classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}
            </SearchableSelect>
          </label>
          <div>
            <p className={fieldLabel}>Day of week</p>
            <div className="mt-1 flex gap-2 overflow-x-auto pb-1" role="tablist" aria-label="Timetable day">
              {weekdays.map((day, index) => ({ day, index })).filter(({ index }) => (
                (selectedTimetableSettings.teaching_weekdays || []).map(Number).includes(index + 1)
              )).map(({ day, index }) => {
                const value = String(index + 1);
                const lectureCount = selectedClassTimetable.filter(item => String(item.weekday) === value).length;
                const active = String(entry.weekday) === value;
                return <button
                  key={day}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setEntry(current => ({ ...current, id: '', weekday: value, start_time: '', end_time: '', room: '' }))}
                  className={`shrink-0 rounded-lg border px-3 py-2 text-xs font-semibold transition ${active ? 'border-blue-600 bg-blue-600 text-white shadow-sm' : 'border-slate-200 bg-white text-slate-600 hover:border-blue-300 hover:text-blue-700'}`}
                >
                  {day.slice(0, 3)}{lectureCount > 0 && <span className={`ml-1.5 rounded-full px-1.5 py-0.5 text-[10px] ${active ? 'bg-white/20' : 'bg-slate-100'}`}>{lectureCount}</span>}
                </button>;
              })}
            </div>
          </div>
        </div>

        {canManageYearOperations && <form onSubmit={saveAcademicDay} className="mt-5 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold text-slate-800">Academic day settings</h3>
              <p className="mt-1 text-xs text-slate-500">Set the usable clock range and teaching weekdays for the selected class.</p>
            </div>
            <button type="submit" disabled={busy || !entry.class_id} className="rounded-lg bg-slate-800 px-3 py-2 text-xs font-semibold text-white transition hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50">
              {busy ? 'Saving…' : 'Save academic day'}
            </button>
          </div>
          <div className="mt-4 grid gap-4 lg:grid-cols-[180px_180px_1fr]">
            <label className={fieldLabel}>Academic day starts<input required disabled={!entry.class_id} type="time" step="300" className={input} value={academicDay.day_start_time} onChange={e => setAcademicDay(value => ({ ...value, day_start_time: e.target.value }))}/></label>
            <label className={fieldLabel}>Academic day ends<input required disabled={!entry.class_id} type="time" step="300" className={input} value={academicDay.day_end_time} onChange={e => setAcademicDay(value => ({ ...value, day_end_time: e.target.value }))}/></label>
            <fieldset disabled={!entry.class_id}>
              <legend className={fieldLabel}>Teaching weekdays</legend>
              <div className="mt-1 flex flex-wrap gap-2">
                {weekdays.map((day, index) => {
                  const weekday = index + 1;
                  const selected = academicDay.teaching_weekdays.includes(weekday);
                  return <button
                    key={day}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => setAcademicDay(value => ({
                      ...value,
                      teaching_weekdays: selected
                        ? value.teaching_weekdays.filter(item => item !== weekday)
                        : [...value.teaching_weekdays, weekday].sort((left, right) => left - right),
                    }))}
                    className={`rounded-lg border px-3 py-2 text-xs font-semibold transition ${selected ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-slate-200 bg-white text-slate-500 hover:border-indigo-300'}`}
                  >{day.slice(0, 3)}</button>;
                })}
              </div>
            </fieldset>
          </div>
        </form>}
      </section>

      <AcademicDayClock
        entries={selectedDayTimetable}
        dayStart={selectedTimetableSettings.day_start_time}
        dayEnd={selectedTimetableSettings.day_end_time}
        selectedEntryId={entry.id}
        disabled={!entry.class_id || busy}
        onSelectEntry={editTimetableEntry}
        onSelectSlot={prepareTimetableSlot}
      />

      {canManageYearOperations && <section className={card}>
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-2 font-bold text-slate-800">{entry.id ? <Pencil size={17} className="text-amber-600"/> : <Plus size={17} className="text-blue-600"/>}{entry.id ? 'Edit scheduled lecture' : 'Add a lecture'}</h2>
            <p className="mt-1 text-xs text-slate-500">Use the clock to suggest a time or enter exact values below. Start and end time are required.</p>
          </div>
          {entry.id && <button type="button" onClick={cancelTimetableEdit} className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"><X size={14}/>Cancel edit</button>}
        </div>
        <form onSubmit={saveTimetable} className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <label className={`${fieldLabel} md:col-span-2`}>Lecture or configured practical
            <SearchableSelect required disabled={!entry.class_id} className={input} value={entry.source_key} onChange={e => {
              const sourceKey = e.target.value;
              if (sourceKey.startsWith('practical:')) {
                const practical = selectedPracticals.find(item => `practical:${item.id}` === sourceKey);
                setEntry(v => ({ ...v, source_key: sourceKey, practical_id: practical?.id || '', faculty_username: practical?.faculty_username || '', subject_name: practical?.subject_name || '', room: practical?.room || v.room }));
                return;
              }
              const selected = selectedAssignments.find(item => `assignment:${item.id}` === sourceKey);
              setEntry(v => ({ ...v, source_key: sourceKey, practical_id: '', faculty_username: selected?.faculty_username || '', subject_name: selected?.subject_name || '' }));
            }}>
              <option value="">{entry.class_id ? 'Select a lecture or practical' : 'Choose a class first'}</option>
              {selectedAssignments.length > 0 && <optgroup label="Subject lectures">
                {selectedAssignments.map(item => <option key={`assignment:${item.id}`} value={`assignment:${item.id}`}>{item.subject_name} — {item.faculty_username}</option>)}
              </optgroup>}
              {selectedPracticals.length > 0 && <optgroup label="Configured practicals">
                {selectedPracticals.map(item => <option key={`practical:${item.id}`} value={`practical:${item.id}`} disabled={!item.faculty_username}>{item.name} · {item.session_type} — {item.subject_name}{item.faculty_username ? ` — ${item.faculty_username}` : ' — assign faculty first'}</option>)}
              </optgroup>}
            </SearchableSelect>
          </label>
          <label className={fieldLabel}>Period number<input required type="number" min="1" max="20" className={input} placeholder="Example: 1" value={entry.period_number} onChange={e => setEntry(v => ({ ...v, period_number: e.target.value }))}/></label>
          <label className={fieldLabel}>Room or classroom (optional)<input maxLength={80} className={input} placeholder="Example: Lab 3" value={entry.room} onChange={e => setEntry(v => ({ ...v, room: e.target.value }))}/></label>
          <label className={fieldLabel}>Lecture start time<input required type="time" step="300" className={input} value={entry.start_time} onChange={e => setEntry(v => ({ ...v, start_time: e.target.value }))}/></label>
          <label className={fieldLabel}>Lecture end time<input required type="time" step="300" className={input} value={entry.end_time} onChange={e => setEntry(v => ({ ...v, end_time: e.target.value }))}/></label>
          <div className="md:col-span-2 flex items-end">
            <button disabled={busy || !entry.class_id || !entry.faculty_username || !entry.start_time || !entry.end_time} className="inline-flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50">
              {entry.id ? <Pencil size={16}/> : <Plus size={16}/>}{busy ? 'Saving lecture…' : entry.id ? 'Update lecture' : 'Add lecture'}
            </button>
          </div>
        </form>
        {entry.class_id && selectedAssignments.length === 0 && selectedPracticals.length === 0 && <p className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">No faculty-subject assignment or active practical is available for this class. Configure an assignment, or mark a practical Active and assign its faculty first.</p>}
      </section>}

      <section className={card}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-bold text-slate-800">{weekdays[Number(entry.weekday) - 1]} schedule</h2>
            <p className="mt-1 text-xs text-slate-500">Select any lecture to load it into the editor. Changes remain protected by class, faculty and room conflict checks.</p>
          </div>
          <span className="text-xs font-semibold text-slate-500">{selectedDayTimetable.length} {selectedDayTimetable.length === 1 ? 'lecture' : 'lectures'}</span>
        </div>
        <div className="mt-4 divide-y divide-slate-100 overflow-hidden rounded-xl border border-slate-200">
          {!entry.class_id ? <p className="p-5 text-sm text-slate-500">Select a class to view its timetable.</p> : selectedDayTimetable.length === 0 ? <p className="p-5 text-sm text-slate-500">No lectures are scheduled for this class on {weekdays[Number(entry.weekday) - 1]}.</p> : selectedDayTimetable.map(item => <div key={item.id} className={`flex flex-wrap items-center justify-between gap-3 p-4 transition ${String(entry.id) === String(item.id) ? 'bg-blue-50' : 'bg-white hover:bg-slate-50'}`}>
            <button type="button" onClick={() => editTimetableEntry(item)} className="min-w-0 flex-1 text-left">
              <strong className="text-sm text-slate-800">{formatTime(item.start_time)} – {formatTime(item.end_time)} · {item.subject_name}</strong>
              <p className="mt-1 truncate text-xs text-slate-500">Period {item.period_number} · {item.faculty_username}{item.room ? ` · ${item.room}` : ''}</p>
            </button>
            {canManageYearOperations && <div className="flex items-center gap-2">
              <button type="button" onClick={() => editTimetableEntry(item)} aria-label={`Edit ${item.subject_name}`} className="rounded-lg border border-slate-200 p-2 text-slate-500 hover:border-blue-300 hover:text-blue-600"><Pencil size={15}/></button>
              <button type="button" disabled={busy} onClick={() => removeTimetableEntry(item)} aria-label={`Delete ${item.subject_name}`} className="rounded-lg border border-red-100 p-2 text-red-500 hover:border-red-300 hover:bg-red-50 disabled:opacity-50"><Trash2 size={15}/></button>
            </div>}
          </div>)}
        </div>
      </section>
    </div>}

    {section === 'calendar' && <>
    <section className={card}>
      <div className="mb-2 flex items-center gap-2"><Settings2 size={20} className="text-fuchsia-600"/><h2 className="font-bold text-slate-800">Configurable academic event types</h2></div>
      <p className="mb-4 text-xs text-slate-500">Defaults include preparatory leave, holiday, in-semester, end-semester and practical exams. Add any branch-specific type you need.</p>
      {canManageYearOperations && <form onSubmit={saveEventType} className="grid gap-3 md:grid-cols-5">
        <label className={fieldLabel}>Branch / program<SearchableSelect required className={input} value={eventType.program_id} onChange={e => setEventType(v => ({ ...v, program_id: e.target.value }))}><option value="">Select branch</option>{data.branch_scopes.map(scope => <option key={scope.id} value={scope.program_id}>{scope.session_code} · {scope.program_code}</option>)}</SearchableSelect></label>
        <label className={fieldLabel}>Event type name<input required maxLength={100} className={input} placeholder="Example: In-semester exam" value={eventType.name} onChange={e => setEventType(v => ({ ...v, name: e.target.value }))}/></label>
        <label className={fieldLabel}>Event category<SearchableSelect className={input} value={eventType.category} onChange={e => setEventType(v => ({ ...v, category: e.target.value, attendance_mode: ['HOLIDAY', 'LEAVE'].includes(e.target.value) ? 'DISABLED' : v.attendance_mode }))}><option value="LECTURE">Lecture</option><option value="EXAM">Exam</option><option value="HOLIDAY">Holiday</option><option value="LEAVE">Leave</option><option value="OTHER">Other</option></SearchableSelect></label>
        <label className={fieldLabel}>Attendance requirement<SearchableSelect disabled={['HOLIDAY', 'LEAVE'].includes(eventType.category)} className={input} value={eventType.attendance_mode} onChange={e => setEventType(v => ({ ...v, attendance_mode: e.target.value }))}><option value="REQUIRED">Attendance required</option><option value="OPTIONAL">Attendance optional</option><option value="DISABLED">No attendance</option></SearchableSelect></label>
        <button disabled={busy} className="self-end rounded-lg bg-fuchsia-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Add event type</button>
      </form>}
      <div className="mt-4 flex flex-wrap gap-2">{data.event_types.map(item => <span key={item.id} className="inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs text-slate-700"><span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: item.color || '#64748b' }}/>{item.program_code} · {item.name} · {item.attendance_mode === 'DISABLED' ? 'No attendance' : item.attendance_mode.toLowerCase()}{canManageYearOperations && !item.is_default && <button type="button" onClick={() => remove(`/academic/event-types/${item.id}`, `Delete ${item.name}?`)} className="text-red-500"><Trash2 size={13}/></button>}</span>)}</div>
    </section>

    <section className={card}>
      <div className="mb-2 flex items-center gap-2"><CalendarDays size={20} className="text-amber-600"/><h2 className="font-bold text-slate-800">Academic calendar and exam planner</h2></div>
      <p className="mb-4 text-xs text-slate-500">A dated entry overrides the normal weekly period for the selected class. An all-day holiday or leave overrides every period on that date.</p>
      {canManageYearOperations && <form onSubmit={saveCalendarEvent} className="grid gap-3 md:grid-cols-4">
        <label className={fieldLabel}>Branch, year and class<SearchableSelect required className={input} value={calendarEvent.class_id} onChange={e => setCalendarEvent(v => ({ ...v, class_id: e.target.value, event_type_id: '', faculty_username: '', subject_name: '' }))}><option value="">Select class</option>{data.classes.map(item => <option key={item.id} value={item.id}>{classLabel(item)}</option>)}</SearchableSelect></label>
        <label className={fieldLabel}>Event type<SearchableSelect required disabled={!calendarEvent.class_id} className={input} value={calendarEvent.event_type_id} onChange={e => { const type = data.event_types.find(item => String(item.id) === e.target.value); setCalendarEvent(v => ({ ...v, event_type_id: e.target.value, faculty_username: type?.attendance_mode === 'DISABLED' ? '' : v.faculty_username, subject_name: type?.attendance_mode === 'DISABLED' ? '' : v.subject_name, period_number: ['HOLIDAY', 'LEAVE'].includes(type?.category) ? '' : v.period_number })); }}><option value="">Select event type</option>{availableEventTypes.map(item => <option key={item.id} value={item.id}>{item.name} · {item.attendance_mode === 'DISABLED' ? 'No attendance' : item.attendance_mode.toLowerCase()}</option>)}</SearchableSelect></label>
        <label className={fieldLabel}>Event date<input required type="date" className={input} value={calendarEvent.event_date} onChange={e => setCalendarEvent(v => ({ ...v, event_date: e.target.value }))}/></label>
        <label className={fieldLabel}>Period number{!['LECTURE', 'EXAM'].includes(selectedEventType?.category) && ' (optional)'}<input required={['LECTURE', 'EXAM'].includes(selectedEventType?.category)} disabled={['HOLIDAY', 'LEAVE'].includes(selectedEventType?.category)} type="number" min="1" max="20" className={input} placeholder="Example: 2" value={calendarEvent.period_number} onChange={e => setCalendarEvent(v => ({ ...v, period_number: e.target.value }))}/></label>
        {selectedEventType?.attendance_mode !== 'DISABLED' && <label className={fieldLabel}>Faculty and subject<SearchableSelect required className={input} value={`${calendarEvent.faculty_username}|${calendarEvent.subject_name}`} onChange={e => { const [faculty_username, subject_name] = e.target.value.split('|'); setCalendarEvent(v => ({ ...v, faculty_username, subject_name })); }}><option value="|">Select faculty and subject</option>{calendarAssignments.map(item => <option key={item.id} value={`${item.faculty_username}|${item.subject_name}`}>{item.subject_name} — {item.faculty_username}</option>)}</SearchableSelect></label>}
        <label className={fieldLabel}>Start time{!['LECTURE', 'EXAM'].includes(selectedEventType?.category) && ' (optional)'}<input required={['LECTURE', 'EXAM'].includes(selectedEventType?.category)} disabled={selectedEventType?.attendance_mode === 'DISABLED'} type="time" className={input} value={calendarEvent.start_time} onChange={e => setCalendarEvent(v => ({ ...v, start_time: e.target.value }))}/></label>
        <label className={fieldLabel}>End time{!['LECTURE', 'EXAM'].includes(selectedEventType?.category) && ' (optional)'}<input required={['LECTURE', 'EXAM'].includes(selectedEventType?.category)} disabled={selectedEventType?.attendance_mode === 'DISABLED'} type="time" className={input} value={calendarEvent.end_time} onChange={e => setCalendarEvent(v => ({ ...v, end_time: e.target.value }))}/></label>
        <label className={fieldLabel}>Display title (optional)<input maxLength={150} className={input} placeholder="Example: Mathematics practical exam" value={calendarEvent.title} onChange={e => setCalendarEvent(v => ({ ...v, title: e.target.value }))}/></label>
        <label className={fieldLabel}>Room or exam hall (optional)<input maxLength={80} disabled={selectedEventType?.attendance_mode === 'DISABLED'} className={input} placeholder="Example: Lab 3" value={calendarEvent.room} onChange={e => setCalendarEvent(v => ({ ...v, room: e.target.value }))}/></label>
        <label className={`${fieldLabel} md:col-span-2`}>Notes or instructions (optional)<input maxLength={500} className={input} placeholder="Enter instructions for faculty and students" value={calendarEvent.notes} onChange={e => setCalendarEvent(v => ({ ...v, notes: e.target.value }))}/></label>
        <button disabled={busy || !selectedEventType} className="self-end rounded-lg bg-amber-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">Schedule event</button>
      </form>}
      <div className="mt-5 divide-y rounded-lg border">{data.calendar_events.length === 0 ? <p className="p-4 text-sm text-slate-500">No dated academic events configured.</p> : data.calendar_events.map(item => <div key={item.id} className="flex items-center justify-between gap-3 p-3"><div><strong className="text-sm text-slate-800">{String(item.event_date).slice(0, 10)} · {item.event_type_name}{item.period_number ? ` · Period ${item.period_number}` : ' · All day'}</strong><p className="text-xs text-slate-500">{item.class_label}{item.subject_name ? ` · ${item.subject_name}` : ''}{item.start_time ? ` · ${item.start_time}-${item.end_time}` : ''}{item.room ? ` · ${item.room}` : ''} · {item.attendance_mode === 'DISABLED' ? 'Attendance disabled' : `${item.attendance_mode.toLowerCase()} attendance`}</p></div>{canManageYearOperations && <button type="button" onClick={() => remove(`/academic/calendar-events/${item.id}`, 'Delete this scheduled event?')} className="text-red-500"><Trash2 size={16}/></button>}</div>)}</div>
    </section>
    </>}
  </div>;
}
