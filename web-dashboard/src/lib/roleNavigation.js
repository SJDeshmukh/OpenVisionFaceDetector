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
  if (role === 'staff' || staffSession) return '/leave-management';
  if (role === 'user' || role === 'student') {
    if (isTuitionVertical(user?.vertical)) return '/attendance';
    return usesStudentRecords(user?.vertical) && hasFeature(user, 'leave_management')
      ? '/leave-management'
      : '/attendance';
  }
  return '/dashboard';
};
