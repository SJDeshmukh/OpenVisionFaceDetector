import { NavLink, useNavigate } from 'react-router-dom';
import { useEffect, useId, useState } from 'react';
import { useAuth } from '../context/AuthContext';
import { FRONTEND_BUNDLES, FEATURE_TO_SIDEBAR_MAP, ALWAYS_VISIBLE_ITEMS } from '../config';
import { motion, AnimatePresence } from 'framer-motion';
import {
  LayoutDashboard, Users, ClipboardList, Video, FileText, Settings,
  Shield, Bell, LogOut, CalendarClock, DollarSign, Activity,
  Menu, X, FileCheck, Zap, ChevronRight, Building2, BedDouble, GraduationCap, UserCog, BookOpen, MessageCircle, Beaker, DoorOpen
} from 'lucide-react';
import { Image as ImageIcon } from 'lucide-react';
import BrandLogo from './BrandLogo';
import NotificationCenter from './NotificationCenter';
import ThemeSwitch from './ThemeSwitch';
import {
  getBusinessTerminology,
  isCollegeAcademicVertical,
  isTuitionVertical,
  normalizeBusinessVertical,
  usesStudentRecords,
} from '../lib/businessTerminology';
import { staffCanAccessNav, staffCanAccessPath } from '../lib/staffNavigation';

const adminNavItems = [
  { name: 'Dashboard',            path: '/dashboard',            icon: LayoutDashboard },
  { name: 'People',               path: '/people',               icon: Users },
  { name: 'Faces',                path: '/faces',                icon: ImageIcon },
  { name: 'Classes',              path: '/classes',              icon: Users },
  { name: 'Institution Access',   path: '/institution-access',   icon: UserCog },
  { name: 'Promotion Queue',      path: '/promotion-queue',       icon: GraduationCap },
  { name: 'Resident Academic Setup', path: '/resident-academic-setup', icon: GraduationCap },
  { name: 'Timetable',            path: '/timetable',            icon: CalendarClock },
  { name: 'Wages',                path: '/wages',                icon: DollarSign },
  { name: 'Attendance',           path: '/attendance',           icon: ClipboardList },
  { name: 'Bulk Image Attendance',path: '/bulk-image-attendance',icon: ClipboardList },
  { name: 'Live Attendance',      path: '/live-attendance',      icon: Activity },
  { name: 'Cameras',              path: '/cameras',              icon: Video },
  { name: 'Reports',              path: '/reports',              icon: FileText },
  { name: 'Settings',             path: '/settings',             icon: Settings },
  { name: 'Audit Logs',           path: '/audit-logs',           icon: Shield },
  { name: 'Leave Management',     path: '/leave-management',     icon: FileCheck },
  { name: 'Face Reset Requests',  path: '/face-reset-requests',  icon: Shield },
  { name: 'Hostel Alerts',        path: '/hostel-alerts',        icon: Bell },
  { name: 'Hostel Allocation',    path: '/hostel-allocation',    icon: Building2 },
];

const superAdminNavItems = [
  { name: 'Vendors',       path: '/admin/vendors',       icon: Users },
  { name: 'Live Feed',     path: '/admin/live-feed',     icon: Video },
  { name: 'Audit Logs',    path: '/admin/audit-logs',    icon: Shield },
  { name: 'System Health', path: '/admin/system-health', icon: Activity },
  { name: 'Background Jobs',path: '/admin/jobs',         icon: Activity },
];

const userNavItems = [
  { name: 'Attendance',      path: '/attendance',      icon: ClipboardList },
  { name: 'Leave Management',path: '/leave-management',icon: FileCheck },
];

const ownerNavItems = [
  { name: 'Advance Approvals', path: '/owner/advances', icon: DollarSign },
  { name: 'Attendance',        path: '/attendance',     icon: ClipboardList },
  { name: 'Hostel Alerts',     path: '/hostel-alerts',  icon: Bell },
  { name: 'Hostel Allocation', path: '/hostel-allocation', icon: Building2 },
];

const facultyNavItems = [
  { name: 'Dashboard',        path: '/faculty-dashboard',     icon: LayoutDashboard },
  { name: 'My Students',      path: '/faculty-students',      icon: GraduationCap },
  { name: 'Attendance',       path: '/academic-attendance',   icon: ClipboardList },
  { name: 'Academic Reports', path: '/academic-reports',      icon: FileText },
  { name: 'Examinations',    path: '/exam-rooms',            icon: DoorOpen },
  { name: 'Bulk Attendance',  path: '/bulk-image-attendance',icon: ClipboardList },
];

const tuitionFacultyNavItems = [
  { name: 'Attendance',      path: '/academic-attendance',   icon: ClipboardList },
  { name: 'Bulk Attendance', path: '/bulk-image-attendance', icon: ClipboardList },
  { name: 'Academic Reports', path: '/academic-reports',     icon: FileText },
];

const branchAdminNavItems = [
  { name: 'Year Administrators', path: '/branch-year-admins', icon: UserCog },
  { name: 'Faculty Oversight', path: '/branch-faculty', icon: Users },
  { name: 'Year Classes', path: '/branch-classes', icon: Building2 },
  { name: 'Year Students', path: '/branch-students', icon: GraduationCap },
  { name: 'Year Practicals', path: '/branch-practicals', icon: Beaker },
  { name: 'Year Subjects', path: '/branch-subjects', icon: BookOpen },
  { name: 'Year Assignments', path: '/branch-assignments', icon: UserCog },
  { name: 'Year Timetables', path: '/branch-timetable', icon: CalendarClock },
  { name: 'Year Calendars', path: '/branch-calendar', icon: CalendarClock },
  { name: 'Exam Rooms', path: '/exam-rooms', icon: DoorOpen },
  { name: 'Attendance', path: '/academic-attendance', icon: ClipboardList },
  { name: 'Bulk Attendance', path: '/bulk-image-attendance', icon: ClipboardList },
  { name: 'Academic Reports', path: '/academic-reports', icon: FileText },
  { name: 'Face Corrections', path: '/faces', icon: ImageIcon },
  { name: 'Promotion Queue', path: '/promotion-queue', icon: GraduationCap },
  { name: 'Activity Log', path: '/audit-logs', icon: Shield },
];

const yearAdminNavItems = [
  { name: 'Faculty Management', path: '/branch-faculty', icon: Users },
  { name: 'Class & Division Setup', path: '/branch-classes', icon: Building2 },
  { name: 'Students', path: '/branch-students', icon: GraduationCap },
  { name: 'Practical Groups', path: '/branch-practicals', icon: Beaker },
  { name: 'Subjects', path: '/branch-subjects', icon: BookOpen },
  { name: 'Faculty Assignments', path: '/branch-assignments', icon: UserCog },
  { name: 'Timetable', path: '/branch-timetable', icon: CalendarClock },
  { name: 'Academic Calendar', path: '/branch-calendar', icon: CalendarClock },
  { name: 'Exam Rooms', path: '/exam-rooms', icon: DoorOpen },
  { name: 'Attendance', path: '/academic-attendance', icon: ClipboardList },
  { name: 'Academic Reports', path: '/academic-reports', icon: FileText },
  { name: 'Face Corrections', path: '/faces', icon: ImageIcon },
  { name: 'Promotion Queue', path: '/promotion-queue', icon: GraduationCap },
  { name: 'Bulk Attendance', path: '/bulk-image-attendance', icon: ClipboardList },
  { name: 'Activity Log', path: '/audit-logs', icon: Shield },
];

const roleDisplayName = (user) => {
  const role = String(user?.role || '').toLowerCase();
  const labels = {
    super_admin: 'Super Administrator',
    vendor_admin: isCollegeAcademicVertical(user?.vertical) ? 'College Administrator' : 'Administrator',
    admin: 'Administrator',
    owner: 'Owner',
    year_admin: 'Year Administrator',
    branch_admin: 'Branch Administrator',
    faculty: 'Faculty',
    staff: 'Staff',
    rector: 'Rector',
    hod: 'HOD',
    parent: 'Parent',
    student: 'Student',
  };
  if (labels[role]) return labels[role];
  return usesStudentRecords(user?.vertical) ? 'Student' : 'Employee';
};

/* ── Variants ── */
const navItemVariants = {
  hidden:  { opacity: 0, x: -14 },
  visible: (i) => ({
    opacity: 1, x: 0,
    transition: { delay: i * 0.045, duration: 0.32, ease: [0.22, 1, 0.36, 1] }
  }),
};

const overlayVariants = {
  hidden:  { opacity: 0 },
  visible: { opacity: 1, transition: { duration: 0.2 } },
  exit:    { opacity: 0, transition: { duration: 0.18 } },
};

const ProductMark = ({ attendX = false, className = 'h-9 w-9' }) => {
  const id = useId().replace(/:/g, '');
  const maskId = `attendx-mask-${id}`;
  const gradientId = `attendx-gradient-${id}`;
  const filterId = `attendx-contrast-${id}`;
  return (
    <div className={`${className} flex shrink-0 items-center justify-center rounded-[10px] border border-violet-200 bg-white shadow-sm`} aria-hidden="true">
        {attendX ? (
          <svg viewBox="0 0 484 536" className="h-[86%] w-[86%]" focusable="false">
            <defs>
              <linearGradient id={gradientId} x1="0" y1="0" x2="0.8" y2="1">
                <stop offset="0" stopColor="#5b21b6" />
                <stop offset="0.55" stopColor="#9333ea" />
                <stop offset="1" stopColor="#e11d78" />
              </linearGradient>
              <filter id={filterId} x="0" y="0" width="100%" height="100%" colorInterpolationFilters="sRGB">
                <feColorMatrix type="luminanceToAlpha" />
                <feComponentTransfer>
                  <feFuncA type="linear" slope="5" intercept="-0.08" />
                </feComponentTransfer>
              </filter>
              <mask id={maskId} maskUnits="userSpaceOnUse" x="0" y="0" width="484" height="536" style={{ maskType: 'alpha' }}>
                <image href="/attendx-logo.png" x="0" y="0" width="484" height="536" filter={`url(#${filterId})`} />
              </mask>
            </defs>
            <rect width="484" height="536" fill={`url(#${gradientId})`} mask={`url(#${maskId})`} />
          </svg>
        ) : (
          <BrandLogo className="h-[82%] w-[82%]" alt="" />
        )}
    </div>
  );
};

/* ── Sidebar ── */
export const Sidebar = ({ isOpen, onClose }) => {
  const { user, staffSession, logoutWithTransition, isAuthTransitioning } = useAuth();
  const terminology = getBusinessTerminology(user?.vertical);
  const vertical = normalizeBusinessVertical(user?.vertical);
  const navigate = useNavigate();
  const [liveFeedUnlocked, setLiveFeedUnlocked] = useState(false);
  const [seqIndex, setSeqIndex] = useState(0);
  const secret = ['j', 'o', 'n', 'a', 's'];

  useEffect(() => {
    const handler = (e) => {
      if (!user || user.role !== 'super_admin') return;
      const k = String(e.key || '').toLowerCase();
      if (k === secret[seqIndex]) {
        const ni = seqIndex + 1;
        if (ni >= secret.length) { setLiveFeedUnlocked(true); setSeqIndex(0); }
        else setSeqIndex(ni);
      } else {
        setSeqIndex(k === secret[0] ? 1 : 0);
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [user, seqIndex]);

  const handleLogout = async () => {
    await logoutWithTransition(() => navigate('/login', { replace: true }));
  };

  let navItems;
  if (user?.role === 'super_admin') {
    navItems = superAdminNavItems.filter(item => item.path !== '/admin/live-feed' || liveFeedUnlocked);
  } else if (user?.role === 'faculty') {
    navItems = isTuitionVertical(user?.vertical) ? tuitionFacultyNavItems : facultyNavItems;
  } else if (user?.role === 'year_admin') {
    navItems = yearAdminNavItems;
  } else if (user?.role === 'branch_admin') {
    navItems = branchAdminNavItems;
  } else if (user?.role === 'owner') {
    navItems = ownerNavItems;
  } else if (user?.role === 'admin' || user?.role === 'vendor_admin' || user?.role === 'staff') {
    if (staffSession) {
      navItems = adminNavItems.filter(item => staffCanAccessPath(staffSession, item.path));
    } else {
      navItems = adminNavItems;
    }
  } else {
    const isStudent = usesStudentRecords(user?.vertical);
    const hasHostelOccupancy = Boolean(user?.features?.includes('hostel_allocation'));
    navItems = isStudent
      ? [
          { name: 'Attendance',       path: '/attendance',       icon: ClipboardList },
          ...(hasHostelOccupancy
            ? [{ name: 'Occupancy Selection', path: '/occupancy-selection', icon: BedDouble }]
            : []),
          ...(!isTuitionVertical(user?.vertical) && user?.features?.includes('leave_management')
            ? [{ name: 'Leave Management', path: '/leave-management', icon: FileCheck }]
            : []),
        ]
      : [
          { name: 'Attendance',       path: '/attendance',       icon: ClipboardList },
          ...(hasHostelOccupancy
            ? [{ name: 'Occupancy Selection', path: '/occupancy-selection', icon: BedDouble }]
            : []),
          ...(user?.features?.includes('leave_management') ? [{ name: 'Leave Management', path: '/leave-management', icon: FileCheck }] : []),
        ];
  }

  if (user?.role !== 'super_admin' && user?.role !== 'faculty' && user?.role !== 'year_admin' && user?.role !== 'branch_admin') {
    const bundleId = user?.frontend_bundle_id || 'default_attendance';
    const faceResetSupported = !['daily_wages', 'wages', 'factory', 'enterprise'].includes(vertical) &&
      user?.features?.includes('parent_login');
    const hostelAlertsSupported = (!staffSession || staffCanAccessNav(staffSession, 'hostel_alerts')) &&
      (['vendor_admin', 'admin', 'owner'].includes(user?.role) || (user?.role === 'staff' && Boolean(staffSession))) &&
      user?.features?.includes('hostel_attendance_alerts');
    const hostelAllocationSupported = Boolean(user?.features?.includes('hostel_allocation')) &&
      ((!staffSession && ['vendor_admin', 'admin', 'owner', 'rector', 'hod'].includes(user?.role)) ||
        (Boolean(staffSession) && staffCanAccessNav(staffSession, 'hostel_allocation')));
    const residentAcademicSupported = vertical === 'hostel' &&
      Boolean(user?.features?.includes('academic_management')) &&
      (!staffSession || staffCanAccessNav(staffSession, 'academic_management'));

    // Feature-controlled pages must be added explicitly. Filtering a role's base
    // menu is not sufficient when older accounts have a reduced/default bundle.
    if (hostelAlertsSupported && !navItems.some(item => item.path === '/hostel-alerts')) {
      navItems = [...navItems, { name: 'Hostel Alerts', path: '/hostel-alerts', icon: Bell }];
    }
    if (hostelAllocationSupported && !navItems.some(item => item.path === '/hostel-allocation')) {
      navItems = [...navItems, { name: 'Hostel Allocation', path: '/hostel-allocation', icon: Building2 }];
    }
    if (user?.features && Array.isArray(user.features)) {
      const allowedNames = new Set(ALWAYS_VISIBLE_ITEMS);
      user.features.forEach(fk => { const sn = FEATURE_TO_SIDEBAR_MAP[fk]; if (sn) allowedNames.add(sn); });
      if (user?.role === 'owner') allowedNames.add('Advance Approvals');
      if (faceResetSupported) allowedNames.add('Face Reset Requests');
      if (bundleId === 'class_attendance_ui' || user.features.includes('classes')) allowedNames.add('Faces');
      navItems = navItems.filter(item => allowedNames.has(item.name));
    } else {
      const allowed = FRONTEND_BUNDLES[bundleId] || FRONTEND_BUNDLES['default_attendance'];
      if (allowed !== 'ALL') navItems = navItems.filter(item => allowed.includes(item.name));
    }
    if (!faceResetSupported) navItems = navItems.filter(item => item.name !== 'Face Reset Requests');
    if (!hostelAlertsSupported) navItems = navItems.filter(item => item.name !== 'Hostel Alerts');
    if (!hostelAllocationSupported) navItems = navItems.filter(item => item.name !== 'Hostel Allocation');
    if (!residentAcademicSupported) navItems = navItems.filter(item => item.name !== 'Resident Academic Setup');
    if (staffSession) navItems = navItems.filter(item => staffCanAccessPath(staffSession, item.path));
    const institutionAccessSupported =
      (isCollegeAcademicVertical(user?.vertical) || user?.features?.includes('academic_management')) &&
      ['vendor_admin', 'admin', 'owner'].includes(user?.role) &&
      ['classes', 'academic_management', 'bulk_image_attendance'].some(feature => user?.features?.includes(feature));
    if (institutionAccessSupported && !navItems.some(item => item.path === '/institution-access')) {
      navItems = [...navItems, { name: 'Institution Access', path: '/institution-access', icon: UserCog }];
    }
    if (institutionAccessSupported && !navItems.some(item => item.path === '/promotion-queue')) {
      navItems = [...navItems, { name: 'Promotion Queue', path: '/promotion-queue', icon: GraduationCap }];
    }
  }

  if (isCollegeAcademicVertical(user?.vertical) || user?.features?.includes('academic_management')) {
    navItems = navItems.filter(item => item.path !== '/classes');
    const isCollegeAdmin = ['vendor_admin', 'admin', 'owner'].includes(user?.role);
    const hasAcademicAccess = ['classes', 'academic_management', 'bulk_image_attendance']
      .some(feature => user?.features?.includes(feature));
    if (isCollegeAdmin && hasAcademicAccess) {
      // The academic Students workspace supersedes the generic People page for
      // college/school administrators. Other verticals still use /people.
      navItems = navItems.filter(item => !['/institution-access', '/timetable', '/people'].includes(item.path));
      const institutionSections = [
        { name: 'Institution Overview', path: '/institution-overview', icon: LayoutDashboard },
        { name: 'Academic Structure', path: '/institution-structure', icon: Building2 },
        { name: 'Admin Access', path: '/institution-admins', icon: UserCog },
        { name: 'College Holidays', path: '/institution-holidays', icon: CalendarClock },
        { name: 'Academic Attendance', path: '/academic-attendance', icon: ClipboardList },
        { name: 'Academic Reports', path: '/academic-reports', icon: FileText },
        { name: 'Exam Rooms', path: '/exam-rooms', icon: DoorOpen },
        { name: 'Students', path: '/students', icon: GraduationCap },
        { name: 'Parent WhatsApp', path: '/parent-whatsapp-notifications', icon: MessageCircle },
        { name: 'Activity Log', path: '/audit-logs', icon: Shield },
      ];
      const sectionItems = institutionSections.filter(section => !navItems.some(item => item.path === section.path));
      const dashboardIndex = navItems.findIndex(item => item.path === '/dashboard');
      const insertAt = dashboardIndex >= 0 ? dashboardIndex + 1 : 0;
      navItems = [...navItems.slice(0, insertAt), ...sectionItems, ...navItems.slice(insertAt)];
    }
  }

  if (isTuitionVertical(user?.vertical) && ['vendor_admin', 'admin', 'owner'].includes(user?.role)) {
    // Tuition uses batch/subject attendance, not employee punch reports.
    navItems = navItems.filter(item => !['/attendance', '/reports'].includes(item.path));
    const tuitionSections = [
      { name: 'Attendance', path: '/academic-attendance', icon: ClipboardList },
      { name: 'Academic Reports', path: '/academic-reports', icon: FileText },
    ].filter(item => !navItems.some(existing => existing.path === item.path));
    navItems = [...navItems, ...tuitionSections];
  }

  const parentNotificationsSupported = ['vendor_admin', 'admin', 'owner'].includes(user?.role) &&
    user?.features?.includes('parent_alerts') &&
    user?.features?.includes('bulk_image_attendance');
  if (parentNotificationsSupported && !navItems.some(item => item.path === '/parent-whatsapp-notifications')) {
    navItems = [...navItems, { name: 'Parent Notifications', path: '/parent-whatsapp-notifications', icon: MessageCircle }];
  } else if (!parentNotificationsSupported) {
    // Some role/vertical bundles include this entry before capability filtering.
    // Remove it unless both required features are enabled for this vendor.
    navItems = navItems.filter(item => item.path !== '/parent-whatsapp-notifications');
  }

  const navLabel = (item) => {
    if (item.path === '/people') return terminology.people;
    if (item.path === '/classes') return terminology.groups;
    if (item.path === '/leave-management' && terminology.leaveManagement) return terminology.leaveManagement;
    if (item.path === '/attendance' && terminology.attendance) return terminology.attendance;
    if (item.path === '/dashboard' && terminology.dashboard) return terminology.dashboard;
    return item.name;
  };

  return (
    <>
      {/* Mobile dark overlay */}
      <AnimatePresence>
        {isOpen && (
          <motion.div
            key="overlay"
            variants={overlayVariants}
            initial="hidden" animate="visible" exit="exit"
            className="fixed inset-0 z-30 lg:hidden"
            style={{ background: 'var(--overlay-bg)', backdropFilter: 'blur(5px)' }}
            onClick={onClose}
          />
        )}
      </AnimatePresence>

      {/* Sidebar */}
      <aside
        className={`fixed left-0 top-0 h-full w-64 z-40 flex flex-col transition-transform duration-300 ease-in-out ${
          isOpen ? 'translate-x-0' : '-translate-x-full'
        } lg:translate-x-0`}
        style={{
          background: 'var(--bg-sidebar)',
          backdropFilter: 'blur(28px) saturate(145%)',
          WebkitBackdropFilter: 'blur(28px) saturate(145%)',
          borderRight: '1px solid var(--border-sidebar)',
          boxShadow: 'var(--shadow-sidebar)',
        }}
      >
        {/* Logo */}
        <div
          className="h-16 flex items-center justify-between px-5 flex-shrink-0"
          style={{ borderBottom: '1px solid var(--border-top)' }}
        >
          <div className="flex items-center gap-3">
            <ProductMark attendX={user?.features?.includes('bulk_image_attendance')} />
            <div>
              <p className="text-[15px] font-bold leading-tight tracking-tight" style={{ color: 'var(--text-main)' }}>
                {user?.features?.includes('bulk_image_attendance') ? 'AttendX' : 'TapInX'}
              </p>
              <p className="text-[9px] font-semibold tracking-[0.2em] uppercase" style={{ color: 'var(--brand-subtitle)' }}>
                Powered by OpenVisionX<sup className="ml-0.5 text-[0.65em] font-semibold">™</sup>
              </p>
            </div>
          </div>
          <button
            onClick={onClose}
            className="lg:hidden p-1.5 rounded-lg transition-colors"
            style={{ color: 'var(--text-muted)' }}
            onMouseEnter={e => e.currentTarget.style.color = 'var(--text-muted-hover)'}
            onMouseLeave={e => e.currentTarget.style.color = 'var(--text-muted)'}
          >
            <X size={18} />
          </button>
        </div>

        {/* Nav */}
        <nav className="flex-1 overflow-y-auto py-4 px-3 space-y-0.5 custom-scrollbar">
          {navItems.map((item, i) => (
            <motion.div key={item.path} custom={i} variants={navItemVariants} initial="hidden" animate="visible">
              <NavLink
                to={item.path}
                onClick={() => onClose?.()}
                className="block"
              >
                {({ isActive }) => (
                  <div
                    className="relative flex items-center gap-3 px-3 py-2.5 rounded-[10px] overflow-hidden transition-all duration-200 group cursor-pointer"
                    style={{
                      background: isActive
                ? 'var(--bg-nav-active)'
                        : 'transparent',
                      color: isActive ? 'var(--text-nav-active)' : 'var(--text-muted)',
                      fontWeight: isActive ? 600 : 500,
                    }}
                    onMouseEnter={e => { if (!isActive) { e.currentTarget.style.background = 'var(--bg-nav-hover)'; e.currentTarget.style.color = 'var(--text-nav-hover)'; } }}
                    onMouseLeave={e => { if (!isActive) { e.currentTarget.style.background = 'transparent'; e.currentTarget.style.color = 'var(--text-muted)'; } }}
                  >
                    {/* Active left accent */}
                    {isActive && <span className="nav-glow-line" />}

                    <item.icon
                      size={17}
                      className="relative z-10 flex-shrink-0 transition-all duration-200"
                      style={{
                        color: isActive ? 'var(--text-nav-icon-active)' : 'inherit',
                        filter: 'none',
                      }}
                    />
                    <span className="relative z-10 text-[13px] leading-none truncate flex-1">
                      {navLabel(item)}
                    </span>
                    {isActive && (
                      <ChevronRight size={13} className="relative z-10 flex-shrink-0" style={{ color: 'var(--text-nav-icon-active)' }} />
                    )}
                  </div>
                )}
              </NavLink>
            </motion.div>
          ))}
        </nav>

        {/* User + Logout */}
        <div className="flex-shrink-0 p-3" style={{ borderTop: '1px solid var(--border-top)' }}>
          {user && (
            <div
              className="flex items-center gap-3 px-3 py-2.5 rounded-xl mb-1"
              style={{ background: 'var(--user-chip-bg)' }}
            >
              <div
                className="w-8 h-8 rounded-lg flex items-center justify-center text-xs font-bold flex-shrink-0"
                style={{ background: '#7C3AFF', color: '#fff' }}
              >
                {(staffSession?.name || user?.username || 'U').charAt(0).toUpperCase()}
              </div>
              <div className="min-w-0 flex-1">
                <p className="text-[12px] font-semibold truncate leading-tight" style={{ color: 'var(--text-primary)' }}>
                  {staffSession ? staffSession.name : (user?.username || 'Guest')}
                </p>
                <p className="text-[10px] truncate capitalize" style={{ color: 'var(--user-chip-text)' }}>
                  {staffSession
                    ? `${staffSession.role.toUpperCase()}${staffSession.department ? ` · ${staffSession.department}` : ''}`
                    : roleDisplayName(user)}
                </p>
              </div>
            </div>
          )}
          <button
            onClick={handleLogout}
            disabled={isAuthTransitioning}
            className="auth-logout-trigger flex items-center gap-3 w-full px-3 py-2.5 rounded-xl transition-all duration-200 group disabled:cursor-wait"
            style={{ color: 'var(--text-muted)' }}
            onMouseEnter={e => { e.currentTarget.style.background = 'rgba(255,59,59,0.08)'; e.currentTarget.style.color = '#FF6B6B'; }}
            onMouseLeave={e => { e.currentTarget.style.background = 'transparent'; e.currentTarget.style.color = 'var(--text-muted)'; }}
          >
            <LogOut size={16} className="flex-shrink-0" />
            <span className="text-[13px] font-medium">Sign Out</span>
          </button>
        </div>
      </aside>
    </>
  );
};

/* ── Topbar ── */
export const Topbar = ({ onToggleSidebar }) => {
  const { user, staffSession } = useAuth();

  return (
    <header
      className="fixed top-0 left-0 right-0 z-30 flex h-16 min-w-0 items-center justify-between gap-2 px-3 transition-all duration-300 sm:px-4 lg:left-64 lg:px-8"
      style={{
        background: 'var(--bg-topbar)',
        backdropFilter: 'blur(20px)',
        WebkitBackdropFilter: 'blur(20px)',
        borderBottom: '1px solid var(--border-top)',
        boxShadow: 'var(--shadow-topbar)',
      }}
    >
      <div className="flex items-center gap-4 flex-1 max-w-xl">
        <button
          onClick={onToggleSidebar}
          className="lg:hidden p-2 rounded-xl transition-all duration-200"
          style={{ color: 'var(--text-muted)', background: 'var(--bg-btn-ghost)' }}
          onMouseEnter={e => { e.currentTarget.style.background = 'var(--bg-btn-ghost-hover)'; e.currentTarget.style.color = 'var(--text-muted-hover)'; }}
          onMouseLeave={e => { e.currentTarget.style.background = 'var(--bg-btn-ghost)'; e.currentTarget.style.color = 'var(--text-muted)'; }}
        >
          <Menu size={20} />
        </button>

        <div className="flex items-center gap-2 lg:hidden">
          <ProductMark attendX={user?.features?.includes('bulk_image_attendance')} className="h-8 w-8" />
          <span className="text-sm font-bold" style={{ color: 'var(--text-main)' }}>
            {user?.features?.includes('bulk_image_attendance') ? 'AttendX' : 'TapInX'}
          </span>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-2 sm:gap-3">
        <NotificationCenter />

        <ThemeSwitch />

        {/* Divider */}
        <div className="w-px h-6 hidden sm:block" style={{ background: 'var(--border-top)' }} />

        {/* User chip */}
        <div
          className="flex items-center gap-2.5 px-3 py-1.5 rounded-xl hidden sm:flex"
          style={{ background: 'var(--user-chip-bg)', border: '1px solid var(--border-top)' }}
        >
          <div
            className="w-7 h-7 rounded-lg flex items-center justify-center text-[11px] font-bold flex-shrink-0"
            style={{ background: '#7C3AFF', color: '#fff' }}
          >
            {(staffSession?.name || user?.username || 'U').charAt(0).toUpperCase()}
          </div>
          <div className="hidden md:block">
            <p className="text-[12px] font-semibold leading-tight" style={{ color: 'var(--text-primary)' }}>
              {staffSession ? staffSession.name : (user?.username || 'Guest')}
            </p>
            <p className="text-[10px] capitalize" style={{ color: 'var(--user-chip-text)' }}>
              {staffSession ? staffSession.role : roleDisplayName(user)}
            </p>
          </div>
        </div>

        {/* Online indicator */}
        <div className="flex items-center gap-1.5 hidden sm:flex">
          <span
            className="w-2 h-2 rounded-full"
            style={{ background: 'var(--status-live)' }}
          />
          <span className="text-[10px] font-semibold uppercase tracking-widest" style={{ color: 'var(--status-live)' }}>Live</span>
        </div>
      </div>
    </header>
  );
};
