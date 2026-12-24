import { isTuitionVertical, usesStudentRecords } from './businessTerminology';

const hasFeature = (user, feature) => Array.isArray(user?.features) && user.features.includes(feature);

/** Return a landing page the current role is actually authorized to open. */
export const roleHomePath = (user, { staffSession = null } = {}) => {
  const role = String(user?.role || '').toLowerCase();
  if (role === 'super_admin') return '/admin/vendors';
  if (role === 'parent') return '/parent';
  if (role === 'year_admin' || role === 'branch_admin') return '/branch-classes';
  if (role === 'faculty') {
    return isTuitionVertical(user?.vertical) ? '/bulk-image-attendance' : '/faculty-dashboard';
  }
  if (staffSession) {
    const allowed = new Set(Array.isArray(staffSession.navbar_items) ? staffSession.navbar_items : []);
    if (hasFeature(user, 'leave_management') && allowed.has('leave_management')) return '/leave-management';
    const firstAllowed = [
      ['dashboard', '/dashboard'],
      ['attendance', '/attendance'],
      ['bulk_image_attendance', '/bulk-image-attendance'],
      ['reports', '/reports'],
      ['people', '/people'],
      ['faces', '/faces'],
      ['classes', '/classes'],
      ['academic_management', '/resident-academic-setup'],
      ['timetable', '/timetable'],
      ['wages', '/wages'],
      ['live_attendance', '/live-attendance'],
      ['cameras', '/cameras'],
      ['settings', '/settings'],
      ['face_reset_requests', '/face-reset-requests'],
      ['hostel_alerts', '/hostel-alerts'],
      ['hostel_allocation', '/hostel-allocation'],
    ].find(([key]) => allowed.has(key));
    return firstAllowed?.[1] || '/dashboard';
  }
  if (role === 'staff') {
    return hasFeature(user, 'leave_management') ? '/leave-management' : '/attendance';
  }
  if (role === 'user' || role === 'student') {
    if (isTuitionVertical(user?.vertical)) return '/attendance';
    return usesStudentRecords(user?.vertical) && hasFeature(user, 'leave_management')
      ? '/leave-management'
      : '/attendance';
  }
  return '/dashboard';
};
