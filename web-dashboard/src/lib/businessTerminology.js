const VERTICAL_ALIASES = {
  school_college_bulk_attendance: 'college',
  tuition_bulk_attendance: 'tuition',
};

export const normalizeBusinessVertical = (vertical) => {
  const normalized = String(vertical || '').trim().toLowerCase();
  return VERTICAL_ALIASES[normalized] || normalized;
};

const PROFILES = {
  school: {
    person: 'Student',
    people: 'Students',
    group: 'Class',
    groups: 'Classes',
    section: 'Section',
    staff: 'Faculty',
    staffPlural: 'Faculty',
    groupedPeople: true,
    studentRecords: true,
    academic: true,
    registration: 'Student Registration',
    attendance: 'Student Attendance',
    checkIn: 'Check In',
    checkOut: 'Check Out',
    present: 'Present',
    absent: 'Absent',
    insideLabel: 'Present Today',
    outsideLabel: 'Absent Today',
    leaveManagement: 'Leave Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Attendance Dashboard',
    details: 'Student Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Year',
      secondary: 'Division',
      tertiary: 'Branch',
      labelPlaceholder: 'Label (e.g., TY-CSE-A)',
    },
  },
  college: {
    person: 'Student',
    people: 'Students',
    group: 'Class',
    groups: 'Classes',
    section: 'Section',
    staff: 'Faculty',
    staffPlural: 'Faculty',
    groupedPeople: true,
    studentRecords: true,
    academic: true,
    registration: 'Student Registration',
    attendance: 'Student Attendance',
    checkIn: 'Check In',
    checkOut: 'Check Out',
    present: 'Present',
    absent: 'Absent',
    insideLabel: 'Present Today',
    outsideLabel: 'Absent Today',
    leaveManagement: 'Leave Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Attendance Dashboard',
    details: 'Student Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Year',
      secondary: 'Division',
      tertiary: 'Branch',
      labelPlaceholder: 'Label (e.g., TY-CSE-A)',
    },
  },
  tuition: {
    person: 'Student',
    people: 'Students',
    group: 'Batch',
    groups: 'Batches',
    section: 'Group',
    staff: 'Teacher',
    staffPlural: 'Teachers',
    groupedPeople: true,
    studentRecords: true,
    academic: true,
    registration: 'Student Registration',
    attendance: 'Student Attendance',
    checkIn: 'Check In',
    checkOut: 'Check Out',
    present: 'Present',
    absent: 'Absent',
    insideLabel: 'Present Today',
    outsideLabel: 'Absent Today',
    leaveManagement: 'Leave Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Attendance Dashboard',
    details: 'Student Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Level / Course',
      secondary: 'Group',
      tertiary: 'Subject / Stream',
      labelPlaceholder: 'Batch label (e.g., JEE-Morning-A)',
    },
  },
  hostel: {
    person: 'Resident',
    people: 'Residents',
    group: 'Room',
    groups: 'Rooms',
    section: 'Block',
    staff: 'Warden',
    staffPlural: 'Wardens',
    groupedPeople: true,
    // The API stores hostel residents as the legacy `student` person type.
    studentRecords: true,
    academic: false,
    registration: 'Resident Registration',
    attendance: 'Hostel Attendance',
    checkIn: 'Hostel Entry',
    checkOut: 'Hostel Exit',
    present: 'Inside Hostel',
    absent: 'Outside Hostel',
    insideLabel: 'Inside Hostel',
    outsideLabel: 'Outside Hostel',
    leaveManagement: 'Leave & Gate Pass Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Hostel Operations Dashboard',
    details: 'Resident Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Floor',
      secondary: 'Block',
      tertiary: 'Wing / Building',
      labelPlaceholder: 'Room label (e.g., A-101)',
    },
  },
  daily_wages: {
    person: 'Employee',
    people: 'Employees',
    group: 'Department',
    groups: 'Departments',
    section: 'Team',
    staff: 'Supervisor',
    staffPlural: 'Supervisors',
    groupedPeople: false,
    studentRecords: false,
    academic: false,
    registration: 'Worker Registration',
    attendance: 'Workforce Attendance',
    checkIn: 'Shift Start',
    checkOut: 'Shift End',
    present: 'Present',
    absent: 'Absent',
    insideLabel: 'On Duty Today',
    outsideLabel: 'Absent Today',
    leaveManagement: 'Leave Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Workforce Dashboard',
    details: 'Employee Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Department',
      secondary: 'Team',
      tertiary: 'Site / Shift',
      labelPlaceholder: 'Department label (e.g., Civil-Team-A)',
    },
  },
  wages: {
    person: 'Employee',
    people: 'Employees',
    group: 'Department',
    groups: 'Departments',
    section: 'Team',
    staff: 'Supervisor',
    staffPlural: 'Supervisors',
    groupedPeople: false,
    studentRecords: false,
    academic: false,
    registration: 'Employee Registration',
    attendance: 'Attendance',
    checkIn: 'Check In',
    checkOut: 'Check Out',
    present: 'Present',
    absent: 'Absent',
    insideLabel: 'Present Today',
    outsideLabel: 'Absent Today',
    leaveManagement: 'Leave Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Attendance Dashboard',
    details: 'Employee Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Department',
      secondary: 'Team',
      tertiary: 'Location / Shift',
      labelPlaceholder: 'Department label (e.g., Operations-A)',
    },
  },
  factory: {
    person: 'Employee',
    people: 'Employees',
    group: 'Department',
    groups: 'Departments',
    section: 'Team',
    staff: 'Supervisor',
    staffPlural: 'Supervisors',
    groupedPeople: false,
    studentRecords: false,
    academic: false,
    registration: 'Employee Registration',
    attendance: 'Factory Attendance',
    checkIn: 'Punch In',
    checkOut: 'Punch Out',
    present: 'Present',
    absent: 'Absent',
    insideLabel: 'Present on Floor',
    outsideLabel: 'Absent Today',
    leaveManagement: 'Leave Management',
    leaveApproval: 'Leave Approval',
    dashboard: 'Plant Attendance Dashboard',
    details: 'Employee Details',
    parentPortal: 'Parent Portal',
    groupFields: {
      primary: 'Department',
      secondary: 'Unit / Line',
      tertiary: 'Plant / Wing',
      labelPlaceholder: 'Department label (e.g., Assembly-Line-1)',
    },
  },
};

const DEFAULT_PROFILE = {
  person: 'Employee',
  people: 'Employees',
  group: 'Department',
  groups: 'Departments',
  section: 'Team',
  staff: 'Staff',
  staffPlural: 'Staff',
  groupedPeople: false,
  studentRecords: false,
  academic: false,
  registration: 'Registration',
  attendance: 'Attendance',
  checkIn: 'Check In',
  checkOut: 'Check Out',
  present: 'Present',
  absent: 'Absent',
  insideLabel: 'Present Today',
  outsideLabel: 'Absent Today',
  leaveManagement: 'Leave Management',
  leaveApproval: 'Leave Approval',
  dashboard: 'Dashboard',
  details: 'Details',
  parentPortal: 'Parent Portal',
  groupFields: {
    primary: 'Department',
    secondary: 'Team',
    tertiary: 'Location / Branch',
    labelPlaceholder: 'Department label (e.g., Engineering)',
  },
};

export const getBusinessTerminology = (vertical) => ({
  ...DEFAULT_PROFILE,
  ...(PROFILES[normalizeBusinessVertical(vertical)] || {}),
  vertical: normalizeBusinessVertical(vertical),
});

export const usesStudentRecords = (vertical) => getBusinessTerminology(vertical).studentRecords;
export const isHostelVertical = (vertical) => normalizeBusinessVertical(vertical) === 'hostel';
export const isTuitionVertical = (vertical) => normalizeBusinessVertical(vertical) === 'tuition';
export const isClassroomVertical = (vertical) => {
  const v = normalizeBusinessVertical(vertical);
  return v === 'school' || v === 'college' || v === 'tuition';
};

export const isCollegeAcademicVertical = (vertical) => {
  const v = normalizeBusinessVertical(vertical);
  return v === 'school' || v === 'college';
};

const preserveCase = (source, replacement) => {
  if (source === source.toUpperCase()) return replacement.toUpperCase();
  if (source[0] === source[0].toUpperCase()) return replacement;
  return replacement.toLowerCase();
};

/** Translate legacy/configured labels without changing their stored field keys. */
export const localizeBusinessLabel = (label, terminology) => {
  if (!label || !terminology) return label;
  let result = String(label);
  const replacements = [
    [/\bstudents\b/gi, terminology.people],
    [/\bstudent\b/gi, terminology.person],
    [/\bclasses\b/gi, terminology.groups],
    [/\bclass\b/gi, terminology.group],
    [/\bsection\b/gi, terminology.section],
    [/\bfaculty\b/gi, terminology.staff],
  ];
  replacements.forEach(([pattern, replacement]) => {
    result = result.replace(pattern, match => preserveCase(match, replacement));
  });
  return result.replace(/\b([A-Za-z]+)\s*\/\s*\1\b/gi, '$1');
};
