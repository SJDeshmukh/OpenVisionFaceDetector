import SearchableSelect from "../components/SearchableSelect";
import { AUTO_MAP_MIN_SIMILARITY, strongestUniqueAutoSuggestions } from '../utils/faceAutoMapping';
import { useEffect, useMemo, useState, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';
import Webcam from 'react-webcam';
import axios from 'axios';
import { useAuth } from '../context/AuthContext';
import { API_URL } from '../config';
import { Upload, Check, Users, Camera, Loader2, Wand2, Cpu, BookOpen, Plus, Trash2, ChevronDown, Image as ImageIcon, X } from 'lucide-react';
import { confirmDialog } from '../lib/dialogService';
import { isTuitionVertical } from '../lib/businessTerminology';

const localDateKey = (date = new Date()) => {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
};

const timeToMinutes = (value) => {
  const match = String(value || '').match(/^(\d{1,2}):(\d{2})/);
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 23 || minutes > 59) return null;
  return (hours * 60) + minutes;
};

// Auto-selection follows the live clock and never jumps ahead to a future period.
const currentOrUpcomingPeriod = (items, now = new Date()) => {
  const currentMinutes = (now.getHours() * 60) + now.getMinutes();
  const timed = items
    .map(item => ({
      item,
      start: timeToMinutes(item.start_time),
      end: timeToMinutes(item.end_time),
    }))
    .filter(entry => entry.start !== null)
    .sort((left, right) => left.start - right.start);
  return timed.find(entry => (
    entry.start <= currentMinutes
      && (entry.end === null || currentMinutes <= entry.end)
  ))?.item || null;
};

const examHasEnded = (item, now = new Date()) => {
  const examDate = String(item.exam_date || '').slice(0, 10);
  const today = localDateKey(now);
  if (examDate < today) return true;
  if (examDate > today) return false;
  const end = timeToMinutes(item.end_time);
  return end !== null && ((now.getHours() * 60) + now.getMinutes()) > end;
};

const faceOverlayRevision = (faces = []) => {
  let hash = 2166136261;
  faces.forEach(face => {
    const top = Array.isArray(face.suggestions) ? face.suggestions[0] : null;
    const token = `${face.index}:${face.assigned_person_id || ''}:${face.recognition_decision || ''}:${top?.person_id || ''}:${Math.round(Number(top?.similarity || 0) * 1000)}`;
    for (let index = 0; index < token.length; index += 1) {
      hash ^= token.charCodeAt(index);
      hash = Math.imul(hash, 16777619);
    }
  });
  return (hash >>> 0).toString(36);
};

const BulkImageAttendance = () => {
  const { user } = useAuth();
  const isTuition = isTuitionVertical(user?.vertical);
  const attendanceRole = String(user?.role || '').trim().toLowerCase();
  const canActAsFaculty = [
    'faculty', 'branch_admin', 'year_admin', 'vendor_admin', 'admin', 'owner',
  ].includes(attendanceRole);
  const [searchParams] = useSearchParams();
  const requestedExamId = searchParams.get('exam_session_id') || '';
  const [attendanceMode, setAttendanceMode] = useState(requestedExamId ? 'exam' : 'lecture');
  const [examSessions, setExamSessions] = useState([]);
  const [selectedExamId, setSelectedExamId] = useState(requestedExamId);
  const [faces, setFaces] = useState([]);
  const [people, setPeople] = useState([]);
  const [assign, setAssign] = useState({});
  const [assignmentSources, setAssignmentSources] = useState({});
  const [learningOutcomes, setLearningOutcomes] = useState({});
  const assignmentSourcesRef = useRef({});
  assignmentSourcesRef.current = assignmentSources;
  const [loading, setLoading] = useState(false);
  const [isConfirmingSave, setIsConfirmingSave] = useState(false);
  const [isSavingAssignments, setIsSavingAssignments] = useState(false);
  const [isConfirmingMark, setIsConfirmingMark] = useState(false);
  const [isEndingSession, setIsEndingSession] = useState(false);
  const batchEpochRef = useRef(0);
  const [marking, setMarking] = useState({});
  const [isMarkingAll, setIsMarkingAll] = useState(false);
  const [classes, setClasses] = useState([]);
  const [selectedClass, setSelectedClass] = useState(() => {
    try {
      const saved = localStorage.getItem('lastClassFilter');
      return saved ? JSON.parse(saved) : { id: '', class_year: '', division: '', branch: '' };
    } catch (_) {
      return { id: '', class_year: '', division: '', branch: '' };
    }
  });

  useEffect(() => {
    if (isTuition && attendanceMode !== 'lecture') {
      setAttendanceMode('lecture');
      setSelectedExamId('');
      setSelectedPracticalId('');
    }
  }, [isTuition, attendanceMode]);
  const [selectedSubject, setSelectedSubject] = useState('');
  const [selectedPracticalId, setSelectedPracticalId] = useState('');
  const [sessionError, setSessionError] = useState('');
  const [todaySchedule, setTodaySchedule] = useState([]);
  const [selectedScheduleKey, setSelectedScheduleKey] = useState('');
  const timedClassAutoSelectedRef = useRef(false);
  const [clockTick, setClockTick] = useState(() => Date.now());

  useEffect(() => {
    const timer = window.setInterval(() => setClockTick(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  // ── Lecture mode state ────────────────────────────────────────────────────
  const [lectures, setLectures] = useState([]);
  const [selectedLectureId, setSelectedLectureId] = useState(() => {
    try { return localStorage.getItem('active_lecture_id') || ''; } catch (_) { return ''; }
  });
  const [lectureRoster, setLectureRoster] = useState([]); // [{person_id, status, name}]
  const [rosterMarking, setRosterMarking] = useState({});
  const principalKey = user?.id || user?.username || user?.email || '';
  const batchLsKey = principalKey
    ? `class_batch_id_${principalKey}_${attendanceMode}_${attendanceMode === 'exam' ? selectedExamId || 'unselected' : selectedClass.id || 'unselected'}`
    : null;
  const [batchId, setBatchId] = useState('');
  const [batchItems, setBatchItems] = useState([]);
  const [showWebcam, setShowWebcam] = useState(false);
  const webcamRef = useRef(null);
  const [zoomLevel, setZoomLevel] = useState(1);
  const pinchStartDist = useRef(null);
  const pinchStartZoom = useRef(1);
  // Default threshold is calibrated against the server-side recognition engine.
  const [simThreshold, setSimThreshold] = useState(0.675);
  const peopleById = useRef(null);
  const [pendingFiles, setPendingFiles] = useState([]); // [{ id, file, previewUrl }]
  const pendingFilesRef = useRef([]);
  pendingFilesRef.current = pendingFiles;
  const [regenerating, setRegenerating] = useState({});
  const overridesRef = useRef(new Map()); // key: `${itemId}:${faceIndex}` -> dataURL
  const [useClientAI, setUseClientAI] = useState(false);
  const [frameViews, setFrameViews] = useState({}); // item id -> annotated | original
  const [faceViews, setFaceViews] = useState({}); // global face index -> face | portrait | lmk
  const selectedClassRecord = useMemo(
    () => classes.find(c => (
      selectedClass.id
        ? String(c.id) === String(selectedClass.id)
        : c.class_year === selectedClass.class_year
          && c.division === selectedClass.division
          && c.branch === selectedClass.branch
    )),
    [classes, selectedClass],
  );
  const assignedSubjects = useMemo(() => {
    const mapped = selectedClassRecord?.mapped_subjects || [];
    if (!canActAsFaculty) return mapped;
    const login = String(user?.username || user?.email || '').trim().toLowerCase();
    return mapped.filter(item => String(item.faculty || '').trim().toLowerCase() === login);
  }, [canActAsFaculty, selectedClassRecord, user?.username, user?.email]);
  const assignedPracticals = useMemo(() => {
    const practicals = selectedClassRecord?.practicals || [];
    if (!canActAsFaculty) return practicals;
    const login = String(user?.username || user?.email || '').trim().toLowerCase();
    return practicals.filter(item => (
      String(item.faculty_username || '').trim().toLowerCase() === login
    ));
  }, [canActAsFaculty, selectedClassRecord, user?.username, user?.email]);
  const visiblePracticals = canActAsFaculty
    ? assignedPracticals
    : (selectedClassRecord?.practicals || []);
  const selectedSchedule = useMemo(
    () => todaySchedule.find(item => `${item.source}:${item.id}` === selectedScheduleKey),
    [todaySchedule, selectedScheduleKey],
  );
  const selectedExam = useMemo(
    () => examSessions.find(item => String(item.id) === String(selectedExamId)),
    [examSessions, selectedExamId],
  );
  const canMarkAttendance = attendanceMode === 'exam'
    ? Boolean(canActAsFaculty && selectedExam?.can_take_attendance)
    : attendanceMode === 'practical'
      ? Boolean(canActAsFaculty && selectedPracticalId && assignedPracticals.some(
        item => String(item.id) === String(selectedPracticalId),
      ))
      : Boolean(canActAsFaculty && selectedSubject && assignedSubjects.some(
        item => String(item.subject || '').trim().toLowerCase() === String(selectedSubject).trim().toLowerCase(),
      ));
  const attendanceSchedule = useMemo(
    () => todaySchedule.filter(item => {
      if (item.attendance_mode === 'DISABLED' || !item.subject_name) return false;
      const category = String(item.category || '').trim().toUpperCase();
      const isPractical = ['PRACTICAL', 'LAB'].includes(category) || item.practical_id;
      return attendanceMode === 'practical' ? isPractical : !isPractical;
    }),
    [attendanceMode, todaySchedule],
  );
  const blockedSchedule = useMemo(
    () => todaySchedule.find(item => item.attendance_mode === 'DISABLED' && item.period_number == null),
    [todaySchedule],
  );

  // The lecture response is the authoritative roster for the selected class.
  // Merge it with /persons so faculty-scoped queries cannot leave the count or
  // assignment dropdown empty when the lecture already contains the students.
  const availablePeople = Array.from(new Map([
    ...people,
    ...lectureRoster.map(row => ({
      id: row.person_id,
      name: row.name,
      display_id: row.display_id
    }))
  ].filter(person => person.id && person.name).map(person => [String(person.id), person])).values())
    .sort((a, b) => a.name.localeCompare(b.name));
  peopleById.current = new Map(availablePeople.map(person => [String(person.id), person.name]));

  // Load user-scoped batch ID once user is available
  useEffect(() => {
    if (batchLsKey) {
      const stored = localStorage.getItem(batchLsKey);
      setBatchId(stored || '');
    }
  }, [batchLsKey]);

  const applyAutoMappingsToFaces = () => {
    const computedAssignments = {};
    const computedSources = {};
    const autoSuggestions = strongestUniqueAutoSuggestions(faces);
    faces.forEach(face => {
      const top = autoSuggestions.get(face.globalIndex) || null;
      computedAssignments[face.globalIndex] = top ? String(top.person_id) : '';
      computedSources[face.globalIndex] = top ? 'auto_match' : 'unknown';
    });
    setAssign(prevAssign => {
      const nextAssign = { ...prevAssign };
      faces.forEach(f => {
        const source = assignmentSourcesRef.current[f.globalIndex];
        if (!source || ['auto_match', 'unknown'].includes(source)) {
          nextAssign[f.globalIndex] = computedAssignments[f.globalIndex];
        }
      });
      return nextAssign;
    });
    setAssignmentSources(prevSources => {
      const nextSources = { ...prevSources };
      faces.forEach(f => {
        if (!nextSources[f.globalIndex] || ['auto_match', 'unknown'].includes(nextSources[f.globalIndex])) {
          nextSources[f.globalIndex] = computedSources[f.globalIndex];
        }
      });
      return nextSources;
    });
  };

  const scopeSelected = attendanceMode === 'exam'
    ? Boolean(selectedExamId)
    : Boolean(
      (selectedClass.class_year && selectedClass.class_year.trim()) ||
      (selectedClass.division && selectedClass.division.trim()) ||
      (selectedClass.branch && selectedClass.branch.trim())
    );

  const captureAndUpload = async () => {
    if (!scopeSelected) {
      alert(attendanceMode === 'exam' ? 'Select an examination room first' : 'Select class scope first');
      return;
    }
    const video = webcamRef.current?.video;
    if (!video) return;

    const vw = video.videoWidth || 1280;
    const vh = video.videoHeight || 720;
    const cropW = vw / zoomLevel;
    const cropH = vh / zoomLevel;
    const sx = (vw - cropW) / 2;
    const sy = (vh - cropH) / 2;

    const canvas = document.createElement('canvas');
    canvas.width = vw;
    canvas.height = vh;
    canvas.getContext('2d').drawImage(video, sx, sy, cropW, cropH, 0, 0, vw, vh);
    const dataUrl = canvas.toDataURL('image/jpeg', 0.92);

    const res = await fetch(dataUrl);
    const buf = await res.arrayBuffer();
    const file = new File([buf], `webcam-${Date.now()}.jpg`, { type: 'image/jpeg' });

    setShowWebcam(false);
    setZoomLevel(1);
    addFilesToPending([file]);
  };

  const handlePinchStart = (e) => {
    if (e.touches.length !== 2) return;
    const dx = e.touches[0].clientX - e.touches[1].clientX;
    const dy = e.touches[0].clientY - e.touches[1].clientY;
    pinchStartDist.current = Math.hypot(dx, dy);
    pinchStartZoom.current = zoomLevel;
  };

  const handlePinchMove = (e) => {
    if (e.touches.length !== 2 || !pinchStartDist.current) return;
    e.preventDefault();
    const dx = e.touches[0].clientX - e.touches[1].clientX;
    const dy = e.touches[0].clientY - e.touches[1].clientY;
    const dist = Math.hypot(dx, dy);
    const scale = dist / pinchStartDist.current;
    setZoomLevel(prev => Math.min(4, Math.max(1, pinchStartZoom.current * scale)));
  };

  const handlePinchEnd = () => {
    pinchStartDist.current = null;
  };

  useEffect(() => {
    axios.get(`${API_URL}/academic/exam-sessions`)
      .then(response => {
        const rows = (response.data?.exam_sessions || []).filter(item => (
          item.is_assigned_invigilator || item.can_take_attendance
        ));
        setExamSessions(rows);
        if (requestedExamId && rows.some(item => String(item.id) === String(requestedExamId))) {
          setAttendanceMode('exam');
          setSelectedExamId(String(requestedExamId));
        }
      })
      .catch(() => setExamSessions([]));
  }, [user?.id, requestedExamId]);

  useEffect(() => {
    if (attendanceMode !== 'exam' || selectedExamId || requestedExamId) return;
    const today = localDateKey();
    const eligibleToday = examSessions.filter(item => (
      ['READY', 'ACTIVE'].includes(String(item.status || '').toUpperCase())
        && String(item.exam_date || '').slice(0, 10) === today
        && !examHasEnded(item)
    ));
    const automaticExam = currentOrUpcomingPeriod(eligibleToday);
    if (automaticExam) setSelectedExamId(String(automaticExam.id));
  }, [attendanceMode, clockTick, examSessions, requestedExamId, selectedExamId]);

  useEffect(() => {
    if (requestedExamId || batchId || batchItems.length || pendingFiles.length) return;
    const currentExam = currentOrUpcomingPeriod(examSessions.filter(item => (
      ['READY', 'ACTIVE'].includes(String(item.status || '').toUpperCase())
      && String(item.exam_date || '').slice(0, 10) === localDateKey()
      && !examHasEnded(item)
    )));
    if (currentExam) {
      setAttendanceMode('exam');
      setSelectedExamId(String(currentExam.id));
    }
  }, [batchId, batchItems.length, clockTick, examSessions, pendingFiles.length, requestedExamId]);

  useEffect(() => {
    if (!canActAsFaculty || requestedExamId || batchId || batchItems.length || pendingFiles.length) return;
    const currentExam = currentOrUpcomingPeriod(examSessions.filter(item => (
      ['READY', 'ACTIVE'].includes(String(item.status || '').toUpperCase())
      && String(item.exam_date || '').slice(0, 10) === localDateKey()
      && !examHasEnded(item)
    )));
    if (currentExam) return;
    let cancelled = false;
    axios.get(`${API_URL}/academic/schedule`, {
      params: { date: localDateKey(), assigned_to_me: '1' },
    }).then(response => {
      if (cancelled) return;
      const current = currentOrUpcomingPeriod((response.data?.items || []).filter(item => (
        item.attendance_mode !== 'DISABLED' && item.subject_name
      )));
      if (!current) return;
      const row = classes.find(item => String(item.id) === String(current.class_id));
      if (!row) return;
      const category = String(current.category || '').trim().toUpperCase();
      const nextMode = ['PRACTICAL', 'LAB'].includes(category) || current.practical_id
        ? 'practical'
        : 'lecture';
      const nextClass = {
        id: row.id,
        class_year: row.class_year || '',
        division: row.division || '',
        branch: row.branch || '',
      };
      setAttendanceMode(nextMode);
      setSelectedExamId('');
      setSelectedClass(nextClass);
      setSelectedScheduleKey(`${current.source}:${current.id}`);
      setSelectedSubject(current.subject_name || '');
      setSelectedPracticalId(current.practical_id ? String(current.practical_id) : '');
      localStorage.setItem('lastClassFilter', JSON.stringify(nextClass));
    }).catch(() => { /* Manual selectors remain available when schedule resolution fails. */ });
    return () => { cancelled = true; };
  }, [batchId, batchItems.length, canActAsFaculty, classes, clockTick, examSessions, pendingFiles.length, requestedExamId]);

  useEffect(() => {
    if (!selectedExam || !examHasEnded(selectedExam)) return;
    setSelectedExamId('');
    if (attendanceMode === 'exam') setSessionError('This examination has ended and is no longer selectable for attendance.');
  }, [attendanceMode, clockTick, selectedExam]);

  useEffect(() => {
    if (attendanceMode !== 'exam' || !selectedExamId) return;
    axios.get(`${API_URL}/academic/exam-sessions/${selectedExamId}`)
      .then(response => {
        const exam = response.data?.exam_session;
        const roster = exam?.candidates || [];
        setLectureRoster(roster.map(item => ({
          person_id: item.person_id,
          status: item.status || 'absent',
          marked_at: item.marked_at,
          name: item.name,
          display_id: item.display_id,
        })));
        setPeople(roster.map(item => ({
          id: item.person_id,
          name: item.name,
          display_id: item.display_id,
        })));
        setSelectedSubject(exam?.paper_name || '');
        setSessionError('');
      })
      .catch(error => {
        setLectureRoster([]);
        setPeople([]);
        setSessionError(error.response?.data?.error || 'Could not load the examination-room roster.');
      });
  }, [attendanceMode, selectedExamId]);

  useEffect(() => {
    if (attendanceMode === 'exam') return;
    const fetchPeople = async () => {
      try {
        const res = await axios.get(`${API_URL}/persons`, {
          params: {
            person_type: 'student',
            class_id: selectedClassRecord?.id || selectedClass.id || '',
            class_year: selectedClass.class_year,
            division: selectedClass.division,
            branch: selectedClass.branch
          }
        });
        const list = (res.data?.persons || []).map(p => ({
          id: p.person_id || p.id,
          name: p.name,
          display_id: p.display_id
        })).filter(p => p.id && p.name);
        list.sort((a, b) => a.name.localeCompare(b.name));
        setPeople(list);
      } catch (e) {
        setPeople([]);
      }
    };
    fetchPeople();
    // Load classes for filtering/scope
    (async () => {
      try {
        let rows = [];
        try {
          const scoped = await axios.get(`${API_URL}/bulk-attendance/academic/scopes`, {
            params: canActAsFaculty ? { assigned_to_me: '1' } : {},
          });
          rows = scoped.data?.classes || [];
        } catch (_) {
          const fallback = await axios.get(`${API_URL}/classes`);
          rows = fallback.data?.classes || [];
        }
        setClasses(rows);
        let automaticClass = null;
        if (canActAsFaculty && !timedClassAutoSelectedRef.current) {
          timedClassAutoSelectedRef.current = true;
          try {
            const scheduleResponse = await axios.get(`${API_URL}/academic/schedule`, {
              params: { date: localDateKey(), assigned_to_me: '1' },
            });
            const eligible = (scheduleResponse.data?.items || []).filter(item => (
              item.attendance_mode !== 'DISABLED' && item.subject_name
            ));
            const automaticPeriod = currentOrUpcomingPeriod(eligible);
            automaticClass = rows.find(item => String(item.id) === String(automaticPeriod?.class_id));
          } catch (_) {
            // The normal class selector remains available if no timed assignment exists.
          }
        }
        if (automaticClass || (canActAsFaculty && rows.length === 1)) {
          const row = automaticClass || rows[0];
          const onlyClass = {
            id: row.id,
            class_year: row.class_year || '',
            division: row.division || '',
            branch: row.branch || '',
          };
          setSelectedClass(current => {
            if (automaticClass) {
              localStorage.setItem('lastClassFilter', JSON.stringify(onlyClass));
              return onlyClass;
            }
            const alreadySelected = rows.some(item =>
              (current.id && String(item.id) === String(current.id))
              || (!current.id
                && item.class_year === current.class_year
                && item.division === current.division
                && item.branch === current.branch)
            );
            if (alreadySelected) return current;
            localStorage.setItem('lastClassFilter', JSON.stringify(onlyClass));
            return onlyClass;
          });
        }
      } catch (error) {
        setClasses([]);
        setSessionError(error.response?.data?.error || 'Could not load your assigned academic classes.');
      }
    })();
    // Load threshold for selected class if any
  }, [attendanceMode, user, canActAsFaculty, selectedClass.id, selectedClass.class_year, selectedClass.division, selectedClass.branch, selectedClassRecord?.id]);

  useEffect(() => {
    if (!selectedClassRecord?.id || String(selectedClass.id || '') === String(selectedClassRecord.id)) return;
    const normalized = {
      id: selectedClassRecord.id,
      class_year: selectedClassRecord.class_year || '',
      division: selectedClassRecord.division || '',
      branch: selectedClassRecord.branch || '',
    };
    setSelectedClass(normalized);
    localStorage.setItem('lastClassFilter', JSON.stringify(normalized));
  }, [selectedClass.id, selectedClassRecord]);

  const fetchLectures = async () => {
    try {
      const res = await axios.get(`${API_URL}/bulk-attendance/lectures`);
      setLectures(res.data?.lectures || []);
    } catch (e) {
      console.error(e);
    }
  };

  useEffect(() => {
    if (attendanceMode !== 'exam') fetchLectures();
  }, [attendanceMode, user?.id]);

  useEffect(() => {
    if (attendanceMode === 'exam') {
      setTodaySchedule([]);
      setSelectedScheduleKey('');
      return;
    }
    if (!selectedClassRecord?.id) {
      setTodaySchedule([]);
      setSelectedScheduleKey('');
      return;
    }
    const scheduleDate = localDateKey();
    axios.get(`${API_URL}/academic/schedule`, { params: { date: scheduleDate, class_id: selectedClassRecord.id } })
      .then(response => {
        const items = response.data?.items || [];
        setTodaySchedule(items);
        const allowed = items.filter(item => {
          if (item.attendance_mode === 'DISABLED' || !item.subject_name) return false;
          const category = String(item.category || '').trim().toUpperCase();
          const isPractical = ['PRACTICAL', 'LAB'].includes(category) || item.practical_id;
          return attendanceMode === 'practical' ? isPractical : !isPractical;
        });
        const automaticPeriod = currentOrUpcomingPeriod(allowed);
        if (automaticPeriod) {
          setSelectedScheduleKey(`${automaticPeriod.source}:${automaticPeriod.id}`);
          setSelectedSubject(automaticPeriod.subject_name || '');
          setSelectedPracticalId(automaticPeriod.practical_id ? String(automaticPeriod.practical_id) : '');
        } else {
          setSelectedScheduleKey('');
          const solePractical = attendanceMode === 'practical' && allowed.length === 0 && assignedPracticals.length === 1
            ? assignedPracticals[0]
            : null;
          setSelectedPracticalId(solePractical ? String(solePractical.id) : '');
          setSelectedSubject(solePractical?.subject_name || (
            allowed.length === 0 && attendanceMode === 'lecture' && assignedSubjects.length === 1
              ? assignedSubjects[0].subject
              : ''
          ));
        }
      })
      .catch(() => {
        setTodaySchedule([]);
        setSelectedScheduleKey('');
        const solePractical = attendanceMode === 'practical' && assignedPracticals.length === 1
          ? assignedPracticals[0]
          : null;
        setSelectedPracticalId(solePractical ? String(solePractical.id) : '');
        setSelectedSubject(solePractical?.subject_name || (
          attendanceMode === 'lecture' && assignedSubjects.length === 1 ? assignedSubjects[0].subject : ''
        ));
      });
  }, [attendanceMode, selectedClassRecord?.id, user?.username, assignedPracticals, assignedSubjects]);

  // Implicitly handle lecture creation/selection based on Subject Dropdown
  useEffect(() => {
    const manageLectureAssoc = async () => {
      if (attendanceMode === 'exam') return;
      if (!selectedClass.class_year || !selectedSubject) {
        return;
      }

      // If we already have a session active for this subject/class, keep it
      if (selectedLectureId) {
        const lec = lectures.find(l => String(l.id) === String(selectedLectureId));
        const sameLectureScope = lec
          && lec.subject === selectedSubject
          && (attendanceMode !== 'practical' || String(lec.practical_id || '') === String(selectedPracticalId || ''))
          && (!selectedClassRecord?.id || String(lec.class_id || '') === String(selectedClassRecord.id))
          && String(lec.class_year || '') === String(selectedClass.class_year || '')
          && String(lec.division || '') === String(selectedClass.division || '')
          && String(lec.branch || '') === String(selectedClass.branch || '');
        if (sameLectureScope) {
          setSessionError('');
          return;
        }
      }

      const today = new Date().toLocaleDateString('en-CA');
      const match = lectures.find(l =>
        (!selectedClassRecord?.id || String(l.class_id || '') === String(selectedClassRecord.id)) &&
        l.class_year === selectedClass.class_year &&
        l.division === selectedClass.division &&
        l.branch === selectedClass.branch &&
        l.subject === selectedSubject &&
        (attendanceMode !== 'practical' || String(l.practical_id || '') === String(selectedPracticalId || '')) &&
        (!selectedSchedule || (
          selectedSchedule.source === 'CALENDAR'
            ? String(l.academic_calendar_event_id || '') === String(selectedSchedule.id)
            : String(l.timetable_entry_id || '') === String(selectedSchedule.id)
        )) &&
        l.lecture_date === today
      );

      if (match) {
        setSelectedLectureId(String(match.id));
        localStorage.setItem('active_lecture_id', String(match.id));
        setSessionError('');
      } else {
        const mapped = selectedClassRecord?.mapped_subjects || [];
        const matchRow = attendanceMode === 'practical'
          ? (selectedClassRecord?.practicals || []).find(item => String(item.id) === String(selectedPracticalId))
          : mapped.find(m => m.subject === selectedSubject);
        const autoTeacher = matchRow?.faculty_username || matchRow?.faculty || '';

        try {
          const res = await axios.post(`${API_URL}/bulk-attendance/lectures`, {
            class_id: selectedClassRecord?.id,
            class_year: selectedClass.class_year,
            division: selectedClass.division,
            branch: selectedClass.branch,
            subject: selectedSubject,
            teacher: autoTeacher,
            lecture_date: today,
            start_time: selectedSchedule?.start_time || new Date().toTimeString().slice(0, 5),
            schedule_source: selectedSchedule?.source || '',
            schedule_id: selectedSchedule?.id || null,
            practical_id: selectedSchedule?.practical_id || selectedPracticalId || null,
          });
          await fetchLectures();
          const newId = String(res.data?.lecture_id || '');
          setSelectedLectureId(newId);
          localStorage.setItem('active_lecture_id', newId);
          setSessionError('');
        } catch (e) {
          console.error("Failed to implicitly create lecture", e);
          setSessionError(e.response?.data?.error || 'Could not prepare the selected lecture for attendance.');
        }
      }
    };
    manageLectureAssoc();
  }, [attendanceMode, selectedClass, selectedClassRecord, selectedSubject, selectedPracticalId, selectedSchedule, lectures]); // Re-evaluate when the server lecture list is refreshed.

  // Fetch roster whenever selected lecture changes
  useEffect(() => {
    if (attendanceMode === 'exam') return;
    if (!selectedLectureId) { setLectureRoster([]); return; }
    (async () => {
      try {
        const res = await axios.get(`${API_URL}/bulk-attendance/lectures/${selectedLectureId}`);
        setLectureRoster(res.data.attendance || []);
      } catch (_) { }
    })();
  }, [attendanceMode, selectedLectureId]);


  const toggleRosterStudent = async (personId, currentStatus) => {
    if (attendanceMode === 'exam' ? !selectedExamId : !selectedLectureId) return;
    const newStatus = currentStatus === 'present' ? 'absent' : 'present';
    setRosterMarking(p => ({ ...p, [personId]: true }));
    try {
      const endpoint = attendanceMode === 'exam'
        ? `${API_URL}/academic/exam-sessions/${selectedExamId}/attendance`
        : `${API_URL}/bulk-attendance/lectures/${selectedLectureId}/mark`;
      await axios.post(endpoint, { person_id: personId, status: newStatus });
      setLectureRoster(prev => {
        const exists = prev.find(r => String(r.person_id) === String(personId));
        if (exists) return prev.map(r => String(r.person_id) === String(personId) ? { ...r, status: newStatus } : r);
        const person = availablePeople.find(p => String(p.id) === String(personId));
        return [...prev, { person_id: personId, status: newStatus, name: person?.name || '' }];
      });
    } catch (e) {
      alert(e.response?.data?.error || 'Mark failed');
    } finally {
      setRosterMarking(p => ({ ...p, [personId]: false }));
    }
  };

  useEffect(() => {
    const loadThreshold = async () => {
      if (attendanceMode === 'exam') return;
      const y = selectedClass.class_year || '';
      const d = selectedClass.division || '';
      const b = selectedClass.branch || '';
      if (!y && !d && !b) return;
      try {
        const qs = new URLSearchParams({ class_year: y, division: d, branch: b });
        const r = await axios.get(`${API_URL}/class-threshold?${qs.toString()}`);
        if (r.data && typeof r.data.threshold === 'number') {
          const thr = Math.max(0.40, Math.min(0.95, r.data.threshold));
          setSimThreshold(thr);
          applyAutoMappingsToFaces();
        }
      } catch (_) { }
    };
    loadThreshold();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attendanceMode, selectedClass.class_year, selectedClass.division, selectedClass.branch, user?.id]);

  const ensureBatch = async () => {
    const currentBatchId = batchId || (batchLsKey ? localStorage.getItem(batchLsKey) : '') || '';
    // Keep reusing the current session batch until the user switches scope or clicks End Session
    if (currentBatchId) {
      try {
        const status = await axios.get(`${API_URL}/class-batch/status?batch_id=${currentBatchId}`);
        const batchClassId = status.data?.batch?.class_id;
        const batchExamId = status.data?.batch?.exam_session_id;
        const batchLectureId = status.data?.batch?.lecture_id;
        const matchesScope = attendanceMode === 'exam'
          ? String(batchExamId || '') === String(selectedExamId || '')
          : ((!selectedClassRecord?.id || String(batchClassId || '') === String(selectedClassRecord.id))
            && (!batchLectureId || !selectedLectureId || String(batchLectureId) === String(selectedLectureId)));
        if (matchesScope) {
          if (currentBatchId !== batchId) setBatchId(currentBatchId);
          return currentBatchId; // keep existing processed images & findings in this session
        }
      } catch (e) {
        // Batch is stale/gone; the cleanup below prepares a new draft.
      }
      if (batchLsKey) localStorage.removeItem(batchLsKey);
      setBatchId('');
    }
    const res = await axios.post(`${API_URL}/class-batch/start`, {
      ...(attendanceMode === 'exam' ? {
        exam_session_id: Number(selectedExamId),
      } : {
        ...selectedClass,
        class_id: selectedClassRecord?.id,
        lecture_id: Number(selectedLectureId),
      }),
    });
    const id = res.data?.batch_id;
    if (id) {
      if (batchLsKey) localStorage.setItem(batchLsKey, id);
      setBatchId(id);
    }
    return id;
  };

  const fetchBatchStatus = async (id, expectedEpoch = batchEpochRef.current) => {
    const params = new URLSearchParams({ batch_id: id, exclude_images: '1' });
    const res = await axios.get(`${API_URL}/class-batch/status?${params.toString()}`);
    if (expectedEpoch !== batchEpochRef.current) {
      return { isPending: false, items: [], doneCount: 0, stale: true };
    }
    const rawItems = res.data?.items || [];

    // Compute everything BEFORE setting any React state
    let allFaces = [];
    let isPending = false;
    let globalIndex = 0;

    // Deep-copy items so React detects a new reference
    const enrichedItems = rawItems.map(item => {
      const newItem = { ...item, mappedFaces: [] };
      if (newItem.status === 'pending' || newItem.status === 'processing') {
        isPending = true;
      }
      if (newItem.faces && Array.isArray(newItem.faces)) {
        newItem.faces.forEach((f) => {
          const currentFaceIndex = globalIndex++;
          const normFace = f.thumbs ? { ...f } : { ...f, thumbs: { face: f.thumb } };
          normFace.globalIndex = currentFaceIndex;
          normFace.itemId = newItem.id;
          normFace.faceIndex = typeof f.index === 'number' ? f.index : currentFaceIndex;
          // Apply local override if present to survive polling refresh
          const key = `${normFace.itemId}:${normFace.faceIndex}`;
          const ov = overridesRef.current.get(key);
          if (ov) {
            normFace.thumbs = { ...(normFace.thumbs || {}), face: ov };
            normFace.thumb = ov;
          }
          newItem.mappedFaces.push(normFace);
          allFaces.push(normFace);
        });
      }
      return newItem;
    });

    // Now set all state together — React will batch these
    setBatchItems(enrichedItems);
    setFaces(allFaces);
    const inferredAssignments = {};
    const inferredSources = {};
    const autoSuggestions = strongestUniqueAutoSuggestions(allFaces);
    allFaces.forEach(f => {
      const storedTop = Array.isArray(f.suggestions) && f.suggestions.length ? f.suggestions[0] : null;
      const storedSource = f.assignment_source || 'auto_match';
      const storedAutoIsEligible = storedSource !== 'auto_match'
        || Number(storedTop?.similarity || 0) >= AUTO_MAP_MIN_SIMILARITY;
      if (f.assigned_person_id && storedAutoIsEligible) {
        inferredAssignments[f.globalIndex] = String(f.assigned_person_id);
        inferredSources[f.globalIndex] = storedSource;
      } else {
        const top = autoSuggestions.get(f.globalIndex) || null;
        inferredAssignments[f.globalIndex] = top ? String(top.person_id) : '';
        inferredSources[f.globalIndex] = top ? 'auto_match' : 'unknown';
      }
    });
    setAssign(prevAssign => {
      const nextAssign = { ...prevAssign };
      allFaces.forEach(f => {
        const source = assignmentSourcesRef.current[f.globalIndex];
        if (!source || ['auto_match', 'unknown'].includes(source)) {
          nextAssign[f.globalIndex] = inferredAssignments[f.globalIndex];
        }
      });
      return nextAssign;
    });
    setAssignmentSources(prevSources => {
      const nextSources = { ...prevSources };
      allFaces.forEach(f => {
        if (!nextSources[f.globalIndex] || ['auto_match', 'unknown'].includes(nextSources[f.globalIndex])) {
          nextSources[f.globalIndex] = inferredSources[f.globalIndex];
        }
      });
      return nextSources;
    });

    return { isPending, items: enrichedItems, doneCount: enrichedItems.filter(i => i.status === 'done').length };
  };

  useEffect(() => {
    let interval;
    const poll = async () => {
      if (batchId) {
        try {
          await fetchBatchStatus(batchId);
        } catch (e) {
          // If batch was deleted or never created, clear stale ID to stop 404 spam
          const status = e?.response?.status;
          if (status === 404) {
            try { if (batchLsKey) localStorage.removeItem(batchLsKey); } catch (_) { }
            setBatchId('');
            return;
          }
          // ignore other transient errors; next tick will try again
        }
      }
    };

    if (batchId) {
      poll(); // initial
      interval = setInterval(poll, 2000); // keep polling; lightweight and fixes stale UI after new uploads
    }

    return () => {
      if (interval) clearInterval(interval);
    };
  }, [batchId, user?.id, batchLsKey]);

  const onUploadImages = async (files) => {
    const rawArr = Array.from(files || []).filter(f => f.type.startsWith('image/'));
    if (rawArr.length === 0) return false;
    if (!scopeSelected) {
      alert(attendanceMode === 'exam' ? 'Select an examination room first' : 'Select class scope first');
      return false;
    }

    const operationEpoch = batchEpochRef.current;
    setLoading(true);
    try {
      // Client-side AI path disabled for now; always use server path

      const id = await ensureBatch();
      const fd = new FormData();

      // Compress each image before adding to FormData
      for (const file of rawArr) {
        const compressedFile = await new Promise((resolve, reject) => {
          const img = new Image();
          img.onload = () => {
            let { width, height } = img;
            // Use 1600px max for bulk attendance to preserve some face detail for detection
            const maxDim = 1600;
            if (width > maxDim || height > maxDim) {
              if (width > height) {
                height = Math.round((height * maxDim) / width);
                width = maxDim;
              } else {
                width = Math.round((width * maxDim) / height);
                height = maxDim;
              }
            }
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(img, 0, 0, width, height);

            canvas.toBlob((blob) => {
              if (blob) {
                // Return as a new File object
                resolve(new File([blob], file.name || `image-${Date.now()}.jpg`, {
                  type: 'image/jpeg',
                  lastModified: Date.now()
                }));
              } else {
                resolve(file); // Fallback to original if blob fails
              }
            }, 'image/jpeg', 0.82); // 82% quality yields good compression while keeping faces readable
          };
          img.onerror = () => resolve(file); // fallback on error

          const reader = new FileReader();
          reader.onload = (e) => { img.src = e.target.result; };
          reader.onerror = () => resolve(file);
          reader.readAsDataURL(file);
        });

        fd.append('images', compressedFile);
      }

      fd.append('batch_id', id || '');
      fd.append('class_year', attendanceMode === 'exam' ? '' : selectedClass.class_year || '');
      fd.append('division', attendanceMode === 'exam' ? '' : selectedClass.division || '');
      fd.append('branch', attendanceMode === 'exam' ? '' : selectedClass.branch || '');
      fd.append('fast', 'true');

      const params = new URLSearchParams();
      const res = await axios.post(`${API_URL}/class-batch/add?${params.toString()}`, fd);

      // If we got a task_id, we could track it, but the existing batchId polling
      // already handles the per-item status updates.
      if (res.data?.task_id) {
        console.log('Batch add task started:', res.data.task_id);
      }

      // Proactively refresh state once for immediate UI update; periodic poll continues
      if (id && operationEpoch === batchEpochRef.current) {
        await fetchBatchStatus(id, operationEpoch);
      }
      return true;
    } catch (e) {
      alert(e.response?.data?.error || e.message || 'Detection failed');
      return false;
    } finally {
      setLoading(false);
    }
  };

  const addFilesToPending = (files) => {
    const allowedTypes = new Set(['image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif']);
    const maxBytes = 20 * 1024 * 1024;
    const selected = Array.from(files || []);
    const accepted = selected.filter(file => allowedTypes.has(String(file.type || '').toLowerCase()) && file.size > 0 && file.size <= maxBytes);
    const rejected = selected.length - accepted.length;
    if (rejected > 0) {
      alert(`${rejected} file${rejected === 1 ? '' : 's'} skipped. Use JPEG, PNG, WebP or HEIC images up to 20 MB each.`);
    }
    if (accepted.length === 0) return;
    setPendingFiles(previous => {
      const existing = new Set(previous.map(item => `${item.file.name}:${item.file.size}:${item.file.lastModified}`));
      const additions = accepted
        .filter(file => !existing.has(`${file.name}:${file.size}:${file.lastModified}`))
        .map(file => ({
          id: `${Date.now()}-${crypto.randomUUID?.() || Math.random().toString(36).slice(2)}`,
          file,
          previewUrl: URL.createObjectURL(file),
        }));
      return [...previous, ...additions];
    });
  };

  const removePendingFile = (id) => {
    setPendingFiles(previous => {
      const removed = previous.find(item => item.id === id);
      if (removed) URL.revokeObjectURL(removed.previewUrl);
      return previous.filter(item => item.id !== id);
    });
  };

  const clearPendingFiles = () => {
    setPendingFiles(previous => {
      previous.forEach(item => URL.revokeObjectURL(item.previewUrl));
      return [];
    });
  };

  useEffect(() => () => {
    pendingFilesRef.current.forEach(item => URL.revokeObjectURL(item.previewUrl));
  }, []);

  const scanPendingFiles = async () => {
    if (pendingFiles.length === 0) {
      alert('Please add images to scan');
      return;
    }
    if (!scopeSelected) {
      alert('Select class scope first');
      return;
    }
    const queued = [...pendingFiles];
    const uploaded = await onUploadImages(queued.map(item => item.file));
    if (!uploaded) return;
    const uploadedIds = new Set(queued.map(item => item.id));
    queued.forEach(item => URL.revokeObjectURL(item.previewUrl));
    setPendingFiles(previous => previous.filter(item => !uploadedIds.has(item.id)));
  };

  const commitBatchAssignments = async ({ silent = false } = {}) => {
    const id = batchLsKey ? localStorage.getItem(batchLsKey) : batchId;
    if (!id) {
      if (!silent) alert('No active session');
      return { ok: false };
    }
    const assigns = faces
      .filter(f => assign[f.globalIndex])
      .map(f => ({
        item_id: f.itemId,
        face_index: f.faceIndex,
        person_id: assign[f.globalIndex],
        assignment_source: assignmentSources[f.globalIndex] || 'auto_match'
      }));
    if (assigns.length === 0) {
      if (!silent) alert('Nothing to save');
      return { ok: false };
    }
    const seenPerImage = new Set();
    for (const assignment of assigns) {
      const key = `${assignment.item_id}:${assignment.person_id}`;
      if (seenPerImage.has(key)) {
        if (!silent) {
          alert('The same student is assigned to two faces in one image. Correct the duplicate before saving.');
        }
        return { ok: false };
      }
      seenPerImage.add(key);
    }
    try {
      const response = await axios.post(`${API_URL}/class-batch/commit`, {
        batch_id: id,
        assignments: assigns,
        class_year: selectedClass.class_year || '',
        division: selectedClass.division || '',
        branch: selectedClass.branch || '',
        threshold: simThreshold
      });
      const result = response.data || {};
      const outcomes = Array.isArray(result.learning_outcomes) ? result.learning_outcomes : [];
      setLearningOutcomes(current => ({
        ...current,
        ...Object.fromEntries(outcomes.map(outcome => [
          `${outcome.item_id}:${outcome.face_index}`,
          outcome,
        ])),
      }));
      if (!silent) {
        const rejected = outcomes.filter(outcome => outcome.status === 'quality_rejected');
        const rejectedDetails = rejected.length
          ? `\n\nNot used for learning:\n${rejected.map(outcome => `• ${outcome.person_name}: ${outcome.reason}`).join('\n')}`
          : '';
        alert(
          `Assignments saved. Human-confirmed templates learned: ${result.saved || 0}; ` +
          `recognition disagreements recorded: ${result.skipped_outlier || 0}; ` +
          `duplicate observations ignored: ${result.duplicate_observations || 0}; ` +
          `automatic matches not learned: ${result.skipped_automatic || 0}; ` +
          `quality skips: ${result.skipped_quality || 0}.` + rejectedDetails
        );
      }
      return { ok: true, result };
    } catch (e) {
      if (!silent) {
        alert(e.response?.data?.error || e.message || 'Save failed');
      } else {
        console.warn('Auto-commit of assignments skipped:', e?.response?.data?.error || e.message);
      }
      return { ok: false };
    }
  };

  const saveMappings = async () => {
    if (isConfirmingSave || isSavingAssignments) return;
    const assignedCount = new Set(
      faces.map(face => assign[face.globalIndex]).filter(Boolean).map(String),
    ).size;
    setIsConfirmingSave(true);
    let confirmed = false;
    try {
      confirmed = await confirmDialog(
        `Save the reviewed assignments for ${assignedCount} student${assignedCount === 1 ? '' : 's'}? Manually confirmed labels may update their face templates.`,
        { title: 'Save face assignments?', confirmLabel: 'Save assignments', cancelLabel: 'Cancel' },
      );
    } finally {
      setIsConfirmingSave(false);
    }
    if (!confirmed) return;
    setIsSavingAssignments(true);
    try {
      await commitBatchAssignments({ silent: false });
    } finally {
      setIsSavingAssignments(false);
    }
  };

  const finalizeClassroomEvidence = async () => {
    const id = batchLsKey ? localStorage.getItem(batchLsKey) : batchId;
    if (!id) return;
    await axios.post(`${API_URL}/class-batch/finalize-evidence`, {
      batch_id: id,
      ...(attendanceMode === 'exam'
        ? { exam_session_id: Number(selectedExamId) }
        : { lecture_id: Number(selectedLectureId) }),
    });
  };

  const endImageSession = async () => {
    const id = batchLsKey ? localStorage.getItem(batchLsKey) : batchId;
    if (!(await confirmDialog(
      'This ends the current image session. Draft uploads are cleared, while submitted attendance photos remain safely retained as evidence. Your selected class, subject and lecture will remain ready for the next upload.',
      { title: 'End image session?', confirmLabel: 'End session', tone: 'danger' },
    ))) return;

    setIsEndingSession(true);
    try {
      if (id) {
        try {
          await axios.post(`${API_URL}/class-batch/clear`, { batch_id: id });
        } catch (error) {
          // A missing batch is already ended. Other failures must be visible so
          // the browser does not falsely claim that server data was cleared.
          if (error?.response?.status !== 404) {
            alert(error.response?.data?.error || 'Could not end this session. Please try again.');
            return;
          }
        }
      }

      // Invalidate any status request that was already in flight before the
      // server cleared the batch, then reset only image-session state.
      batchEpochRef.current += 1;
      if (batchLsKey) localStorage.removeItem(batchLsKey);
      overridesRef.current.clear();
      setBatchId('');
      setBatchItems([]);
      setFaces([]);
      setAssign({});
      setAssignmentSources({});
      clearPendingFiles();
      setFrameViews({});
      setFaceViews({});
      setRegenerating({});
      setMarking({});
      setShowWebcam(false);
      setZoomLevel(1);

      // Refreshing lectures also re-runs the implicit lecture association. This
      // repairs an already-missing lecture ID immediately, without requiring a
      // browser refresh, while retaining the selected academic filters.
      if (attendanceMode !== 'exam' && !selectedLectureId) await fetchLectures();
    } finally {
      setIsEndingSession(false);
    }
  };



  const markOne = async (f) => {
    if (!canMarkAttendance) {
      alert('Only the assigned faculty member can mark attendance.');
      return;
    }
    if (!attendanceTargetReady) {
      alert('Select an assigned lecture or examination room before marking attendance.');
      return;
    }
    const personId = assign[f.globalIndex];
    if (!personId) {
      alert('Select a person first');
      return;
    }
    const alreadyPresent = lectureRoster.some(
      row => String(row.person_id) === String(personId) && String(row.status || '').toLowerCase() === 'present'
    );
    if (alreadyPresent) {
      alert(`${peopleById.current?.get(String(personId)) || 'This student'} is already marked present in this session.`);
      return;
    }
    setMarking(prev => ({ ...prev, [f.globalIndex]: true }));
    try {
      const committed = await commitBatchAssignments({ silent: true });
      if (!committed.ok) {
        alert('Save the confirmed face assignments before marking attendance.');
        return;
      }
      if (attendanceMode === 'exam' && selectedExamId) {
        const localNow = new Date().toLocaleString('sv-SE').replace(' ', 'T');
        await axios.post(`${API_URL}/academic/exam-sessions/${selectedExamId}/attendance`, {
          person_id: personId,
          status: 'present',
          image: f.thumbs?.face || f.thumb,
          timestamp: localNow,
        });
        setLectureRoster(prev => prev.map(row => (
          String(row.person_id) === String(personId) ? { ...row, status: 'present' } : row
        )));
      } else if (selectedLectureId) {
        // Lecture mode: mark present for the selected lecture (no check-in/check-out)
        const localNow = new Date().toLocaleString('sv-SE').replace(' ', 'T');
        const res = await axios.post(`${API_URL}/bulk-attendance/lectures/${selectedLectureId}/mark`, {
          person_id: personId,
          status: 'present',
          image: f.thumbs?.face || f.thumb,
          timestamp: localNow
        });
        // Refresh roster
        setLectureRoster(prev => {
          const exists = prev.find(r => String(r.person_id) === String(personId));
          const name = peopleById.current?.get(String(personId)) || '';
          if (exists) return prev.map(r => String(r.person_id) === String(personId) ? { ...r, status: 'present' } : r);
          return [...prev, { person_id: personId, status: 'present', name }];
        });
      }
      await finalizeClassroomEvidence();
    } catch (e) {
      alert(e.response?.data?.error || e.message || 'Mark failed');
    } finally {
      setMarking(prev => ({ ...prev, [f.globalIndex]: false }));
    }
  };

  const markAll = async () => {
    if (isConfirmingMark || isMarkingAll) return;
    if (!canMarkAttendance) {
      alert('Only the assigned faculty member can mark attendance.');
      return;
    }
    if (!attendanceTargetReady) {
      alert('Select an assigned lecture or examination room before marking attendance.');
      return;
    }

    const alreadyPresentIds = new Set(
      lectureRoster
        .filter(row => String(row.status || '').toLowerCase() === 'present')
        .map(row => String(row.person_id))
    );
    const distinctPeople = new Set();
    const newPeople = new Set();
    faces.forEach(f => {
      const pid = assign[f.globalIndex];
      if (pid) {
        const key = String(pid);
        distinctPeople.add(key);
        if (!alreadyPresentIds.has(key)) newPeople.add(key);
      }
    });

    if (distinctPeople.size === 0) {
      alert('No recognized students to mark');
      return;
    }
    if (newPeople.size === 0) {
      alert('All recognized students are already marked present in this session.');
      return;
    }

    const alreadyCount = distinctPeople.size - newPeople.size;
    const confirmText = alreadyCount > 0
      ? `Mark ${newPeople.size} new student${newPeople.size === 1 ? '' : 's'} present for "${selectedSubject}"? (${alreadyCount} already marked in this session will not be marked again.)`
      : `Mark ${newPeople.size} recognized student${newPeople.size === 1 ? '' : 's'} present for "${selectedSubject}"? The reviewed assignments will be saved first.`;

    setIsConfirmingMark(true);
    let confirmed = false;
    try {
      confirmed = await confirmDialog(
        confirmText,
        { title: 'Mark attendance?', confirmLabel: 'Mark attendance', cancelLabel: 'Cancel' },
      );
    } finally {
      setIsConfirmingMark(false);
    }
    if (confirmed) await confirmMarking();
  };

  const confirmMarking = async () => {
    if (!canMarkAttendance) {
      alert('Only the assigned faculty member can mark attendance.');
      return;
    }
    if (!attendanceTargetReady) {
      alert('Select an assigned lecture or examination room before marking attendance.');
      return;
    }
    setIsMarkingAll(true);
    try {
      const alreadyPresentIds = new Set(
        lectureRoster
          .filter(row => String(row.status || '').toLowerCase() === 'present')
          .map(row => String(row.person_id))
      );
      const distinctPeople = new Set();
      const facesToMark = [];

      faces.forEach(f => {
        const pid = assign[f.globalIndex];
        const key = pid ? String(pid) : '';
        if (key && !alreadyPresentIds.has(key) && !distinctPeople.has(key)) {
          distinctPeople.add(key);
          facesToMark.push(f);
        }
      });

      const entries = facesToMark.map(f => ({
        person_id: assign[f.globalIndex],
        status: 'present',
        image: f.thumbs?.face || f.thumb
      }));

      if (entries.length > 0) {
        // Persist confirmed assignments alongside attendance marking.
        const committed = await commitBatchAssignments({ silent: true });
        if (!committed.ok) {
          alert('Attendance was not marked because the confirmed face assignments could not be saved.');
          return;
        }
        if (attendanceMode === 'exam' && selectedExamId) {
          const localNow = new Date().toLocaleString('sv-SE').replace(' ', 'T');
          await axios.post(`${API_URL}/academic/exam-sessions/${selectedExamId}/attendance`, {
            entries,
            timestamp: localNow,
          });
          setLectureRoster(prev => prev.map(row => (
            entries.some(entry => String(entry.person_id) === String(row.person_id))
              ? { ...row, status: 'present' }
              : row
          )));
        } else if (selectedLectureId) {
          const localNow = new Date().toLocaleString('sv-SE').replace(' ', 'T');
          await axios.post(`${API_URL}/bulk-attendance/lectures/${selectedLectureId}/mark`, {
            entries,
            timestamp: localNow
          });

          // Update local roster
          setLectureRoster(prev => {
            const next = [...prev];
            entries.forEach(entry => {
              const pid = String(entry.person_id);
              const name = peopleById.current?.get(pid) || '';
              const exists = next.find(r => String(r.person_id) === pid);
              if (exists) {
                exists.status = 'present';
              } else {
                next.push({ person_id: entry.person_id, status: 'present', name });
              }
            });
            return next;
          });
        }
        await finalizeClassroomEvidence();
      }
    } catch (error) {
      alert(error.response?.data?.error || error.message || 'Attendance could not be marked.');
    } finally {
      setIsMarkingAll(false);
    }
  };

  const handleRegenerate = async (f) => {
    const personId = assign[f.globalIndex];
    if (!personId) {
      alert('Assign a person first');
      return;
    }
    setRegenerating(prev => ({ ...prev, [f.globalIndex]: true }));
    try {
      const resp = await axios.post(`${API_URL}/regenerate`, {
        person_id: personId,
        image: f.thumbs?.face || f.thumb,
        fidelity: 1.0
      });

      if (resp.data?.success && resp.data?.image) {
        // Persist override so it survives polling refreshes
        const key = `${f.itemId}:${f.faceIndex}`;
        overridesRef.current.set(key, resp.data.image);

        // Update the face image in the local state
        setFaces(prevFaces => prevFaces.map(face => {
          if (face.globalIndex === f.globalIndex) {
            return { ...face, thumbs: { ...face.thumbs, face: resp.data.image }, thumb: resp.data.image };
          }
          return face;
        }));

        // Also update batch items for immediate visual update
        setBatchItems(prevItems => prevItems.map(item => {
          if (item.id === f.itemId) {
            return {
              ...item,
              mappedFaces: item.mappedFaces.map(face => {
                if (face.globalIndex === f.globalIndex) {
                  return { ...face, thumbs: { ...face.thumbs, face: resp.data.image }, thumb: resp.data.image };
                }
                return face;
              })
            };
          }
          return item;
        }));
      }
    } catch (e) {
      alert(e.response?.data?.error || e.message || 'Restoration failed');
    } finally {
      setRegenerating(prev => ({ ...prev, [f.globalIndex]: false }));
    }
  };

  // Build merged roster: all people + their status from lectureRoster
  const rosterMap = Object.fromEntries(lectureRoster.map(r => [String(r.person_id), r.status]));
  const presentCount = Object.values(rosterMap).filter(s => s === 'present').length;

  // True while any batch item is still being processed — blocks new uploads
  const isProcessing = batchItems.some(i => i.status === 'processing' || i.status === 'pending');
  const attendanceTargetReady = attendanceMode === 'exam' ? Boolean(selectedExamId) : Boolean(selectedLectureId);
  const canUpload = Boolean(canMarkAttendance && scopeSelected && selectedSubject && attendanceTargetReady && !isProcessing && !loading && !isSavingAssignments && !isEndingSession);
  const hasActiveImageSession = Boolean(batchId || batchItems.length > 0 || pendingFiles.length > 0);

  return (
    <div className="min-w-0 max-w-full space-y-4 overflow-x-clip sm:space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-bold text-slate-800 sm:text-2xl">Bulk Image Attendance</h1>
        {isTuition && (
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-bold ${
              user?.tuition_attendance_mode === 'daily'
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-indigo-200 bg-indigo-50 text-indigo-800'
            }`}
            title={
              user?.tuition_attendance_mode === 'daily'
                ? 'Once a student is marked present today, later scans will skip them.'
                : 'Students are marked present/absent per lecture.'
            }
          >
            {user?.tuition_attendance_mode === 'daily'
              ? 'Daily Mode · 1 attendance / day'
              : 'Lecture-wise Mode'}
          </span>
        )}
      </div>

      <div className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm sm:p-4">
        <div className={`mb-4 grid w-full ${isTuition ? 'grid-cols-1' : 'grid-cols-3'} rounded-lg border border-slate-200 bg-slate-50 p-1 sm:inline-grid sm:w-auto`}>
          <button type="button" onClick={() => { setAttendanceMode('lecture'); setSelectedExamId(''); setSelectedScheduleKey(''); setSelectedLectureId(''); setPeople([]); setLectureRoster([]); setSelectedSubject(''); setSelectedPracticalId(''); }} className={`min-w-0 rounded-md px-2 py-2 text-xs font-semibold sm:px-4 sm:text-sm ${attendanceMode === 'lecture' ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500'}`}>Class / Lecture</button>
          {!isTuition && <button type="button" onClick={() => { setAttendanceMode('practical'); setSelectedExamId(''); setSelectedScheduleKey(''); setSelectedLectureId(''); setPeople([]); setLectureRoster([]); setSelectedSubject(''); setSelectedPracticalId(''); }} className={`min-w-0 rounded-md px-2 py-2 text-xs font-semibold sm:px-4 sm:text-sm ${attendanceMode === 'practical' ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500'}`}>Practical / Lab</button>}
          {!isTuition && <button type="button" onClick={() => { setAttendanceMode('exam'); setSelectedLectureId(''); setPeople([]); setLectureRoster([]); setSelectedSubject(''); setSelectedPracticalId(''); }} className={`min-w-0 rounded-md px-2 py-2 text-xs font-semibold sm:px-4 sm:text-sm ${attendanceMode === 'exam' ? 'bg-white text-violet-700 shadow-sm' : 'text-slate-500'}`}>Examination</button>}
        </div>
        <div className="grid min-w-0 grid-cols-1 gap-3 lg:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {attendanceMode === 'exam' ? <>
            <SearchableSelect
              className="w-full min-w-0 rounded-lg border border-slate-200 bg-white p-2"
              value={selectedExamId}
              onChange={event => {
                setSelectedExamId(event.target.value);
                setBatchItems([]); setFaces([]); setAssign({}); setAssignmentSources({});
              }}
            >
              <option value="">Select assigned examination room</option>
              {examSessions.filter(item => ['READY', 'ACTIVE'].includes(item.status) && !examHasEnded(item)).map(item => <option key={item.id} value={String(item.id)}>{String(item.exam_date).slice(0, 10)} · {item.room} · {item.paper_name} · {item.candidate_count} candidates</option>)}
            </SearchableSelect>
            {selectedExam && <>
              <span className="min-w-0 break-words rounded-lg border border-violet-200 bg-violet-50 px-3 py-2 text-sm font-medium text-violet-800">{selectedExam.scope_type} · {selectedExam.start_time?.slice(0, 5)}–{selectedExam.end_time?.slice(0, 5)}</span>
              <span className="min-w-0 break-words rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-600">Paper: {selectedExam.paper_code ? `${selectedExam.paper_code} · ` : ''}{selectedExam.paper_name}</span>
            </>}
          </> : <>
          <SearchableSelect
            className="relative w-full min-w-0 appearance-none rounded-lg border bg-white p-2 pr-8"
            value={selectedClassRecord?.id ? String(selectedClassRecord.id) : ''}
            onChange={(e) => {
              const row = classes.find(item => String(item.id) === String(e.target.value));
              const newClass = row
                ? { id: row.id, class_year: row.class_year || '', division: row.division || '', branch: row.branch || '' }
                : { id: '', class_year: '', division: '', branch: '' };
              setSelectedClass(newClass);
              localStorage.setItem('lastClassFilter', JSON.stringify(newClass));
              setSelectedSubject(''); // reset subject on class change
              setSelectedPracticalId('');
              setSessionError('');
              setSelectedScheduleKey('');
              setSelectedLectureId('');
            }}
          >
            <option value="">Select Class Scope</option>
            {classes.map(c => (
              <option key={c.id} value={String(c.id)}>
                {c.label || `${c.class_year} ${c.branch} ${c.division}`}
              </option>
            ))}
          </SearchableSelect>

          {attendanceSchedule.length > 0 && (
            <SearchableSelect
              className={`w-full min-w-0 rounded-lg border p-2 ${blockedSchedule ? 'bg-amber-50 text-amber-800' : 'bg-white'}`}
              value={selectedScheduleKey}
              disabled={Boolean(blockedSchedule)}
              onChange={e => {
                const key = e.target.value;
                const scheduled = todaySchedule.find(item => `${item.source}:${item.id}` === key);
                setSelectedScheduleKey(key);
                setSelectedSubject(scheduled?.subject_name || '');
                setSelectedPracticalId(scheduled?.practical_id ? String(scheduled.practical_id) : '');
                setSessionError('');
                setSelectedLectureId('');
                localStorage.removeItem('active_lecture_id');
              }}
            >
              <option value="">{blockedSchedule ? `${blockedSchedule.title} — attendance disabled` : 'Select today’s scheduled period'}</option>
              {!blockedSchedule && attendanceSchedule.map(item => <option key={`${item.source}:${item.id}`} value={`${item.source}:${item.id}`}>Period {item.period_number} · {item.event_type_name} · {item.subject_name} · {item.start_time || 'time not set'}</option>)}
            </SearchableSelect>
          )}

          {(() => {
            const currentClass = selectedClassRecord || null;
            const mapped = attendanceMode === 'practical'
              ? (currentClass?.practicals || [])
              : (currentClass?.mapped_subjects || []);

            if (!currentClass) {
              return <SearchableSelect disabled className="w-full min-w-0 rounded-lg border bg-slate-50 p-2 text-slate-400"><option>Select class to unlock subject</option></SearchableSelect>;
            }
            if (mapped.length === 0) {
              return <SearchableSelect disabled className="w-full min-w-0 rounded-lg border bg-red-50 p-2 text-red-500"><option>{attendanceMode === 'practical' ? 'No practicals configured' : 'No subjects mapped'}</option></SearchableSelect>;
            }

            const filteredMapped = canActAsFaculty
              ? (attendanceMode === 'practical' ? visiblePracticals : assignedSubjects)
              : mapped;

            return (
              <SearchableSelect
                value={attendanceMode === 'practical' ? selectedPracticalId : selectedSubject}
                onChange={e => {
                  if (attendanceMode === 'practical') {
                    const practical = filteredMapped.find(item => String(item.id) === String(e.target.value));
                    setSelectedPracticalId(e.target.value);
                    setSelectedSubject(practical?.subject_name || '');
                  } else {
                    setSelectedSubject(e.target.value);
                  }
                  setSelectedLectureId('');
                  localStorage.removeItem('active_lecture_id');
                  setSessionError('');
                }}
              disabled={attendanceSchedule.length > 0}
                className="w-full min-w-0 rounded-lg border border-slate-200 bg-white p-2"
              >
                <option value="">{attendanceSchedule.length > 0 ? 'Select scheduled period first' : `Select ${attendanceMode === 'practical' ? 'Practical Subject' : 'Subject'}`}</option>
                {filteredMapped.map(item => attendanceMode === 'practical'
                  ? <option key={item.id} value={item.id}>{item.name} · {item.subject_name}{item.session_type ? ` · ${item.session_type}` : ''}{item.room ? ` · ${item.room}` : ''}</option>
                  : <option key={item.subject} value={item.subject}>{item.subject}</option>)}
              </SearchableSelect>
            );
          })()}

          {(() => {
            if (!selectedSubject) return null;
            const currentClass = selectedClassRecord;
            const sub = attendanceMode === 'practical'
              ? (currentClass?.practicals || []).find(item => String(item.id) === String(selectedPracticalId))
              : (currentClass?.mapped_subjects || []).find(m => m.subject === selectedSubject);
            const faculty = sub?.faculty_username || sub?.faculty;
            if (faculty) {
              return <span className="min-w-0 break-words rounded-lg border border-slate-200 bg-slate-100 px-3 py-2 text-sm font-medium text-slate-600">Teacher: {faculty}</span>;
            }
            return null;
          })()}
          </>}

          {attendanceTargetReady ? (
            <span className="min-w-0 break-words rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm font-semibold text-emerald-700 lg:col-span-2 xl:col-span-3 2xl:col-span-4">
              {presentCount} / {lectureRoster.length || availablePeople.length} present (Roster Synced)
            </span>
          ) : attendanceMode !== 'exam' && selectedSubject && !sessionError ? (
            <span className="inline-flex min-w-0 items-center gap-2 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2 text-sm font-medium text-blue-700 lg:col-span-2 xl:col-span-3 2xl:col-span-4">
              <Loader2 size={14} className="animate-spin" /> Preparing attendance session…
            </span>
          ) : (
            <span className="min-w-0 break-words rounded-lg border border-orange-200 bg-orange-50 px-3 py-2 text-sm font-medium text-orange-600 lg:col-span-2 xl:col-span-3 2xl:col-span-4">{attendanceMode === 'exam' ? 'Select an assigned exam room' : 'Select Subject to sync Roster'}</span>
          )}
        </div>
      </div>

      {sessionError && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
          {sessionError}
        </div>
      )}



      <div className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm sm:p-4">
        <div className="mb-3 flex min-w-0 text-sm font-medium">
          {batchItems.some(i => i.status === 'processing' || i.status === 'pending') ? (
            <span className="flex w-full min-w-0 items-center justify-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-center text-amber-600 sm:w-auto sm:justify-start">
              <Loader2 size={16} className="shrink-0 animate-spin" />
              <span>Parsing… {batchItems.filter(i => i.status === 'done').length}/{batchItems.length} parsed</span>
            </span>
          ) : batchItems.length > 0 ? (
            <span className="flex w-full min-w-0 items-center justify-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-center text-emerald-600 sm:w-auto sm:justify-start">
              <Check size={16} className="shrink-0" /> All {batchItems.length} items parsed
            </span>
          ) : (
            <span className="w-full rounded-lg bg-slate-50 px-3 py-2 text-center text-slate-500 sm:w-auto sm:text-left">Status: Idle</span>
          )}
        </div>
        <div className="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap sm:items-center sm:gap-3">
          <label
            title={!scopeSelected ? (attendanceMode === 'exam' ? 'Select an examination room first' : 'Select a class first') : !attendanceTargetReady ? 'Waiting for the attendance session and roster' : isProcessing ? 'Wait for the current images to finish processing' : 'Upload attendance images'}
            className={`inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs transition-colors sm:w-auto sm:px-4 sm:text-sm ${!canUpload ? 'bg-slate-200 text-slate-500 cursor-not-allowed' : 'bg-indigo-600 text-white hover:bg-indigo-700 cursor-pointer'}`}
          >
            <><Upload size={18} /><span>Select Images</span></>
            <input
              type="file"
              accept="image/jpeg,image/png,image/webp,image/heic,image/heif"
              multiple
              className="hidden"
              disabled={!canUpload}
              onChange={(e) => {
                if (e.target.files?.length > 0) addFilesToPending(e.target.files);
                e.target.value = '';
              }}
            />
          </label>
          <button
            onClick={() => { if (canUpload) setShowWebcam(true); }}
            disabled={!canUpload}
            className="inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg bg-slate-100 px-3 py-2 text-xs hover:bg-slate-200 disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto sm:text-sm"
            title="Live Capture"
          >
            <Camera size={16} /> Live
          </button>
          <button
            onClick={saveMappings}
            disabled={faces.length === 0 || isProcessing || isConfirmingSave || isSavingAssignments || isConfirmingMark || isMarkingAll || isEndingSession}
            aria-busy={isConfirmingSave || isSavingAssignments}
            className="inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg bg-emerald-600 px-3 py-2 text-xs text-white hover:bg-emerald-700 disabled:opacity-50 sm:w-auto sm:px-4 sm:text-sm"
          >
            {isConfirmingSave || isSavingAssignments ? (
              <><Loader2 size={18} className="animate-spin" /><span>{isConfirmingSave ? 'Awaiting confirmation…' : 'Saving embeddings…'}</span></>
            ) : (
              <span>Save Assignments</span>
            )}
          </button>

          {canMarkAttendance ? (
            <button
              onClick={markAll}
              disabled={!attendanceTargetReady || faces.length === 0 || isProcessing || isConfirmingMark || isMarkingAll || isConfirmingSave || isSavingAssignments || isEndingSession}
              className="inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg bg-indigo-600 px-3 py-2 text-xs text-white hover:bg-indigo-700 disabled:opacity-50 sm:w-auto sm:px-4 sm:text-sm"
            >
              {isConfirmingMark || isMarkingAll ? (
                <><Loader2 size={18} className="animate-spin" /><span>{isConfirmingMark ? 'Awaiting confirmation…' : 'Marking...'}</span></>
              ) : (
                <span>Mark Attendance</span>
              )}
            </button>
          ) : (
            <div
              className="inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-center text-xs font-medium text-amber-800 sm:w-auto sm:text-sm"
              role="status"
            >
              Review only · Assigned faculty marks attendance
            </div>
          )}
          <button
            onClick={endImageSession}
            disabled={!hasActiveImageSession || isEndingSession || loading || isMarkingAll || isSavingAssignments}
            className="inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-600 hover:bg-red-100 disabled:cursor-not-allowed disabled:opacity-50 sm:w-auto sm:text-sm"
          >
            {isEndingSession && <Loader2 size={15} className="animate-spin" />}
            {isEndingSession ? 'Ending…' : 'End Session'}
          </button>
          {/* Client-Side AI option disabled for now */}
        </div>
      </div>

      {pendingFiles.length > 0 && (
        <section className="rounded-xl border border-indigo-200 bg-white p-3 shadow-sm sm:p-4" aria-label="Selected images waiting to be processed">
          <div className="mb-3 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="min-w-0">
              <h2 className="flex items-center gap-2 font-semibold text-slate-800"><ImageIcon size={18} className="text-indigo-600" />Selected Images ({pendingFiles.length})</h2>
              <p className="mt-0.5 text-xs text-slate-500">Review the images below. Nothing is uploaded until you press Process Images.</p>
            </div>
            <div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto">
              <button type="button" onClick={clearPendingFiles} disabled={loading} className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-lg border border-slate-300 px-3 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50 disabled:opacity-50">
                <Trash2 size={14} /> Clear
              </button>
              <button
                type="button"
                onClick={scanPendingFiles}
                disabled={!scopeSelected || !attendanceTargetReady || isProcessing || loading || isSavingAssignments}
                className="inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-blue-600 px-3 py-2 text-xs font-semibold text-white hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50 sm:px-4 sm:text-sm"
                title="Upload and process the selected images"
              >
                {loading ? <><Loader2 size={16} className="animate-spin" />Uploading…</> : <><Cpu size={16} />Process {pendingFiles.length} Image{pendingFiles.length === 1 ? '' : 's'}</>}
              </button>
            </div>
          </div>
          <div className="grid grid-cols-1 gap-3 min-[360px]:grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 2xl:grid-cols-6">
            {pendingFiles.map((item, index) => (
              <article key={item.id} className="group overflow-hidden rounded-xl border border-slate-200 bg-slate-50">
                <div className="relative aspect-[4/3] bg-slate-100">
                  <div className="absolute inset-0 flex flex-col items-center justify-center gap-1 text-xs text-slate-400"><ImageIcon size={20} /><span>Preview unavailable</span></div>
                  <img src={item.previewUrl} alt={`Selected attendance image ${index + 1}`} className="relative h-full w-full object-cover" onError={event => { event.currentTarget.style.display = 'none'; }} />
                  <span className="absolute bottom-1.5 left-1.5 rounded bg-slate-950/75 px-1.5 py-0.5 text-[10px] font-medium text-white">{index + 1}</span>
                  <button type="button" onClick={() => removePendingFile(item.id)} disabled={loading} aria-label={`Remove ${item.file.name}`} title="Remove image" className="absolute right-1.5 top-1.5 rounded-full bg-slate-950/75 p-1 text-white shadow hover:bg-rose-600 disabled:opacity-50">
                    <X size={14} />
                  </button>
                </div>
                <div className="p-2">
                  <p className="truncate text-xs font-medium text-slate-700" title={item.file.name}>{item.file.name}</p>
                  <p className="mt-0.5 text-[10px] text-slate-500">{(item.file.size / (1024 * 1024)).toFixed(1)} MB · Ready</p>
                </div>
              </article>
            ))}
          </div>
        </section>
      )}

      {batchItems.length > 0 && (
        <div className="min-w-0 space-y-4 sm:space-y-6">
          <div className="flex items-center gap-2">
            <Camera size={18} className="text-slate-500" />
            <h2 className="font-semibold text-slate-800">Uploaded Images ({batchItems.length})</h2>
          </div>
          <div className="grid min-w-0 grid-cols-1 gap-4 xl:grid-cols-2 xl:gap-6">
            {batchItems.map(item => (
              <div key={item.id} className="flex min-w-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
                <div className="flex flex-col gap-2 border-b border-slate-200 bg-white px-3 py-2 sm:flex-row sm:items-center sm:justify-between">
                  <div className="min-w-0">
                    <p className="text-xs font-semibold text-slate-700">Attendance image {item.seq || ''}</p>
                    <p className="text-[10px] text-slate-500">Choose how this upload is displayed</p>
                  </div>
                  <label className="flex w-full min-w-0 items-center gap-2 text-xs text-slate-600 sm:w-auto">
                    <span className="shrink-0 font-medium">Image view</span>
                    <SearchableSelect
                      value={frameViews[item.id] || (item.status === 'done' ? 'annotated' : 'original')}
                      onChange={event => setFrameViews(current => ({ ...current, [item.id]: event.target.value }))}
                      className="min-w-0 flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 sm:flex-none"
                    >
                      <option value="annotated" disabled={item.status !== 'done'}>Detection results</option>
                      <option value="original">Original upload</option>
                    </SearchableSelect>
                  </label>
                </div>
                <div className="relative flex h-52 flex-shrink-0 items-center justify-center overflow-hidden bg-slate-100 min-[420px]:h-64 sm:h-80">
                  <img
                      src={`${API_URL}/class-batch/item-image/${item.id}?type=${(frameViews[item.id] || (item.status === 'done' ? 'annotated' : 'original')) === 'annotated' ? 'annotated' : 'raw'}&v=${faceOverlayRevision(item.mappedFaces)}`}
                      alt={`Attendance upload ${item.seq || ''} — ${(frameViews[item.id] || (item.status === 'done' ? 'annotated' : 'original')) === 'annotated' ? 'detection results' : 'original image'}`}
                      className={`w-full h-full object-contain p-2 ${item.status !== 'done' ? 'opacity-70 blur-[1px]' : ''}`}
                      onError={(e) => {
                        // If annotated fails, try raw
                        if (e.currentTarget.src.includes('type=annotated') && e.currentTarget.dataset.fallback !== 'raw') {
                          e.currentTarget.dataset.fallback = 'raw';
                          e.currentTarget.src = `${API_URL}/class-batch/item-image/${item.id}?type=raw`;
                        }
                      }}
                  />
                  <div className="absolute left-2 right-2 top-2 flex flex-wrap items-start justify-between gap-1.5">
                    {item.status === 'done' && (frameViews[item.id] || 'annotated') === 'annotated' && (
                      <div className="rounded-md border border-white/15 bg-slate-950/80 px-2 py-1 text-[10px] font-medium tracking-[0.02em] text-white backdrop-blur-sm">
                        Analysis · {item.mappedFaces?.length || 0} faces detected
                      </div>
                    )}
                    <div className="ml-auto flex items-center gap-1.5 rounded-md border border-white/15 bg-slate-950/80 px-2 py-1 text-[10px] font-medium tracking-[0.02em] text-white shadow-sm backdrop-blur-sm">
                      <span className={`h-1.5 w-1.5 rounded-full ${item.status === 'done' ? 'bg-emerald-400' :
                        item.status === 'processing' ? 'bg-amber-400' :
                          item.status === 'failed' ? 'bg-rose-400' : 'bg-slate-400'}`} aria-hidden="true" />
                      {item.status === 'done' ? 'Analysis complete' : item.status === 'processing' ? 'Analysing' : item.status === 'failed' ? 'Analysis failed' : 'Waiting'}
                    </div>
                  </div>
                  {item.status === 'done' && (frameViews[item.id] || 'annotated') === 'annotated' && item.mappedFaces?.length > 0 && (
                    <div className="absolute bottom-2 left-2 right-2 hidden flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-white/10 bg-slate-950/80 px-2.5 py-1.5 text-[10px] font-normal text-white backdrop-blur-sm sm:flex">
                      <span className="flex items-center gap-1.5"><i className="h-1.5 w-1.5 rounded-full bg-emerald-400" />Matched automatically</span>
                      <span className="flex items-center gap-1.5"><i className="h-1.5 w-1.5 rounded-full bg-amber-400" />Manual verification required</span>
                      <span className="flex items-center gap-1.5"><i className="h-1.5 w-1.5 rounded-full bg-rose-400" />Image quality issue</span>
                    </div>
                  )}
                </div>
                {item.status === 'done' && (frameViews[item.id] || 'annotated') === 'annotated' && item.mappedFaces?.length > 0 && (
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 bg-slate-950 px-3 py-2 text-[10px] font-normal text-white sm:hidden">
                    <span className="flex items-center gap-1.5"><i className="h-1.5 w-1.5 rounded-full bg-emerald-400" />Matched automatically</span>
                    <span className="flex items-center gap-1.5"><i className="h-1.5 w-1.5 rounded-full bg-amber-400" />Manual verification required</span>
                    <span className="flex items-center gap-1.5"><i className="h-1.5 w-1.5 rounded-full bg-rose-400" />Image quality issue</span>
                  </div>
                )}

                {item.mappedFaces && item.mappedFaces.length > 0 && (
                  <div className="border-t bg-slate-50 p-3 sm:p-4">
                    {(() => {
                      const confirmed = item.mappedFaces.filter(f => f.landmarks_3d && f.landmarks_3d.length > 0);
                      const total = item.mappedFaces.length;
                      // LOW_RAM_MODE intentionally runs without the optional 3D
                      // mesh. In that case all primary-detector faces are valid.
                      const usingDetectorFallback = confirmed.length === 0;
                      const visibleCount = usingDetectorFallback ? total : confirmed.length;
                      const filtered = usingDetectorFallback ? 0 : total - confirmed.length;
                      return (
                        <h3 className="mb-3 flex flex-wrap items-center gap-2 text-sm font-semibold text-slate-700">
                          <Users size={14} />
                          Face verification ({visibleCount})
                          {filtered > 0 && (
                            <span className="text-[10px] font-normal text-slate-400" title={`${filtered} detection(s) removed — no 3D landmark mesh found (likely false positives)`}>
                              · {filtered} low-confidence detections excluded
                            </span>
                          )}
                        </h3>
                      );
                    })()}

                    <div className="mb-3 flex flex-wrap items-center gap-2 rounded-lg border border-slate-200 bg-white p-2">
                      <span className="text-xs text-slate-600">Review confidence reference</span>
                      <input
                        type="number"
                        min={40}
                        max={95}
                        step={1}
                        value={Math.round(simThreshold * 100)}
                        onChange={e => setSimThreshold(Math.max(40, Math.min(95, parseInt(e.target.value || '40', 10))) / 100)}
                        className="w-16 p-1.5 border rounded"
                      />
                      <span className="text-xs text-slate-600">%</span>
                      <span className="basis-full text-[10px] text-slate-500 sm:basis-auto">The strongest unique match is mapped automatically.</span>
                    </div>
                    <div className="grid grid-cols-1 gap-3 min-[360px]:grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-3 2xl:grid-cols-4">
                      {((() => {
                        const withLmk = item.mappedFaces.filter(f => f.landmarks_3d && f.landmarks_3d.length > 0);
                        return withLmk.length > 0 ? withLmk : item.mappedFaces;
                      })()).map(f => {
                        const sharpness = typeof f.sharpness === 'number' ? f.sharpness : null;
                        const isBlurry = sharpness !== null && sharpness < 60;
                        const isMarginal = sharpness !== null && sharpness >= 60 && sharpness < 150;
                        const isExtremePose = typeof f.pose_yaw === 'number' && f.pose_yaw > 0.55;
                        const hasNoMatch = !Array.isArray(f.suggestions) || f.suggestions.length === 0;
                        const needsReview = f.recognition_decision === 'review_required' || f.duplicate_identity_conflict;
                        return (
                        <div key={f.globalIndex} className={`flex min-w-0 flex-col rounded-xl border bg-white p-2 shadow-sm ${needsReview ? 'border-amber-400 bg-amber-50/30' : isExtremePose ? 'border-red-300 bg-red-50/30' : isBlurry ? 'border-orange-300' : hasNoMatch ? 'border-slate-300 opacity-80' : ''}`}>
                          <div className="w-full aspect-square mb-2 bg-slate-100 rounded-lg overflow-hidden border relative group">
                            <img
                              src={(faceViews[f.globalIndex] === 'portrait' && f.thumbs?.portrait) || (faceViews[f.globalIndex] === 'lmk' && f.thumbs?.lmk) || f.thumbs?.face || f.thumb}
                              alt={`face-${f.globalIndex}`}
                              className={`w-full h-full object-cover transition-opacity duration-200 ${isBlurry && faceViews[f.globalIndex] !== 'lmk' ? 'opacity-90' : ''}`}
                            />

                            {/* Quality / Sharpness Badge */}
                            {isBlurry ? (
                              <div className="absolute left-1 top-1 rounded-md border border-orange-300/70 bg-orange-600/85 px-1.5 py-0.5 text-[9px] font-medium tracking-[0.01em] text-white shadow-sm backdrop-blur-sm" title={`Sharpness: ${sharpness} — blurry face, enhance recommended`}>
                                Blurred
                              </div>
                            ) : isMarginal ? (
                              <div className="absolute left-1 top-1 rounded-md border border-amber-300/70 bg-amber-500/85 px-1.5 py-0.5 text-[9px] font-medium tracking-[0.01em] text-white shadow-sm backdrop-blur-sm" title={`Sharpness: ${sharpness} — slightly soft`}>
                                Low sharpness
                              </div>
                            ) : sharpness !== null ? (
                              <div className="absolute left-1 top-1 rounded-md border border-emerald-300/50 bg-emerald-700/75 px-1.5 py-0.5 text-[9px] font-medium tracking-[0.01em] text-white shadow-sm backdrop-blur-sm" title={`Sharpness: ${sharpness} — clear`}>
                                Good quality
                              </div>
                            ) : null}

                            {/* Extreme pose badge */}
                            {isExtremePose && (
                              <div className="absolute left-1 top-7 rounded-md border border-rose-300/70 bg-rose-600/90 px-1.5 py-0.5 text-[9px] font-medium tracking-[0.01em] text-white shadow-sm backdrop-blur-sm" title={`Extreme angle (yaw ${typeof f.pose_yaw === 'number' ? (f.pose_yaw * 100).toFixed(0) : '?'}%) — identification unreliable`}>
                                Side angle
                              </div>
                            )}

                            {needsReview && (
                              <div className="absolute bottom-1 left-1 rounded-md border border-amber-300/70 bg-amber-600/85 px-1.5 py-0.5 text-[9px] font-medium tracking-[0.01em] text-white shadow-sm backdrop-blur-sm" title={f.duplicate_identity_conflict ? 'Another face in this image has the same predicted identity' : 'The top candidates are too close for automatic attendance'}>
                                Verify identity
                              </div>
                            )}

                            {/* Enhance button — only for blurry/soft faces that have an assignment */}
                            {assign[f.globalIndex] && (isBlurry || isMarginal) && (
                              <button
                                onClick={() => handleRegenerate(f)}
                                disabled={regenerating[f.globalIndex]}
                                className={`absolute bottom-1 right-1 ${isBlurry ? 'bg-orange-500/90 hover:bg-orange-600' : 'bg-amber-500/90 hover:bg-amber-600'} text-white p-1.5 rounded-lg shadow-lg backdrop-blur transition-all transform hover:scale-105 disabled:opacity-50`}
                                title={isBlurry ? 'Enhance blurry face using reference photo' : 'Sharpen soft face using reference photo'}
                              >
                                {regenerating[f.globalIndex] ? <Loader2 size={14} className="animate-spin" /> : <Wand2 size={14} />}
                              </button>
                            )}
                          </div>
                          {(f.thumbs?.portrait || f.thumbs?.lmk) && (
                            <label className="mb-2 flex min-w-0 items-center gap-2 text-[10px] font-medium text-slate-500">
                              <span className="shrink-0">Crop view</span>
                              <SearchableSelect
                                value={faceViews[f.globalIndex] || 'face'}
                                onChange={event => setFaceViews(current => ({ ...current, [f.globalIndex]: event.target.value }))}
                                className="min-w-0 flex-1 rounded border border-slate-200 bg-slate-50 px-1.5 py-1 text-[10px] font-semibold text-slate-700"
                                aria-label={`Image view for detected face ${f.globalIndex + 1}`}
                              >
                                <option value="face">Face crop</option>
                                {f.thumbs?.portrait && <option value="portrait">Context view</option>}
                                {f.thumbs?.lmk && <option value="lmk">Landmark view</option>}
                              </SearchableSelect>
                            </label>
                          )}
                          {assign[f.globalIndex] ? (
                            <div className="mb-2 flex min-w-0 flex-wrap gap-1">
                              <span className="max-w-full truncate rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white">
                                {(() => {
                                  const p = availablePeople.find(person => String(person.id) === String(assign[f.globalIndex]));
                                  return p ? `${p.name} (#${p.display_id})` : 'Assigned';
                                })()}
                              </span>
                              <span className={`rounded px-1.5 py-0.5 text-[9px] ${assignmentSources[f.globalIndex] === 'auto_match' ? 'bg-blue-100 text-blue-700' : 'bg-violet-100 text-violet-700'}`}>
                                {assignmentSources[f.globalIndex] === 'auto_match' ? 'Automatic match' : 'Manually assigned'}
                              </span>
                            </div>
                          ) : null}
                          <SearchableSelect
                            className="w-full p-1.5 border rounded-md bg-slate-50 text-xs mb-2"
                            value={assign[f.globalIndex] || ''}
                            onChange={(e) => {
                              const selected = e.target.value;
                              const top = Array.isArray(f.suggestions) && f.suggestions.length ? f.suggestions[0] : null;
                              setAssign(prev => ({ ...prev, [f.globalIndex]: selected }));
                              setLearningOutcomes(current => {
                                const next = { ...current };
                                delete next[`${f.itemId}:${f.faceIndex}`];
                                return next;
                              });
                              setAssignmentSources(prev => ({
                                ...prev,
                                [f.globalIndex]: !selected
                                  ? 'manual_clear'
                                  : String(top?.person_id) === String(selected)
                                    ? 'manual_confirm'
                                    : 'manual_correction'
                              }));
                            }}
                          >
                            <option value="">Select student…</option>
                            {availablePeople.map(p => (
                              <option key={p.id} value={p.id}>{p.name} (#{p.display_id})</option>
                            ))}
                          </SearchableSelect>
                          {(() => {
                            const outcome = learningOutcomes[`${f.itemId}:${f.faceIndex}`];
                            if (!outcome) return null;
                            const learned = outcome.status === 'learned';
                            const alreadyLearned = outcome.status === 'already_learned';
                            return (
                              <div
                                role="status"
                                title={outcome.reason}
                                className={`mb-2 rounded-md border px-2 py-1.5 text-[10px] leading-snug ${
                                  learned
                                    ? 'border-emerald-300 bg-emerald-50 text-emerald-800'
                                    : alreadyLearned
                                      ? 'border-blue-300 bg-blue-50 text-blue-800'
                                      : 'border-amber-300 bg-amber-50 text-amber-900'
                                }`}
                              >
                                <span className="font-semibold">
                                  {learned
                                    ? 'Face learning completed'
                                    : alreadyLearned
                                      ? 'Already learned'
                                      : 'Attendance saved · not used for learning'}
                                </span>
                                <span className="mt-0.5 block">{outcome.reason}</span>
                              </div>
                            );
                          })()}
                          <div className="break-words text-[10px] text-slate-500">
                            Best candidate: {Array.isArray(f.suggestions) && f.suggestions.length
                              ? (
                                <>
                                  <span className={`font-semibold ${f.suggestions[0].is_ambiguous ? 'text-amber-600' : 'text-slate-700'}`}>
                                    {f.suggestions[0].name}
                                  </span>
                                  {" "}
                                  {(f.suggestions[0].similarity * 100).toFixed(1)}%
                                  {f.suggestions[0].similarity < AUTO_MAP_MIN_SIMILARITY && (
                                    <span className="ml-1 rounded-md border border-slate-300 bg-slate-100 px-1.5 py-0.5 text-[9px] font-medium text-slate-700" title="Candidates below 60% are suggestions only and are not automatically assigned.">
                                      Below 60% · review only
                                    </span>
                                  )}
                                  {typeof f.suggestions[0].score_margin === 'number' && (
                                    <span className="ml-1 text-slate-400" title="Difference between the best and second-best candidates">
                                      Δ{(f.suggestions[0].score_margin * 100).toFixed(1)}
                                    </span>
                                  )}
                                  {f.suggestions[0].is_ambiguous && (
                                    <span className="ml-1 rounded-md border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-[9px] font-medium text-amber-700" title="Another candidate has a close score; the strongest unique identity is still used when it passes the threshold.">
                                      Close alternative
                                    </span>
                                  )}
                                  {f.suggestions[0].perfect_scope === false && (
                                    <span className="ml-1 text-[9px] px-1 bg-amber-100 text-amber-700 border border-amber-200 rounded font-medium" title="Matched from a different class/batch">
                                      Outside selected class
                                    </span>
                                  )}
                                </>
                              )
                              : (typeof f.pose_yaw === 'number' && f.pose_yaw > 0.55)
                                ? <span className="text-red-500 font-semibold" title={`Extreme pose angle (yaw ${(f.pose_yaw * 100).toFixed(0)}%) — match confidence too low`}>Extreme angle, no match</span>
                                : (typeof f.sharpness === 'number' && f.sharpness < 15)
                                  ? <span className="text-orange-500 font-semibold" title="Face too blurry for reliable identification">Too blurry, no confident match</span>
                                  : <span className="text-slate-400 italic">No confident match</span>}
                          </div>
                        </div>
                      ); })}
                    </div>
                  </div>
                )}
                {item.status === 'done' && (!item.mappedFaces || item.mappedFaces.length === 0) && (
                  <div className="p-3 text-center text-sm text-slate-500 bg-slate-50 border-t">
                    No faces detected in this image.
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {showWebcam && (
        <div className="fixed inset-0 z-50 flex flex-col bg-black">
          {/* Top bar */}
          <div className="absolute left-0 right-0 top-0 z-10 flex items-center justify-between gap-2 bg-black/70 px-3 py-3 sm:px-4" style={{ paddingTop: 'max(0.75rem, env(safe-area-inset-top))' }}>
            <button
              onClick={() => { setShowWebcam(false); setZoomLevel(1); }}
              className="text-white text-sm font-medium bg-white/20 px-3 py-1.5 rounded-full"
            >
              Cancel
            </button>
            <span className="min-w-0 truncate text-sm font-bold tracking-wide text-white sm:text-base">
              {zoomLevel > 1 ? `${zoomLevel.toFixed(1)}×` : 'Pinch to zoom'}
            </span>
            {zoomLevel > 1 && (
              <button
                onClick={() => setZoomLevel(1)}
                className="text-white text-sm bg-white/20 px-3 py-1.5 rounded-full"
              >
                Reset
              </button>
            )}
            {zoomLevel <= 1 && <div className="w-16" />}
          </div>

          {/* Camera view with pinch zoom */}
          <div
            className="flex-1 overflow-hidden flex items-center justify-center bg-black"
            onTouchStart={handlePinchStart}
            onTouchMove={handlePinchMove}
            onTouchEnd={handlePinchEnd}
            style={{ touchAction: 'none' }}
          >
            <Webcam
              audio={false}
              ref={webcamRef}
              screenshotFormat="image/jpeg"
              videoConstraints={{ facingMode: 'environment', width: { ideal: 1920 }, height: { ideal: 1080 } }}
              style={{
                width: '100%',
                height: '100%',
                objectFit: 'cover',
                transform: `scale(${zoomLevel})`,
                transformOrigin: 'center center',
                transition: pinchStartDist.current ? 'none' : 'transform 0.1s ease-out',
              }}
            />
          </div>

          {/* Zoom slider + capture button */}
          <div className="absolute bottom-0 left-0 right-0 flex flex-col items-center gap-4 bg-black/60 px-4 pb-8 pt-4 sm:px-6" style={{ paddingBottom: 'max(2rem, env(safe-area-inset-bottom))' }}>
            <input
              type="range"
              min="1"
              max="4"
              step="0.1"
              value={zoomLevel}
              onChange={e => setZoomLevel(parseFloat(e.target.value))}
              className="w-48 accent-white"
            />
            <button
              onClick={captureAndUpload}
              disabled={loading}
              className="w-16 h-16 rounded-full bg-white border-4 border-white/50 flex items-center justify-center shadow-xl active:scale-95 transition-transform disabled:opacity-50"
            >
              <Camera size={28} className="text-black" />
            </button>
          </div>
        </div>
      )}
    </div>
  );
};

export default BulkImageAttendance;
