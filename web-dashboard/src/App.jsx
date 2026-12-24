import { BrowserRouter, Routes, Route, Navigate, Outlet, useLocation, useSearchParams } from 'react-router-dom';
import Layout from './components/Layout';
import Dashboard from './pages/Dashboard';
import People from './pages/People';
import Attendance from './pages/Attendance';
import Cameras from './pages/Cameras';
import Reports from './pages/Reports';
import Settings from './pages/Settings';
import AuditLogs from './pages/AuditLogs';
import Login from './pages/Login';
import ParentLogin from './pages/ParentLogin';
import ParentPortal from './pages/ParentPortal';
import Recharge from './pages/Recharge';
import Timetable from './pages/Timetable';
import Wages from './pages/Wages';
import LiveAttendance from './pages/LiveAttendance';
import BulkImageAttendance from './pages/BulkImageAttendance';
import FacultyDashboard from './pages/FacultyDashboard';
import FacultyStudents from './pages/FacultyStudents';
import AcademicAttendance from './pages/AcademicAttendance';
import AcademicReports from './pages/AcademicReports';
import BranchStudents from './pages/BranchStudents';
import PracticalGroups from './pages/PracticalGroups';
import ExamRooms from './pages/ExamRooms';
import Classes from './pages/Classes';
import AcademicManagement from './pages/AcademicManagement';
import InstitutionAccess from './pages/InstitutionAccess';
import PromotionQueue from './pages/PromotionQueue';
import BranchWorkspace from './pages/BranchWorkspace';
import SuperAdminDashboard from './pages/SuperAdminDashboard'; // New
import SuperAdminLogin from './pages/SuperAdminLogin';
import LiveFeed from './pages/LiveFeed';
import SystemHealth from './pages/SystemHealth';
import JobsDashboard from './pages/JobsDashboard';
import { AuthProvider, useAuth } from './context/AuthContext';
import { SocketProvider } from './context/SocketContext';
import Faces from './pages/Faces';
import LeaveManagement from './pages/LeaveManagement';
import FaceResetRequests from './pages/FaceResetRequests';
import OwnerAdvances from './pages/OwnerAdvances';
import HostelAlerts from './pages/HostelAlerts';
import HostelAllocation from './pages/HostelAllocation';
import LectureParentNotifications from './pages/LectureParentNotifications';
import PrivacyPolicy from './pages/PrivacyPolicy';
import WeatherThemeManager from './components/WeatherThemeManager';
import SessionTransitionLayer from './components/SessionTransitionLayer';
import AppDialogHost from './components/AppDialogHost';

import {
  isCollegeAcademicVertical,
  normalizeBusinessVertical,
  usesStudentRecords,
} from './lib/businessTerminology';
import { staffCanAccessNav } from './lib/staffNavigation';

// Root Redirection Handler (handles ?redirect=... query param from email links or latest login session)
const RootRedirect = () => {
  const [searchParams] = useSearchParams();
  const redirectTarget = searchParams.get('redirect');
  const { user } = useAuth();

  if (redirectTarget) {
    return <Navigate to={redirectTarget} replace />;
  }
  if (user?.role === 'super_admin') {
    return <Navigate to="/admin/vendors" replace />;
  }
  if (user?.role === 'staff') {
    return <Navigate to="/leave-management" replace />;
  }
  if (user?.role === 'year_admin') {
    return <Navigate to="/branch-classes" replace />;
  }
  if (user?.role === 'branch_admin') {
    return <Navigate to="/branch-classes" replace />;
  }
  if (user?.role === 'faculty') {
    return <Navigate to="/faculty-dashboard" replace />;
  }
  if (user?.role === 'parent') {
    return <Navigate to="/parent" replace />;
  }
  if (user?.role === 'user' || user?.role === 'student') {
    const isStudent = usesStudentRecords(user?.vertical);
    return <Navigate to={isStudent ? "/leave-management" : "/attendance"} replace />;
  }
  return <Navigate to="/dashboard" replace />;
};

// Protected Route Component
const ProtectedRoute = ({ allowedRoles }) => {
  const { user, entryTransitionPending } = useAuth();
  const location = useLocation();

  if (!user) {
    if (location.pathname.startsWith('/parent')) {
      return <Navigate to="/parent-login" replace />;
    }
    const currentTarget = location.pathname + location.search;
    const loginTarget = currentTarget && currentTarget !== '/'
      ? `/login?redirect=${encodeURIComponent(currentTarget)}`
      : '/login';
    return <Navigate to={loginTarget} replace />;
  }

  // A newly authenticated user remains on the login route until the opening
  // wave covers the viewport. This guard prevents protected UI from being
  // exposed if a route changes early (history, deep link, or duplicate event).
  if (entryTransitionPending) {
    return <div className="auth-route-guard" aria-hidden="true" />;
  }

  if (allowedRoles && !allowedRoles.includes(user.role)) {
    // If role not allowed, redirect to home or authorized page
    if (user.role === 'super_admin') return <Navigate to="/admin/vendors" replace />;
    if (user.role === 'year_admin') return <Navigate to="/branch-classes" replace />;
    if (user.role === 'branch_admin') return <Navigate to="/branch-classes" replace />;
    if (user.role === 'faculty') return <Navigate to="/faculty-dashboard" replace />;
    if (user.role === 'staff') return <Navigate to="/leave-management" replace />;
    if (user.role === 'parent') return <Navigate to="/parent" replace />;
    if (user.role === 'user' || user.role === 'student') {
      const isStudent = usesStudentRecords(user?.vertical);
      return <Navigate to={isStudent ? "/leave-management" : "/attendance"} replace />;
    }
    return <Navigate to="/attendance" replace />;
  }

  return <Outlet />;
};

const FeatureRoute = ({ anyOf, children }) => {
  const { user } = useAuth();
  if (user?.role === 'super_admin') return children;
  const enabled = Array.isArray(user?.features) ? user.features : [];
  return anyOf.some(feature => enabled.includes(feature))
    ? children
    : <Navigate to="/dashboard" replace />;
};

const InstitutionClassesRoute = ({ children }) => {
  const { user } = useAuth();
  if (user?.role === 'branch_admin') return <Navigate to="/branch-classes" replace />;
  if (user?.role === 'year_admin') return <Navigate to="/branch-classes" replace />;
  if (!isCollegeAcademicVertical(user?.vertical)) return children;
  if (['admin', 'vendor_admin', 'owner'].includes(user?.role)) {
    return <Navigate to="/institution-structure" replace />;
  }
  return <Navigate to="/dashboard" replace />;
};

const InstitutionManagementRoute = ({ children }) => {
  const { user } = useAuth();
  if (user?.role === 'super_admin') return children;
  const enabled = Array.isArray(user?.features) ? user.features : [];
  return isCollegeAcademicVertical(user?.vertical) || enabled.includes('academic_management')
    ? children
    : <Navigate to="/dashboard" replace />;
};

const StaffNavigationRoute = ({ navKey, children }) => {
  const { staffSession } = useAuth();
  if (!staffSession || staffCanAccessNav(staffSession, navKey)) return children;
  return <Navigate to="/leave-management" replace />;
};

const PeopleRoute = () => {
  const { user } = useAuth();
  const isInstitutionAdmin = ['admin', 'vendor_admin', 'owner'].includes(user?.role);
  const hasAcademicAccess = ['classes', 'academic_management', 'bulk_image_attendance']
    .some(feature => user?.features?.includes(feature));

  // College and school tenants use the enrollment-aware Students workspace.
  // Keep /people intact for workforce, hostel and other business verticals.
  if (isCollegeAcademicVertical(user?.vertical) && isInstitutionAdmin && hasAcademicAccess) {
    return <Navigate to="/students" replace />;
  }
  return <People />;
};

const FaceResetRoute = () => {
  const { user } = useAuth();
  const vertical = normalizeBusinessVertical(user?.vertical);
  const supported = !['daily_wages', 'wages', 'factory', 'enterprise'].includes(vertical) &&
    user?.features?.includes('parent_login');
  return supported ? <FaceResetRequests /> : <Navigate to="/dashboard" replace />;
};

const HostelAlertsRoute = () => {
  const { user, staffSession } = useAuth();
  const allowedRole = ['vendor_admin', 'admin', 'owner'].includes(user?.role) ||
    (user?.role === 'staff' && Boolean(staffSession));
  const allowed = allowedRole && (!staffSession || staffCanAccessNav(staffSession, 'hostel_alerts')) &&
    user?.features?.includes('hostel_attendance_alerts');
  return allowed ? <HostelAlerts /> : <Navigate to="/dashboard" replace />;
};

const HostelAllocationRoute = () => {
  const { user, staffSession } = useAuth();
  const staffAllowed = !staffSession || staffCanAccessNav(staffSession, 'hostel_allocation');
  const allowed = staffAllowed && (Boolean(staffSession) || ['vendor_admin', 'admin', 'owner', 'rector', 'hod'].includes(user?.role)) &&
    user?.features?.includes('hostel_allocation');
  return allowed ? <HostelAllocation /> : <Navigate to="/dashboard" replace />;
};

function App() {
  return (
    <AuthProvider>
      <SocketProvider>
        <BrowserRouter>
          <AppDialogHost />
          <WeatherThemeManager />
          <SessionTransitionLayer />
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route path="/parent-login" element={<ParentLogin />} />
            <Route path="/privacy-policy" element={<PrivacyPolicy />} />
            <Route path="/privacy" element={<Navigate to="/privacy-policy" replace />} />
            <Route path="/leave" element={<Navigate to="/leave-management" replace />} />
            <Route path="/super_admin" element={<SuperAdminLogin />} />

            <Route element={<ProtectedRoute allowedRoles={['parent']} />}>
              <Route path="/parent" element={<ParentPortal />} />
              <Route path="/parent/leaves" element={<ParentPortal />} />
              <Route path="/parent/attendance" element={<ParentPortal />} />
            </Route>

            {/* Standalone Protected Routes */}
            <Route element={<ProtectedRoute allowedRoles={['vendor_admin', 'admin']} />}>
              <Route path="/recharge" element={<Recharge />} />
            </Route>

            <Route element={<Layout />}>
              <Route element={<ProtectedRoute allowedRoles={['super_admin', 'admin', 'vendor_admin', 'owner', 'rector', 'hod', 'user', 'student', 'staff', 'faculty', 'branch_admin', 'year_admin']} />}>
                <Route path="/" element={<RootRedirect />} />
              </Route>

              {/* SuperAdmin Routes */}
              <Route element={<ProtectedRoute allowedRoles={['super_admin']} />}>
                <Route path="/admin/vendors" element={<SuperAdminDashboard />} />
                <Route path="/admin/audit-logs" element={<AuditLogs />} />
                <Route path="/admin/live-feed" element={<LiveFeed />} />
                <Route path="/admin/system-health" element={<SystemHealth />} />
                <Route path="/admin/jobs" element={<JobsDashboard />} />
              </Route>

              <Route element={<ProtectedRoute allowedRoles={['owner']} />}>
                <Route path="/owner/advances" element={<FeatureRoute anyOf={['payroll', 'report_payroll']}><OwnerAdvances /></FeatureRoute>} />
              </Route>

              <Route element={<ProtectedRoute allowedRoles={['admin', 'vendor_admin', 'owner']} />}>
                <Route path="/institution-access" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><InstitutionAccess section="overview" /></FeatureRoute></InstitutionManagementRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['admin', 'vendor_admin', 'owner']} />}>
                <Route path="/institution-overview" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><InstitutionAccess section="overview" /></FeatureRoute></InstitutionManagementRoute>} />
                <Route path="/institution-structure" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><InstitutionAccess section="structure" /></FeatureRoute></InstitutionManagementRoute>} />
                <Route path="/institution-admins" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><InstitutionAccess section="admins" /></FeatureRoute></InstitutionManagementRoute>} />
                <Route path="/institution-holidays" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><InstitutionAccess section="holidays" /></FeatureRoute></InstitutionManagementRoute>} />
                <Route path="/parent-whatsapp-notifications" element={<FeatureRoute anyOf={['parent_alerts']}><LectureParentNotifications /></FeatureRoute>} />
                <Route path="/audit-logs" element={<AuditLogs />} />
                <Route path="/students" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchStudents /></FeatureRoute></InstitutionManagementRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['year_admin', 'branch_admin']} />}>
                <Route path="/audit-logs" element={<AuditLogs />} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['admin', 'vendor_admin', 'owner', 'year_admin', 'branch_admin', 'rector', 'hod', 'user', 'student', 'staff']} />}>
                <Route path="/classes" element={<InstitutionClassesRoute><StaffNavigationRoute navKey="classes"><FeatureRoute anyOf={['classes', 'bulk_image_attendance']}><Classes /></FeatureRoute></StaffNavigationRoute></InstitutionClassesRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['admin', 'vendor_admin', 'owner', 'year_admin', 'branch_admin']} />}>
                <Route path="/promotion-queue" element={<InstitutionManagementRoute><FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><PromotionQueue /></FeatureRoute></InstitutionManagementRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['branch_admin']} />}>
                <Route path="/branch-workspace" element={<Navigate to="/branch-classes" replace />} />
                <Route path="/branch-year-admins" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><InstitutionAccess section="admins" /></FeatureRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['branch_admin', 'year_admin']} />}>
                <Route path="/branch-faculty" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchWorkspace section="faculty" /></FeatureRoute>} />
                <Route path="/branch-classes" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><Classes branchSetup /></FeatureRoute>} />
                <Route path="/branch-students" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchStudents /></FeatureRoute>} />
                <Route path="/branch-practicals" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><PracticalGroups /></FeatureRoute>} />
                <Route path="/branch-subjects" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchWorkspace section="subjects" /></FeatureRoute>} />
                <Route path="/branch-assignments" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchWorkspace section="assignments" /></FeatureRoute>} />
                <Route path="/branch-timetable" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchWorkspace section="timetable" /></FeatureRoute>} />
                <Route path="/branch-calendar" element={<FeatureRoute anyOf={['classes', 'academic_management', 'bulk_image_attendance']}><BranchWorkspace section="calendar" /></FeatureRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['faculty']} />}>
                <Route path="/faculty-dashboard" element={<FeatureRoute anyOf={['bulk_image_attendance', 'classes', 'lecture_wise_reports']}><FacultyDashboard /></FeatureRoute>} />
                <Route path="/faculty-students" element={<FeatureRoute anyOf={['bulk_image_attendance', 'classes']}><FacultyStudents /></FeatureRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['admin', 'vendor_admin', 'owner', 'rector', 'hod', 'faculty', 'year_admin']} />}>
                <Route path="/bulk-image-attendance" element={<FeatureRoute anyOf={['bulk_image_attendance']}><BulkImageAttendance /></FeatureRoute>} />
              </Route>
              <Route element={<ProtectedRoute allowedRoles={['super_admin', 'admin', 'vendor_admin', 'owner', 'faculty', 'branch_admin', 'year_admin']} />}>
                <Route path="/academic-attendance" element={<FeatureRoute anyOf={['bulk_image_attendance', 'classes', 'lecture_wise_reports']}><AcademicAttendance /></FeatureRoute>} />
                <Route path="/academic-reports" element={<FeatureRoute anyOf={['bulk_image_attendance', 'classes', 'lecture_wise_reports']}><AcademicReports /></FeatureRoute>} />
                <Route path="/exam-rooms" element={<InstitutionManagementRoute><FeatureRoute anyOf={['bulk_image_attendance', 'classes', 'academic_management']}><ExamRooms /></FeatureRoute></InstitutionManagementRoute>} />
              </Route>
              {/* Admin/Rector/HOD/Faculty Routes */}
              <Route element={<ProtectedRoute allowedRoles={['admin', 'vendor_admin', 'owner', 'rector', 'hod', 'user', 'student', 'staff']} />}>
                <Route path="/dashboard" element={<StaffNavigationRoute navKey="dashboard"><Dashboard /></StaffNavigationRoute>} />
                <Route path="/people" element={<StaffNavigationRoute navKey="people"><PeopleRoute /></StaffNavigationRoute>} />
                <Route path="/attendance" element={<StaffNavigationRoute navKey="attendance"><Attendance /></StaffNavigationRoute>} />
                <Route path="/cameras" element={<StaffNavigationRoute navKey="cameras"><FeatureRoute anyOf={['cameras']}><Cameras /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/reports" element={<StaffNavigationRoute navKey="reports"><FeatureRoute anyOf={['reports', 'report_detailed', 'report_payroll', 'lecture_wise_reports', 'parent_login']}><Reports /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/settings" element={<StaffNavigationRoute navKey="settings"><Settings /></StaffNavigationRoute>} />
                <Route path="/timetable" element={<StaffNavigationRoute navKey="timetable"><FeatureRoute anyOf={['shifts', 'add_shift']}><Timetable /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/wages" element={<StaffNavigationRoute navKey="wages"><FeatureRoute anyOf={['payroll', 'report_payroll', 'payable_hours']}><Wages /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/live-attendance" element={<StaffNavigationRoute navKey="live_attendance"><FeatureRoute anyOf={['live_attendance']}><LiveAttendance /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/resident-academic-setup" element={<StaffNavigationRoute navKey="academic_management"><FeatureRoute anyOf={['academic_management']}><AcademicManagement /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/faces" element={<StaffNavigationRoute navKey="faces"><FeatureRoute anyOf={['bulk_image_attendance', 'classes']}><Faces /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/leave-management" element={<StaffNavigationRoute navKey="leave_management"><FeatureRoute anyOf={['leave_management', 'parent_login']}><LeaveManagement /></FeatureRoute></StaffNavigationRoute>} />
                <Route path="/face-reset-requests" element={<StaffNavigationRoute navKey="face_reset_requests"><FaceResetRoute /></StaffNavigationRoute>} />
                <Route path="/hostel-alerts" element={<StaffNavigationRoute navKey="hostel_alerts"><HostelAlertsRoute /></StaffNavigationRoute>} />
                <Route path="/hostel-allocation" element={<HostelAllocationRoute />} />
              </Route>

              {/* Shared/User Routes */}
              <Route element={<ProtectedRoute allowedRoles={['admin', 'user', 'student', 'vendor_admin', 'owner', 'staff']} />}>
                <Route path="/users" element={<StaffNavigationRoute navKey="people"><People /></StaffNavigationRoute>} />
              </Route>
            </Route>
          </Routes>
        </BrowserRouter>
      </SocketProvider>
    </AuthProvider>
  );
}

export default App;
