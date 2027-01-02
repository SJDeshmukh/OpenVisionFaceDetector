import SearchableSelect from "../components/SearchableSelect";
import HostelBranchPromotionPanel from "../components/HostelBranchPromotionPanel";
import TuitionPromotionPanel from "../components/TuitionPromotionPanel";
import InternationalPhoneInput, { isValidInternationalPhone, toInternationalPhone } from '../components/InternationalPhoneInput';
import { useState, useEffect, useMemo, useCallback, useRef } from 'react';
import { createPortal } from 'react-dom';
import axios from 'axios';
import { useAuth } from '../context/AuthContext';
import { useUploadBeforeUnload } from '../hooks/useUploadSessionGuard';
import {
  MoreVertical,
  Search,
  Plus,
  Filter,
  Download,
  Trash2,
  Edit2,
  Shield,
  Upload,
  X,
  User,
  Camera,
  ChevronLeft,
  BookOpen,
  Check,
  Hash,
  Type,
  HelpCircle,
  GraduationCap,
  LogOut,
  Home,
  AlertOctagon,
  CheckCircle2,
  Calendar,
  Eye,
  GitBranch
} from 'lucide-react';
import { useSocket } from '../context/SocketContext';
import { API_URL, BASE_URL } from '../config';
import { motion, AnimatePresence } from 'framer-motion';
import { getBusinessTerminology, localizeBusinessLabel, usesStudentRecords, isHostelVertical, isTuitionVertical, isClassroomVertical } from '../lib/businessTerminology';
import { confirmDialog } from '../lib/dialogService';

const Toast = ({ message, type, onClose }) => (
  <motion.div
    initial={{ opacity: 0, y: 50, scale: 0.9 }}
    animate={{ opacity: 1, y: 0, scale: 1 }}
    exit={{ opacity: 0, scale: 0.9, transition: { duration: 0.2 } }}
    className={`fixed bottom-6 right-6 z-[9999] flex items-center gap-3 px-5 py-3 rounded-xl shadow-2xl border ${
      type === 'success'
        ? 'bg-emerald-50 border-emerald-100 text-emerald-800'
        : 'bg-rose-50 border-rose-100 text-rose-800'
    }`}
  >
    <div className={`w-2 h-2 rounded-full ${type === 'success' ? 'bg-emerald-500' : 'bg-rose-500'} animate-pulse`} />
    <span className="font-medium text-sm">{message}</span>
    <button onClick={onClose} className="ml-2 hover:bg-black/5 p-1 rounded-md transition-colors">
      <X size={14} className="opacity-60" />
    </button>
  </motion.div>
);

const emptyPersonForm = (fields = []) => {
  const values = {
    id: null,
    name: '',
    phone: '',
    photo: null,
    photoPreview: null,
    templates: '',
    class_id: '',
  };
  fields.forEach((field) => {
    const key = field?.key || field?.field;
    if (key) values[key] = field?.type === 'multiselect' ? [] : '';
  });
  return values;
};

const normalizeToken = (value) => String(value || '').trim()
  .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
  .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
  .toLowerCase()
  .replace(/[^a-z0-9]+/g, '_')
  .replace(/^_+|_+$/g, '');
const normalizedFieldKey = (field) => String(field?.key || field?.field || '').trim();
const normalizedFieldIdentity = (field) => normalizeToken(normalizedFieldKey(field));
const NAME_FIELD_IDENTITIES = new Set([
  'name',
  'full_name',
  'student_name',
  'name_of_student',
  'resident_name',
  'name_of_resident',
  'employee_name',
  'name_of_employee',
  'person_name',
  'name_of_person',
]);
const isNameField = (field) => Boolean(field?.is_name)
  || NAME_FIELD_IDENTITIES.has(normalizedFieldIdentity(field))
  || NAME_FIELD_IDENTITIES.has(normalizeToken(field?.label));
const isPhoneField = (field) => field?.is_phone || ['phone', 'mobile', 'mobile_number', 'phone_number', 'contact_number'].includes(normalizedFieldIdentity(field));
const isContactPhoneField = field => {
  const identity = normalizedFieldIdentity(field);
  return isPhoneField(field) || /(^|_)(phone|mobile|whatsapp|contact_number)$/.test(identity);
};
const isClassField = (field) => ['class', 'class_id', 'class_section'].includes(normalizedFieldIdentity(field));
const isBranchField = (field) => ['branch', 'stream', 'course'].includes(normalizedFieldIdentity(field));
const isAcademicYearField = (field) => ['academic_year', 'year', 'class_year', 'year_of_study', 'study_year'].includes(normalizedFieldIdentity(field));
const editableSpreadsheetFieldTypes = [
  { value: 'text', label: 'Text' },
  { value: 'number', label: 'Numerical' },
  { value: 'select', label: 'Dropdown' },
];
const normalizedRegistrationFieldType = (value) => {
  const normalized = String(value || 'text').trim().toLowerCase();
  return normalized === 'dropdown' ? 'select' : normalized;
};
const registrationFieldTypeLabel = (value) => {
  const normalized = normalizedRegistrationFieldType(value);
  if (normalized === 'number') return 'Numerical';
  if (normalized === 'select') return 'Dropdown';
  if (normalized === 'class_select') return 'Class selector';
  if (normalized === 'multiselect') return 'Multi-select';
  return normalized.charAt(0).toUpperCase() + normalized.slice(1);
};
const peopleCachePayload = (people) => people.map((person) => {
  const cached = { ...person };
  delete cached.templates;
  delete cached.face_image;
  return cached;
});

const lifecycleStatusFor = (person) => {
  const studentStatus = String(person?.student_status || 'active').trim().toLowerCase();
  const hostelStatus = String(person?.hostel_status || '').trim().toLowerCase();

  // Academic lifecycle states take precedence. Completing a program or leaving college
  // also ends hostel residency, but those people still belong in their more
  // specific archive tab rather than being counted as "Left Hostel".
  if (['graduated', 'left_college', 'suspended'].includes(studentStatus)) {
    return studentStatus;
  }
  if (studentStatus === 'left_hostel' || hostelStatus === 'left_hostel') {
    return 'left_hostel';
  }
  return 'active';
};

const runWithTransactionRetry = async (operation, maxAttempts = 3) => {
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      return await operation();
    } catch (error) {
      // Retry only when the server explicitly confirms that its transaction
      // was rolled back. A generic network failure has an unknown outcome and
      // must not be replayed automatically for a destructive request.
      const retryable = error.response?.status === 503 && error.response?.data?.retryable === true;
      if (!retryable || attempt === maxAttempts) throw error;

      const retryAfterSeconds = Number(error.response?.headers?.['retry-after']);
      const delayMs = Number.isFinite(retryAfterSeconds) && retryAfterSeconds > 0
        ? Math.min(retryAfterSeconds * 1000, 3000)
        : Math.min(250 * (2 ** (attempt - 1)), 2000);
      await new Promise((resolve) => setTimeout(resolve, delayMs));
    }
  }
  throw new Error('Transaction retry attempts exhausted');
};

const deletePersonWithRetry = (personId) => runWithTransactionRetry(
  () => axios.delete(`${API_URL}/sync/delete/id/${personId}`)
);

const personImageSource = (person) => {
  if (person.image_url) return person.image_url;
  if (!person.face_image) return null;
  if (person.face_image.startsWith('http') || person.face_image.startsWith('data:')) {
    return person.face_image;
  }
  return `data:image/jpeg;base64,${person.face_image}`;
};

const PersonAvatar = ({ person, large = false }) => {
  const source = personImageSource(person);
  const [failedAttempts, setFailedAttempts] = useState(0);
  useEffect(() => setFailedAttempts(0), [source]);
  const separator = source?.includes('?') ? '&' : '?';
  const renderedSource = failedAttempts === 1
    ? `${source}${separator}image_retry=1`
    : source;

  if (!source || failedAttempts > 1) {
    return (
      <div className={`${large ? 'h-16 w-16 rounded-2xl text-xl' : 'h-10 w-10 rounded-xl text-sm mr-3'} shrink-0 bg-slate-100 flex items-center justify-center text-slate-400 font-bold border border-slate-200`}>
        {person.name?.charAt(0)}
      </div>
    );
  }

  return (
    <img
      src={renderedSource}
      alt={person.name}
      loading="lazy"
      decoding="async"
      onError={() => setFailedAttempts((attempts) => attempts + 1)}
      className={`${large ? 'h-16 w-16 rounded-2xl' : 'h-10 w-10 rounded-xl mr-3'} shrink-0 object-cover border border-slate-200 shadow-sm`}
    />
  );
};

const People = () => {
  const { user } = useAuth();
  const terminology = useMemo(() => getBusinessTerminology(user?.vertical), [user?.vertical]);
  const schoolFlow = usesStudentRecords(user?.vertical);
  const isHostel = useMemo(() => isHostelVertical(user?.vertical), [user?.vertical]);
  const isTuition = useMemo(() => isTuitionVertical(user?.vertical), [user?.vertical]);
  const supportsBranchYearFlow = isHostel || isTuition;
  const academicImportEnabled = terminology.academic || (isHostel && user?.features?.includes('academic_management'));
  const requiresClassroomAllocation = useMemo(() => isClassroomVertical(user?.vertical), [user?.vertical]);
  const personLabel = terminology.person;
  const peopleLabel = terminology.people;
  const groupLabel = terminology.group;
  const groupsLabel = terminology.groups;
  const staffLabel = terminology.staff;
  const staffPluralLabel = terminology.staffPlural;
  const canManageRegistrationFields = ['super_admin', 'vendor_admin', 'admin', 'owner'].includes(user?.role);
  const peopleCacheKey = `people_cache_${user?.vendor_id}_${schoolFlow ? 'student' : 'people'}_${user?.role || 'anonymous'}_${user?.username || ''}`;
  const [users, setUsers] = useState([]);
  const [searchTerm, setSearchTerm] = useState('');
  const [shifts, setShifts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [isEditing, setIsEditing] = useState(false);
  const [formData, setFormData] = useState(() => emptyPersonForm());
  const [faceChanged, setFaceChanged] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [vendorConfig, setVendorConfig] = useState([]);
  const [vendorDepartments, setVendorDepartments] = useState([]);
  const [vendorClasses, setVendorClasses] = useState([]);
  const [bulkAttendanceFields, setBulkAttendanceFields] = useState([]);
  const [isFieldManagerOpen, setIsFieldManagerOpen] = useState(false);
  const [editableRegistrationFields, setEditableRegistrationFields] = useState([]);
  const [fieldManagerSaving, setFieldManagerSaving] = useState(false);
  const [fieldManagerError, setFieldManagerError] = useState('');
  const [isBulkImportModalOpen, setIsBulkImportModalOpen] = useState(false);
  const [bulkImportProgress, setBulkImportProgress] = useState(null);
  const [bulkImportError, setBulkImportError] = useState(null);
  const [bulkMappingRequest, setBulkMappingRequest] = useState(null);
  const [isFacultyUploadModalOpen, setIsFacultyUploadModalOpen] = useState(false);
  const [facultyUploadProgress, setFacultyUploadProgress] = useState(null);
  const [facultyUploadResult, setFacultyUploadResult] = useState(null);
  const [facultyUploadError, setFacultyUploadError] = useState(null);

  const [bulkImportPhase, setBulkImportPhase] = useState('cards'); // 'cards' | 'upload'
  const [selectedBulkClass, setSelectedBulkClass] = useState(null);

  const [activeTab, setActiveTab] = useState('people'); // 'people' | 'faculty'
  const [facultyLogins, setFacultyLogins] = useState([]);
  const [facultyLoading, setFacultyLoading] = useState(false);

  // Faculty Edit State
  const [isFacultyEditModalOpen, setIsFacultyEditModalOpen] = useState(false);
  const [selectedFaculty, setSelectedFaculty] = useState(null);
  const [facultyFormData, setFacultyFormData] = useState({
    name: '',
    email: '',
    phone: '',
    designation: ''
  });

  // Add Faculty (single) State
  const [isAddFacultyModalOpen, setIsAddFacultyModalOpen] = useState(false);
  const [addFacultyFormData, setAddFacultyFormData] = useState({
    name: '', email: '', phone: '', designation: ''
  });

  // Toast State
  const [toasts, setToasts] = useState([]);
  const addToast = (message, type = 'success') => {
    const id = Math.random().toString(36).substr(2, 9);
    setToasts(prev => [...prev, { id, message, type }]);
    setTimeout(() => setToasts(prev => prev.filter(t => t.id !== id)), 3000);
  };

  // Student Lifecycle States
  const [statusFilter, setStatusFilter] = useState('all');
  const [selectedDeptFilter, setSelectedDeptFilter] = useState('all');
  const [selectedGroupFilter, setSelectedGroupFilter] = useState('all');
  const [faceFilter, setFaceFilter] = useState('all'); // 'all' | 'registered' | 'missing'
  const [parentFilter, setParentFilter] = useState('all'); // 'all' | 'linked' | 'missing'
  const [activeMenuPersonId, setActiveMenuPersonId] = useState(null);
  const [menuOpenUpward, setMenuOpenUpward] = useState(false);

  // Multi-select & Bulk Status States
  const [selectedPersonIds, setSelectedPersonIds] = useState([]);
  const [isBulkStatusModalOpen, setIsBulkStatusModalOpen] = useState(false);
  const [bulkStatusData, setBulkStatusData] = useState({
    status: 'graduated',
    effective_date: new Date().toISOString().split('T')[0],
    reason: ''
  });
  const [bulkStatusSubmitting, setBulkStatusSubmitting] = useState(false);
  const [bulkDeleteSubmitting, setBulkDeleteSubmitting] = useState(false);

  // TapInX (Hostel) Branch-Wise & Year-Wise Management States
  const [configuredBranches, setConfiguredBranches] = useState([]);
  const [isBranchPromoModalOpen, setIsBranchPromoModalOpen] = useState(false);
  const [bulkImportBranch, setBulkImportBranch] = useState('');
  const [bulkImportYear, setBulkImportYear] = useState('');
  const [selectedYearFilter, setSelectedYearFilter] = useState('all');
  const [isBulkBranchYearModalOpen, setIsBulkBranchYearModalOpen] = useState(false);
  const [bulkBranchYearForm, setBulkBranchYearForm] = useState({ branch: '', academic_year: '' });
  const [bulkBranchYearSubmitting, setBulkBranchYearSubmitting] = useState(false);
  useUploadBeforeUnload(submitting || bulkStatusSubmitting || bulkDeleteSubmitting || bulkBranchYearSubmitting);

  // Column-level and Batch Filters
  const [selectedBatchFilter, setSelectedBatchFilter] = useState('all');
  const [columnFilters, setColumnFilters] = useState({});
  const [activeHeaderFilterCol, setActiveHeaderFilterCol] = useState(null);
  const [headerFilterPosition, setHeaderFilterPosition] = useState(null);
  const headerFilterAnchorRef = useRef(null);
  const [currentPage, setCurrentPage] = useState(1);

  const updateHeaderFilterPosition = useCallback(() => {
    const anchor = headerFilterAnchorRef.current;
    if (!anchor?.isConnected) {
      setHeaderFilterPosition(null);
      return;
    }

    const rect = anchor.getBoundingClientRect();
    const viewportPadding = 12;
    const popupWidth = 224;
    const popupHeight = 142;
    const gap = 8;
    const alignRight = anchor.dataset.filterAlign === 'right';
    const preferredLeft = alignRight ? rect.right - popupWidth : rect.left;
    const left = Math.min(
      Math.max(viewportPadding, preferredLeft),
      Math.max(viewportPadding, window.innerWidth - popupWidth - viewportPadding),
    );
    const hasRoomBelow = rect.bottom + gap + popupHeight <= window.innerHeight - viewportPadding;
    const top = hasRoomBelow
      ? rect.bottom + gap
      : Math.max(viewportPadding, rect.top - gap - popupHeight);

    setHeaderFilterPosition({ top, left });
  }, []);

  useEffect(() => {
    if (!activeHeaderFilterCol) {
      headerFilterAnchorRef.current = null;
      setHeaderFilterPosition(null);
      return undefined;
    }

    updateHeaderFilterPosition();
    const handleViewportChange = () => updateHeaderFilterPosition();
    window.addEventListener('resize', handleViewportChange);
    window.addEventListener('scroll', handleViewportChange, true);
    return () => {
      window.removeEventListener('resize', handleViewportChange);
      window.removeEventListener('scroll', handleViewportChange, true);
    };
  }, [activeHeaderFilterCol, updateHeaderFilterPosition]);

  // Status Modal State
  const [isStatusModalOpen, setIsStatusModalOpen] = useState(false);
  const [statusModalTarget, setStatusModalTarget] = useState(null);
  const [statusModalData, setStatusModalData] = useState({
    status: 'active',
    effective_date: new Date().toISOString().split('T')[0],
    reason: ''
  });
  const [statusSubmitting, setStatusSubmitting] = useState(false);

  // Profile Modal State
  const [isProfileModalOpen, setIsProfileModalOpen] = useState(false);
  const [profileTarget, setProfileTarget] = useState(null);
  const [profileData, setProfileData] = useState(null);
  const [profileLoading, setProfileLoading] = useState(false);
  const [parentLanguageSaving, setParentLanguageSaving] = useState(null);

  useEffect(() => {
    const handleCloseMenu = () => {
      setActiveMenuPersonId(null);
      setActiveHeaderFilterCol(null);
    };
    window.addEventListener('click', handleCloseMenu);
    return () => window.removeEventListener('click', handleCloseMenu);
  }, []);

  const handleOpenStatusModal = (person, targetStatus) => {
    setStatusModalTarget(person);
    setStatusModalData({
      status: targetStatus,
      effective_date: new Date().toISOString().split('T')[0],
      reason: ''
    });
    setIsStatusModalOpen(true);
  };

  const handleOpenBulkStatusModal = (targetStatus) => {
    setBulkStatusData({
      status: targetStatus,
      effective_date: new Date().toISOString().split('T')[0],
      reason: targetStatus === 'graduated' ? 'Program Completed' : ''
    });
    setIsBulkStatusModalOpen(true);
  };

  const handleBulkStatusSubmit = async (e) => {
    e.preventDefault();
    if (selectedPersonIds.length === 0) return;
    setBulkStatusSubmitting(true);
    try {
      const res = await runWithTransactionRetry(() => axios.post(`${API_URL}/persons/bulk-status`, {
          person_ids: selectedPersonIds,
          status: bulkStatusData.status,
          effective_date: bulkStatusData.effective_date,
          reason: bulkStatusData.reason
        }));
      addToast(`Successfully updated status for ${res.data.updated_count || selectedPersonIds.length} ${peopleLabel.toLowerCase()}`, 'success');
      setIsBulkStatusModalOpen(false);

      updateUsersAndCache(prev => prev.map(u => {
        if (selectedPersonIds.includes(u.id)) {
          return {
            ...u,
            student_status: res.data.student_status,
            hostel_status: res.data.hostel_status,
            login_enabled: res.data.login_enabled ? 1 : 0,
            exit_date: res.data.exit_date,
            exit_reason: res.data.exit_reason,
            status_updated_at: res.data.status_updated_at,
            status_updated_by: res.data.status_updated_by
          };
        }
        return u;
      }));
      setSelectedPersonIds([]);
    } catch (err) {
      console.error('Failed to update bulk status:', err);
      addToast(err.response?.data?.error || 'Failed to update student lifecycle status in bulk', 'error');
    } finally {
      setBulkStatusSubmitting(false);
    }
  };

  const handleStatusSubmit = async (e) => {
    e.preventDefault();
    if (!statusModalTarget) return;
    setStatusSubmitting(true);
    try {
      const res = await runWithTransactionRetry(
        () => axios.put(`${API_URL}/persons/${statusModalTarget.id}/status`, statusModalData)
      );
      addToast('Student status updated successfully', 'success');
      setIsStatusModalOpen(false);

      updateUsersAndCache(prev => prev.map(u => {
        if (u.id === statusModalTarget.id) {
          return {
            ...u,
            student_status: res.data.student_status,
            hostel_status: res.data.hostel_status,
            login_enabled: res.data.login_enabled,
            exit_date: res.data.exit_date,
            exit_reason: res.data.exit_reason,
            status_updated_at: res.data.status_updated_at,
            status_updated_by: res.data.status_updated_by
          };
        }
        return u;
      }));
    } catch (err) {
      addToast(err.response?.data?.error || err.message || 'Failed to update status', 'error');
    } finally {
      setStatusSubmitting(false);
    }
  };

  const resolvePersonParents = (profile, target) => {
    // 1. If profile has linked parents from server, return them
    if (profile?.parents && Array.isArray(profile.parents) && profile.parents.length > 0) {
      return profile.parents;
    }

    // 2. Otherwise extract parent name/phone from custom_data
    const cd = profile?.custom_data || target?.custom_data || {};
    let parentPhone = '';
    let parentName = '';
    let parentEmail = '';

    for (const [k, v] of Object.entries(cd)) {
      if (!v) continue;
      const val = String(v).trim();
      const normKey = String(k).toLowerCase().replace(/[^a-z0-9]/g, '_');

      if (!parentPhone && (normKey.includes('parent') || normKey.includes('guardian') || normKey.includes('father') || normKey.includes('mother') || normKey.includes('emergency')) &&
          (normKey.includes('phone') || normKey.includes('mobile') || normKey.includes('number') || normKey.includes('contact') || normKey.includes('no') || normKey.includes('whatsapp') || normKey.includes('cell'))) {
        if (/\d{7,}/.test(val)) parentPhone = val;
      }

      if (!parentName && (normKey.includes('parent') || normKey.includes('guardian') || normKey.includes('father') || normKey.includes('mother')) &&
          (normKey.includes('name') || normKey === 'parent' || normKey === 'guardian' || normKey === 'parents')) {
        if (!/^[\d\s+-]+$/.test(val)) parentName = val;
      }

      if (!parentEmail && (normKey.includes('parent') || normKey.includes('guardian')) && normKey.includes('email')) {
        if (val.includes('@')) parentEmail = val;
      }
    }

    // 3. Fallback: check dynamic registration columns
    if (!parentPhone || !parentName) {
      (registrationColumns || []).forEach(col => {
        const val = getCellValue(profile || target, col.field);
        if (!val || val === '-') return;
        const norm = String(col.label || col.field).toLowerCase();
        if (!parentPhone && (norm.includes('parent') || norm.includes('guardian') || norm.includes('emergency')) && (norm.includes('phone') || norm.includes('mobile') || norm.includes('contact') || norm.includes('number') || norm.includes('no'))) {
          if (/\d{7,}/.test(val)) parentPhone = val;
        }
        if (!parentName && (norm.includes('parent') || norm.includes('guardian')) && norm.includes('name')) {
          parentName = val;
        }
      });
    }

    if (parentPhone || parentName || parentEmail) {
      return [{
        id: null,
        username: parentName || 'Parent / Guardian',
        contact_phone: parentPhone || '',
        contact_email: parentEmail || '',
        status: 'pending_login'
      }];
    }

    return [];
  };

  const handleViewProfile = async (person) => {
    setProfileTarget(person);
    setProfileData(null);
    setIsProfileModalOpen(true);
    setProfileLoading(true);
    try {
      const res = await axios.get(`${API_URL}/persons/${person.id}/profile`);
      setProfileData(res.data.person);
    } catch (err) {
      addToast('Failed to load profile details', 'error');
    } finally {
      setProfileLoading(false);
    }
  };

  const handleParentLanguageChange = async (parentId, preferredLanguage) => {
    if (!profileTarget?.id || !parentId) return;
    setParentLanguageSaving(parentId);
    try {
      const response = await axios.put(
        `${API_URL}/persons/${profileTarget.id}/parents/${parentId}/language`,
        { preferred_language: preferredLanguage },
      );
      setProfileData((current) => ({
        ...current,
        parents: (current?.parents || []).map((parent) => (
          parent.id === parentId
            ? { ...parent, preferred_language: response.data.preferred_language }
            : parent
        )),
      }));
      addToast('Parent notification language updated', 'success');
    } catch (err) {
      addToast(err.response?.data?.error || 'Could not update the parent notification language', 'error');
    } finally {
      setParentLanguageSaving(null);
    }
  };

  const statusCounts = useMemo(() => {
    if (!isHostel) return { all: users.length, active: users.length, graduated: 0, left_college: 0, left_hostel: 0, suspended: 0 };
    const counts = { all: users.length, active: 0, graduated: 0, left_college: 0, left_hostel: 0, suspended: 0 };
    users.forEach(u => {
      counts[lifecycleStatusFor(u)]++;
    });
    return counts;
  }, [users, isHostel]);

  const StatusBadge = ({ person }) => {
    const status = lifecycleStatusFor(person);

    switch (status) {
      case 'graduated':
        return (
          <div>
            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-indigo-50 text-indigo-700 border border-indigo-200">
              <GraduationCap size={12} />
              Program Completed
            </span>
            {person.exit_date && <div className="text-[10px] text-slate-400 mt-0.5 font-medium">Eff: {person.exit_date}</div>}
          </div>
        );
      case 'left_college':
        return (
          <div>
            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-orange-50 text-orange-700 border border-orange-200">
              <LogOut size={12} />
              Left College
            </span>
            {person.exit_date && <div className="text-[10px] text-slate-400 mt-0.5 font-medium">Eff: {person.exit_date}</div>}
          </div>
        );
      case 'left_hostel':
        return (
          <div>
            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-amber-50 text-amber-700 border border-amber-200">
              <Home size={12} />
              Left Hostel
            </span>
            {person.exit_date && <div className="text-[10px] text-slate-400 mt-0.5 font-medium">Eff: {person.exit_date}</div>}
          </div>
        );
      case 'suspended':
        return (
          <div>
            <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-rose-50 text-rose-700 border border-rose-200">
              <AlertOctagon size={12} />
              Suspended
            </span>
            {person.exit_date && <div className="text-[10px] text-slate-400 mt-0.5 font-medium">Eff: {person.exit_date}</div>}
          </div>
        );
      case 'active':
      default:
        return (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
            Active
          </span>
        );
    }
  };

  // Class Selection View State
  const [selectedClassForView, setSelectedClassForView] = useState(null);
  const isBulkAttendanceEnabled = user?.features?.includes('bulk_image_attendance');

  const { socket, joinVendor } = useSocket();
  const updateUsersAndCache = (updater) => {
    setUsers((current) => {
      const next = typeof updater === 'function' ? updater(current) : updater;
      if (user?.role !== 'faculty') {
        localStorage.setItem(peopleCacheKey, JSON.stringify(peopleCachePayload(next)));
      }
      return next;
    });
  };

  useEffect(() => {
    if (user) {
      // Load initial data from localStorage for instant loading
      const cachedUsers = localStorage.getItem(peopleCacheKey);
      if (cachedUsers) {
        try {
          setUsers(JSON.parse(cachedUsers));
          setLoading(false);
        } catch (e) {
          console.error("Error parsing people cache:", e);
        }
      }

      fetchUsers();
      fetchShifts();
      fetchConfig();
      if (supportsBranchYearFlow) {
        fetchConfiguredBranches();
      }

      if (socket) {
        const handleConnect = () => {
          if (user.vendor_id) {
            joinVendor(user.vendor_id);
          }
        };

        const handlePersonsUpdated = (data) => {
          if (String(data?.vendor_id) !== String(user.vendor_id)) return;

          if (data.action === 'delete') {
            const deletedIds = new Set(
              [data.person_id, ...(data.person_ids || [])]
                .filter(Boolean)
                .map(String)
            );
            const displayIds = new Map(
              (data.renumbered || []).map((item) => [String(item.person_id), item.display_id])
            );
            updateUsersAndCache((current) => current
              .filter((person) => !deletedIds.has(String(person.id || person.person_id)))
              .map((person, index) => {
                const id = String(person.id || person.person_id);
                const serverId = displayIds.get(id);
                return {
                  ...person,
                  display_id: serverId !== undefined && serverId !== null && Number(serverId) > 0
                    ? serverId
                    : (index + 1)
                };
              }));
            return;
          }

          if (data.action === 'metadata_update' && data.person) {
            updateUsersAndCache((current) => current.map((person) =>
              String(person.id || person.person_id) === String(data.person.id || data.person.person_id)
                ? { ...person, ...data.person }
                : person
            ));
            return;
          }

          // A new or replaced face needs its recognition assets exactly once.
          fetchUsers();
        };

        socket.on('connect', handleConnect);
        socket.on('persons_updated', handlePersonsUpdated);

        return () => {
          socket.off('connect', handleConnect);
          socket.off('persons_updated', handlePersonsUpdated);
        };
      }
    }
  }, [user, socket]);

  const fetchConfiguredBranches = async () => {
    try {
      const endpoint = isTuition
        ? `${API_URL}/academic/tuition/programs-summary`
        : `${API_URL}/hostel-management/configured-branches`;
      const res = await axios.get(endpoint);
      const list = isTuition ? (res.data?.programs || []) : (res.data?.branches || []);
      setConfiguredBranches(list);
    } catch (err) {
      console.error('Error fetching configured branches/programs:', err);
    }
  };

  const handleBulkBranchYearSubmit = async (e) => {
    e.preventDefault();
    if (selectedPersonIds.length === 0) return;
    if (!bulkBranchYearForm.branch && !bulkBranchYearForm.academic_year) {
      addToast('Select a branch/program or academic year to update', 'error');
      return;
    }
    setBulkBranchYearSubmitting(true);
    try {
      const endpoint = isTuition
        ? `${API_URL}/academic/tuition/students/bulk-update`
        : `${API_URL}/hostel-management/students/bulk-update`;
      const matchedProgram = isTuition
        ? configuredBranches.find(b => String(b.code || b.name || '').toLowerCase() === String(bulkBranchYearForm.branch || '').toLowerCase())
        : null;
      const payload = {
        person_ids: selectedPersonIds,
        branch: bulkBranchYearForm.branch || undefined,
        ...(isTuition && matchedProgram ? { program_id: matchedProgram.id } : {}),
        academic_year: bulkBranchYearForm.academic_year || undefined,
      };
      const res = await axios.post(endpoint, payload);
      addToast(`Updated ${res.data?.updated_count ?? selectedPersonIds.length} ${personLabel.toLowerCase()}(s)`);
      setIsBulkBranchYearModalOpen(false);
      setBulkBranchYearForm({ branch: '', academic_year: '' });
      setSelectedPersonIds([]);
      await Promise.all([fetchUsers(), fetchConfiguredBranches()]);
    } catch (err) {
      addToast(err?.response?.data?.error || err?.message || 'Bulk update failed', 'error');
    } finally {
      setBulkBranchYearSubmitting(false);
    }
  };

  const fetchUsers = async () => {
    try {
      // Residents/People is the authoritative roster and must include archived
      // lifecycle states. /sync/download intentionally contains active faces
      // only and is reserved for recognition devices.
      const response = await axios.get(`${API_URL}/persons`, {
        params: {
          include_images: false,
          limit: 0,
          ...(schoolFlow ? { person_type: 'student' } : {})
        }
      });
      const receivedFaces = response.data.persons || [];
      const faces = schoolFlow
        ? receivedFaces.filter(face => (face.person_type || face.custom_data?.person_type || 'student') === 'student' && face.role !== 'faculty')
        : receivedFaces;
      const normalizedFaces = faces.map((face, index) => ({
        ...face,
        display_id: index + 1
      }));
      setUsers(normalizedFaces);
      setLoading(false);
      if (user?.role !== 'faculty') {
        // Face images and templates can make this synchronous browser write
        // several megabytes. Cache the list metadata used for the first paint;
        // the authoritative fetch fills recognition assets afterward.
        localStorage.setItem(peopleCacheKey, JSON.stringify(peopleCachePayload(normalizedFaces)));
      }
    } catch (error) {
      console.error("Error fetching users:", error);
      setLoading(false);
    }
  };

  const fetchFacultyLogins = async () => {
    setFacultyLoading(true);
    try {
      const res = await axios.get(`${API_URL}/bulk-registration/faculty-logins`);
      setFacultyLogins(res.data.logins || []);
    } catch (e) {
      console.error('Error fetching faculty logins:', e);
    } finally {
      setFacultyLoading(false);
    }
  };

  const fetchShifts = async () => {
    try {
      const companyId = user?.company_id;
      if (!companyId) {
        setShifts([]);
        return;
      }
      const response = await axios.get(`${API_URL}/companies/${companyId}`);
      if (response.data && response.data.shifts) {
        setShifts(response.data.shifts);
      }
    } catch (error) {
      console.error("Error fetching shifts:", error);
    }
  };

  // Fetch all dynamic config (registration fields, departments, classes, bulk fields)
  const fetchConfig = () => {
    if (!user?.vendor_id) return;

    axios.get(`${API_URL}/admin/vendors/${user.vendor_id}/registration-config`)
      .then(res => setVendorConfig(res.data.config || []))
      .catch(() => setVendorConfig([]));

    axios.get(`${API_URL}/leave/admin/departments`, { params: { vendor_id: user.vendor_id } })
      .then(res => setVendorDepartments(res.data.departments || []))
      .catch(() => setVendorDepartments([]));

    const classFeatures = new Set(user?.features || []);
    const canUseClasses = requiresClassroomAllocation
      || classFeatures.has('classes')
      || classFeatures.has('bulk_image_attendance')
      || classFeatures.has('lecture_wise_reports');
    if (canUseClasses) {
      axios.get(`${API_URL}/classes`)
        .then(res => setVendorClasses((res.data.classes || []).filter(cls => !cls.academic_session_id || cls.status === 'ACTIVE')))
        .catch(() => setVendorClasses([]));
    } else {
      setVendorClasses([]);
    }

    if (user.features?.includes('bulk_image_attendance')) {
      axios.get(`${API_URL}/bulk-attendance/config`)
        .then(res => setBulkAttendanceFields(res.data.fields || []))
        .catch(() => setBulkAttendanceFields([]));
    }
  };

  const handleImageChange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    try {
      // Compress the image before using it
      const compressedDataUrl = await new Promise((resolve, reject) => {
        const img = new Image();
        img.onload = () => {
          let { width, height } = img;
          const maxDim = 640;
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
          resolve(canvas.toDataURL('image/webp', 0.6));
        };
        img.onerror = reject;

        const reader = new FileReader();
        reader.onload = (ev) => { img.src = ev.target.result; };
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });

      setFormData({ ...formData, photo: compressedDataUrl, photoPreview: compressedDataUrl });
      setFaceChanged(true);
    } catch (error) {
      console.error("Error compressing image:", error);
      alert("Failed to process image. Please try a different photo.");
    }
  };

  const openAddModal = () => {
    setIsEditing(false);
    setFaceChanged(false);
    setFormData(emptyPersonForm(registrationColumns));
    setIsModalOpen(true);
  };

  const handleEdit = (user) => {
    setIsEditing(true);
    setFaceChanged(false);
    const dynamicFields = user.custom_data || {};

    // Find class_id if missing but class scope exists (Backward compatibility for bulk imports)
    let classId = user.custom_data?.class_id || '';
    if (!classId && user.custom_data?.class_year && (user.custom_data?.division || user.custom_data?.Section)) {
       const year = user.custom_data.class_year;
       const div = user.custom_data.division || user.custom_data.Section;
       const branch = user.custom_data.branch || user.custom_data.Department;

       const matchedClass = vendorClasses.find(c =>
         String(c.class_year) === String(year) &&
         String(c.division) === String(div) &&
         (!branch || String(c.branch) === String(branch))
       );
       if (matchedClass) classId = matchedClass.id;
    }

    setFormData({
      id: user.person_id || user.id,
      name: user.name || '',
      phone: user.phone || '',
      department: user.department || '',
      designation: user.designation || '',
      shift: user.shift || '',
      photo: user.face_image,
      photoPreview: user.image_url
        ? user.image_url
        : (user.face_image && (user.face_image.startsWith('http') || user.face_image.startsWith('data:'))
          ? user.face_image
          : (user.face_image ? `data:image/jpeg;base64,${user.face_image}` : null)),
      templates: user.templates || '',
      class_id: classId,
      display_id: user.display_id || '',
      ...dynamicFields,
      // Hostel imports keep the canonical branch in custom_data.branch and in
      // the core department column. Read both so older imported residents also
      // populate the single Branch selector when edited.
      ...(isHostel ? {
        branch: dynamicFields.branch || dynamicFields.Branch || dynamicFields.stream || user.department || '',
        academic_year: (() => {
          const rawYr = dynamicFields.academic_year ?? dynamicFields.year ?? dynamicFields.class_year ?? dynamicFields.year_of_study;
          if (rawYr === undefined || rawYr === null || String(rawYr).trim() === '') return '';
          const match = String(rawYr).match(/(\d+)/);
          return match ? match[1] : '';
        })(),
      } : {})
    });
    setIsModalOpen(true);
  };

  const handleDelete = async (id, name) => {
    if (!(await confirmDialog(
      `This will permanently delete ${name} and their linked records.`,
      { title: `Delete ${personLabel.toLowerCase()}?`, confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    const previousUsers = users;
    updateUsersAndCache((current) => current
        .filter((person) => String(person.id || person.person_id) !== String(id))
        .map((person, index) => ({ ...person, display_id: index + 1 })));
    try {
      const resp = await deletePersonWithRetry(id);
      if (resp.data && resp.data.status === 'success') {
        const displayIds = new Map(
          (resp.data.renumbered || []).map((item) => [String(item.person_id), item.display_id])
        );
        updateUsersAndCache((current) => current.map((person, index) => {
          const personId = String(person.id || person.person_id);
          const serverId = displayIds.get(personId);
          return {
            ...person,
            display_id: serverId !== undefined && serverId !== null && Number(serverId) > 0
              ? serverId
              : (index + 1)
          };
        }));
        addToast(`${personLabel} deleted successfully.`, 'success');
      } else {
        updateUsersAndCache(previousUsers);
        const msg = resp.data?.error || 'Failed to delete';
        alert(msg);
      }
    } catch (error) {
      updateUsersAndCache(previousUsers);
      console.error("Error deleting user:", error);
      const msg = error.response?.data?.error || "Failed to delete user";
      alert(msg);
    }
  };

  const handleBulkDelete = async () => {
    const personIds = Array.from(new Set(
      selectedPersonIds
        .map((id) => Number(id))
        .filter((id) => Number.isSafeInteger(id) && id > 0)
    ));
    if (personIds.length === 0) return;

    const confirmed = await confirmDialog(
      `This will permanently delete ${personIds.length} selected ${personIds.length === 1 ? personLabel.toLowerCase() : peopleLabel.toLowerCase()}, including face registrations and linked operational records.`,
      { title: `Delete ${personIds.length} selected?`, confirmLabel: 'Delete permanently', tone: 'danger' },
    );
    if (!confirmed) return;

    setBulkDeleteSubmitting(true);
    const deletedIds = [];
    const failedIds = [];

    // Delete sequentially because every deletion compacts the tenant's display
    // IDs. Parallel requests could race while applying that compaction.
    for (const personId of personIds) {
      try {
        const response = await deletePersonWithRetry(personId);
        if (response.data?.status === 'success') {
          deletedIds.push(personId);
        } else {
          failedIds.push(personId);
        }
      } catch (error) {
        console.error(`Failed to delete person ${personId}:`, error);
        failedIds.push(personId);
      }
    }

    if (deletedIds.length > 0) {
      const deletedSet = new Set(deletedIds.map(String));
      updateUsersAndCache((current) => current.filter(
        (person) => !deletedSet.has(String(person.id || person.person_id))
      ));
      addToast(
        `${deletedIds.length} ${deletedIds.length === 1 ? personLabel.toLowerCase() : peopleLabel.toLowerCase()} deleted permanently.`,
        'success'
      );
    }

    setSelectedPersonIds(failedIds);
    if (failedIds.length > 0) {
      addToast(
        `${failedIds.length} selected ${failedIds.length === 1 ? 'record could' : 'records could'} not be deleted. Please try again.`,
        'error'
      );
    }

    // Refresh once after the batch so server-assigned display IDs are applied.
    await fetchUsers();
    setBulkDeleteSubmitting(false);
  };

  const handleClearAll = async () => {
    const isFacultyTab = activeTab === 'faculty';
    const confirmMsg = isFacultyTab
      ? `This will permanently delete all ${staffPluralLabel.toLowerCase()} login accounts. ${peopleLabel} and attendance records will not be affected.`
      : `This will permanently delete all registered ${peopleLabel.toLowerCase()} and their facial data. Field configuration will be preserved.`;

    if (!(await confirmDialog(confirmMsg, {
      title: isFacultyTab ? `Delete all ${staffPluralLabel.toLowerCase()} accounts?` : `Delete all ${peopleLabel.toLowerCase()}?`,
      confirmLabel: 'Delete all',
      tone: 'danger',
    }))) return;
    try {
        const url = isFacultyTab ? `${API_URL}/sync/delete-all?target=faculty` : `${API_URL}/sync/delete-all`;
        const resp = await axios.delete(url);

        if (resp.data && resp.data.status === 'success') {
          addToast(isFacultyTab ? `All ${staffPluralLabel.toLowerCase()} accounts cleared` : `All ${peopleLabel.toLowerCase()} cleared`, 'success');
          if (isFacultyTab) {
            setFacultyLogins([]);
          } else {
            setUsers([]);
            setSelectedClassForView(null);
            fetchConfig();
          }
        } else {
          addToast(resp.data?.error || "Failed to clear all", 'error');
        }
    } catch (error) {
      console.error("Error clearing all:", error);
      addToast(error.response?.data?.error || "Failed to clear all data", 'error');
    }
  };

  const handleEditFaculty = (faculty) => {
    setSelectedFaculty(faculty);
    setFacultyFormData({
      name: faculty.name || '',
      email: faculty.email || '',
      phone: faculty.phone || '',
      designation: faculty.designation || ''
    });
    setIsFacultyEditModalOpen(true);
  };

  const saveFacultyChanges = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      const resp = await axios.put(`${API_URL}/bulk-registration/faculty/${selectedFaculty.email}`, facultyFormData);
      if (resp.data && resp.data.success) {
        addToast(`${staffLabel} updated successfully`, 'success');
        setIsFacultyEditModalOpen(false);
        fetchFacultyLogins();
      } else {
        addToast(resp.data?.error || "Failed to update faculty", 'error');
      }
    } catch (e) {
      console.error("Error updating faculty:", e);
      addToast(e.response?.data?.error || "Update failed", 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const createFacultySingle = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      const res = await axios.post(`${API_URL}/bulk-registration/faculty`, addFacultyFormData);
      if (res.data?.success) {
        addToast(`${staffLabel} added successfully`, 'success');
        setIsAddFacultyModalOpen(false);
        setAddFacultyFormData({ name: '', email: '', phone: '', designation: '' });
        fetchFacultyLogins();
      } else {
        addToast(res.data?.error || 'Failed to add faculty', 'error');
      }
    } catch (e) {
      addToast(e.response?.data?.error || 'Failed to add faculty', 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteFaculty = async (email) => {
    if (!(await confirmDialog(
      `This will permanently delete the ${staffLabel.toLowerCase()} account for ${email}.`,
      { title: `Delete ${staffLabel.toLowerCase()}?`, confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/bulk-registration/faculty/${encodeURIComponent(email)}`);
      setFacultyLogins(prev => prev.filter(f => f.email !== email));
      addToast(`${staffLabel} deleted successfully`, 'success');
    } catch (e) {
      addToast(e.response?.data?.error || 'Delete failed', 'error');
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!formData.name || !String(formData.name).trim()) return;
    if (requiresClassroomAllocation && !formData.class_id) {
      alert(`Please allocate the ${personLabel.toLowerCase()} to a ${groupLabel.toLowerCase()}.`);
      return;
    }
    const invalidPhoneField = (registrationColumns || []).find(field => {
      if (!isContactPhoneField(field)) return false;
      const key = isPhoneField(field) ? 'phone' : (field.key || field.field);
      return formData[key] && !isValidInternationalPhone(formData[key]);
    });
    if (invalidPhoneField) {
      alert(`Enter a valid country code and mobile number for ${invalidPhoneField.label || 'the contact'}.`);
      return;
    }

    setSubmitting(true);
    try {
      const missingRequired = (registrationColumns || []).filter(f => f.required).some(f => {
        const key = f.key || f.field;
        if (isNameField(f)) return !String(formData.name || '').trim();
        if (isPhoneField(f)) return !String(formData.phone || '').trim();
        return !formData[key] || String(formData[key]).trim() === '';
      });
      if (missingRequired) {
        alert("Please fill all required registration fields");
        setSubmitting(false);
        return;
      }
      const payload = {
        ...formData,
        person_id: formData.id,
        name: formData.name,
        display_id: formData.display_id,
        ...(schoolFlow ? { person_type: 'student' } : {}),
      };
      (registrationColumns || []).filter(isContactPhoneField).forEach(field => {
        const key = isPhoneField(field) ? 'phone' : (field.key || field.field);
        if (payload[key]) payload[key] = toInternationalPhone(payload[key]);
      });

      // Cleanup
      delete payload.photoPreview;
      delete payload.photo;
      delete payload.id;

      // Text-only edits must not upload and re-run face extraction. That work
      // takes several seconds and is only required when the photo changed.
      if (!formData.id || faceChanged) {
        payload.face_image = formData.photo;
        payload.templates = formData.templates;
      } else {
        delete payload.face_image;
        delete payload.templates;
      }

      // Set hostel branch, department, and academic year
      if (isHostel) {
        const existingCustom = typeof payload.custom_data === 'string'
          ? JSON.parse(payload.custom_data || '{}')
          : (payload.custom_data || {});
        const nextCustom = {
          ...existingCustom,
          person_type: 'student',
        };
        if (formData.branch) {
          payload.branch = formData.branch;
          payload.department = formData.branch;
          nextCustom.branch = formData.branch;
          nextCustom.department = formData.branch;
        }
        const normalizedYear = formData.academic_year ? String(formData.academic_year).trim() : '';
        payload.academic_year = normalizedYear || null;
        nextCustom.academic_year = normalizedYear || null;
        nextCustom.year = normalizedYear || null;
        nextCustom.class_year = normalizedYear || null;
        payload.custom_data = JSON.stringify(nextCustom);
      }

      // Map class_id to scope fields if selected (Prefer these over manual Year/Div inputs)
      if (formData.class_id) {
        const selectedClass = vendorClasses.find(c => String(c.id) === String(formData.class_id));
        if (selectedClass) {
          payload.class_year = selectedClass.class_year;
          payload.division = selectedClass.division;
          payload.branch = selectedClass.branch;
          // Store original mapping in custom_data
          const existingCustom = typeof formData.custom_data === 'string'
            ? JSON.parse(formData.custom_data || '{}')
            : (formData.custom_data || {});
          payload.custom_data = JSON.stringify({
             ...existingCustom,
             ...(schoolFlow ? { person_type: 'student' } : {}),
             class_id: formData.class_id,
             class_year: selectedClass.class_year,
             division: selectedClass.division,
             branch: selectedClass.branch
          });
        }
      }

      const response = await runWithTransactionRetry(
        () => axios.post(`${API_URL}/sync/upload`, payload)
      );
      if (response.data.status === 'success') {
        const committedPerson = response.data.person;
        if (formData.id && committedPerson) {
          updateUsersAndCache((current) => current.map((person) =>
            String(person.id || person.person_id) === String(committedPerson.id || committedPerson.person_id)
              ? {
                  ...person,
                  ...committedPerson,
                  custom_data: {
                    ...(person.custom_data || {}),
                    ...(committedPerson.custom_data || {}),
                  }
                }
              : person
          ));
          addToast(`${personLabel} updated successfully.`, 'success');
        } else {
          // New registrations need the server-generated face assets.
          fetchUsers();
          addToast(`${personLabel} registered successfully.`, 'success');
        }
        setIsModalOpen(false);
        setFormData(emptyPersonForm(registrationColumns));
        setFaceChanged(false);
      }
    } catch (error) {
      console.error("Error registering user:", error);
      const msg = error?.response?.data?.error || "Failed to register user";
      addToast(msg, 'error');
      alert(msg);
    } finally {
      setSubmitting(false);
    }
  };

  const handleSpreadsheetFileSelected = async (file) => {
    if (!file) return;
    setBulkImportProgress('inspecting');
    setBulkImportError(null);
    try {
      const formData = new FormData();
      formData.append('file', file);
      if (selectedBulkClass) {
        formData.append('class_id', selectedBulkClass.id);
      }
      const res = await axios.post(`${API_URL}/bulk-registration/inspect-file`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' }
      });
      if (!res.data.success) throw new Error(res.data.error || 'Inspection failed');

      const fields = (res.data.fields || []).map(f => ({
        header: f.header,
        role: f.role || 'custom',
        type: f.type || 'text',
        required: !!f.required,
        options: Array.isArray(f.options) ? f.options : [],
        sample_values: Array.isArray(f.sample_values) ? f.sample_values : [],
      }));

      setBulkMappingRequest({
        file,
        filename: res.data.filename || file.name,
        totalRows: res.data.total_rows || 0,
        headers: res.data.headers || [],
        fields,
        mapping: res.data.suggested_mapping || {},
      });
      setBulkImportProgress('mapping');
    } catch (err) {
      console.error("Spreadsheet inspection error:", err);
      setBulkImportError(err.response?.data?.error || err.message || 'Failed to inspect file');
      setBulkImportProgress(null);
    }
  };

  const updateFieldType = (header, newType) => {
    setBulkMappingRequest(prev => {
      if (!prev) return prev;
      return {
        ...prev,
        fields: prev.fields.map(f => {
          if (f.header === header) {
            return { ...f, type: newType };
          }
          return f;
        })
      };
    });
  };

  const updateFieldRole = (header, newRole) => {
    setBulkMappingRequest(prev => {
      if (!prev) return prev;
      const newFields = prev.fields.map(f => {
        if (f.header === header) {
          return {
            ...f,
            role: newRole,
            required: newRole === 'name' ? true : f.required,
            type: newRole === 'name' ? 'text' : f.type,
          };
        }
        if (newRole === 'name' && f.role === 'name' && f.header !== header) {
          return { ...f, role: 'custom' };
        }
        return f;
      });

      const newMapping = { ...prev.mapping };
      Object.keys(newMapping).forEach(key => {
        if (newMapping[key] === header) delete newMapping[key];
      });
      if ([
        'name', 'phone', 'email', 'person_id', 'branch', 'department', 'designation', 'shift',
        'academic_session', 'program_code', 'year_of_study', 'semester',
        'division', 'roll_number', 'parent_name', 'parent_phone',
      ].includes(newRole)) {
        newMapping[newRole] = header;
      }

      return {
        ...prev,
        fields: newFields,
        mapping: newMapping,
      };
    });
  };

  const updateFieldRequired = (header, isRequired) => {
    setBulkMappingRequest(prev => {
      if (!prev) return prev;
      return {
        ...prev,
        fields: prev.fields.map(f => {
          if (f.header === header) {
            return { ...f, required: isRequired };
          }
          return f;
        })
      };
    });
  };

  const addOptionToField = (header, optionVal) => {
    const cleanOpt = String(optionVal || '').trim();
    if (!cleanOpt) return;
    setBulkMappingRequest(prev => {
      if (!prev) return prev;
      return {
        ...prev,
        fields: prev.fields.map(f => {
          if (f.header === header) {
            const currentOpts = Array.isArray(f.options) ? f.options : [];
            if (!currentOpts.includes(cleanOpt)) {
              return { ...f, options: [...currentOpts, cleanOpt] };
            }
          }
          return f;
        })
      };
    });
  };

  const removeOptionFromField = (header, optionToRemove) => {
    setBulkMappingRequest(prev => {
      if (!prev) return prev;
      return {
        ...prev,
        fields: prev.fields.map(f => {
          if (f.header === header) {
            const currentOpts = Array.isArray(f.options) ? f.options : [];
            return { ...f, options: currentOpts.filter(o => o !== optionToRemove) };
          }
          return f;
        })
      };
    });
  };

  const handleConfirmImport = async () => {
    if (!bulkMappingRequest) return;
    const { file, fields, mapping } = bulkMappingRequest;

    const hasName = fields.some(f => f.role === 'name') || mapping.name;
    if (!hasName) {
      alert("Please designate one column as 'Person Name'.");
      return;
    }

    const fieldTypes = {};
    const fieldOptions = {};
    const fieldRequired = {};
    const headerMapping = { ...mapping };

    fields.forEach(f => {
      fieldTypes[f.header] = f.type;
      if (f.type === 'select') {
        fieldOptions[f.header] = f.options || [];
      }
      fieldRequired[f.header] = !!f.required;
      if (f.role && f.role !== 'custom') {
        headerMapping[f.role] = f.header;
      }
    });

    if (!headerMapping.branch) {
      const branchField = fields.find(f => ['branch', 'stream', 'course'].includes(String(f.header).toLowerCase()));
      if (branchField) {
        headerMapping.branch = branchField.header;
      }
    }

    await uploadPeopleSpreadsheet(file, headerMapping, fieldTypes, fieldOptions, fieldRequired);
  };

  const downloadAcademicTemplate = () => {
    const lines = [
      ['admission_number', 'student_name', 'branch', 'academic_session', 'program_code', 'year_of_study', 'division', 'phone', 'parent_name', 'parent_phone', 'email', 'semester', 'roll_number'],
      ['ADM-001', 'Sample Resident', 'Computer Science', '2026-27', 'BSC-CS', '1', 'A', '9000000001', 'Sample Parent', '9000000101', 'resident@example.com', '1', '11'],
    ];
    const csv = lines.map(row => row.map(value => `"${String(value).replaceAll('"', '""')}"`).join(',')).join('\n');
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = isHostel ? 'hostel_resident_academic_import_template.csv' : 'academic_student_import_template.csv';
    link.click();
    URL.revokeObjectURL(url);
  };

  const uploadPeopleSpreadsheet = async (file, headerMapping = null, fieldTypes = null, fieldOptions = null, fieldRequired = null) => {
    if (!file) return;
    const formData = new FormData();
    formData.append('file', file);
    if (headerMapping) formData.append('header_mapping', JSON.stringify(headerMapping));
    if (fieldTypes) formData.append('field_types', JSON.stringify(fieldTypes));
    if (fieldOptions) formData.append('field_options', JSON.stringify(fieldOptions));
    if (fieldRequired) formData.append('field_required', JSON.stringify(fieldRequired));

    if (selectedBulkClass) {
      formData.append('class_id', selectedBulkClass.id);
      formData.append('class_year', selectedBulkClass.class_year);
      formData.append('division', selectedBulkClass.division);
      formData.append('branch', selectedBulkClass.branch);
    }
    if (supportsBranchYearFlow) {
      if (bulkImportBranch) formData.append('branch', bulkImportBranch);
      if (bulkImportYear) formData.append('academic_year', bulkImportYear);
    }
    setBulkImportProgress('uploading');
    setBulkImportError(null);
    try {
      const res = await axios.post(`${API_URL}/bulk-registration/upload`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' }
      });
      if (!res.data.success) throw new Error(res.data.error || 'Import failed');
      setBulkMappingRequest(null);
      setBulkImportProgress('success');
      if (res.data.mapping_warning) addToast(res.data.mapping_warning, 'warning');
      if (Array.isArray(res.data.errors) && res.data.errors.length > 0) {
        addToast(
          `${res.data.skipped || res.data.errors.length} row(s) were skipped. ${res.data.errors[0]}`,
          'warning'
        );
      }
      setTimeout(() => {
        setIsBulkImportModalOpen(false);
        setBulkImportProgress(null);
        setBulkImportPhase('cards');
        setSelectedBulkClass(null);
        setBulkImportBranch('');
        setBulkImportYear('');
        fetchUsers();
        fetchConfig();
        if (supportsBranchYearFlow) fetchConfiguredBranches();
      }, 2000);
    } catch (err) {
      const payload = err.response?.data;
      setBulkImportError(payload?.error || err.message || 'Connection error');
      setBulkImportProgress(null);
    }
  };

  // Determine columns based on Vendor Config (SuperAdmin defined)
  const registrationColumns = useMemo(() => {
    let baseColumns = [];

    // 1. Prioritize Vendor Registration Config (Mobile Registration Fields)
    if (vendorConfig && Array.isArray(vendorConfig) && vendorConfig.length > 0) {
        baseColumns = vendorConfig.filter(field => field && field.enabled !== false).map(field => ({
          ...field,
          field: field.field || field.key,
          type: field.type || 'text',
          label: localizeBusinessLabel(field.label, terminology),
        }));
    } else if (user?.features?.includes('bulk_image_attendance')) {
      // Fallback logic
      (bulkAttendanceFields || []).forEach(f => {
        let fieldName = f.name;
        if (['mobile_number', 'contact_number'].includes(fieldName.toLowerCase())) {
            fieldName = 'phone';
        }
        baseColumns.push({
          field: fieldName,
          key: fieldName,
          label: localizeBusinessLabel(f.label, terminology),
          required: f.required,
          type: f.type,
          options: f.options
        });
      });
    }

    if (requiresClassroomAllocation && !baseColumns.some(isClassField)) {
      baseColumns.push({
        field: 'class_id', key: 'class_id', label: groupLabel,
        type: 'class_select', required: true,
      });
    }
    return baseColumns;
  }, [vendorConfig, bulkAttendanceFields, user?.features, requiresClassroomAllocation, groupLabel, terminology]);

  const openFieldManager = () => {
    const fields = (vendorConfig || []).map((field) => ({
      ...field,
      field: String(field?.field || field?.key || field?.name || '').trim(),
      label: String(field?.label || field?.field || field?.key || field?.name || '').trim(),
      type: normalizedRegistrationFieldType(field?.type),
      required: Boolean(field?.required),
      enabled: field?.enabled !== false,
      options: Array.isArray(field?.options)
        ? Array.from(new Set(field.options.map(option => String(option).trim()).filter(Boolean)))
        : [],
      optionDraft: '',
    })).filter(field => field.field);
    setEditableRegistrationFields(fields);
    setFieldManagerError('');
    setIsFieldManagerOpen(true);
  };

  const updateManagedField = (index, patch) => {
    setEditableRegistrationFields(prev => prev.map((field, fieldIndex) => (
      fieldIndex === index ? { ...field, ...patch } : field
    )));
  };

  const addManagedFieldOption = (index) => {
    setEditableRegistrationFields(prev => prev.map((field, fieldIndex) => {
      if (fieldIndex !== index) return field;
      const option = String(field.optionDraft || '').trim();
      if (!option || field.options.some(existing => existing.toLowerCase() === option.toLowerCase())) {
        return { ...field, optionDraft: '' };
      }
      return { ...field, options: [...field.options, option], optionDraft: '' };
    }));
  };

  const removeManagedFieldOption = (fieldIndex, optionIndex) => {
    setEditableRegistrationFields(prev => prev.map((field, index) => (
      index === fieldIndex
        ? { ...field, options: field.options.filter((_, currentOptionIndex) => currentOptionIndex !== optionIndex) }
        : field
    )));
  };

  const saveManagedFields = async () => {
    const emptyDropdown = editableRegistrationFields.find(field => (
      field.enabled
      && field.type === 'select'
      && field.options.length === 0
      && !field.options_source
      && !isNameField(field)
      && !isPhoneField(field)
      && !field.is_id
    ));
    if (emptyDropdown) {
      setFieldManagerError(`Add at least one dropdown option for ${emptyDropdown.label}.`);
      return;
    }

    const config = editableRegistrationFields.map((field) => {
      const coreTextField = isNameField(field) || isPhoneField(field) || field.is_id;
      const item = {
        field: field.field,
        name: field.field,
        label: field.label || field.field,
        type: coreTextField ? 'text' : field.type,
        required: isNameField(field) || isClassField(field) ? true : Boolean(field.required),
        enabled: field.enabled !== false,
        options: !coreTextField && ['select', 'multiselect'].includes(field.type) ? field.options : [],
        is_name: Boolean(field.is_name),
        is_phone: Boolean(field.is_phone),
        is_id: Boolean(field.is_id),
      };
      if (field.options_source) item.options_source = field.options_source;
      if (field.default !== undefined) item.default = Boolean(field.default);
      return item;
    });

    setFieldManagerSaving(true);
    setFieldManagerError('');
    try {
      const response = await axios.put(
        `${API_URL}/admin/vendors/${user.vendor_id}/registration-config`,
        { config }
      );
      setVendorConfig(response.data.config || config);
      setIsFieldManagerOpen(false);
      addToast('Registration column types updated.');
      fetchConfig();
    } catch (error) {
      setFieldManagerError(error.response?.data?.error || 'Unable to update registration columns.');
    } finally {
      setFieldManagerSaving(false);
    }
  };

  // Dynamically identify the Name header from the registration config
  const nameHeaderObj = registrationColumns.find(isNameField);
  const nameHeader = nameHeaderObj?.label || personLabel;
  const phoneField = registrationColumns.find(isPhoneField);
  const classField = registrationColumns.find(isClassField);
  const branchField = registrationColumns.find(isBranchField);

  const hostelBranchOptions = useMemo(() => {
    const values = new Set();
    const addValue = (value) => {
      const normalized = typeof value === 'string' ? value.trim() : '';
      if (normalized) values.add(normalized);
    };

    (branchField?.options || []).forEach(addValue);
    (configuredBranches || []).forEach((item) => addValue(item?.name));
    (vendorClasses || []).forEach((item) => addValue(item?.branch));
    (vendorDepartments || []).forEach((item) => addValue(typeof item === 'string' ? item : item?.name));

    let accountDepartments = user?.departments || [];
    if (typeof accountDepartments === 'string') {
      try {
        accountDepartments = JSON.parse(accountDepartments || '[]');
      } catch {
        accountDepartments = [];
      }
    }
    (Array.isArray(accountDepartments) ? accountDepartments : []).forEach(addValue);
    addValue(formData.branch);

    return Array.from(values).sort((left, right) => left.localeCompare(right));
  }, [branchField, configuredBranches, vendorClasses, vendorDepartments, user?.departments, formData.branch]);

  const hostelModalYearOptions = useMemo(() => {
    const branchKey = String(formData.branch || '').trim().toLowerCase();
    const matched = (configuredBranches || []).find(
      (b) => String(b?.name || '').trim().toLowerCase() === branchKey
        || (b?.code && String(b.code).trim().toLowerCase() === branchKey),
    );
    const maxYears = matched
      ? Math.max(1, Number(matched.duration_years) || 4)
      : Math.max(4, ...(configuredBranches || []).map((b) => Number(b?.duration_years) || 0));
    return Array.from({ length: maxYears }, (_, idx) => String(idx + 1));
  }, [configuredBranches, formData.branch]);

  const tableColumns = useMemo(() => {
    return (registrationColumns || []).filter((col) => {
      // Skip the Name column because it's already rendered in the first 'Student' column
      if (isNameField(col)) return false;

      return true;
    });
  }, [registrationColumns]);

  const getCellValue = (person, field) => {
    let rawValue = null;

    // Normalize field mapping: if the field is a variant of mobile number, use 'phone'
    let effectiveField = field;
    if (['mobile_number', 'mobile number', 'phone_number', 'contact', 'phone'].includes(String(field).toLowerCase())) {
        effectiveField = 'phone';
    }

    if (effectiveField === 'phone') {
      rawValue = (person?.phone && String(person.phone).trim()) || person?.custom_data?.phone || person?.custom_data?.mobile_number;
    } else if (person?.custom_data && person.custom_data[effectiveField] !== undefined && person.custom_data[effectiveField] !== null) {
      rawValue = person.custom_data[effectiveField];
    } else if (person && person[effectiveField] !== undefined && person[effectiveField] !== null) {
      rawValue = person[effectiveField];
    }

    // Fallback for student ID fields
    if ((rawValue === null || rawValue === '') && ['student_id', 'student id'].includes(String(effectiveField).toLowerCase())) {
      rawValue = person?.custom_data?.student_id || person?.student_id || person?.display_id;
    }

    if (isClassField({ field: effectiveField }) && rawValue !== null && rawValue !== '') {
      const assignedClass = vendorClasses.find(cls => String(cls.id) === String(rawValue));
      if (assignedClass) {
        return assignedClass.label || [assignedClass.class_year, assignedClass.division, assignedClass.branch]
          .filter(Boolean).join(' - ');
      }
    }

    if (rawValue !== null && rawValue !== undefined) {
      const v = rawValue;
      const s = typeof v === 'string' ? v.trim() : v;
      return s === '' ? '-' : s;
    }
    return '-';
  };

  // Extract unique departments (include configured hostel branches for TapInX)
  const uniqueDepartments = useMemo(() => {
    const set = new Set();
    (vendorDepartments || []).forEach(d => {
      const name = typeof d === 'string' ? d : d?.name;
      if (name && typeof name === 'string' && name.trim()) set.add(name.trim());
    });
    if (supportsBranchYearFlow) {
      (configuredBranches || []).forEach(b => {
        const label = isTuition ? (b?.code || b?.name) : b?.name;
        if (label && String(label).trim()) set.add(String(label).trim());
      });
    }
    users.forEach(u => {
      const dept = u.department || u.custom_data?.department || u.custom_data?.branch;
      if (dept && typeof dept === 'string' && dept.trim()) set.add(dept.trim());
    });
    return Array.from(set).sort();
  }, [vendorDepartments, configuredBranches, supportsBranchYearFlow, isTuition, users]);

  const hostelYearOptions = useMemo(() => {
    const maxDur = (configuredBranches || []).reduce(
      (max, b) => Math.max(max, Number(b?.duration_years) || 0),
      4,
    );
    const years = new Set(Array.from({ length: maxDur }, (_, i) => String(i + 1)));
    users.forEach(u => {
      const raw = u.custom_data?.academic_year ?? u.custom_data?.year ?? u.custom_data?.class_year ?? u.custom_data?.year_of_study;
      if (raw !== undefined && raw !== null && String(raw).trim() !== '') {
        const m = String(raw).match(/(\d+)/);
        if (m) years.add(m[1]);
      }
    });
    return Array.from(years).sort((a, b) => Number(a) - Number(b));
  }, [configuredBranches, users]);

  const selectedBulkImportBranchObj = useMemo(() => (
    configuredBranches.find(b => {
      const key = String(bulkImportBranch || '').toLowerCase();
      return String(b.name || '').toLowerCase() === key || String(b.code || '').toLowerCase() === key;
    }) || null
  ), [configuredBranches, bulkImportBranch]);

  const selectedBulkUpdateBranchObj = useMemo(() => (
    configuredBranches.find(b => {
      const key = String(bulkBranchYearForm.branch || '').toLowerCase();
      return String(b.name || '').toLowerCase() === key || String(b.code || '').toLowerCase() === key;
    }) || null
  ), [configuredBranches, bulkBranchYearForm.branch]);

  // Extract unique groups / rooms / classes
  const uniqueGroups = useMemo(() => {
    const set = new Set();
    users.forEach(u => {
      const grp = u.hostel_room || u.custom_data?.room_number || u.custom_data?.room ||
        (u.custom_data?.class_year ? `${u.custom_data.class_year}${u.custom_data.division ? ` - ${u.custom_data.division}` : ''}` : null) ||
        u.class_name;
      if (grp && typeof grp === 'string' && grp.trim()) set.add(grp.trim());
    });
    return Array.from(set).sort();
  }, [users]);

  // Extract unique batches / passing years
  const uniqueBatches = useMemo(() => {
    const set = new Set();
    users.forEach(u => {
      const b = u.batch || u.custom_data?.batch || u.custom_data?.admission_year || u.custom_data?.class_year || u.year_of_study;
      if (b && typeof b === 'string' && b.trim()) set.add(b.trim());
      else if (typeof b === 'number') set.add(String(b));
    });
    return Array.from(set).sort();
  }, [users]);

  const isAnyFilterActive = selectedDeptFilter !== 'all' || selectedGroupFilter !== 'all' || selectedBatchFilter !== 'all' || selectedYearFilter !== 'all' || faceFilter !== 'all' || parentFilter !== 'all' || Object.values(columnFilters).some(v => Boolean(v)) || Boolean(searchTerm);

  const handleClearFilters = () => {
    setSelectedDeptFilter('all');
    setSelectedGroupFilter('all');
    setSelectedBatchFilter('all');
    setSelectedYearFilter('all');
    setFaceFilter('all');
    setParentFilter('all');
    setColumnFilters({});
    setSearchTerm('');
  };

  const filteredUsers = useMemo(() => {
    let result = users;

    // Filter by selected class if in class view
    if (selectedClassForView) {
      if (selectedClassForView.id === 'unassigned') {
        result = result.filter(u => !u.custom_data?.class_id && !u.custom_data?.class_year && u.role !== 'faculty');
      } else {
        result = result.filter(u => {
          if (u.custom_data?.class_id) {
            return String(u.custom_data.class_id) === String(selectedClassForView.id);
          }
          return (
            String(u.custom_data?.class_year) === String(selectedClassForView.class_year) &&
            String(u.custom_data?.division) === String(selectedClassForView.division) &&
            String(u.custom_data?.branch || '') === String(selectedClassForView.branch || '')
          );
        });
      }
    }

    // Filter by student lifecycle status (strictly for hostel vertical)
    if (isHostel && statusFilter !== 'all') {
      result = result.filter(u => lifecycleStatusFor(u) === statusFilter);
    }

    // Filter by Department / Branch
    if (selectedDeptFilter !== 'all') {
      result = result.filter(u => {
        const d = (u.department || u.custom_data?.department || u.custom_data?.branch || '').trim().toLowerCase();
        return d === selectedDeptFilter.trim().toLowerCase();
      });
    }

    // Filter by Group / Room / Class
    if (selectedGroupFilter !== 'all') {
      result = result.filter(u => {
        const grp = (u.hostel_room || u.custom_data?.room_number || u.custom_data?.room ||
          (u.custom_data?.class_year ? `${u.custom_data.class_year}${u.custom_data.division ? ` - ${u.custom_data.division}` : ''}` : null) ||
          u.class_name || '').trim().toLowerCase();
        return grp === selectedGroupFilter.trim().toLowerCase();
      });
    }

    // Filter by Face Registration Status
    if (faceFilter !== 'all') {
      result = result.filter(u => {
        const hasFace = Boolean(personImageSource(u));
        return faceFilter === 'registered' ? hasFace : !hasFace;
      });
    }

    // Filter by Parent Link Status
    if (parentFilter !== 'all') {
      result = result.filter(u => {
        const hasParent = Boolean(
          u.parent_phone || u.custom_data?.parent_phone || u.custom_data?.parent_mobile || u.custom_data?.guardian_phone || u.parent_user_id
        );
        return parentFilter === 'linked' ? hasParent : !hasParent;
      });
    }

    // Filter by Batch / Year
    if (selectedBatchFilter !== 'all') {
      result = result.filter(u => {
        const b = String(u.batch || u.custom_data?.batch || u.custom_data?.admission_year || u.custom_data?.class_year || u.custom_data?.academic_year || u.custom_data?.year || u.year_of_study || '').trim().toLowerCase();
        return b === selectedBatchFilter.trim().toLowerCase();
      });
    }

    // Filter by Academic Year (TapInX Hostel & Tuition Bulk Attendance)
    if (supportsBranchYearFlow && selectedYearFilter !== 'all') {
      result = result.filter(u => {
        const raw = u.custom_data?.academic_year ?? u.custom_data?.year ?? u.custom_data?.class_year ?? u.custom_data?.year_of_study;
        const text = raw === undefined || raw === null ? '' : String(raw).trim();
        if (selectedYearFilter === 'none') return text === '';
        const match = text.match(/(\d+)/);
        return match ? match[1] === selectedYearFilter : false;
      });
    }

    // Filter by column-level filters
    const activeColFilters = Object.entries(columnFilters).filter(([, val]) => val && String(val).trim());
    if (activeColFilters.length > 0) {
      result = result.filter(u => {
        return activeColFilters.every(([colField, filterVal]) => {
          const search = String(filterVal).trim().toLowerCase();
          const words = search.split(/\s+/).filter(Boolean);
          const containsEveryWord = (value) => {
            const normalized = String(value || '').toLowerCase();
            return words.every(word => normalized.includes(word));
          };
          if (colField === '__name') {
            return containsEveryWord(u.name);
          }
          if (colField === '__status') {
            const s = (u.student_status || 'active').toLowerCase();
            const h = (u.hostel_status || '').toLowerCase();
            return containsEveryWord(`${s} ${h}`);
          }
          const val = getCellValue(u, colField);
          return containsEveryWord(val);
        });
      });
    }

    if (!searchTerm) return result;
    const lowerSearch = searchTerm.toLowerCase();
    return result.filter(u => {
      if ((u.name || '').toLowerCase().includes(lowerSearch) ||
          (String(u.id || '')).includes(lowerSearch) ||
          (String(u.display_id || '')).includes(lowerSearch) ||
          (u.phone || '').toLowerCase().includes(lowerSearch) ||
          (u.department || '').toLowerCase().includes(lowerSearch)) {
        return true;
      }

      // Expand search across all dynamically registered fields
      for (const col of registrationColumns) {
        if (col.field) {
          let rawValue = null;
          if (u?.custom_data && u.custom_data[col.field] !== undefined && u.custom_data[col.field] !== null) {
            rawValue = u.custom_data[col.field];
          } else if (u[col.field] !== undefined && u[col.field] !== null && typeof u[col.field] !== 'object') {
            rawValue = u[col.field];
          }

          if ((rawValue === null || rawValue === '') && ['student_id'].includes(col.field)) {
            rawValue = u?.custom_data?.student_id;
          }

          if (rawValue !== null && rawValue !== undefined && String(rawValue).toLowerCase().includes(lowerSearch)) {
            return true;
          }
        }
      }
      return false;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [users, searchTerm, selectedClassForView, statusFilter, isHostel, selectedDeptFilter, selectedGroupFilter, selectedBatchFilter, selectedYearFilter, faceFilter, parentFilter, columnFilters, registrationColumns]);

  const peoplePerPage = 25;
  const totalPages = Math.max(1, Math.ceil(filteredUsers.length / peoplePerPage));
  const visiblePage = Math.min(currentPage, totalPages);
  const pageStart = (visiblePage - 1) * peoplePerPage;
  const paginatedUsers = filteredUsers.slice(pageStart, pageStart + peoplePerPage);

  useEffect(() => {
    setCurrentPage(1);
  }, [searchTerm, selectedClassForView, statusFilter, selectedDeptFilter, selectedGroupFilter, selectedBatchFilter, selectedYearFilter, faceFilter, parentFilter, columnFilters]);

  useEffect(() => {
    if (currentPage > totalPages) setCurrentPage(totalPages);
  }, [currentPage, totalPages]);

  const renderHeaderWithFilter = (title, fieldKey) => {
    const isFiltered = Boolean(columnFilters[fieldKey]);
    const isOpen = activeHeaderFilterCol === fieldKey;
    const isRightAligned = fieldKey === '__status' || fieldKey === 'actions';

    return (
      <div className="relative inline-flex items-center gap-1.5 group select-none">
        <span className="font-bold">{title}</span>
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            if (isOpen) {
              setActiveHeaderFilterCol(null);
              return;
            }
            headerFilterAnchorRef.current = e.currentTarget;
            e.currentTarget.dataset.filterAlign = isRightAligned ? 'right' : 'left';
            setActiveHeaderFilterCol(fieldKey);
          }}
          className={`p-1 rounded transition-colors ${
            isFiltered
              ? 'text-blue-600 bg-blue-100 ring-1 ring-blue-400'
              : 'text-slate-400 hover:text-slate-700 hover:bg-slate-200/60 opacity-60 group-hover:opacity-100'
          }`}
          title={`Filter by ${title}`}
        >
          <Filter size={11} className={isFiltered ? 'fill-blue-600 text-blue-600' : ''} />
        </button>

        {isOpen && headerFilterPosition && createPortal(
          <div
            onClick={(e) => e.stopPropagation()}
            style={{ top: headerFilterPosition.top, left: headerFilterPosition.left }}
            className={`fixed w-56 bg-white border border-slate-200 rounded-xl shadow-2xl z-[10000] p-2.5 text-xs text-slate-700 font-normal normal-case animate-in fade-in zoom-in-95 duration-100 ${isRightAligned ? 'origin-top-right' : 'origin-top-left'}`}
          >
            <div className="flex items-center justify-between pb-1.5 mb-2 border-b border-slate-100">
              <span className="font-semibold text-slate-800">Filter: {title}</span>
              {isFiltered && (
                <button
                  type="button"
                  onClick={() => {
                    setColumnFilters(prev => {
                      const next = { ...prev };
                      delete next[fieldKey];
                      return next;
                    });
                  }}
                  className="text-[10px] text-rose-600 hover:underline font-semibold"
                >
                  Clear
                </button>
              )}
            </div>

            <div className="relative mb-2">
              <Search size={12} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400" />
              <input
                type="text"
                placeholder={`Type words for ${title}...`}
                value={columnFilters[fieldKey] || ''}
                onChange={(e) => {
                  const val = e.target.value;
                  setColumnFilters(prev => ({
                    ...prev,
                    [fieldKey]: val
                  }));
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    setActiveHeaderFilterCol(null);
                  } else if (e.key === 'Escape') {
                    e.preventDefault();
                    setActiveHeaderFilterCol(null);
                  }
                }}
                className="w-full pl-7 pr-2 py-1 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-blue-500 focus:border-blue-500"
                autoFocus
              />
            </div>
            <p className="px-0.5 text-[10px] leading-4 text-slate-500">
              Press Enter to apply and close. Separate multiple words with spaces.
            </p>
          </div>,
          document.body,
        )}
      </div>
    );
  };

  return (
    <div className="p-6 max-w-7xl mx-auto">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 mb-6">
        <div>
          <h1 className="text-2xl font-bold text-slate-800">{user?.role === 'faculty' ? `My ${peopleLabel}` : `${peopleLabel} Management`}</h1>
          <p className="text-slate-500">{user?.role === 'faculty' ? `${peopleLabel} enrolled in your assigned ${groupsLabel.toLowerCase()}.` : `Manage ${peopleLabel.toLowerCase()} and their facial data.`}</p>
        </div>

        {user?.role !== 'faculty' && (
          <div className="flex items-center gap-2">
            {activeTab === 'people' && (
              <>
                <button
                  onClick={openAddModal}
                  className="flex items-center gap-2 bg-blue-600 text-white px-4 py-2 rounded-lg hover:bg-blue-700 font-medium transition-all shadow-lg shadow-blue-500/20"
                >
                  <Plus size={18} /> Add {personLabel}
                </button>
                {supportsBranchYearFlow && ['super_admin', 'vendor_admin', 'admin', 'owner', 'rector'].includes(user?.role) && (
                  <button
                    onClick={() => setIsBranchPromoModalOpen(true)}
                    className="flex items-center gap-2 bg-indigo-50 border border-indigo-200 text-indigo-700 px-4 py-2 rounded-lg hover:bg-indigo-100 font-medium transition-all shadow-sm"
                    title="Preview year promotion with safeguards and rollback"
                  >
                    <GitBranch size={18} /> {isTuition ? 'Year Promotion' : 'Branches & Promotion'}
                  </button>
                )}
                {canManageRegistrationFields && (
                  <button
                    onClick={openFieldManager}
                    className="flex items-center gap-2 bg-white border border-slate-200 text-slate-700 px-4 py-2 rounded-lg hover:bg-slate-50 font-medium transition-all shadow-sm"
                    title="View and edit the data type used by each imported column"
                  >
                    <Type size={18} /> Manage Fields
                  </button>
                )}
                <button
                  onClick={() => {
                    setBulkImportPhase(requiresClassroomAllocation ? 'cards' : 'upload');
                    setSelectedBulkClass(null);
                    setIsBulkImportModalOpen(true);
                  }}
                  className="flex items-center gap-2 bg-white border border-slate-200 text-slate-700 px-4 py-2 rounded-lg hover:bg-slate-50 font-medium transition-all shadow-sm"
                >
                  <Upload size={18} /> Bulk Import
                </button>
              </>
            )}
            {activeTab === 'faculty' && (
              <>
                <button
                  onClick={() => setIsAddFacultyModalOpen(true)}
                  className="flex items-center gap-2 bg-indigo-600 text-white px-4 py-2 rounded-lg hover:bg-indigo-700 font-medium transition-all shadow-lg shadow-indigo-500/20"
                >
                  <Plus size={18} /> Add {staffLabel}
                </button>
                <button
                  onClick={() => setIsFacultyUploadModalOpen(true)}
                  className="flex items-center gap-2 bg-white border border-slate-200 text-slate-700 px-4 py-2 rounded-lg hover:bg-slate-50 font-medium transition-all shadow-sm"
                >
                  <Upload size={18} /> Bulk Upload {staffPluralLabel}
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {/* Tab switcher — only show for non-faculty admins */}
      {user?.role !== 'faculty' && terminology.groupedPeople && (user?.features?.includes('bulk_image_attendance') || user?.features?.includes('classes')) && (
        <div className="flex gap-1 border-b border-slate-200">
          <button
            onClick={() => setActiveTab('people')}
            className={`px-4 py-2.5 text-sm font-semibold transition-colors rounded-t-lg ${activeTab === 'people' ? 'bg-white border border-b-white border-slate-200 text-blue-600' : 'text-slate-500 hover:text-slate-700'}`}
          >
            {peopleLabel}
          </button>
          <button
            onClick={() => { setActiveTab('faculty'); fetchFacultyLogins(); }}
            className={`px-4 py-2.5 text-sm font-semibold transition-colors rounded-t-lg ${activeTab === 'faculty' ? 'bg-white border border-b-white border-slate-200 text-indigo-600' : 'text-slate-500 hover:text-slate-700'}`}
          >
            {staffLabel} Logins
          </button>
        </div>
      )}

      {/* Faculty Logins Tab */}
      {activeTab === 'faculty' && (<div className="bg-white rounded-2xl shadow-xl border border-slate-200 overflow-hidden">
          <div className="px-8 py-6 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
            <div>
              <h3 className="text-lg font-bold text-slate-800 flex items-center gap-2">
                <Shield size={20} className="text-indigo-600" />
                {staffLabel} Accounts
              </h3>
              <p className="text-sm text-slate-500 mt-1">Passwordless accounts use Google sign-in, with a five-minute one-time email code as fallback.</p>
            </div>
            <div className="flex gap-2">
              <button
                onClick={handleClearAll}
                className="flex items-center gap-2 px-4 py-2 bg-white border border-rose-200 text-rose-600 font-bold rounded-lg hover:bg-rose-50 transition-all shadow-sm"
              >
                <Trash2 size={16} />
                Clear All {staffPluralLabel}
              </button>
              <button
                onClick={fetchFacultyLogins}
                disabled={facultyLoading}
                className="flex items-center gap-2 px-4 py-2 bg-white border border-slate-200 text-slate-600 font-bold rounded-lg hover:bg-slate-50 transition-all shadow-sm disabled:opacity-50"
              >
                <Upload size={16} className={facultyLoading ? 'animate-spin' : ''} />
                Refresh
              </button>
            </div>
          </div>
          {facultyLoading ? (
            <div className="py-12 text-center text-slate-400 text-sm">Loading {staffPluralLabel.toLowerCase()}...</div>
          ) : facultyLogins.length === 0 ? (
            <div className="py-16 text-center text-slate-400">
              <User size={40} className="mx-auto mb-3 opacity-20" />
              <p className="text-sm">No {staffPluralLabel.toLowerCase()} logins yet.</p>
              <p className="text-xs mt-1">Use "Upload {staffLabel} Logins" to create them from an Excel file.</p>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="bg-slate-50 border-b border-slate-200 text-slate-500 text-xs uppercase tracking-wider">
                    <th className="px-6 py-3 font-semibold">Email (Username)</th>
                    <th className="px-6 py-3 font-semibold">Authentication</th>
                    <th className="px-6 py-3 font-semibold">Last Login</th>
                    <th className="px-6 py-3 font-semibold">Status</th>
                    <th className="px-6 py-3 font-semibold text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {facultyLogins.map((f, idx) => (
                    <tr key={idx} className="hover:bg-slate-50/60 transition-colors">
                      <td className="px-6 py-3">
                        <span className="font-mono text-indigo-600 font-medium text-xs">{f.email}</span>
                      </td>
                      <td className="px-6 py-3">
                        <span className="text-xs font-medium text-slate-600">{f.authentication || 'Google or one-time email code'}</span>
                      </td>
                      <td className="px-6 py-3 text-slate-500 text-xs">{f.last_login || 'Never'}</td>
                      <td className="px-6 py-3">
                        <span className="inline-flex items-center gap-1.5 text-green-600 text-xs font-semibold">
                          <div className="w-1.5 h-1.5 rounded-full bg-green-500" />
                          Passwordless
                        </span>
                      </td>
                      <td className="px-6 py-3 text-right">
                        <div className="flex justify-end space-x-2">
                          <button
                            onClick={() => handleEditFaculty(f)}
                            className="p-1 text-slate-400 hover:text-indigo-600 transition-colors"
                            title="Edit Password"
                          >
                            <Edit2 size={15} />
                          </button>
                          <button
                            onClick={() => handleDeleteFaculty(f.email)}
                            className="p-1 text-slate-400 hover:text-red-500 transition-colors"
                            title={`Delete ${staffLabel}`}
                          >
                            <Trash2 size={15} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Filters & Search + Table — only shown on people tab */}
      {activeTab === 'people' && (
        <>
          {terminology.groupedPeople && isBulkAttendanceEnabled && !selectedClassForView ? (
            <div className="mt-4">
              <div className="flex items-center justify-between mb-6">
                <div>
                  <h2 className="text-xl font-bold text-slate-800">Select {groupLabel}</h2>
                  <p className="text-sm text-slate-500">View and manage {peopleLabel.toLowerCase()} by their assigned {groupsLabel.toLowerCase()}.</p>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
                {vendorClasses.map((cls) => {
                  const studentsInClass = users.filter(u => {
                    if (u.custom_data?.class_id) {
                      return String(u.custom_data.class_id) === String(cls.id);
                    }
                    return (
                      String(u.custom_data?.class_year) === String(cls.class_year) &&
                      String(u.custom_data?.division) === String(cls.division) &&
                      String(u.custom_data?.branch || '') === String(cls.branch || '')
                    );
                  }).length;

                  return (
                    <button
                      key={cls.id}
                      onClick={() => setSelectedClassForView(cls)}
                      className="flex flex-col p-5 bg-white border border-slate-200 rounded-xl hover:border-blue-500 hover:shadow-md transition-all group text-left relative overflow-hidden"
                    >
                      <div className="absolute top-0 right-0 p-2 opacity-10 group-hover:opacity-20 transition-opacity">
                        <BookOpen size={64} className="-rotate-12 translate-x-4 translate-y-2" />
                      </div>

                      <div className="flex items-center gap-2 mb-3">
                        <div className="w-10 h-10 bg-blue-50 rounded-lg flex items-center justify-center text-blue-600 group-hover:bg-blue-600 group-hover:text-white transition-all">
                          <BookOpen size={20} />
                        </div>
                        <span className="text-xs font-bold text-blue-600 bg-blue-50 px-2.5 py-1 rounded-full">{cls.division}</span>
                      </div>

                      <div className="relative z-10">
                        <h3 className="font-bold text-slate-800 text-lg leading-tight group-hover:text-blue-700 transition-colors">
                          {cls.class_year}
                        </h3>
                        <p className="text-sm text-slate-500 font-medium mt-1">{cls.branch}</p>
                      </div>

                      <div className="mt-4 pt-4 border-t border-slate-100 flex items-center justify-between text-xs font-bold text-slate-400">
                        <span>{studentsInClass} {peopleLabel.toUpperCase()}</span>
                        <span className="text-blue-500 group-hover:translate-x-1 transition-transform">VIEW ALL →</span>
                      </div>
                    </button>
                  );
                })}

                {/* Direct Access for unassigned students */}
                <button
                   onClick={() => setSelectedClassForView({ id: 'unassigned', class_year: 'Unassigned', branch: `No ${groupLabel}` })}
                   className="flex flex-col p-5 bg-slate-50 border border-slate-200 border-dashed rounded-xl hover:bg-slate-100 transition-all text-left"
                >
                   <div className="w-10 h-10 bg-slate-200 rounded-lg flex items-center justify-center text-slate-500 mb-3">
                     <User size={20} />
                   </div>
                   <h3 className="font-bold text-slate-600">Unassigned</h3>
                   <p className="text-sm text-slate-400 mt-1">{peopleLabel} not assigned to a {groupLabel.toLowerCase()}</p>
                   <div className="mt-auto pt-4 text-[10px] font-bold text-slate-400">VIEW REMAINING</div>
                </button>
              </div>
            </div>
          ) : (
            <>
              {terminology.groupedPeople && isBulkAttendanceEnabled && selectedClassForView && (
                <div className="flex items-center justify-between mb-8">
                  <div className="flex items-center gap-4">
                    <button
                      onClick={() => setSelectedClassForView(null)}
                      className="p-2 hover:bg-white rounded-xl transition-all border border-transparent hover:border-slate-200 shadow-sm group"
                    >
                      <ChevronLeft size={24} className="text-slate-400 group-hover:text-blue-600" />
                    </button>
                    <div>
                      <h2 className="text-3xl font-black text-slate-800 tracking-tight flex items-center gap-3">
                        {selectedClassForView.class_year} - {selectedClassForView.branch}
                        <span className="text-sm font-bold bg-blue-100 text-blue-700 px-3 py-1 rounded-full uppercase tracking-wider">
                          {terminology.section} {selectedClassForView.division || selectedClassForView.Section}
                        </span>
                      </h2>
                      <p className="text-slate-500 font-medium mt-1">Manage {peopleLabel.toLowerCase()} and registration records for this {groupLabel.toLowerCase()}</p>
                    </div>
                  </div>
                  <button
                    onClick={handleClearAll}
                    className="flex items-center gap-2 px-5 py-2.5 bg-white border border-rose-200 text-rose-600 font-bold rounded-xl hover:bg-rose-50 transition-all shadow-sm group"
                  >
                    <Trash2 size={18} className="group-hover:scale-110 transition-transform" />
                    Clear All {peopleLabel}
                  </button>
                </div>
              )}
              {/* Search & Status Filter bar */}
              <div className={`flex flex-col md:flex-row items-stretch md:items-center ${isHostel ? 'justify-between' : 'justify-end'} gap-3 mb-4`}>
                {isHostel && (
                  <div className="flex items-center gap-1.5 overflow-x-auto pb-1 md:pb-0">
                    {[
                      { key: 'all', label: 'All', count: statusCounts.all },
                      { key: 'active', label: 'Active', count: statusCounts.active },
                      { key: 'graduated', label: 'Program Completed', count: statusCounts.graduated },
                      { key: 'left_college', label: 'Left College', count: statusCounts.left_college },
                      { key: 'left_hostel', label: 'Left Hostel', count: statusCounts.left_hostel },
                      { key: 'suspended', label: 'Suspended', count: statusCounts.suspended },
                    ].map(tab => (
                      <button
                        key={tab.key}
                        onClick={() => setStatusFilter(tab.key)}
                        className={`px-3 py-1.5 rounded-lg text-xs font-semibold whitespace-nowrap transition-all border flex items-center gap-1.5 ${
                          statusFilter === tab.key
                            ? 'bg-slate-800 text-white border-slate-800 shadow-sm'
                            : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
                        }`}
                      >
                        <span>{tab.label}</span>
                        <span className={`px-1.5 py-0.2 rounded-full text-[10px] font-bold ${
                          statusFilter === tab.key ? 'bg-slate-700 text-slate-100' : 'bg-slate-100 text-slate-500'
                        }`}>
                          {tab.count}
                        </span>
                      </button>
                    ))}
                  </div>
                )}

                <div className={`relative w-full min-w-0 ${isHostel ? 'md:min-w-[240px] md:w-auto' : 'md:w-80'}`}>
                  <Search size={15} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                  <input
                    type="text"
                    value={searchTerm}
                    onChange={(e) => setSearchTerm(e.target.value)}
                    placeholder={`Search ${peopleLabel.toLowerCase()} by name, ID, phone...`}
                    className="w-full pl-9 pr-8 py-1.5 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 shadow-sm"
                  />
                  {searchTerm && (
                    <button onClick={() => setSearchTerm('')} className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600">
                      <X size={13} />
                    </button>
                  )}
                </div>
              </div>

              {/* Dropdown Filters Bar */}
              <div className="flex flex-wrap items-center gap-2.5 mb-4 p-3 bg-white border border-slate-200 rounded-xl shadow-sm text-xs">
                <div className="flex items-center gap-1.5 text-slate-500 font-semibold shrink-0 mr-1">
                  <Filter size={14} className="text-blue-600" />
                  <span>Filters:</span>
                </div>

                {/* Department / Branch Filter */}
                {uniqueDepartments.length > 0 && (
                  <div className="flex items-center">
                    <SearchableSelect
                      value={selectedDeptFilter}
                      onChange={(e) => setSelectedDeptFilter(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-slate-700 font-medium focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 outline-none transition-all cursor-pointer"
                    >
                      <option value="all">All Departments / Branches</option>
                      {uniqueDepartments.map(dept => (
                        <option key={dept} value={dept}>{dept}</option>
                      ))}
                    </SearchableSelect>
                  </div>
                )}

                {/* Group / Room / Class Filter */}
                {uniqueGroups.length > 0 && (
                  <div className="flex items-center">
                    <SearchableSelect
                      value={selectedGroupFilter}
                      onChange={(e) => setSelectedGroupFilter(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-slate-700 font-medium focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 outline-none transition-all cursor-pointer"
                    >
                      <option value="all">All {groupsLabel}</option>
                      {uniqueGroups.map(grp => (
                        <option key={grp} value={grp}>{grp}</option>
                      ))}
                    </SearchableSelect>
                  </div>
                )}

                {/* Academic Year Filter (TapInX Hostel & Tuition Bulk Attendance) */}
                {supportsBranchYearFlow && (
                  <div className="flex items-center">
                    <SearchableSelect
                      value={selectedYearFilter}
                      onChange={(e) => setSelectedYearFilter(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-slate-700 font-medium focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 outline-none transition-all cursor-pointer"
                    >
                      <option value="all">All Academic Years</option>
                      {hostelYearOptions.map(yr => (
                        <option key={yr} value={yr}>Year {yr}</option>
                      ))}
                      <option value="none">Completed / No Year</option>
                    </SearchableSelect>
                  </div>
                )}

                {/* Face Registration Status Filter */}
                <div className="flex items-center">
                  <SearchableSelect
                    value={faceFilter}
                    onChange={(e) => setFaceFilter(e.target.value)}
                    className="px-2.5 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-slate-700 font-medium focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 outline-none transition-all cursor-pointer"
                  >
                    <option value="all">All Photos (Face Status)</option>
                    <option value="registered">With Photo (Registered)</option>
                    <option value="missing">Missing Photo</option>
                  </SearchableSelect>
                </div>

                {/* Batch / Year of Passing Filter */}
                {(isHostel || schoolFlow) && uniqueBatches.length > 0 && (
                  <div className="flex items-center">
                    <SearchableSelect
                      value={selectedBatchFilter}
                      onChange={(e) => setSelectedBatchFilter(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-slate-700 font-medium focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 outline-none transition-all cursor-pointer"
                    >
                      <option value="all">All Batches / Years</option>
                      {uniqueBatches.map(b => (
                        <option key={b} value={b}>{b}</option>
                      ))}
                    </SearchableSelect>
                  </div>
                )}

                {/* Parent Status Filter (for student / hostel records) */}
                {schoolFlow && (
                  <div className="flex items-center">
                    <SearchableSelect
                      value={parentFilter}
                      onChange={(e) => setParentFilter(e.target.value)}
                      className="px-2.5 py-1.5 bg-slate-50 border border-slate-200 rounded-lg text-slate-700 font-medium focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 outline-none transition-all cursor-pointer"
                    >
                      <option value="all">All Parent Links</option>
                      <option value="linked">Parent Linked</option>
                      <option value="missing">Missing Parent Info</option>
                    </SearchableSelect>
                  </div>
                )}

                {/* Active Filter Clear Button */}
                {isAnyFilterActive && (
                  <button
                    onClick={handleClearFilters}
                    className="ml-auto flex items-center gap-1.5 px-3 py-1.5 bg-rose-50 border border-rose-200 text-rose-600 rounded-lg font-bold hover:bg-rose-100 transition-colors shadow-sm"
                  >
                    <X size={13} />
                    <span>Clear Filters</span>
                  </button>
                )}
              </div>

              {/* Table */}
              <div className="bg-white border border-slate-200 rounded-xl shadow-sm overflow-hidden text-sm">
                <div className="overflow-x-auto">
                  <table className="w-full text-left border-collapse">
                    <thead>
                      <tr className="bg-slate-50 border-b border-slate-200 text-slate-500 text-xs uppercase tracking-wider">
                        {supportsBranchYearFlow && user?.role !== 'faculty' && (
                          <th className="w-10 px-4 py-4 text-center">
                            <input
                              type="checkbox"
                              checked={filteredUsers.length > 0 && filteredUsers.every(p => selectedPersonIds.includes(p.id))}
                              ref={el => {
                                if (el) {
                                  el.indeterminate = filteredUsers.some(p => selectedPersonIds.includes(p.id)) && !filteredUsers.every(p => selectedPersonIds.includes(p.id));
                                }
                              }}
                              onChange={(e) => {
                                if (e.target.checked) {
                                  const visibleIds = filteredUsers.map(p => p.id);
                                  setSelectedPersonIds(prev => Array.from(new Set([...prev, ...visibleIds])));
                                } else {
                                  const visibleIdsSet = new Set(filteredUsers.map(p => p.id));
                                  setSelectedPersonIds(prev => prev.filter(id => !visibleIdsSet.has(id)));
                                }
                              }}
                              className="w-4 h-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500 cursor-pointer accent-blue-600"
                              title="Select all filtered students"
                            />
                          </th>
                        )}
                        <th className="px-6 py-4 font-bold">
                          <div className="flex items-center gap-2 whitespace-nowrap">
                            {renderHeaderWithFilter(nameHeader, '__name')}
                            {nameHeaderObj && (
                              <span
                                className="rounded-full border border-slate-200 bg-white px-1.5 py-0.5 text-[9px] font-bold normal-case tracking-normal text-slate-500"
                                title={`Column data type: ${registrationFieldTypeLabel(nameHeaderObj.type)}`}
                              >
                                {registrationFieldTypeLabel(nameHeaderObj.type)}
                              </span>
                            )}
                          </div>
                        </th>
                        {tableColumns.map(col => (
                          <th key={col.field} className="px-6 py-4 font-bold">
                            <div className="flex items-center gap-2 whitespace-nowrap">
                              {renderHeaderWithFilter(col.label, col.field)}
                              <span
                                className="rounded-full border border-slate-200 bg-white px-1.5 py-0.5 text-[9px] font-bold normal-case tracking-normal text-slate-500"
                                title={`Column data type: ${registrationFieldTypeLabel(col.type)}`}
                              >
                                {registrationFieldTypeLabel(col.type)}
                              </span>
                            </div>
                          </th>
                        ))}
                        {isHostel && (
                          <th className="px-6 py-4 font-bold">
                            {renderHeaderWithFilter('Status', '__status')}
                          </th>
                        )}
                        {user?.role !== 'faculty' && <th className="px-6 py-4 font-bold text-right">Actions</th>}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {loading ? (
                        <tr>
                          <td colSpan={tableColumns.length + 1 + (isHostel ? 1 : 0) + (user?.role !== 'faculty' ? 1 : 0) + (supportsBranchYearFlow && user?.role !== 'faculty' ? 1 : 0)} className="px-6 py-8 text-center text-slate-400 italic">Loading {peopleLabel.toLowerCase()}...</td>
                        </tr>
                      ) : filteredUsers.length === 0 ? (
                        <tr>
                          <td colSpan={tableColumns.length + 1 + (isHostel ? 1 : 0) + (user?.role !== 'faculty' ? 1 : 0) + (supportsBranchYearFlow && user?.role !== 'faculty' ? 1 : 0)} className="px-6 py-8 text-center text-slate-400">No records found.</td>
                        </tr>
                      ) : (
                        paginatedUsers.map((person, idx) => (
                          <tr key={person.id || person.person_id || idx} className={`hover:bg-slate-50/60 transition-colors ${supportsBranchYearFlow && selectedPersonIds.includes(person.id) ? 'bg-blue-50/40' : ''}`}>
                            {supportsBranchYearFlow && user?.role !== 'faculty' && (
                              <td className="w-10 px-4 py-4 text-center" onClick={(e) => e.stopPropagation()}>
                                <input
                                  type="checkbox"
                                  checked={selectedPersonIds.includes(person.id)}
                                  onChange={(e) => {
                                    e.stopPropagation();
                                    setSelectedPersonIds(prev =>
                                      prev.includes(person.id) ? prev.filter(id => id !== person.id) : [...prev, person.id]
                                    );
                                  }}
                                  className="w-4 h-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500 cursor-pointer accent-blue-600"
                                />
                              </td>
                            )}
                            <td className="px-6 py-4 whitespace-nowrap">
                              <div className="flex items-center">
                                <PersonAvatar person={person} />
                                <div>
                                  <div className="text-sm font-bold text-slate-800 tracking-tight">{person.name}</div>
                                  <div className="text-[10px] text-slate-400 font-mono uppercase">#{person.display_id || (pageStart + idx + 1)}</div>
                                </div>
                              </div>
                            </td>

                            {tableColumns.map(col => (
                              <td key={col.field} className="px-6 py-4 whitespace-nowrap text-slate-600 font-medium">
                                {getCellValue(person, col.field)}
                              </td>
                            ))}

                            {/* Status Column (Hostel only) */}
                            {isHostel && (
                              <td className="px-6 py-4 whitespace-nowrap">
                                <StatusBadge person={person} />
                              </td>
                            )}

                            {user?.role !== 'faculty' && (
                              <td className="px-6 py-4 whitespace-nowrap text-right">
                                {isHostel ? (
                                  <div className="flex justify-end items-center space-x-1 relative">
                                    <button
                                      onClick={() => handleViewProfile(person)}
                                      className="p-1.5 text-slate-400 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg transition-all"
                                      title={`View ${personLabel} Profile`}
                                    >
                                      <Eye size={16} />
                                    </button>
                                    <button
                                      onClick={() => handleEdit(person)}
                                      className="p-1.5 text-slate-400 hover:text-blue-600 hover:bg-blue-50 rounded-lg transition-all"
                                      title={`Edit ${personLabel}`}
                                    >
                                      <Edit2 size={16} />
                                    </button>

                                    {/* Resident Lifecycle Action Menu */}
                                    <div className="relative">
                                      <button
                                        onClick={(e) => {
                                          e.stopPropagation();
                                          if (activeMenuPersonId === person.id) {
                                            setActiveMenuPersonId(null);
                                          } else {
                                            const rect = e.currentTarget.getBoundingClientRect();
                                            const spaceBelow = window.innerHeight - rect.bottom;
                                            setMenuOpenUpward(spaceBelow < 280);
                                            setActiveMenuPersonId(person.id);
                                          }
                                        }}
                                        className={`p-1.5 rounded-lg transition-all ${
                                          activeMenuPersonId === person.id
                                            ? 'bg-slate-200 text-slate-800'
                                            : 'text-slate-400 hover:text-slate-600 hover:bg-slate-100'
                                        }`}
                                        title={`${personLabel} Lifecycle Actions`}
                                      >
                                        <MoreVertical size={16} />
                                      </button>

                                      {activeMenuPersonId === person.id && (
                                        <div
                                          onClick={(e) => e.stopPropagation()}
                                          className={`absolute right-0 ${
                                            menuOpenUpward ? 'bottom-full mb-1 origin-bottom-right' : 'top-full mt-1 origin-top-right'
                                          } w-56 bg-white border border-slate-200 rounded-xl shadow-xl z-30 py-1.5 text-left text-xs divide-y divide-slate-100 animate-in fade-in zoom-in-95 duration-100`}
                                        >
                                          <div className="py-1">
                                            <button
                                              onClick={() => { setActiveMenuPersonId(null); handleViewProfile(person); }}
                                              className="w-full px-3.5 py-2 flex items-center gap-2.5 text-slate-700 hover:bg-slate-50 font-medium"
                                            >
                                              <User size={14} className="text-slate-400" />
                                              View Profile
                                            </button>
                                            <button
                                              onClick={() => { setActiveMenuPersonId(null); handleEdit(person); }}
                                              className="w-full px-3.5 py-2 flex items-center gap-2.5 text-slate-700 hover:bg-slate-50 font-medium"
                                            >
                                              <Edit2 size={14} className="text-slate-400" />
                                              Edit {personLabel}
                                            </button>
                                          </div>

                                          <div className="py-1">
                                            <div className="px-3.5 py-1 text-[10px] font-bold text-slate-400 uppercase tracking-wider">
                                              Lifecycle Actions
                                            </div>
                                            {(person.student_status || 'active').toLowerCase() !== 'active' ? (
                                              <button
                                                onClick={() => { setActiveMenuPersonId(null); handleOpenStatusModal(person, 'active'); }}
                                                className="w-full px-3.5 py-2 flex items-center gap-2.5 text-emerald-600 hover:bg-emerald-50 font-semibold"
                                              >
                                                <CheckCircle2 size={14} />
                                                Reactivate {personLabel}
                                              </button>
                                            ) : (
                                              <>
                                                <button
                                                  onClick={() => { setActiveMenuPersonId(null); handleOpenStatusModal(person, 'graduated'); }}
                                                  className="w-full px-3.5 py-2 flex items-center gap-2.5 text-indigo-600 hover:bg-indigo-50 font-medium"
                                                >
                                                  <GraduationCap size={14} />
                                                  Mark Program Completed
                                                </button>
                                                <button
                                                  onClick={() => { setActiveMenuPersonId(null); handleOpenStatusModal(person, 'left_college'); }}
                                                  className="w-full px-3.5 py-2 flex items-center gap-2.5 text-orange-600 hover:bg-orange-50 font-medium"
                                                >
                                                  <LogOut size={14} />
                                                  Mark as Left College
                                                </button>
                                                <button
                                                  onClick={() => { setActiveMenuPersonId(null); handleOpenStatusModal(person, 'left_hostel'); }}
                                                  className="w-full px-3.5 py-2 flex items-center gap-2.5 text-amber-600 hover:bg-amber-50 font-medium"
                                                >
                                                  <Home size={14} />
                                                  Mark as Left Hostel
                                                </button>
                                                <button
                                                  onClick={() => { setActiveMenuPersonId(null); handleOpenStatusModal(person, 'suspended'); }}
                                                  className="w-full px-3.5 py-2 flex items-center gap-2.5 text-rose-600 hover:bg-rose-50 font-medium"
                                                >
                                                  <AlertOctagon size={14} />
                                                  Suspend {personLabel}
                                                </button>
                                              </>
                                            )}
                                          </div>

                                          <div className="py-1">
                                            <button
                                              onClick={() => { setActiveMenuPersonId(null); handleDelete(person.id, person.name); }}
                                              className="w-full px-3.5 py-2 flex items-center gap-2.5 text-red-600 hover:bg-red-50 font-medium"
                                            >
                                              <Trash2 size={14} />
                                              Delete {personLabel}
                                            </button>
                                          </div>
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                ) : (
                                  <div className="flex justify-end items-center space-x-2">
                                    <button
                                      onClick={() => handleEdit(person)}
                                      className="p-1.5 text-slate-400 hover:text-blue-600 hover:bg-blue-50 rounded-lg transition-all"
                                      title={`Edit ${personLabel}`}
                                    >
                                      <Edit2 size={16} />
                                    </button>
                                    <button
                                      onClick={() => handleDelete(person.id, person.name)}
                                      className="p-1.5 text-slate-400 hover:text-rose-600 hover:bg-rose-50 rounded-lg transition-all"
                                      title={`Delete ${personLabel}`}
                                    >
                                      <Trash2 size={16} />
                                    </button>
                                  </div>
                                )}
                              </td>
                            )}
                          </tr>
                        ))
                      )}
                    </tbody>
                  </table>
                </div>
              </div>

              {/* Pagination info */}
              <div className="mt-4 flex items-center justify-between text-xs text-slate-500 font-medium bg-white p-4 rounded-xl border border-slate-200 shadow-sm">
                <div>
                  Showing <span className="font-bold text-slate-800">{filteredUsers.length ? pageStart + 1 : 0}</span> to <span className="font-bold text-slate-800">{Math.min(pageStart + peoplePerPage, filteredUsers.length)}</span> of <span className="font-bold text-slate-800">{filteredUsers.length}</span> results
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setCurrentPage((page) => Math.max(1, page - 1))}
                    disabled={visiblePage === 1}
                    className="px-3 py-1.5 border border-slate-200 rounded-lg transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Previous
                  </button>
                  <span className="px-2 font-bold text-slate-700">Page {visiblePage} of {totalPages}</span>
                  <button
                    type="button"
                    onClick={() => setCurrentPage((page) => Math.min(totalPages, page + 1))}
                    disabled={visiblePage === totalPages}
                    className="px-3 py-1.5 border border-slate-200 rounded-lg transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    Next
                  </button>
                </div>
              </div>
            </>
          )}
        </>
      )}

      {/* Registration Modal */}
      {isModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl shadow-xl w-full max-w-md overflow-hidden max-h-[90vh] flex flex-col">
            <div className="flex justify-between items-center px-6 py-4 border-b border-slate-100 shrink-0 bg-white z-10">
              <h2 className="text-xl font-bold text-slate-800">{isEditing ? `Edit ${personLabel}` : `Add New ${personLabel}`}</h2>
              <button onClick={() => setIsModalOpen(false)} className="text-slate-400 hover:text-slate-600">
                <X size={24} />
              </button>
            </div>

            <form onSubmit={handleSubmit} className="flex flex-col flex-1 min-h-0 overflow-hidden">
              <div className="p-6 space-y-6 overflow-y-auto flex-1">
                <div className="flex flex-col items-center justify-center space-y-4">
                <div className="relative group cursor-pointer">
                  <div className="w-32 h-32 rounded-full bg-slate-100 flex items-center justify-center overflow-hidden border-2 border-dashed border-slate-300 group-hover:border-blue-500 transition-colors">
                    {formData.photoPreview ? (
                      <img src={formData.photoPreview} alt="Preview" className="w-full h-full object-cover" />
                    ) : (
                      <div className="text-center p-4">
                        <Camera className="mx-auto text-slate-400 mb-2" size={32} />
                        <span className="text-xs text-slate-400">Upload Photo</span>
                      </div>
                    )}
                  </div>
                  <input
                    type="file"
                    accept="image/*"
                    onChange={handleImageChange}
                    className="absolute inset-0 w-full h-full opacity-0 cursor-pointer"
                  />
                </div>
                <p className="text-sm text-slate-500">Click to upload a clear face photo</p>
              </div>

              <div className="space-y-2">
                <label className="text-sm font-medium text-slate-700">
                  {nameHeader || `${personLabel} Name`}
                  <span className="text-red-500 ml-1">*</span>
                </label>
                <div className="relative">
                  <User className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" size={18} />
                  <input
                    type="text"
                    value={formData.name || ''}
                    onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                    placeholder={`Enter ${nameHeader || `${personLabel} Name`}`}
                    className="w-full pl-10 pr-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                    required
                  />
                </div>
              </div>

              {registrationColumns.length === 0 && (
                <p className="rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
                  No registration fields are configured for this business. Ask the Superadmin to configure the Faces form or upload an Excel file to synchronize its columns.
                </p>
              )}

              {/* Phone Field */}
              {phoneField && <div className="space-y-2">
                <label className="text-sm font-medium text-slate-700">
                  {phoneField.label || 'Phone'}
                  {phoneField.required && <span className="text-red-500 ml-1">*</span>}
                </label>
                <InternationalPhoneInput
                  value={formData.phone || ''}
                  onChange={(phone) => setFormData({ ...formData, phone })}
                  required={phoneField.required}
                />
              </div>}

              {/* Dynamic Fields Rendering */}
              <div className="space-y-4">
                {registrationColumns.map((col, idx) => {
                  const fieldKey = col.key || col.field;
                  // Skip core fields to prevent duplication, and skip room/class/year fields for hostel since they are rendered canonically
                  if (isNameField(col) || isPhoneField(col) || isClassField(col) || (isHostel && (isBranchField(col) || isAcademicYearField(col)))) return null;

                  const inputType = col.type || 'text';
                  const options = Array.isArray(col.options) ? col.options : [];

                  return (
                    <div key={fieldKey || idx} className="space-y-2">
                      <label className="text-sm font-medium text-slate-700">
                        {col.label}
                        {col.required && <span className="text-red-500 ml-1">*</span>}
                        <span className="ml-2 rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-500">
                          {registrationFieldTypeLabel(inputType)}
                        </span>
                      </label>
                      {inputType === 'multiselect' ? (
                        <select
                          multiple
                          value={Array.isArray(formData[fieldKey]) ? formData[fieldKey] : []}
                          onChange={(e) => setFormData({
                            ...formData,
                            [fieldKey]: Array.from(e.target.selectedOptions, option => option.value)
                          })}
                          className="w-full px-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                          required={col.required}
                        >
                          {options.map(option => <option key={String(option)} value={option}>{option}</option>)}
                        </select>
                      ) : ['select', 'dropdown'].includes(inputType) ? (
                        <SearchableSelect
                          value={formData[fieldKey] || ''}
                          onChange={(e) => setFormData({
                            ...formData,
                            [fieldKey]: e.target.value
                          })}
                          className="w-full px-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                          required={col.required}
                        >
                          <option value="">-- Select {col.label} --</option>
                          {options.map(option => <option key={String(option)} value={option}>{option}</option>)}
                        </SearchableSelect>
                      ) : isContactPhoneField(col) ? (
                        <InternationalPhoneInput
                          value={formData[fieldKey] || ''}
                          onChange={(phone) => setFormData({ ...formData, [fieldKey]: phone })}
                          required={col.required}
                        />
                      ) : (
                        <input
                          type={inputType}
                          value={formData[fieldKey] || ''}
                          onChange={(e) => setFormData({ ...formData, [fieldKey]: e.target.value })}
                          placeholder={`Enter ${col.label}`}
                          className="w-full px-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                          required={col.required}
                        />
                      )}
                    </div>
                  );
                })}

                {/* Canonical Branch & Academic Year Selection for Hostel Residents */}
                {isHostel && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div className="space-y-2">
                      <label className="text-sm font-medium text-slate-700">
                        {branchField?.label || 'Branch'} <span className="text-red-500 ml-1">*</span>
                      </label>
                      <div className="relative">
                        <SearchableSelect
                          value={formData.branch || ''}
                          onChange={(e) => {
                            const val = e.target.value;
                            const nextBranch = (configuredBranches || []).find(
                              (b) => String(b?.name || '').trim().toLowerCase() === val.trim().toLowerCase()
                                || (b?.code && String(b.code).trim().toLowerCase() === val.trim().toLowerCase()),
                            );
                            const maxYr = nextBranch ? Math.max(1, Number(nextBranch.duration_years) || 4) : null;
                            setFormData(prev => ({
                              ...prev,
                              branch: val,
                              department: val,
                              Department: val,
                              academic_year: (maxYr && prev.academic_year && Number(prev.academic_year) > maxYr) ? '' : prev.academic_year,
                            }));
                          }}
                          className="w-full px-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                          required
                        >
                          <option value="">-- Select Branch --</option>
                          {hostelBranchOptions.map(br => (
                            <option key={br} value={br}>{br}</option>
                          ))}
                        </SearchableSelect>
                      </div>
                    </div>

                    <div className="space-y-2">
                      <label className="text-sm font-medium text-slate-700">
                        Academic Year
                      </label>
                      <div className="relative">
                        <SearchableSelect
                          value={formData.academic_year || ''}
                          onChange={(e) => setFormData(prev => ({
                            ...prev,
                            academic_year: e.target.value,
                            year: e.target.value,
                            class_year: e.target.value,
                          }))}
                          className="w-full px-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                        >
                          <option value="">-- Not Set / Completed --</option>
                          {hostelModalYearOptions.map(yr => (
                            <option key={yr} value={yr}>Year {yr}</option>
                          ))}
                        </SearchableSelect>
                      </div>
                    </div>
                  </div>
                )}

                {/* Simplified Class Selection - Hidden for Hostels where allocations are done on the floor map */}
                {classField && !isHostel && (
                  <div className="space-y-2">
                    <label className="text-sm font-medium text-slate-700">
                      {classField.label || `Select ${groupLabel}`}
                      {(requiresClassroomAllocation || classField.required) && <span className="text-red-500 ml-1">*</span>}
                    </label>
                    <div className="relative">
                      <SearchableSelect
                        value={formData.class_id != null ? String(formData.class_id) : ''}
                        onChange={(e) => {
                          const cid = e.target.value;
                          const sel = vendorClasses.find(c => String(c.id) === String(cid));
                          const classKey = normalizedFieldKey(classField);
                          if (sel) {
                            const classDisplayValue = sel.label || [sel.class_year, sel.branch, sel.division].filter(Boolean).join(' ');
                            setFormData(prev => ({
                              ...prev,
                              ...(classKey && classKey !== 'class_id' ? { [classKey]: classDisplayValue } : {}),
                              class_id: String(cid),
                              class_year: sel.class_year,
                              division: sel.division,
                              branch: sel.branch,
                              Section: sel.division, // Compatibility
                              Department: sel.branch // Compatibility
                            }));
                          } else {
                            setFormData(prev => ({
                              ...prev,
                              ...(classKey && classKey !== 'class_id' ? { [classKey]: '' } : {}),
                              class_id: cid ? String(cid) : '',
                            }));
                          }
                        }}
                        className="w-full px-4 py-2 bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                        required={requiresClassroomAllocation || classField.required}
                      >
                        <option value="">{isHostel ? `-- None (Allocate Later) --` : `-- Choose ${groupLabel} --`}</option>
                        {vendorClasses.map(c => (
                          <option key={c.id} value={String(c.id)}>
                            {c.label || `${c.class_year} - ${c.branch} (${c.division})`}
                          </option>
                        ))}
                      </SearchableSelect>
                    </div>
                  </div>
                )}
              </div>
            </div>

              <div className="flex gap-3 p-4 border-t border-slate-100 bg-slate-50/80 shrink-0">
                <button
                  type="button"
                  onClick={() => setIsModalOpen(false)}
                  className="flex-1 px-4 py-2.5 bg-white border border-slate-200 rounded-xl text-slate-600 hover:bg-slate-50 font-semibold text-sm shadow-sm transition-all"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting || !formData.name}
                  className="flex-1 px-4 py-2.5 bg-blue-600 text-white rounded-xl hover:bg-blue-700 font-semibold text-sm disabled:opacity-50 disabled:cursor-not-allowed shadow-sm transition-all"
                >
                  {submitting ? 'Saving...' : (isEditing ? 'Save Changes' : `Register ${personLabel}`)}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Imported registration column manager */}
      {isFieldManagerOpen && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-sm">
          <div className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl">
            <div className="flex shrink-0 items-start justify-between border-b border-slate-100 bg-slate-50/70 px-6 py-4">
              <div>
                <div className="flex items-center gap-2">
                  <Type size={20} className="text-blue-600" />
                  <h2 className="text-xl font-bold text-slate-800">Registration Fields</h2>
                </div>
                <p className="mt-1 text-xs text-slate-500">
                  These are the columns saved from the latest Excel import. Their types control the table and the {personLabel.toLowerCase()} edit form.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setIsFieldManagerOpen(false)}
                disabled={fieldManagerSaving}
                className="rounded-lg p-2 text-slate-400 transition-colors hover:bg-slate-200 hover:text-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                aria-label="Close registration field manager"
              >
                <X size={20} />
              </button>
            </div>

            <div className="flex-1 space-y-3 overflow-y-auto p-6">
              {editableRegistrationFields.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 px-6 py-10 text-center">
                  <Type size={30} className="mx-auto mb-3 text-slate-300" />
                  <p className="font-semibold text-slate-700">No imported fields are configured yet.</p>
                  <p className="mt-1 text-xs text-slate-500">Upload an Excel or CSV file first; its columns will appear here.</p>
                </div>
              ) : editableRegistrationFields.map((field, fieldIndex) => {
                const typeIsEditable = editableSpreadsheetFieldTypes.some(type => type.value === field.type)
                  && !isNameField(field)
                  && !isPhoneField(field)
                  && !field.is_id
                  && !isClassField(field)
                  && !field.options_source;
                const requiredIsLocked = isNameField(field) || isClassField(field);
                return (
                  <div key={`${field.field}-${fieldIndex}`} className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
                    <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                      <div className="min-w-0 flex-1">
                        <label className="mb-1 block text-[11px] font-bold uppercase tracking-wider text-slate-500">
                          Display label
                        </label>
                        <input
                          type="text"
                          value={field.label}
                          maxLength={160}
                          onChange={(event) => updateManagedField(fieldIndex, { label: event.target.value })}
                          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-semibold text-slate-800 outline-none transition focus:border-blue-500 focus:ring-2 focus:ring-blue-500/15"
                        />
                        <div className="mt-1 flex items-center gap-2 text-[11px] text-slate-400">
                          <span>Excel/system key:</span>
                          <code className="rounded bg-slate-200/70 px-1.5 py-0.5 text-slate-600">{field.field}</code>
                        </div>
                      </div>

                      <div className="shrink-0">
                        <div className="mb-1 flex items-center justify-between gap-3">
                          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-500">Data type</span>
                          <span className="rounded-full bg-blue-50 px-2 py-0.5 text-[10px] font-bold text-blue-700">
                            {registrationFieldTypeLabel(field.type)}
                          </span>
                        </div>
                        {typeIsEditable ? (
                          <div className="flex items-center gap-1 rounded-lg bg-slate-200/80 p-1">
                            {editableSpreadsheetFieldTypes.map(type => (
                              <button
                                key={type.value}
                                type="button"
                                onClick={() => updateManagedField(fieldIndex, { type: type.value })}
                                className={`rounded-md px-2.5 py-1.5 text-xs font-semibold transition-all ${
                                  field.type === type.value
                                    ? 'bg-white text-blue-600 shadow-sm'
                                    : 'text-slate-600 hover:text-slate-900'
                                }`}
                              >
                                {type.label}
                              </button>
                            ))}
                          </div>
                        ) : (
                          <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-500">
                            Managed by the system configuration
                          </div>
                        )}
                      </div>
                    </div>

                    <div className="mt-3 flex items-center gap-5 border-t border-slate-200/80 pt-3">
                      <label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-700">
                        <input
                          type="checkbox"
                          checked={requiredIsLocked || field.required}
                          disabled={requiredIsLocked}
                          onChange={(event) => updateManagedField(fieldIndex, { required: event.target.checked })}
                          className="h-4 w-4 rounded border-slate-300 text-blue-600 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
                        />
                        Required during registration{requiredIsLocked ? ' (system)' : ''}
                      </label>
                    </div>

                    {field.type === 'select' && !field.options_source && (
                      <div className="mt-3 border-t border-slate-200/80 pt-3">
                        <div className="mb-2 flex items-center justify-between gap-3">
                          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
                            Dropdown options ({field.options.length})
                          </span>
                          <span className="text-[10px] text-slate-400">Used when adding or editing a record</span>
                        </div>
                        <div className="mb-2 flex max-h-24 flex-wrap gap-1.5 overflow-y-auto">
                          {field.options.map((option, optionIndex) => (
                            <span key={`${option}-${optionIndex}`} className="inline-flex items-center gap-1 rounded-full border border-blue-200 bg-blue-50 px-2 py-1 text-xs font-medium text-blue-700">
                              {option}
                              <button
                                type="button"
                                onClick={() => removeManagedFieldOption(fieldIndex, optionIndex)}
                                className="ml-0.5 text-blue-400 hover:text-blue-800"
                                aria-label={`Remove ${option}`}
                              >
                                <X size={12} />
                              </button>
                            </span>
                          ))}
                        </div>
                        <div className="flex gap-2">
                          <input
                            type="text"
                            value={field.optionDraft}
                            maxLength={160}
                            placeholder="Add a dropdown option"
                            onChange={(event) => updateManagedField(fieldIndex, { optionDraft: event.target.value })}
                            onKeyDown={(event) => {
                              if (event.key === 'Enter') {
                                event.preventDefault();
                                addManagedFieldOption(fieldIndex);
                              }
                            }}
                            className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-700 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-500/15"
                          />
                          <button
                            type="button"
                            onClick={() => addManagedFieldOption(fieldIndex)}
                            className="rounded-lg bg-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 transition hover:bg-slate-300"
                          >
                            Add option
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}

              {fieldManagerError && (
                <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm font-medium text-rose-700">
                  {fieldManagerError}
                </div>
              )}
            </div>

            <div className="flex shrink-0 items-center justify-end gap-3 border-t border-slate-100 bg-slate-50/80 px-6 py-4">
              <button
                type="button"
                onClick={() => setIsFieldManagerOpen(false)}
                disabled={fieldManagerSaving}
                className="rounded-xl border border-slate-200 bg-white px-5 py-2.5 text-sm font-semibold text-slate-600 transition hover:bg-slate-100 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={saveManagedFields}
                disabled={fieldManagerSaving || editableRegistrationFields.length === 0}
                className="rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white shadow-lg shadow-blue-500/20 transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {fieldManagerSaving ? 'Saving...' : 'Save field types'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Bulk Import Modal */}
      {isBulkImportModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm">
          <div className={`bg-white rounded-2xl w-full ${bulkImportProgress === 'mapping' ? 'max-w-2xl' : 'max-w-md'} shadow-2xl overflow-hidden border border-slate-200 transition-all`}>
            <div className="px-6 py-4 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
              <h2 className="text-xl font-bold text-slate-800">
                {bulkImportProgress === 'mapping' ? 'Map Spreadsheet Headers & Types' : `Bulk Import ${peopleLabel}`}
              </h2>
              <button
                onClick={() => {
                  setIsBulkImportModalOpen(false);
                  setBulkImportError(null);
                  setBulkImportProgress(null);
                  setBulkMappingRequest(null);
                  setBulkImportPhase(requiresClassroomAllocation ? 'cards' : 'upload');
                  setSelectedBulkClass(null);
                  setBulkImportBranch('');
                  setBulkImportYear('');
                }}
                className="p-2 hover:bg-slate-200 rounded-lg transition-colors"
              >
                <X size={20} className="text-slate-500" />
              </button>
            </div>

            <div className={`p-8 text-center ${bulkImportPhase === 'cards' || bulkImportProgress === 'mapping' ? 'max-h-[75vh] overflow-y-auto' : ''}`}>
              {bulkImportPhase === 'cards' ? (
                <>
                  <BookOpen size={48} className="mx-auto text-blue-500 mb-4 opacity-80" />
                  <h3 className="text-lg font-bold text-slate-800 mb-2">Select Target {groupLabel}</h3>
                  <p className="text-sm text-slate-500 mb-6">Which {groupLabel.toLowerCase()} are these {peopleLabel.toLowerCase()} from? Their records will be auto-assigned to this {groupLabel.toLowerCase()}.</p>

                  <div className="grid grid-cols-1 gap-3">
                    {vendorClasses.map((cls) => (
                      <button
                        key={cls.id}
                        onClick={() => {
                          setSelectedBulkClass(cls);
                          setBulkImportPhase('upload');
                        }}
                        className="flex flex-col items-start p-4 bg-slate-50 hover:bg-white border border-slate-200 hover:border-blue-400 rounded-xl transition-all group text-left shadow-sm hover:shadow-md"
                      >
                        <div className="flex items-center justify-between w-full mb-1">
                          <span className="font-bold text-slate-800 group-hover:text-blue-600 transition-colors">
                            {cls.session_code ? `${cls.session_code} · ` : ''}{cls.program_code || cls.branch} · Year {cls.year_of_study || cls.class_year} ({cls.division})
                          </span>
                          <span className="text-[10px] bg-blue-100 text-blue-700 px-2 py-0.5 rounded-full font-bold">SELECT</span>
                        </div>
                        <span className="text-xs text-slate-500">{cls.subjects || 'Multiple Subjects'}</span>
                      </button>
                    ))}

                    {(!requiresClassroomAllocation || vendorClasses.length === 0 || academicImportEnabled) && <button
                      onClick={() => {
                        setSelectedBulkClass(null);
                        setBulkImportPhase('upload');
                      }}
                      className="flex items-center justify-center p-4 border border-dashed border-slate-300 rounded-xl hover:border-slate-400 hover:bg-slate-50 transition-all text-slate-500 text-sm font-medium"
                    >
                      {academicImportEnabled ? `Upload Mixed ${isHostel ? 'Resident' : 'Academic'} File` : `Skip ${groupLabel} Assignment (Upload All)`}
                    </button>}
                  </div>
                </>
              ) : !bulkImportProgress ? (
                <>
                  {requiresClassroomAllocation && vendorClasses.length > 0 && <button
                    onClick={() => setBulkImportPhase('cards')}
                    className="flex items-center gap-1.5 text-xs font-bold text-blue-600 hover:text-blue-700 mb-6 transition-colors"
                  >
                    <ChevronLeft size={14} /> Back to {groupLabel} Selection
                  </button>}

                  <div className="w-20 h-20 bg-blue-50 rounded-3xl flex items-center justify-center mx-auto mb-6 text-blue-600 ring-4 ring-blue-50/50">
                    <Upload size={32} />
                  </div>
                  <h3 className="text-lg font-semibold text-slate-800 mb-2">Upload {selectedBulkClass ? `${selectedBulkClass.class_year} - ${selectedBulkClass.branch}` : 'Registration'} File</h3>
                  <p className="text-slate-500 text-sm mb-5 leading-relaxed">
                    {selectedBulkClass
                      ? `Select the Excel/CSV file for ${peopleLabel.toLowerCase()} of ${selectedBulkClass.class_year} ${selectedBulkClass.division}.`
                      : `Upload a CSV or Excel file containing your ${peopleLabel.toLowerCase()} data. Headers will be reviewed and mapped before importing.`
                    }
                  </p>

                  {supportsBranchYearFlow && (
                    <div className="text-left mb-5 p-3.5 rounded-xl bg-indigo-50/60 border border-indigo-200 space-y-3">
                      <div className="text-xs font-bold text-indigo-900">
                        Default {isTuition ? 'Program / Branch' : 'Branch'} & Academic Year (Overrides Excel)
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        <div>
                          <label className="block text-[11px] font-semibold text-slate-600 mb-1">{isTuition ? 'Program / Branch' : 'Branch'}</label>
                          {configuredBranches.length > 0 ? (
                            <SearchableSelect
                              value={bulkImportBranch}
                              onChange={(e) => {
                                setBulkImportBranch(e.target.value);
                                setBulkImportYear('');
                              }}
                              className="w-full px-2.5 py-1.5 text-xs bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
                            >
                              <option value="">Use Excel column</option>
                              {configuredBranches.map(b => {
                                const val = isTuition ? (b.code || b.name) : b.name;
                                const lbl = isTuition && b.code ? `${b.code} · ${b.name}` : b.name;
                                return (
                                  <option key={b.id} value={val}>
                                    {lbl} ({b.duration_years} yrs)
                                  </option>
                                );
                              })}
                            </SearchableSelect>
                          ) : (
                            <input
                              type="text"
                              value={bulkImportBranch}
                              onChange={(e) => setBulkImportBranch(e.target.value)}
                              placeholder={isTuition ? 'Optional (add in Batches)' : 'Optional (configure in Branches)'}
                              className="w-full px-2.5 py-1.5 text-xs bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
                            />
                          )}
                        </div>
                        <div>
                          <label className="block text-[11px] font-semibold text-slate-600 mb-1">Academic Year</label>
                          <SearchableSelect
                            value={bulkImportYear}
                            onChange={(e) => setBulkImportYear(e.target.value)}
                            className="w-full px-2.5 py-1.5 text-xs bg-white border border-slate-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
                          >
                            <option value="">Use Excel column</option>
                            {Array.from(
                              { length: Number(selectedBulkImportBranchObj?.duration_years) || 6 },
                              (_, idx) => idx + 1
                            ).map(yr => (
                              <option key={yr} value={String(yr)}>Year {yr}</option>
                            ))}
                          </SearchableSelect>
                        </div>
                      </div>
                      <p className="text-[11px] text-indigo-700 leading-snug">
                        Selected {isTuition ? 'Program/Branch' : 'Branch'} and Year take priority and overwrite any corresponding values in the Excel file.
                      </p>
                    </div>
                  )}

                  <div className="flex flex-col gap-3">
                    <label className="flex items-center justify-center gap-2 w-full py-3 px-4 bg-blue-600 text-white rounded-xl hover:bg-blue-700 transition-all cursor-pointer font-medium shadow-lg shadow-blue-500/30">
                      <input
                        type="file"
                        className="hidden"
                        accept=".csv, .xls, .xlsx"
                        onChange={async (e) => {
                          const file = e.target.files[0];
                          if (!file) return;
                          await handleSpreadsheetFileSelected(file);
                          e.target.value = '';
                        }}
                      />
                      <Upload size={18} />
                      Select File
                    </label>
                    {academicImportEnabled && <button type="button" onClick={downloadAcademicTemplate} className="w-full py-2.5 px-4 border border-slate-200 text-slate-700 rounded-xl hover:bg-slate-50 text-sm font-semibold">
                      Download {isHostel ? 'Resident Academic' : 'Academic'} CSV Template
                    </button>}
                  </div>
                </>
              ) : bulkImportProgress === 'inspecting' ? (
                <div className="py-12 flex flex-col items-center">
                  <div className="relative w-16 h-16 mb-6">
                    <div className="absolute inset-0 border-4 border-slate-100 rounded-full"></div>
                    <div className="absolute inset-0 border-4 border-blue-600 rounded-full border-t-transparent animate-spin"></div>
                  </div>
                  <p className="text-slate-700 font-medium">Inspecting Spreadsheet...</p>
                  <p className="text-slate-400 text-sm mt-1">Detecting columns, formats, and sample values</p>
                </div>
              ) : bulkImportProgress === 'mapping' && bulkMappingRequest ? (
                <div className="space-y-4 text-left">
                  <div className="bg-blue-50/70 border border-blue-100 rounded-xl p-3.5 flex items-start gap-3">
                    <div className="p-1.5 bg-blue-100/80 rounded-lg text-blue-600 shrink-0 mt-0.5">
                      <Upload size={16} />
                    </div>
                    <div>
                      <h4 className="text-xs font-bold text-blue-900">
                        File: <span className="font-mono">{bulkMappingRequest.filename}</span> ({bulkMappingRequest.totalRows} records detected)
                      </h4>
                      <p className="text-[11px] text-blue-700 mt-0.5 leading-relaxed">
                        Review each column's type (<strong>Text</strong>, <strong>Numerical</strong>, or <strong>Dropdown</strong>). All types, mappings, and custom dropdown options are automatically remembered and retained for future imports and edits.
                      </p>
                    </div>
                  </div>

                  <div className="max-h-[50vh] space-y-3 overflow-y-auto pr-1">
                    {(bulkMappingRequest.fields || []).map((field) => (
                      <div key={field.header} className="p-3.5 bg-slate-50 hover:bg-slate-50/90 border border-slate-200/90 rounded-xl space-y-2.5 transition-colors">
                        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="font-bold text-slate-800 text-sm">{field.header}</span>
                              {field.required && (
                                <span className="px-1.5 py-0.5 text-[10px] font-bold bg-rose-100 text-rose-700 rounded-full">Required</span>
                              )}
                              <span className="px-1.5 py-0.5 text-[10px] font-medium bg-slate-200 text-slate-700 rounded-full uppercase">
                                {field.type === 'select' ? 'Dropdown' : field.type === 'number' ? 'Numerical' : 'Text'}
                              </span>
                            </div>
                            {field.sample_values && field.sample_values.length > 0 && (
                              <div className="flex items-center gap-1.5 mt-1 text-xs text-slate-500 flex-wrap">
                                <span className="text-slate-400 font-medium text-[11px]">Preview:</span>
                                {field.sample_values.slice(0, 4).map((sample, sIdx) => (
                                  <span key={sIdx} className="px-1.5 py-0.5 bg-white border border-slate-200 rounded text-slate-600 font-mono text-[11px]">
                                    {String(sample)}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>

                          {/* Type Selector Pills */}
                          <div className="flex items-center gap-1 bg-slate-200/80 p-1 rounded-lg self-start sm:self-center shrink-0">
                            <button
                              type="button"
                              onClick={() => updateFieldType(field.header, 'text')}
                              className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-all ${
                                field.type === 'text' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600 hover:text-slate-800'
                              }`}
                            >
                              Text
                            </button>
                            <button
                              type="button"
                              onClick={() => updateFieldType(field.header, 'number')}
                              className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-all ${
                                field.type === 'number' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600 hover:text-slate-800'
                              }`}
                            >
                              Numerical
                            </button>
                            <button
                              type="button"
                              onClick={() => updateFieldType(field.header, 'select')}
                              className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-all ${
                                field.type === 'select' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600 hover:text-slate-800'
                              }`}
                            >
                              Dropdown
                            </button>
                          </div>
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-2 border-t border-slate-200/60">
                          <div>
                            <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                              System Role Mapping
                            </label>
                            <SearchableSelect
                              value={field.role || 'custom'}
                              onChange={(e) => updateFieldRole(field.header, e.target.value)}
                              className="w-full text-xs bg-white border border-slate-200 rounded-lg p-1.5 font-normal text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-500"
                            >
                              <option value="name">Person Name *</option>
                              <option value="phone">Phone / Mobile</option>
                              <option value="email">Email</option>
                              <option value="person_id">Admission / Student / Employee ID</option>
                              <option value="branch">Branch / Stream</option>
                              <option value="department">Department</option>
                              <option value="division">Division / Section</option>
                              <option value="academic_session">Academic Session</option>
                              <option value="program_code">Program Code</option>
                              <option value="year_of_study">Year of Study</option>
                              <option value="semester">Semester</option>
                              <option value="roll_number">Roll Number</option>
                              <option value="designation">Designation</option>
                              <option value="shift">Shift</option>
                              <option value="parent_name">Parent / Guardian Name</option>
                              <option value="parent_phone">Parent / Guardian Phone</option>
                              <option value="custom">Custom Field</option>
                            </SearchableSelect>
                          </div>

                          <div className="flex items-center sm:justify-end gap-2 pt-2 sm:pt-4">
                            <label className="flex items-center gap-2 text-xs font-medium text-slate-700 cursor-pointer">
                              <input
                                type="checkbox"
                                checked={field.required}
                                disabled={field.role === 'name'}
                                onChange={(e) => updateFieldRequired(field.header, e.target.checked)}
                                className="rounded border-slate-300 text-blue-600 focus:ring-blue-500 h-4 w-4"
                              />
                              Required in Registration
                            </label>
                          </div>
                        </div>

                        {/* Options tag editor for Dropdown */}
                        {field.type === 'select' && (
                          <div className="pt-2 border-t border-slate-200/60">
                            <div className="flex items-center justify-between mb-1">
                              <label className="text-[11px] font-semibold text-slate-600">
                                Dropdown Options ({field.options?.length || 0})
                              </label>
                              <span className="text-[10px] text-slate-400">Detected from Excel + custom additions</span>
                            </div>

                            <div className="flex flex-wrap gap-1.5 mb-2 max-h-24 overflow-y-auto">
                              {(field.options || []).map((opt, optIdx) => (
                                <span key={optIdx} className="inline-flex items-center gap-1 px-2 py-0.5 bg-blue-50 text-blue-700 border border-blue-200/70 rounded-full text-xs font-medium">
                                  {opt}
                                  <button
                                    type="button"
                                    onClick={() => removeOptionFromField(field.header, opt)}
                                    className="text-blue-400 hover:text-blue-800 ml-0.5 focus:outline-none"
                                  >
                                    ×
                                  </button>
                                </span>
                              ))}
                              {(!field.options || field.options.length === 0) && (
                                <span className="text-xs text-slate-400 italic">No options defined yet. Add some below.</span>
                              )}
                            </div>

                            <div className="flex gap-2">
                              <input
                                type="text"
                                placeholder="Type option and press Enter..."
                                id={`new-opt-${field.header}`}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter') {
                                    e.preventDefault();
                                    addOptionToField(field.header, e.target.value);
                                    e.target.value = '';
                                  }
                                }}
                                className="text-xs flex-1 bg-white border border-slate-200 rounded-lg px-2.5 py-1.5 text-slate-700 focus:outline-none focus:ring-1 focus:ring-blue-500"
                              />
                              <button
                                type="button"
                                onClick={() => {
                                  const input = document.getElementById(`new-opt-${field.header}`);
                                  if (input && input.value) {
                                    addOptionToField(field.header, input.value);
                                    input.value = '';
                                  }
                                }}
                                className="px-3 py-1 bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-medium rounded-lg transition-colors"
                              >
                                + Add
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>

                  <div className="flex flex-col sm:flex-row items-center justify-between gap-3 pt-3 border-t border-slate-100">
                    <button
                      type="button"
                      onClick={() => {
                        setBulkMappingRequest(null);
                        setBulkImportProgress(null);
                      }}
                      className="w-full sm:w-auto px-4 py-2 text-sm text-slate-600 hover:text-slate-800 bg-slate-100 hover:bg-slate-200 rounded-xl transition-colors font-medium"
                    >
                      Choose Another File
                    </button>
                    <button
                      type="button"
                      onClick={handleConfirmImport}
                      className="w-full sm:w-auto px-6 py-2.5 text-sm font-semibold text-white bg-blue-600 hover:bg-blue-700 rounded-xl shadow-lg shadow-blue-500/20 transition-all flex items-center justify-center gap-2"
                    >
                      Confirm & Import ({bulkMappingRequest.totalRows} Records)
                    </button>
                  </div>
                </div>
              ) : bulkImportProgress === 'uploading' ? (
                <div className="py-12 flex flex-col items-center">
                  <div className="relative w-16 h-16 mb-6">
                    <div className="absolute inset-0 border-4 border-slate-100 rounded-full"></div>
                    <div className="absolute inset-0 border-4 border-blue-600 rounded-full border-t-transparent animate-spin"></div>
                  </div>
                  <p className="text-slate-700 font-medium">Processing File...</p>
                  <p className="text-slate-400 text-sm mt-1">Extracting fields and registering records</p>
                </div>
              ) : (
                <div className="py-12 text-center">
                  <div className="w-20 h-20 bg-green-50 rounded-full flex items-center justify-center mx-auto mb-6 text-green-600 ring-4 ring-green-50/50">
                    <Shield size={32} />
                  </div>
                  <h3 className="text-xl font-bold text-slate-800 mb-2">Import Successful!</h3>
                  <p className="text-slate-500">The {peopleLabel.toLowerCase()} list is being updated.</p>
                </div>
              )}

              {bulkImportError && (
                <div className="mt-6 p-4 bg-red-50 border border-red-100 rounded-xl flex items-start gap-3 text-left">
                  <div className="text-red-500 mt-0.5">
                    <X size={18} />
                  </div>
                  <div>
                    <p className="text-red-800 text-sm font-semibold mb-0.5">Import Error</p>
                    <p className="text-red-600 text-xs leading-relaxed">{bulkImportError}</p>
                  </div>
                </div>
              )}
            </div>

            <div className="px-6 py-4 bg-slate-50/50 border-t border-slate-100 text-center">
              <p className="text-[10px] text-slate-400 uppercase tracking-widest font-bold">
                Supported: CSV, XLS, XLSX
              </p>
            </div>
          </div>
        </div>
      )}

      {isFacultyUploadModalOpen && (
        <div className="fixed inset-0 bg-slate-900/60 backdrop-blur-sm z-50 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-md overflow-hidden">
            <div className="flex items-center justify-between px-6 py-4 border-b border-slate-100">
              <div>
                <h2 className="text-lg font-bold text-slate-800">Upload {staffLabel} Logins</h2>
                <p className="text-xs text-slate-500 mt-0.5">Extracts emails and creates passwordless {staffLabel.toLowerCase()} accounts</p>
              </div>
              <button onClick={() => { setIsFacultyUploadModalOpen(false); setFacultyUploadProgress(null); setFacultyUploadResult(null); setFacultyUploadError(null); }} className="p-2 rounded-lg hover:bg-slate-100 transition-colors">
                <X size={20} className="text-slate-500" />
              </button>
            </div>

            <div className="p-6">
              {!facultyUploadProgress && (
                <>
                  <p className="text-slate-500 text-sm mb-6 leading-relaxed">
                    Upload a CSV or Excel file containing {staffLabel.toLowerCase()} data. Any cell with an <strong>@ symbol</strong> will be treated as an email and a {staffLabel.toLowerCase()} login will be created for it.
                    <br /><br />
                    Accounts use Google sign-in. If Google is unavailable, the {staffLabel.toLowerCase()} can request a single-use email code valid for five minutes.
                  </p>
                  <label className="flex items-center justify-center gap-2 w-full py-3 px-4 bg-indigo-600 text-white rounded-xl hover:bg-indigo-700 transition-all cursor-pointer font-medium shadow-lg shadow-indigo-500/30">
                    <input
                      type="file"
                      className="hidden"
                      accept=".csv, .xls, .xlsx"
                      onChange={async (e) => {
                        const file = e.target.files[0];
                        if (!file) return;
                        const formData = new FormData();
                        formData.append('file', file);
                        setFacultyUploadProgress('uploading');
                        setFacultyUploadError(null);
                        try {
                          const res = await axios.post(`${API_URL}/bulk-registration/upload-faculty`, formData, {
                            headers: { 'Content-Type': 'multipart/form-data' }
                          });
                          if (res.data.success) {
                            setFacultyUploadResult(res.data);
                            setFacultyUploadProgress('success');
                            fetchFacultyLogins();
                          } else {
                            setFacultyUploadError(res.data.error || 'Upload failed');
                            setFacultyUploadProgress(null);
                          }
                        } catch (err) {
                          setFacultyUploadError(err.response?.data?.error || 'Connection error');
                          setFacultyUploadProgress(null);
                        }
                      }}
                    />
                    <Upload size={18} />
                    Select File
                  </label>
                </>
              )}

              {facultyUploadProgress === 'uploading' && (
                <div className="py-12 flex flex-col items-center">
                  <div className="relative w-16 h-16 mb-6">
                    <div className="absolute inset-0 border-4 border-slate-100 rounded-full"></div>
                    <div className="absolute inset-0 border-4 border-indigo-600 rounded-full border-t-transparent animate-spin"></div>
                  </div>
                  <p className="text-slate-700 font-medium">Extracting emails & creating logins...</p>
                </div>
              )}

              {facultyUploadProgress === 'success' && facultyUploadResult && (
                <div className="py-8 text-center">
                  <div className="w-16 h-16 bg-green-50 rounded-full flex items-center justify-center mx-auto mb-4 text-green-600 ring-4 ring-green-50/50">
                    <Shield size={28} />
                  </div>
                  <h3 className="text-lg font-bold text-slate-800 mb-1">Logins Created!</h3>
                  <p className="text-slate-500 text-sm">{facultyUploadResult.message}</p>
                  <p className="text-xs text-slate-400 mt-2">{staffPluralLabel} can now sign in with Google or request a one-time email code.</p>
                  <button
                    onClick={() => { setIsFacultyUploadModalOpen(false); setFacultyUploadProgress(null); setFacultyUploadResult(null); }}
                    className="mt-6 px-6 py-2 bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 transition-all font-medium text-sm"
                  >
                    Done
                  </button>
                </div>
              )}

              {facultyUploadError && (
                <div className="mt-4 p-4 bg-red-50 border border-red-100 rounded-xl flex items-start gap-3 text-left">
                  <X size={18} className="text-red-500 mt-0.5 shrink-0" />
                  <div>
                    <p className="text-red-800 text-sm font-semibold mb-0.5">Upload Error</p>
                    <p className="text-red-600 text-xs leading-relaxed">{facultyUploadError}</p>
                  </div>
                </div>
              )}
            </div>

            <div className="px-6 py-4 bg-slate-50/50 border-t border-slate-100 text-center">
              <p className="text-[10px] text-slate-400 uppercase tracking-widest font-bold">Supported: CSV, XLS, XLSX</p>
            </div>
          </div>
        </div>
      )}
      {/* Add staff (single) modal. The API retains the legacy faculty role. */}
      {isAddFacultyModalOpen && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm">
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: 20 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            className="bg-white rounded-2xl w-full max-w-lg shadow-2xl overflow-hidden border border-slate-200"
          >
            <div className="px-6 py-4 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
              <div>
                <h2 className="text-xl font-bold text-slate-800">Add {staffLabel}</h2>
                <p className="text-xs text-slate-500 mt-0.5 uppercase font-bold tracking-tight">Create a new {staffLabel.toLowerCase()} login account</p>
              </div>
              <button onClick={() => setIsAddFacultyModalOpen(false)} className="p-2 hover:bg-slate-200 rounded-lg transition-colors">
                <X size={20} className="text-slate-500" />
              </button>
            </div>

            <form onSubmit={createFacultySingle} className="p-6 space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2">
                  <label className="text-sm font-bold text-slate-700">Full Name</label>
                  <input
                    type="text"
                    value={addFacultyFormData.name}
                    onChange={(e) => setAddFacultyFormData({ ...addFacultyFormData, name: e.target.value })}
                    className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none"
                    placeholder="Enter name"
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-sm font-bold text-slate-700">Phone Number</label>
                  <input
                    type="text"
                    value={addFacultyFormData.phone}
                    onChange={(e) => setAddFacultyFormData({ ...addFacultyFormData, phone: e.target.value })}
                    className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none"
                    placeholder="Enter phone"
                  />
                </div>
              </div>

              <div className="space-y-2">
                <label className="text-sm font-bold text-slate-700">Email <span className="text-red-500">*</span></label>
                <input
                  type="email"
                  required
                  value={addFacultyFormData.email}
                  onChange={(e) => setAddFacultyFormData({ ...addFacultyFormData, email: e.target.value })}
                  className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none font-medium"
                  placeholder={`${staffLabel.toLowerCase()}@example.com`}
                />
              </div>

              <div className="space-y-2">
                <label className="text-sm font-bold text-slate-700">Designation / Role</label>
                <input
                  type="text"
                  value={addFacultyFormData.designation}
                  onChange={(e) => setAddFacultyFormData({ ...addFacultyFormData, designation: e.target.value })}
                  className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none"
                  placeholder="e.g. Professor, HOD"
                />
              </div>

              <p className="rounded-xl border border-indigo-100 bg-indigo-50 px-4 py-3 text-xs text-indigo-700">
                No password is created. The {staffLabel.toLowerCase()} will use Google or a single-use email code.
              </p>

              <div className="flex gap-3 pt-4">
                <button
                  type="button"
                  onClick={() => setIsAddFacultyModalOpen(false)}
                  className="flex-1 px-4 py-3 bg-white border border-slate-200 rounded-xl text-slate-600 hover:bg-slate-50 font-bold"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting || !addFacultyFormData.email}
                  className="flex-1 px-4 py-3 bg-indigo-600 text-white rounded-xl hover:bg-indigo-700 font-bold shadow-lg shadow-indigo-500/30 disabled:opacity-50"
                >
                  {submitting ? 'Creating...' : `Create ${staffLabel}`}
                </button>
              </div>
            </form>
          </motion.div>
        </div>
      )}

      {/* Staff edit modal. */}
      {isFacultyEditModalOpen && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm">
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: 20 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            className="bg-white rounded-2xl w-full max-w-lg shadow-2xl overflow-hidden border border-slate-200"
          >
            <div className="px-6 py-4 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
              <div>
                <h2 className="text-xl font-bold text-slate-800">Edit {staffLabel} Profile</h2>
                <p className="text-xs text-slate-500 mt-0.5 tracking-tight uppercase font-bold">Updating {selectedFaculty?.email}</p>
              </div>
              <button onClick={() => setIsFacultyEditModalOpen(false)} className="p-2 hover:bg-slate-200 rounded-lg transition-colors">
                <X size={20} className="text-slate-500" />
              </button>
            </div>

            <form onSubmit={saveFacultyChanges} className="p-6 space-y-4">
              <div className="grid grid-cols-2 gap-4">
                <div className="space-y-2">
                  <label className="text-sm font-bold text-slate-700">Full Name</label>
                  <input
                    type="text"
                    value={facultyFormData.name}
                    onChange={(e) => setFacultyFormData({ ...facultyFormData, name: e.target.value })}
                    className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none"
                    placeholder="Enter name"
                  />
                </div>
                <div className="space-y-2">
                  <label className="text-sm font-bold text-slate-700">Phone Number</label>
                  <input
                    type="text"
                    value={facultyFormData.phone}
                    onChange={(e) => setFacultyFormData({ ...facultyFormData, phone: e.target.value })}
                    className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none"
                    placeholder="Enter phone"
                  />
                </div>
              </div>

              <div className="space-y-2">
                <label className="text-sm font-bold text-slate-700">Email (Username)</label>
                <input
                  type="email"
                  value={facultyFormData.email}
                  onChange={(e) => setFacultyFormData({ ...facultyFormData, email: e.target.value })}
                  className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none font-medium"
                  placeholder={`${staffLabel.toLowerCase()}@example.com`}
                />
              </div>

              <div className="space-y-2">
                <label className="text-sm font-bold text-slate-700">Designation / Role</label>
                <input
                  type="text"
                  value={facultyFormData.designation}
                  onChange={(e) => setFacultyFormData({ ...facultyFormData, designation: e.target.value })}
                  className="w-full px-4 py-2.5 bg-slate-50 border border-slate-200 rounded-xl focus:ring-2 focus:ring-indigo-500/20 focus:outline-none font-medium"
                  placeholder="e.g. Professor, HOD"
                />
              </div>

              <p className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs text-slate-600">
                Authentication remains passwordless. Updating the email also changes the Google and one-time-code sign-in address.
              </p>

              <div className="flex gap-3 pt-4">
                <button
                  type="button"
                  onClick={() => setIsFacultyEditModalOpen(false)}
                  className="flex-1 px-4 py-3 bg-white border border-slate-200 rounded-xl text-slate-600 hover:bg-slate-50 font-bold"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting}
                  className="flex-1 px-4 py-3 bg-indigo-600 text-white rounded-xl hover:bg-indigo-700 font-bold shadow-lg shadow-indigo-500/30 group"
                >
                  {submitting ? 'Updating...' : 'Save Profile'}
                </button>
              </div>
            </form>
          </motion.div>
        </div>
      )}

      {/* Student/Resident Lifecycle Status Modal (Hostel only) */}
      {isHostel && isStatusModalOpen && statusModalTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-lg overflow-hidden animate-in fade-in zoom-in-95 duration-150">
            <div className="p-6 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
              <div className="flex items-center gap-3">
                <div className={`w-10 h-10 rounded-xl flex items-center justify-center ${
                  statusModalData.status === 'active' ? 'bg-emerald-100 text-emerald-700' :
                  statusModalData.status === 'graduated' ? 'bg-indigo-100 text-indigo-700' :
                  statusModalData.status === 'left_college' ? 'bg-orange-100 text-orange-700' :
                  statusModalData.status === 'left_hostel' ? 'bg-amber-100 text-amber-700' :
                  'bg-rose-100 text-rose-700'
                }`}>
                  {statusModalData.status === 'active' && <CheckCircle2 size={22} />}
                  {statusModalData.status === 'graduated' && <GraduationCap size={22} />}
                  {statusModalData.status === 'left_college' && <LogOut size={22} />}
                  {statusModalData.status === 'left_hostel' && <Home size={22} />}
                  {statusModalData.status === 'suspended' && <AlertOctagon size={22} />}
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-800">
                    {statusModalData.status === 'active' ? `Reactivate ${personLabel}` :
                     statusModalData.status === 'graduated' ? 'Mark Program Completed' :
                     statusModalData.status === 'left_college' ? 'Mark as Left College' :
                     statusModalData.status === 'left_hostel' ? 'Mark as Left Hostel' :
                     `Suspend ${personLabel}`}
                  </h3>
                  <p className="text-xs text-slate-500 font-medium">
                    {statusModalTarget.name} (#{statusModalTarget.display_id || statusModalTarget.id})
                  </p>
                </div>
              </div>
              <button
                onClick={() => setIsStatusModalOpen(false)}
                className="p-1.5 text-slate-400 hover:text-slate-600 rounded-lg"
              >
                <X size={20} />
              </button>
            </div>

            <form onSubmit={handleStatusSubmit} className="p-6 space-y-5">
              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1.5 uppercase tracking-wider">
                  Target Lifecycle Status
                </label>
                <SearchableSelect
                  value={statusModalData.status}
                  onChange={(e) => setStatusModalData(prev => ({ ...prev, status: e.target.value }))}
                  className="w-full px-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 font-medium text-slate-800"
                >
                  <option value="active">Active (Full Access & Attendance)</option>
                  <option value="graduated">Program Completed (Login & Attendance Disabled)</option>
                  <option value="left_college">Left College (Login & Attendance Disabled)</option>
                  <option value="left_hostel">Left Hostel (Hostel Attendance & Occupancy Disabled)</option>
                  <option value="suspended">Suspended (Temporary Access Blocked)</option>
                </SearchableSelect>
              </div>

              <div className={`p-3.5 rounded-xl text-xs leading-relaxed border ${
                statusModalData.status === 'active' ? 'bg-emerald-50 text-emerald-800 border-emerald-200' :
                statusModalData.status === 'left_hostel' ? 'bg-amber-50 text-amber-800 border-amber-200' :
                'bg-slate-50 text-slate-700 border-slate-200'
              }`}>
                {statusModalData.status === 'active' && 'Reactivating will re-enable student login, restore active attendance tracking, and allow new leave requests.'}
                {statusModalData.status === 'graduated' && 'Program completion disables student login and removes them from daily attendance tracking. Academic history, attendance, and parent portal access are preserved.'}
                {statusModalData.status === 'left_college' && 'Disables student portal login and daily attendance tracking. Historical records remain fully archived and accessible.'}
                {statusModalData.status === 'left_hostel' && 'Student will be removed from hostel occupancy and hostel gate pass tracking. If enrolled in college, college account remains active.'}
                {statusModalData.status === 'suspended' && 'Suspends portal login, invalidates active sessions, and disables biometric attendance punches until reactivated.'}
              </div>

              {statusModalData.status !== 'active' && (
                <>
                  <div>
                    <label className="block text-xs font-bold text-slate-700 mb-1.5 uppercase tracking-wider">
                      Effective Date <span className="text-rose-500">*</span>
                    </label>
                    <div className="relative">
                      <Calendar size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                      <input
                        type="date"
                        required
                        value={statusModalData.effective_date}
                        onChange={(e) => setStatusModalData(prev => ({ ...prev, effective_date: e.target.value }))}
                        className="w-full pl-9 pr-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 font-medium text-slate-800"
                      />
                    </div>
                  </div>

                  <div>
                    <label className="block text-xs font-bold text-slate-700 mb-1.5 uppercase tracking-wider">
                      Reason for Status Change <span className="text-rose-500">*</span>
                    </label>
                    <textarea
                      required
                      rows={3}
                      value={statusModalData.reason}
                      onChange={(e) => setStatusModalData(prev => ({ ...prev, reason: e.target.value }))}
                      placeholder="Enter detailed reason for audit records..."
                      className="w-full px-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 text-slate-800 placeholder-slate-400"
                    />

                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {(statusModalData.status === 'graduated' ? [
                        'Completed degree requirements', 'Course completion', 'Final semester passed'
                      ] : statusModalData.status === 'left_college' ? [
                        'College transfer', 'Personal relocation', 'Discontinued course'
                      ] : statusModalData.status === 'left_hostel' ? [
                        'Day scholar conversion', 'Vacated hostel room', 'Completed tenure'
                      ] : [
                        'Disciplinary action', 'Pending inquiry', 'Administrative suspension'
                      ]).map((sug, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setStatusModalData(prev => ({ ...prev, reason: sug }))}
                          className="text-[11px] px-2.5 py-1 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg transition-colors"
                        >
                          + {sug}
                        </button>
                      ))}
                    </div>
                  </div>
                </>
              )}

              <div className="pt-3 border-t border-slate-100 flex items-center justify-end gap-2.5">
                <button
                  type="button"
                  onClick={() => setIsStatusModalOpen(false)}
                  className="px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-100 rounded-xl transition-colors"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={statusSubmitting}
                  className={`px-5 py-2 text-xs font-bold text-white rounded-xl shadow-lg transition-all flex items-center gap-2 ${
                    statusModalData.status === 'active'
                      ? 'bg-emerald-600 hover:bg-emerald-700 shadow-emerald-500/20'
                      : 'bg-blue-600 hover:bg-blue-700 shadow-blue-500/20'
                  }`}
                >
                  {statusSubmitting ? 'Updating...' : 'Confirm Status Change'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Floating Bulk Action Bar (TapInX Hostel & Tuition Bulk Attendance) */}
      {supportsBranchYearFlow && selectedPersonIds.length > 0 && user?.role !== 'faculty' && (
        <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 bg-slate-900/95 backdrop-blur-md text-white px-5 py-3 rounded-2xl shadow-2xl border border-slate-700/70 flex flex-wrap items-center justify-center gap-3 animate-in slide-in-from-bottom-5 duration-200">
          <div className="flex items-center gap-2 pr-3 border-r border-slate-700">
            <span className="w-6 h-6 rounded-full bg-blue-600 text-white text-xs font-bold flex items-center justify-center shadow-inner">
              {selectedPersonIds.length}
            </span>
            <span className="text-xs font-semibold whitespace-nowrap">
              {selectedPersonIds.length === 1 ? `${personLabel} Selected` : `${peopleLabel} Selected`}
            </span>
            <button
              onClick={() => setSelectedPersonIds([])}
              className="ml-2 text-slate-400 hover:text-white text-xs underline cursor-pointer"
            >
              Clear
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setBulkBranchYearForm({ branch: '', academic_year: '' });
                setIsBulkBranchYearModalOpen(true);
              }}
              disabled={bulkDeleteSubmitting}
              className="flex items-center gap-1.5 px-3 py-1.5 bg-blue-600 hover:bg-blue-500 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-blue-900/50 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <GitBranch size={15} />
              <span>{isTuition ? 'Update Program / Year' : 'Update Branch / Year'}</span>
            </button>

            {isHostel && (
              <>
                <button
                  type="button"
                  onClick={() => handleOpenBulkStatusModal('graduated')}
                  disabled={bulkDeleteSubmitting}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-indigo-600 hover:bg-indigo-500 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-indigo-900/50 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <GraduationCap size={15} />
                  <span>Mark Program Completed</span>
                </button>

                <button
                  type="button"
                  onClick={() => handleOpenBulkStatusModal('left_college')}
                  disabled={bulkDeleteSubmitting}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-orange-600 hover:bg-orange-500 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-orange-900/50 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <LogOut size={15} />
                  <span>Mark Left College</span>
                </button>

                <button
                  type="button"
                  onClick={() => handleOpenBulkStatusModal('left_hostel')}
                  disabled={bulkDeleteSubmitting}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-amber-600 hover:bg-amber-500 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-amber-900/50 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <Home size={15} />
                  <span>Mark Left Hostel</span>
                </button>

                <button
                  type="button"
                  onClick={() => handleOpenBulkStatusModal('suspended')}
                  disabled={bulkDeleteSubmitting}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-rose-600 hover:bg-rose-500 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-rose-900/50 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <AlertOctagon size={15} />
                  <span>Suspend</span>
                </button>

                <button
                  type="button"
                  onClick={() => handleOpenBulkStatusModal('active')}
                  disabled={bulkDeleteSubmitting}
                  className="flex items-center gap-1.5 px-3 py-1.5 bg-emerald-600 hover:bg-emerald-500 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-emerald-900/50 cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  <CheckCircle2 size={15} />
                  <span>Reactivate</span>
                </button>
              </>
            )}

            <button
              type="button"
              onClick={handleBulkDelete}
              disabled={bulkDeleteSubmitting}
              className="flex items-center gap-1.5 ml-1 pl-3 pr-3 py-1.5 bg-red-700 hover:bg-red-600 text-white rounded-xl text-xs font-bold transition-all shadow-sm shadow-red-950/50 cursor-pointer disabled:opacity-60 disabled:cursor-wait"
            >
              <Trash2 size={15} />
              <span>{bulkDeleteSubmitting ? 'Deleting...' : 'Delete'}</span>
            </button>
          </div>
        </div>
      )}

      {/* Bulk Lifecycle Status Modal (Hostel only) */}
      {isHostel && isBulkStatusModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-lg overflow-hidden animate-in fade-in zoom-in-95 duration-150">
            <div className="p-6 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
              <div className="flex items-center gap-3">
                <div className={`w-10 h-10 rounded-xl flex items-center justify-center ${
                  bulkStatusData.status === 'active' ? 'bg-emerald-100 text-emerald-700' :
                  bulkStatusData.status === 'graduated' ? 'bg-indigo-100 text-indigo-700' :
                  bulkStatusData.status === 'left_college' ? 'bg-orange-100 text-orange-700' :
                  bulkStatusData.status === 'left_hostel' ? 'bg-amber-100 text-amber-700' :
                  'bg-rose-100 text-rose-700'
                }`}>
                  {bulkStatusData.status === 'active' && <CheckCircle2 size={22} />}
                  {bulkStatusData.status === 'graduated' && <GraduationCap size={22} />}
                  {bulkStatusData.status === 'left_college' && <LogOut size={22} />}
                  {bulkStatusData.status === 'left_hostel' && <Home size={22} />}
                  {bulkStatusData.status === 'suspended' && <AlertOctagon size={22} />}
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-800">
                    {bulkStatusData.status === 'active' ? `Bulk Reactivate ${peopleLabel}` :
                     bulkStatusData.status === 'graduated' ? 'Bulk Mark Program Completed' :
                     bulkStatusData.status === 'left_college' ? `Bulk Mark as Left College` :
                     bulkStatusData.status === 'left_hostel' ? `Bulk Mark as Left Hostel` :
                     `Bulk Suspend ${peopleLabel}`}
                  </h3>
                  <p className="text-xs text-slate-500 font-medium">
                    Applying to <span className="font-bold text-blue-600">{selectedPersonIds.length}</span> selected {peopleLabel.toLowerCase()}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setIsBulkStatusModalOpen(false)}
                className="p-1.5 text-slate-400 hover:text-slate-600 rounded-lg cursor-pointer"
              >
                <X size={20} />
              </button>
            </div>

            <form onSubmit={handleBulkStatusSubmit} className="p-6 space-y-5">
              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1.5 uppercase tracking-wider">
                  Target Lifecycle Status
                </label>
                <SearchableSelect
                  value={bulkStatusData.status}
                  onChange={(e) => setBulkStatusData(prev => ({ ...prev, status: e.target.value }))}
                  className="w-full px-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 font-medium text-slate-800 cursor-pointer"
                >
                  <option value="graduated">Program Completed (Login & Attendance Disabled)</option>
                  <option value="active">Active (Full Access & Attendance Restored)</option>
                  <option value="left_college">Left College (Login & Attendance Disabled)</option>
                  {isHostel && <option value="left_hostel">Left Hostel (Hostel Attendance & Occupancy Disabled)</option>}
                  <option value="suspended">Suspended (Temporary Access Blocked)</option>
                </SearchableSelect>
              </div>

              <div className={`p-3.5 rounded-xl text-xs leading-relaxed border ${
                bulkStatusData.status === 'active' ? 'bg-emerald-50 text-emerald-800 border-emerald-200' :
                bulkStatusData.status === 'left_hostel' ? 'bg-amber-50 text-amber-800 border-amber-200' :
                'bg-slate-50 text-slate-700 border-slate-200'
              }`}>
                {bulkStatusData.status === 'active' && `Reactivating will restore portal login, enable attendance tracking, and allow new leave requests for all ${selectedPersonIds.length} students.`}
                {bulkStatusData.status === 'graduated' && `Program completion disables student login and daily attendance tracking for all ${selectedPersonIds.length} students. Academic history, attendance logs, and parent records are securely archived.`}
                {bulkStatusData.status === 'left_college' && `Disables student portal login and daily attendance tracking for all ${selectedPersonIds.length} students. Historical records remain fully archived.`}
                {bulkStatusData.status === 'left_hostel' && `All ${selectedPersonIds.length} students will be removed from hostel occupancy and hostel gate pass tracking. College enrollment accounts remain active.`}
                {bulkStatusData.status === 'suspended' && `Suspends portal logins, invalidates active sessions, and disables biometric attendance punches for all ${selectedPersonIds.length} students until reactivated.`}
              </div>

              {bulkStatusData.status !== 'active' && (
                <>
                  <div>
                    <label className="block text-xs font-bold text-slate-700 mb-1.5 uppercase tracking-wider">
                      Effective Date <span className="text-rose-500">*</span>
                    </label>
                    <div className="relative">
                      <Calendar size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                      <input
                        type="date"
                        required
                        value={bulkStatusData.effective_date}
                        onChange={(e) => setBulkStatusData(prev => ({ ...prev, effective_date: e.target.value }))}
                        className="w-full pl-9 pr-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 font-medium text-slate-800"
                      />
                    </div>
                  </div>

                  <div>
                    <label className="block text-xs font-bold text-slate-700 mb-1.5 uppercase tracking-wider">
                      Reason for Status Change <span className="text-rose-500">*</span>
                    </label>
                    <textarea
                      required
                      rows={3}
                      value={bulkStatusData.reason}
                      onChange={(e) => setBulkStatusData(prev => ({ ...prev, reason: e.target.value }))}
                      placeholder="Enter program completion reason or audit note..."
                      className="w-full px-3 py-2 text-sm bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500 text-slate-800 placeholder-slate-400"
                    />

                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {(bulkStatusData.status === 'graduated' ? [
                        'Program Completed', 'Completed program requirements', 'Final term passed', 'Completion approved'
                      ] : bulkStatusData.status === 'left_college' ? [
                        'Batch Passed Out', 'College transfer', 'Discontinued course'
                      ] : bulkStatusData.status === 'left_hostel' ? [
                        'Tenure completed', 'Vacated hostel rooms', 'Day scholar conversion'
                      ] : [
                        'Disciplinary action', 'Pending inquiry', 'Administrative suspension'
                      ]).map((sug, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setBulkStatusData(prev => ({ ...prev, reason: sug }))}
                          className="text-[11px] px-2.5 py-1 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg transition-colors cursor-pointer"
                        >
                          + {sug}
                        </button>
                      ))}
                    </div>
                  </div>
                </>
              )}

              <div className="pt-3 border-t border-slate-100 flex items-center justify-end gap-2.5">
                <button
                  type="button"
                  onClick={() => setIsBulkStatusModalOpen(false)}
                  className="px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-100 rounded-xl transition-colors cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={bulkStatusSubmitting}
                  className={`px-5 py-2 text-xs font-bold text-white rounded-xl shadow-lg transition-all flex items-center gap-2 cursor-pointer ${
                    bulkStatusData.status === 'active'
                      ? 'bg-emerald-600 hover:bg-emerald-700 shadow-emerald-500/20'
                      : 'bg-blue-600 hover:bg-blue-700 shadow-blue-500/20'
                  }`}
                >
                  {bulkStatusSubmitting ? 'Updating...' : `Confirm & Apply to ${selectedPersonIds.length} ${peopleLabel}`}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Resident Profile Modal (Hostel only) */}
      {isHostel && isProfileModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl overflow-hidden max-h-[90vh] flex flex-col animate-in fade-in zoom-in-95 duration-150">
            <div className="p-6 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
              <div className="flex items-center gap-4">
                <PersonAvatar person={profileData || profileTarget} large />
                <div>
                  <div className="flex items-center gap-2.5">
                    <h2 className="text-xl font-bold text-slate-800">{(profileData || profileTarget)?.name}</h2>
                    <span className="text-xs font-mono bg-slate-100 text-slate-600 px-2 py-0.5 rounded">
                      #{(profileData || profileTarget)?.display_id || (profileData || profileTarget)?.id}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500 mt-0.5 font-medium">
                    {(profileData || profileTarget)?.department || 'General'}
                    {(profileData || profileTarget)?.custom_data?.branch ? ` • ${(profileData || profileTarget).custom_data.branch}` : ''}
                  </p>
                </div>
              </div>
              <button onClick={() => setIsProfileModalOpen(false)} className="p-1.5 text-slate-400 hover:text-slate-600 rounded-lg">
                <X size={20} />
              </button>
            </div>

            <div className="p-6 overflow-y-auto space-y-6">
              {profileLoading ? (
                <div className="py-12 text-center text-slate-400 text-sm">Loading profile...</div>
              ) : profileData ? (
                <>
                  <div className="p-4 rounded-xl border border-slate-200 bg-slate-50 flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-3">
                      <StatusBadge person={profileData} />
                      <span className={`text-xs px-2.5 py-0.5 rounded-full font-semibold ${
                        profileData.login_enabled
                          ? 'bg-blue-50 text-blue-700 border border-blue-200'
                          : 'bg-slate-200 text-slate-600'
                      }`}>
                        Account: {profileData.login_enabled ? 'Enabled' : 'Disabled'}
                      </span>
                      {profileData.hostel_status && profileData.hostel_status !== 'not_applicable' && (
                        <span className={`text-xs px-2.5 py-0.5 rounded-full font-semibold ${
                          profileData.hostel_status === 'resident'
                            ? 'bg-teal-50 text-teal-700 border border-teal-200'
                            : 'bg-amber-50 text-amber-700 border border-amber-200'
                        }`}>
                          Hostel: {profileData.hostel_status === 'resident' ? 'Resident' : 'Left Hostel'}
                        </span>
                      )}
                    </div>
                    {profileData.exit_date && (
                      <div className="text-xs text-slate-500 font-medium">
                        Effective: <span className="font-bold text-slate-700">{profileData.exit_date}</span>
                      </div>
                    )}
                  </div>

                  {profileData.exit_reason && (
                    <div className="p-3 bg-amber-50/60 border border-amber-200 rounded-xl text-xs text-amber-900">
                      <span className="font-bold">Deactivation Reason:</span> {profileData.exit_reason}
                    </div>
                  )}

                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                    <div className="p-3 bg-white border border-slate-200 rounded-xl shadow-xs">
                      <div className="text-[10px] font-bold text-slate-400 uppercase tracking-wider">Attendance</div>
                      <div className="text-lg font-bold text-slate-800 mt-0.5">
                        {profileData.attendance_stats?.total_punches || 0}
                      </div>
                      <div className="text-[10px] text-slate-400">Total punches</div>
                    </div>
                    <div className="p-3 bg-white border border-slate-200 rounded-xl shadow-xs">
                      <div className="text-[10px] font-bold text-slate-400 uppercase tracking-wider">Total Leaves</div>
                      <div className="text-lg font-bold text-slate-800 mt-0.5">
                        {profileData.leave_stats?.total || 0}
                      </div>
                      <div className="text-[10px] text-slate-400">Requests</div>
                    </div>
                    <div className="p-3 bg-white border border-slate-200 rounded-xl shadow-xs">
                      <div className="text-[10px] font-bold text-slate-400 uppercase tracking-wider">Approved</div>
                      <div className="text-lg font-bold text-emerald-600 mt-0.5">
                        {profileData.leave_stats?.approved || 0}
                      </div>
                      <div className="text-[10px] text-slate-400">Leaves</div>
                    </div>
                    <div className="p-3 bg-white border border-slate-200 rounded-xl shadow-xs">
                      <div className="text-[10px] font-bold text-slate-400 uppercase tracking-wider">Pending</div>
                      <div className="text-lg font-bold text-amber-600 mt-0.5">
                        {profileData.leave_stats?.pending || 0}
                      </div>
                      <div className="text-[10px] text-slate-400">In review</div>
                    </div>
                  </div>

                  <div>
                    <h4 className="text-xs font-bold text-slate-400 uppercase tracking-wider mb-2.5">
                      Academic & Contact Information
                    </h4>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs bg-slate-50/50 p-4 rounded-xl border border-slate-100">
                      <div>
                        <span className="text-slate-400">Phone:</span>
                        <span className="ml-2 font-medium text-slate-800">{profileData.phone || '-'}</span>
                      </div>
                      <div>
                        <span className="text-slate-400">Department:</span>
                        <span className="ml-2 font-medium text-slate-800">{profileData.department || '-'}</span>
                      </div>
                      <div>
                        <span className="text-slate-400">Branch:</span>
                        <span className="ml-2 font-medium text-slate-800">{profileData.custom_data?.branch || '-'}</span>
                      </div>
                      <div>
                        <span className="text-slate-400">Class / Section:</span>
                        <span className="ml-2 font-medium text-slate-800">
                          {[profileData.custom_data?.class_year, profileData.custom_data?.division].filter(Boolean).join(' - ') || '-'}
                        </span>
                      </div>
                      <div>
                        <span className="text-slate-400">Registered:</span>
                        <span className="ml-2 font-medium text-slate-800">
                          {profileData.registered_at ? new Date(profileData.registered_at).toLocaleDateString() : '-'}
                        </span>
                      </div>
                      {profileData.status_updated_by && (
                        <div>
                          <span className="text-slate-400">Status Updated By:</span>
                          <span className="ml-2 font-medium text-slate-800">{profileData.status_updated_by}</span>
                        </div>
                      )}
                    </div>
                  </div>

                  {profileData.hostel_allocation && (
                    <div>
                      <h4 className="text-xs font-bold text-slate-400 uppercase tracking-wider mb-2.5">
                        Hostel Occupancy
                      </h4>
                      <div className="p-3.5 bg-blue-50/50 border border-blue-100 rounded-xl text-xs flex items-center justify-between">
                        <div>
                          <div className="font-bold text-slate-800">
                            Building: {profileData.hostel_allocation.building_name} • Floor: {profileData.hostel_allocation.floor_name}
                          </div>
                          <div className="text-slate-500 mt-0.5">
                            Room: {profileData.hostel_allocation.room_number} • Bed: {profileData.hostel_allocation.bed_label}
                          </div>
                        </div>
                        <span className="px-2.5 py-1 bg-blue-100 text-blue-700 font-bold rounded-lg text-[10px]">
                          ALLOCATED
                        </span>
                      </div>
                    </div>
                  )}

                  {(() => {
                    const displayParents = resolvePersonParents(profileData, profileTarget);
                    return (
                      <div>
                        <h4 className="text-xs font-bold text-slate-400 uppercase tracking-wider mb-2.5">
                          Parent / Guardian Information ({displayParents.length})
                        </h4>
                        {displayParents.length === 0 ? (
                          <div className="p-3 bg-slate-50 rounded-xl text-slate-400 text-xs italic">
                            No parent contact or mobile account linked to this {personLabel.toLowerCase()}.
                          </div>
                        ) : (
                          <div className="space-y-2">
                            {displayParents.map((p, idx) => (
                              <div key={p.id || p.username || idx} className="p-3 bg-slate-50 rounded-xl border border-slate-100 text-xs flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                                <div>
                                  <div className="font-bold text-slate-800">{p.username}</div>
                                  <div className="text-slate-500 text-[11px] mt-0.5">
                                    {p.contact_phone ? `Phone: ${p.contact_phone}` : 'No phone registered'}
                                    {p.contact_email ? ` • ${p.contact_email}` : ''}
                                  </div>
                                </div>
                                <div className="flex flex-wrap items-center gap-2">
                                  {p.id ? (
                                    <label className="flex items-center gap-2 text-[11px] font-semibold text-slate-600">
                                      WhatsApp language
                                      <SearchableSelect
                                        value={p.preferred_language || 'en'}
                                        disabled={parentLanguageSaving === p.id}
                                        onChange={(event) => handleParentLanguageChange(p.id, event.target.value)}
                                        className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none focus:border-indigo-400 disabled:cursor-wait disabled:opacity-60"
                                      >
                                        <option value="en">English</option>
                                        <option value="hi">हिंदी</option>
                                        <option value="mr">मराठी</option>
                                      </SearchableSelect>
                                    </label>
                                  ) : null}
                                  <span className={`px-2.5 py-1 font-bold rounded-lg text-[10px] uppercase tracking-wider ${
                                    p.status === 'pending_login'
                                      ? 'bg-amber-100 text-amber-800 border border-amber-200'
                                      : 'bg-emerald-100 text-emerald-800 border border-emerald-200'
                                  }`}>
                                    {p.status === 'pending_login' ? 'App Login Pending' : 'Linked'}
                                  </span>
                                </div>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    );
                  })()}

                  {profileData.lifecycle_history && profileData.lifecycle_history.length > 0 && (
                    <div>
                      <h4 className="text-xs font-bold text-slate-400 uppercase tracking-wider mb-2.5">
                        Lifecycle Audit History
                      </h4>
                      <div className="space-y-2">
                        {profileData.lifecycle_history.map((log, idx) => (
                          <div key={idx} className="p-3 bg-slate-50 rounded-xl border border-slate-100 text-xs">
                            <div className="flex items-center justify-between">
                              <span className="font-semibold text-slate-700 capitalize">
                                {log.parsed_details?.new_status?.replace('_', ' ') || 'Status Update'}
                              </span>
                              <span className="text-[10px] text-slate-400">{log.timestamp}</span>
                            </div>
                            {log.parsed_details?.reason && (
                              <div className="text-slate-500 text-[11px] mt-1">
                                Reason: {log.parsed_details.reason}
                              </div>
                            )}
                            <div className="text-[10px] text-slate-400 mt-1">
                              By {log.actor_username} (Effective: {log.parsed_details?.effective_date || 'Immediate'})
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <div className="py-8 text-center text-slate-400 text-xs">Failed to load profile.</div>
              )}
            </div>

            <div className="p-4 border-t border-slate-100 bg-slate-50/50 flex justify-end">
              <button
                onClick={() => setIsProfileModalOpen(false)}
                className="px-5 py-2 text-xs font-semibold bg-white border border-slate-200 text-slate-700 rounded-xl hover:bg-slate-100 shadow-sm"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Branches / Programs & Automatic Year Promotion Modal */}
      {supportsBranchYearFlow && isBranchPromoModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl w-full max-w-4xl max-h-[90vh] flex flex-col shadow-2xl border border-slate-200 overflow-hidden">
            <div className="px-6 py-4 border-b border-slate-100 bg-slate-50/70 flex items-center justify-between">
              <div>
                <h2 className="text-lg font-bold text-slate-800 flex items-center gap-2">
                  <GitBranch size={18} className="text-indigo-600" />
                  {isTuition ? 'Tuition Year Promotion' : 'Branches & Automatic Year Promotion'}
                </h2>
                <p className="text-xs text-slate-500">
                  {isTuition
                    ? 'Preview promotions across configured programs with duplicate-cycle protection and rollback.'
                    : 'Configure branch durations, preview promotions with safeguards, or roll back the latest batch.'}
                </p>
              </div>
              <button
                type="button"
                onClick={() => setIsBranchPromoModalOpen(false)}
                className="p-2 rounded-lg text-slate-500 hover:bg-slate-200 transition-colors"
              >
                <X size={20} />
              </button>
            </div>
            <div className="p-6 overflow-y-auto flex-1">
              {isTuition ? (
                <TuitionPromotionPanel
                  showToast={addToast}
                  onChanged={() => {
                    fetchConfiguredBranches();
                    fetchUsers();
                  }}
                />
              ) : (
                <HostelBranchPromotionPanel
                  showToast={addToast}
                  onChanged={() => {
                    fetchConfiguredBranches();
                    fetchUsers();
                  }}
                />
              )}
            </div>
          </div>
        </div>
      )}

      {/* Bulk Update Branch/Program & Academic Year Modal */}
      {supportsBranchYearFlow && isBulkBranchYearModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 backdrop-blur-sm p-4">
          <div className="bg-white rounded-2xl w-full max-w-md shadow-2xl border border-slate-200 overflow-hidden">
            <div className="px-6 py-4 border-b border-slate-100 bg-slate-50/70 flex items-center justify-between">
              <h2 className="text-base font-bold text-slate-800">
                Update {isTuition ? 'Program / Year' : 'Branch / Year'} ({selectedPersonIds.length} Selected)
              </h2>
              <button
                type="button"
                onClick={() => setIsBulkBranchYearModalOpen(false)}
                className="p-1.5 rounded-lg text-slate-500 hover:bg-slate-200 transition-colors"
              >
                <X size={18} />
              </button>
            </div>
            <form onSubmit={handleBulkBranchYearSubmit} className="p-6 space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-600 uppercase tracking-wide mb-1">
                  {isTuition ? 'Program / Branch' : 'Branch'}
                </label>
                {configuredBranches.length > 0 ? (
                  <SearchableSelect
                    value={bulkBranchYearForm.branch}
                    onChange={(e) => setBulkBranchYearForm(prev => ({ ...prev, branch: e.target.value, academic_year: '' }))}
                    className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                  >
                    <option value="">Keep current {isTuition ? 'program' : 'branch'}</option>
                    {configuredBranches.map(b => {
                      const val = isTuition ? (b.code || b.name) : b.name;
                      const lbl = isTuition && b.code ? `${b.code} · ${b.name}` : b.name;
                      return (
                        <option key={b.id} value={val}>
                          {lbl} ({b.duration_years} yrs)
                        </option>
                      );
                    })}
                  </SearchableSelect>
                ) : (
                  <input
                    type="text"
                    value={bulkBranchYearForm.branch}
                    onChange={(e) => setBulkBranchYearForm(prev => ({ ...prev, branch: e.target.value }))}
                    placeholder={`Leave blank to keep current ${isTuition ? 'program' : 'branch'}`}
                    className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                  />
                )}
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-600 uppercase tracking-wide mb-1">
                  Academic Year
                </label>
                <SearchableSelect
                  value={bulkBranchYearForm.academic_year}
                  onChange={(e) => setBulkBranchYearForm(prev => ({ ...prev, academic_year: e.target.value }))}
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                >
                  <option value="">Keep current year</option>
                  {Array.from(
                    { length: Number(selectedBulkUpdateBranchObj?.duration_years) || 6 },
                    (_, idx) => idx + 1
                  ).map(yr => (
                    <option key={yr} value={String(yr)}>Year {yr}</option>
                  ))}
                  <option value="CLEAR">Clear Year (Set to NULL / Completed)</option>
                </SearchableSelect>
              </div>

              <div className="flex items-center justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setIsBulkBranchYearModalOpen(false)}
                  className="px-4 py-2 text-xs font-semibold bg-white border border-slate-200 text-slate-700 rounded-xl hover:bg-slate-50"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={bulkBranchYearSubmitting || (!bulkBranchYearForm.branch && !bulkBranchYearForm.academic_year)}
                  className="px-4 py-2 text-xs font-bold bg-blue-600 text-white rounded-xl hover:bg-blue-700 disabled:opacity-50"
                >
                  {bulkBranchYearSubmitting ? 'Updating...' : 'Apply Update'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Toast Notifications */}
      <AnimatePresence>
        {toasts.map(toast => (
          <Toast
            key={toast.id}
            message={toast.message}
            type={toast.type}
            onClose={() => setToasts(prev => prev.filter(t => t.id !== toast.id))}
          />
        ))}
      </AnimatePresence>
    </div>
  );
};

export default People;
