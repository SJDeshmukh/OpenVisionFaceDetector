import SearchableSelect from "../components/SearchableSelect";
import { Fragment, useState, useEffect, useRef } from 'react';
import axios from 'axios';
import { useAuth } from '../context/AuthContext';
import {
  Search,
  Filter,
  Download,
  Calendar,
  MapPin,
  User,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  RefreshCw,
  Save
} from 'lucide-react';
import { cn } from '../lib/utils';
import { API_URL } from '../config';
import { getBusinessTerminology, usesStudentRecords, isHostelVertical } from '../lib/businessTerminology';

import { useSocket } from '../context/SocketContext';

const localDateString = (date = new Date()) => {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
};

const previousDateString = (dateString) => {
  const [year, month, day] = String(dateString).split('-').map(Number);
  const previous = new Date(Date.UTC(year, month - 1, day));
  previous.setUTCDate(previous.getUTCDate() - 1);
  return previous.toISOString().slice(0, 10);
};

const MAX_ATTENDANCE_RANGE_DAYS = 31;

const shiftDateString = (dateString, days) => {
  const [year, month, day] = String(dateString).split('-').map(Number);
  if (![year, month, day].every(Number.isFinite)) return '';
  const shifted = new Date(Date.UTC(year, month - 1, day));
  shifted.setUTCDate(shifted.getUTCDate() + days);
  return shifted.toISOString().slice(0, 10);
};

const currentShiftOperationalDate = (schedules = [], now = new Date()) => {
  let shiftTimezoneDate = '';
  for (const schedule of schedules) {
    if (!schedule?.is_cross_midnight || !schedule?.start_time) continue;
    try {
      const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone: schedule.timezone || 'Asia/Kolkata',
        year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      }).formatToParts(now);
      const value = (type) => Number(parts.find((part) => part.type === type)?.value);
      const dateString = `${value('year')}-${String(value('month')).padStart(2, '0')}-${String(value('day')).padStart(2, '0')}`;
      if (!shiftTimezoneDate) shiftTimezoneDate = dateString;
      const [startHour, startMinute] = String(schedule.start_time).split(':').map(Number);
      const currentMinutes = value('hour') * 60 + value('minute');
      const startMinutes = startHour * 60 + startMinute;
      if ([startHour, startMinute, currentMinutes].every(Number.isFinite) && currentMinutes < startMinutes) {
        return previousDateString(dateString);
      }
    } catch {
      // An invalid tenant timezone falls back to the browser's local clock.
      const [startHour, startMinute] = String(schedule.start_time).split(':').map(Number);
      if (now.getHours() * 60 + now.getMinutes() < startHour * 60 + startMinute) {
        return localDateString(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1));
      }
    }
  }
  return shiftTimezoneDate || localDateString(now);
};

const Attendance = () => {
  const { socket } = useSocket();
  const [logs, setLogs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [expandedRow, setExpandedRow] = useState(null);
  const [currentPage, setCurrentPage] = useState(1);
  const [paginationWarning, setPaginationWarning] = useState(null);
  const [dateRangeNotice, setDateRangeNotice] = useState('');
  const lastRequestIdRef = useRef(0);
  const parseDate = (timestamp) => {
    if (!timestamp) return new Date();
    // Handle various formats: ISO, SQLite, Postgres
    const ts = typeof timestamp === 'string' ? timestamp.replace(' ', 'T') : timestamp;
    const d = new Date(ts);
    return isNaN(d.getTime()) ? new Date() : d;
  };
  const imageSource = (value) => {
    if (!value) return '';
    if (value.startsWith('data:') || value.startsWith('http://') || value.startsWith('https://')) return value;
    return `data:image/jpeg;base64,${value}`;
  };

  const getLocalDateString = localDateString;

  const [filterOptions, setFilterOptions] = useState({ names: [], departments: [], designations: [], shifts: [], phones: [], dynamic_filters: {}, visible_standard_filters: {}, shift_schedules: [] });
  const [summarySelection, setSummarySelection] = useState({ key: '', status: 'all' });
  const [checkoutTimes, setCheckoutTimes] = useState({});
  const [checkoutSavingKey, setCheckoutSavingKey] = useState('');
  const [checkoutErrors, setCheckoutErrors] = useState({});
  const [checkoutMessage, setCheckoutMessage] = useState('');
  const [filters, setFilters] = useState(() => {
    const today = getLocalDateString();
    return {
      startDate: today,
      endDate: today,
      department: '',
      designation: '',
      shift: '',
      phone: '',
      name: '',
      deviceName: '',
      sourceType: ''
    };
  });
  const [deviceOptions, setDeviceOptions] = useState([]);
  const [filtersReady, setFiltersReady] = useState(false);
  const initialOperationalDateResolvedRef = useRef(false);
  const { user } = useAuth();
  const terminology = getBusinessTerminology(user?.vertical);
  const schoolFlow = usesStudentRecords(user?.vertical);
  const isHostel = isHostelVertical(user?.vertical);
  const isRegularUser = user?.role === 'user' || user?.role === 'student';
  const supportsAcademicSourceFilter = Boolean(
    terminology.academic
    && !isHostel
    && user?.features?.some((feature) => (
      ['bulk_image_attendance', 'classes', 'lecture_wise_reports'].includes(feature)
    ))
  );
  const effectiveSourceType = supportsAcademicSourceFilter
    && ['bulk', 'standard'].includes(filters.sourceType)
    ? filters.sourceType
    : '';
  const canManageCheckout = ['super_admin', 'vendor_admin', 'admin', 'owner'].includes(String(user?.role || '').toLowerCase());
  const canViewEveningRound = isHostel
    && user?.features?.includes('hostel_evening_attendance')
    && canManageCheckout;
  const lateMarkEnabled = user?.features?.includes('late_mark');
  const [personType, setPersonType] = useState('student');
  const [eveningRound, setEveningRound] = useState(null);
  const [eveningSelection, setEveningSelection] = useState({ roundDate: '', status: '' });
  const filtersRef = useRef(filters);
  const fetchLogsRef = useRef(null);
  useEffect(() => {
    filtersRef.current = filters;
  }, [filters]);
  const personLabel = schoolFlow ? (personType === 'faculty' ? terminology.staff : terminology.person) : terminology.person;

  useEffect(() => {
    if (!canViewEveningRound) {
      setEveningRound(null);
      return undefined;
    }
    let active = true;
    const refreshEveningRound = () => axios.get(`${API_URL}/hostel-evening/summary`, {
      params: {
        start_date: filters.startDate || undefined,
        end_date: filters.endDate || undefined,
      },
    })
      .then((response) => {
        if (active) setEveningRound(response.data?.enabled ? response.data : null);
      })
      .catch((requestError) => {
        if (active) setEveningRound(null);
        if (requestError.response?.status !== 403) {
          console.warn('Unable to refresh evening hostel attendance', requestError);
        }
      });
    refreshEveningRound();
    const timer = window.setInterval(refreshEveningRound, 15000);
    const onRoundUpdated = (event) => {
      if (String(event?.vendor_id) === String(user?.vendor_id)) refreshEveningRound();
    };
    socket?.on('hostel_evening_updated', onRoundUpdated);
    socket?.on('attendance_updated', onRoundUpdated);
    return () => {
      active = false;
      window.clearInterval(timer);
      socket?.off('hostel_evening_updated', onRoundUpdated);
      socket?.off('attendance_updated', onRoundUpdated);
    };
  }, [canViewEveningRound, socket, user?.vendor_id, filters.startDate, filters.endDate]);

  useEffect(() => {
    setEveningSelection({ roundDate: '', status: '' });
  }, [filters.startDate, filters.endDate]);

  useEffect(() => {
    fetchFilters(filtersRef.current);
  }, []);

  useEffect(() => {
    if (!filtersReady) return;
    fetchLogs(); // Trigger fetch after shift-aware filters are ready.
    setCurrentPage(1);
    setExpandedRow(null);
    setSummarySelection({ key: '', status: 'all' });
  }, [filters, personType, filtersReady]);

  useEffect(() => {
    if (!socket || !user?.vendor_id) return;
    const handleAttendanceUpdated = (ev) => {
      // If filters are active, we might need a full refresh to be safe
      // but for "real time" we can just re-fetch the current view.
      if (String(ev.vendor_id) === String(user.vendor_id)) {
        fetchLogsRef.current?.(true, true);
        fetchFilters(filtersRef.current);
      }
    };
    const handlePersonsUpdated = (ev) => {
      if (String(ev.vendor_id) === String(user.vendor_id)) {
        if (ev.action === 'reconcile') return; // Ignore kiosk connection handshake
        fetchLogsRef.current?.(true, true);
        fetchFilters(filtersRef.current);
      }
    };
    socket.on('attendance_updated', handleAttendanceUpdated);
    socket.on('persons_updated', handlePersonsUpdated);

    return () => {
      socket.off('attendance_updated', handleAttendanceUpdated);
      socket.off('persons_updated', handlePersonsUpdated);
    };
  }, [socket, user?.vendor_id]);

  useEffect(() => {
    const t = setTimeout(() => fetchFilters(filtersRef.current), 250);
    return () => clearTimeout(t);
  }, [filters, personType]);

  const fetchFilters = async (activeFilters) => {
    try {
      const params = new URLSearchParams();
      if (schoolFlow) params.append('person_type', personType);
      const f = activeFilters || {};
      Object.entries(filterOptions.dynamic_filters || {}).forEach(([key]) => {
        const v = f[key];
        if (v && String(v).trim() !== '') params.append(key, v);
      });
      const res = await axios.get(`${API_URL}/attendance/filters?${params.toString()}`);
      const nextOptions = res.data || {};
      setFilterOptions(nextOptions);
      const nextFilters = { ...filtersRef.current };
      const schedules = Array.isArray(nextOptions.shift_schedules) ? nextOptions.shift_schedules : [];
      if (!initialOperationalDateResolvedRef.current && schedules.length > 0) {
        initialOperationalDateResolvedRef.current = true;
        const calendarToday = getLocalDateString();
        if (nextFilters.startDate === calendarToday && nextFilters.endDate === calendarToday) {
          const operationalDate = currentShiftOperationalDate(schedules);
          nextFilters.startDate = operationalDate;
          nextFilters.endDate = operationalDate;
        }
      }
      Object.entries(nextOptions.dynamic_filters || {}).forEach(([key, cfg]) => {
        const allowed = new Set(((cfg && cfg.options) || []).map(String));
        if (nextFilters[key] && !allowed.has(String(nextFilters[key]))) nextFilters[key] = '';
      });
      const current = filtersRef.current;
      const changed = Object.keys(nextFilters).some(k => String(nextFilters[k] ?? '') !== String(current[k] ?? ''));
      if (changed) setFilters(nextFilters);
    } catch (error) {
      console.error("Error fetching filters:", error);
    } finally {
      setFiltersReady(true);
    }
  };

  const fetchLogs = async (isBackground = false, forceRefresh = false) => {
    const requestId = ++lastRequestIdRef.current;
    // Only set refreshing state for manual actions (not auto-refresh)
    if (!isBackground) setIsRefreshing(true);

    try {
      const params = new URLSearchParams();
      if (schoolFlow) params.append('person_type', personType);
      if (filters.startDate) params.append('start_date', filters.startDate);
      if (filters.endDate) params.append('end_date', filters.endDate);
      if (isRegularUser && (user?.person_id || user?.id)) {
        params.append('person_id', user.person_id || user.id);
      }
      Object.entries(filterOptions.dynamic_filters || {}).forEach(([key, cfg]) => {
        const val = filters[key];
        if (val && String(val).trim() !== '') {
          params.append(key, val);
        }
      });

      if (filters.deviceName && String(filters.deviceName).trim() !== '') {
        params.append('device_name', filters.deviceName);
      }
      if (forceRefresh) {
        params.append('nocache', '1');
      }
      const headers = forceRefresh ? { 'Cache-Control': 'no-cache' } : {};
      const batchSize = 500;
      const maximumEvents = 10000;
      const eventsById = new Map();
      let offset = 0;
      let hasMore = true;

      while (hasMore && offset < maximumEvents) {
        params.set('limit', String(batchSize));
        params.set('offset', String(offset));
        const response = await axios.get(`${API_URL}/attendance?${params.toString()}`, { headers });
        if (requestId !== lastRequestIdRef.current) return;

        const batch = response.data?.attendance || [];
        batch.forEach((item) => {
          const key = item.id != null
            ? `id:${item.id}`
            : `${item.person_id || item.name}:${item.timestamp}:${item.status}`;
          eventsById.set(key, item);
        });
        const pageInfo = response.data?.pagination;
        hasMore = pageInfo ? pageInfo.has_more === true : batch.length === batchSize;
        offset += batchSize;
      }

      const list = Array.from(eventsById.values());
      setLogs(list);
      setPaginationWarning(
        hasMore
          ? `More than ${maximumEvents.toLocaleString()} events match these filters. Narrow the date range to view every record.`
          : null
      );
      try {
        const setNames = new Set();
        list.forEach(l => {
          const dn = l.device_name || '';
          if (dn && dn.trim() !== '') setNames.add(dn.trim());
        });
        setDeviceOptions(Array.from(setNames).sort());
      } catch (e) { }
      setError(null);
    } catch (error) {
      if (requestId !== lastRequestIdRef.current) return;
      console.error("Error fetching logs:", error);
      setPaginationWarning(null);
      if (error.response && error.response.status === 403) {
        setError(error.response.data.error || "Access Denied");
      }
    } finally {
      if (requestId === lastRequestIdRef.current) {
        // Always turn off blocking loader (for initial load) and refreshing spinner
        setLoading(false);
        setIsRefreshing(false);
      }
    }
  };

  const handleSearch = () => {
    fetchLogs(false, true);
  };
  fetchLogsRef.current = fetchLogs;

  const updateStartDate = (startDate) => {
    if (!startDate) {
      setDateRangeNotice('');
      setFilters({ ...filters, startDate });
      return;
    }
    const maximumEndDate = shiftDateString(startDate, MAX_ATTENDANCE_RANGE_DAYS - 1);
    let endDate = filters.endDate;
    if (!endDate || endDate < startDate) endDate = startDate;
    if (endDate > maximumEndDate) endDate = maximumEndDate;
    setDateRangeNotice(endDate !== filters.endDate
      ? `Date ranges are limited to ${MAX_ATTENDANCE_RANGE_DAYS} days. The end date was adjusted automatically.`
      : '');
    setFilters({ ...filters, startDate, endDate });
  };

  const updateEndDate = (endDate) => {
    if (!endDate) {
      setDateRangeNotice('');
      setFilters({ ...filters, endDate });
      return;
    }
    let startDate = filters.startDate;
    const minimumStartDate = shiftDateString(endDate, -(MAX_ATTENDANCE_RANGE_DAYS - 1));
    if (!startDate || startDate > endDate) startDate = endDate;
    if (startDate < minimumStartDate) startDate = minimumStartDate;
    setDateRangeNotice(startDate !== filters.startDate
      ? `Date ranges are limited to ${MAX_ATTENDANCE_RANGE_DAYS} days. The start date was adjusted automatically.`
      : '');
    setFilters({ ...filters, startDate, endDate });
  };

  const handleExport = () => {
    const params = new URLSearchParams();
    if (schoolFlow) params.append('person_type', personType);
    if (filters.startDate) params.append('start_date', filters.startDate);
    if (filters.endDate) params.append('end_date', filters.endDate);
    Object.entries(filterOptions.dynamic_filters || {}).forEach(([key, cfg]) => {
      const val = filters[key];
      if (val && String(val).trim() !== '') {
        params.append(key, val);
      }
    });

    // Add token for auth
    if (user?.token) params.append('token', user.token);

    window.location.href = `${API_URL}/reports/export?${params.toString()}`;
  };

  const getStatus = (log) => {
    if (isHostel) {
      if (log.status === 'CHECK_OUT') {
        return { label: 'Hostel Exit', color: 'bg-sky-100 text-sky-800' };
      }
      return { label: 'Hostel Entry', color: 'bg-emerald-100 text-emerald-800' };
    }

    if (!lateMarkEnabled) {
      return log.status === 'CHECK_OUT'
        ? { label: 'Check Out', color: 'bg-slate-100 text-slate-700' }
        : { label: 'Check In', color: 'bg-green-100 text-green-700' };
    }

    // Backend provided late flag
    // Handle both integer 1/0 and boolean true/false or string "1"
    if (log.is_late === 1 || log.is_late === true || log.is_late === '1') {
      return { label: 'Late', color: 'bg-amber-100 text-amber-700' };
    }

    // Check Out
    if (log.status === 'CHECK_OUT') {
      return { label: 'Check Out', color: 'bg-slate-100 text-slate-700' };
    }

    // On Time Check In
    if (log.status === 'CHECK_IN') {
      return { label: 'On Time', color: 'bg-green-100 text-green-700' };
    }

    // Fallback based on timestamp if old data (legacy support)
    // Note: This fallback uses hardcoded 9:30 AM which might differ from DB logic
    // but useful for old records without is_late flag.
    const d = parseDate(log.timestamp);
    const hour = d.getHours();
    if (hour < 9) return { label: 'Early', color: 'bg-blue-100 text-blue-700' };
    if (hour === 9 && d.getMinutes() <= 30) return { label: 'On Time', color: 'bg-green-100 text-green-700' };
    return { label: 'Late', color: 'bg-amber-100 text-amber-700' };
  };

  const showShiftColumn = user?.features?.includes('shifts') && !!(filterOptions.dynamic_filters && filterOptions.dynamic_filters.shift);

  const operationalDateKey = (log) => {
    const storedDate = String(log.attendance_date || '').trim().slice(0, 10);
    if (/^\d{4}-\d{2}-\d{2}$/.test(storedDate)) return storedDate;
    return getLocalDateString(parseDate(log.timestamp));
  };

  const formatOperationalDate = (value) => {
    const parts = String(value || '').split('-').map(Number);
    if (parts.length === 3 && parts.every(Number.isFinite)) {
      return new Date(parts[0], parts[1] - 1, parts[2]).toLocaleDateString();
    }
    return value || '';
  };

  const filteredBySource = logs.filter((log) => {
    if (!effectiveSourceType) return true;
    const isBulk =
      String(log.device_name || '').trim().toLowerCase() === 'bulk_image_api' ||
      String(log.shift_name || log.activity || '').trim().toLowerCase().startsWith('lecture:');
    return effectiveSourceType === 'bulk' ? isBulk : !isBulk;
  });

  const groupedLogs = filteredBySource.reduce((acc, log) => {
    // Group by the immutable shift/operational day from the backend. Grouping
    // by the timestamp's calendar date splits overnight IN/OUT pairs.
    const logDate = operationalDateKey(log);
    // A date change renders before the replacement request completes. Keep
    // the previous response from briefly leaking into the new date's cards.
    if (filters.startDate && logDate < filters.startDate) return acc;
    if (filters.endDate && logDate > filters.endDate) return acc;
    const shiftName = String(log.shift || 'Work').trim() || 'Work';
    const key = log.person_id
      ? `id:${log.person_id}-${logDate}-${shiftName}`
      : `name:${log.vendor_id || 'unknown'}:${log.name}-${logDate}-${shiftName}`;

    if (!acc[key]) {
      acc[key] = {
        key,
        name: log.name,
        person_id: log.person_id || null,
        attendanceDate: logDate,
        shiftName,
        logs: []
      };
    }
    acc[key].logs.push(log);
    return acc;
  }, {});

  // Convert to array and sort by latest timestamp
  const sortedGroups = Object.entries(groupedLogs)
    .map(([_, group]) => ({
      key: group.key,
      name: group.name,
      person_id: group.person_id,
      attendanceDate: group.attendanceDate,
      shiftName: group.shiftName,
      logs: group.logs.sort((a, b) => parseDate(b.timestamp) - parseDate(a.timestamp)),
      latestLog: group.logs.sort((a, b) => parseDate(b.timestamp) - parseDate(a.timestamp))[0]
    }))
    .sort((a, b) => parseDate(b.latestLog.timestamp) - parseDate(a.latestLog.timestamp));

  const shiftSchedules = Array.isArray(filterOptions.shift_schedules) ? filterOptions.shift_schedules : [];
  const scheduleByName = new Map(shiftSchedules.map((shift) => [String(shift.name || '').trim().toLowerCase(), shift]));
  const summaryKeys = new Set(sortedGroups.map((group) => `${group.attendanceDate}::${group.shiftName}`));
  if (filters.startDate && filters.startDate === filters.endDate) {
    shiftSchedules.forEach((shift) => summaryKeys.add(`${filters.startDate}::${shift.name}`));
  }

  const isShiftComplete = (attendanceDate, schedule) => {
    if (!schedule?.end_time) return attendanceDate < getLocalDateString();
    const [year, month, day] = attendanceDate.split('-').map(Number);
    const [hour, minute] = String(schedule.end_time).split(':').map(Number);
    if (![year, month, day, hour, minute].every(Number.isFinite)) return false;
    const end = new Date(Date.UTC(year, month - 1, day, hour, minute));
    if (schedule.is_cross_midnight) end.setUTCDate(end.getUTCDate() + 1);
    try {
      const parts = new Intl.DateTimeFormat('en-CA', {
        timeZone: schedule.timezone || 'Asia/Kolkata',
        year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
      }).formatToParts(new Date());
      const value = (type) => Number(parts.find((part) => part.type === type)?.value);
      const zonedNow = Date.UTC(value('year'), value('month') - 1, value('day'), value('hour'), value('minute'));
      return end.getTime() <= zonedNow;
    } catch {
      const localEnd = new Date(year, month - 1, day, hour, minute);
      if (schedule.is_cross_midnight) localEnd.setDate(localEnd.getDate() + 1);
      return localEnd.getTime() <= Date.now();
    }
  };

  const completedShiftSummaries = Array.from(summaryKeys)
    .map((key) => {
      const separator = key.indexOf('::');
      const attendanceDate = key.slice(0, separator);
      const shiftName = key.slice(separator + 2);
      const schedule = scheduleByName.get(shiftName.trim().toLowerCase());
      if (!schedule || !isShiftComplete(attendanceDate, schedule)) return null;
      const groups = sortedGroups.filter((group) => group.attendanceDate === attendanceDate && group.shiftName === shiftName);
      return {
        key,
        attendanceDate,
        shiftName,
        schedule,
        checkedIn: groups.filter((group) => group.logs.some((log) => log.status === 'CHECK_IN')).length,
        checkedOut: groups.filter((group) => group.logs.some((log) => log.status === 'CHECK_OUT')).length,
        missingCheckout: groups.filter((group) => (
          group.logs.some((log) => log.status === 'CHECK_IN')
          && group.latestLog.status !== 'CHECK_OUT'
        )).length,
      };
    })
    .filter(Boolean)
    .sort((a, b) => b.attendanceDate.localeCompare(a.attendanceDate) || a.schedule.start_time.localeCompare(b.schedule.start_time));

  const showManualCheckoutColumn = canManageCheckout
    && !schoolFlow
    && !isHostel
    && summarySelection.key
    && ['missing_checkout', 'check_out'].includes(summarySelection.status);

  const checkoutInputTime = (timestamp) => {
    const parsed = parseDate(timestamp);
    if (Number.isNaN(parsed.getTime())) return '';
    return `${String(parsed.getHours()).padStart(2, '0')}:${String(parsed.getMinutes()).padStart(2, '0')}`;
  };

  const handleManualCheckout = async (group, existingCheckout = null) => {
    const checkoutTime = checkoutTimes[group.key]
      || (existingCheckout ? checkoutInputTime(existingCheckout.timestamp) : '');
    if (!group.person_id || !checkoutTime) {
      setCheckoutErrors((current) => ({
        ...current,
        [group.key]: !group.person_id ? 'This record is not linked to an employee.' : 'Choose a checkout time.',
      }));
      return;
    }

    setCheckoutSavingKey(group.key);
    setCheckoutMessage('');
    setCheckoutErrors((current) => ({ ...current, [group.key]: '' }));
    try {
      let response;
      if (existingCheckout) {
        response = await axios.patch(`${API_URL}/attendance/manual-checkout/${existingCheckout.id}`, {
          checkout_time: checkoutTime,
        });
      } else {
        const sourceEventId = globalThis.crypto?.randomUUID?.()
          || `manual-checkout-${group.person_id}-${group.attendanceDate}-${Date.now()}`;
        response = await axios.post(`${API_URL}/attendance/manual-checkout`, {
          person_id: group.person_id,
          attendance_date: group.attendanceDate,
          checkout_time: checkoutTime,
          source_event_id: sourceEventId,
        });
      }
      setCheckoutMessage(response.data?.message || `${existingCheckout ? 'Checkout updated' : 'Checkout saved'} for ${group.name}. Working hours and wages are updated.`);
      setCheckoutTimes((current) => {
        const next = { ...current };
        delete next[group.key];
        return next;
      });
      await Promise.all([
        fetchLogs(false, true),
        fetchFilters(filtersRef.current),
      ]);
    } catch (requestError) {
      const message = requestError.response?.data?.error || 'Unable to save the checkout. Please try again.';
      setCheckoutErrors((current) => ({ ...current, [group.key]: message }));
    } finally {
      setCheckoutSavingKey('');
    }
  };

  const eveningDays = Array.isArray(eveningRound?.days) && eveningRound.days.length
    ? eveningRound.days
    : (eveningRound?.enabled ? [eveningRound] : []);

  const eveningBadgeMeta = {
    verified: { label: 'Evening Verified', color: 'bg-emerald-100 text-emerald-800' },
    inside: { label: 'Inside Hostel', color: 'bg-indigo-100 text-indigo-800' },
    on_leave: { label: 'On Approved Leave', color: 'bg-amber-100 text-amber-800' },
    not_verified: { label: 'Awaiting Verification', color: 'bg-rose-100 text-rose-800' },
  };

  const toggleEveningSelection = (roundDate, status) => {
    setCurrentPage(1);
    setExpandedRow(null);
    setEveningSelection((current) => (
      current.roundDate === roundDate && current.status === status
        ? { roundDate: '', status: '' }
        : { roundDate, status }
    ));
  };

  const visibleGroups = (() => {
    if (eveningSelection.roundDate && eveningSelection.status) {
      const dayEntry = eveningDays.find((d) => d.round_date === eveningSelection.roundDate);
      const idKey = `${eveningSelection.status}_ids`;
      const idList = Array.isArray(dayEntry?.[idKey]) ? dayEntry[idKey] : [];
      const idSet = new Set(idList.map(Number));
      const matched = sortedGroups.filter(
        (group) => group.attendanceDate === eveningSelection.roundDate && idSet.has(Number(group.person_id))
      );
      const presentIds = new Set(matched.map((g) => Number(g.person_id)));
      const residentsById = eveningRound?.residents_by_id || {};
      const badge = eveningBadgeMeta[eveningSelection.status] || eveningBadgeMeta.not_verified;
      const synthetic = idList
        .filter((pid) => !presentIds.has(Number(pid)))
        .map((pid) => {
          const r = residentsById[String(pid)] || {};
          const name = r.name || `Resident #${pid}`;
          const syntheticLog = {
            id: `evening-${eveningSelection.roundDate}-${pid}`,
            name,
            person_id: Number(pid),
            captured_image: r.face_image || '',
            activity: 'Evening Round',
            timestamp: null,
            status: eveningSelection.status === 'inside' ? 'CHECK_IN' : badge.label,
            _syntheticBadge: badge,
          };
          return {
            key: `evening:${eveningSelection.roundDate}:${pid}`,
            name,
            person_id: Number(pid),
            attendanceDate: eveningSelection.roundDate,
            shiftName: 'Evening Round',
            logs: [],
            latestLog: syntheticLog,
          };
        });
      return [...matched, ...synthetic];
    }
    return sortedGroups.filter((group) => {
      if (!summarySelection.key) return true;
      if (`${group.attendanceDate}::${group.shiftName}` !== summarySelection.key) return false;
      if (summarySelection.status === 'check_in') return group.logs.some((log) => log.status === 'CHECK_IN');
      if (summarySelection.status === 'check_out') return group.logs.some((log) => log.status === 'CHECK_OUT');
      if (summarySelection.status === 'missing_checkout') {
        return group.logs.some((log) => log.status === 'CHECK_IN')
          && group.latestLog.status !== 'CHECK_OUT';
      }
      return true;
    });
  })();

  const groupsPerPage = 25;
  const totalPages = Math.max(1, Math.ceil(visibleGroups.length / groupsPerPage));
  const visiblePage = Math.min(currentPage, totalPages);
  const pageStart = (visiblePage - 1) * groupsPerPage;
  const paginatedGroups = visibleGroups.slice(pageStart, pageStart + groupsPerPage);
  const tableColumnCount = 8 + (showShiftColumn ? 1 : 0) + (showManualCheckoutColumn ? 1 : 0);

  const changePage = (page) => {
    setCurrentPage(Math.max(1, Math.min(page, totalPages)));
    setExpandedRow(null);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-800">
            {isRegularUser ? "My Attendance" : (isHostel ? "Hostel Attendance Logs" : "Attendance Logs")}
          </h1>
          <p className="text-slate-500">
            {isRegularUser ? "View your personal punch logs and attendance history." : (isHostel ? "Track resident entries, exits, and gate movements." : `Track ${personLabel.toLowerCase()} check-ins and movements.`)}
          </p>
        </div>
        <div className="flex space-x-3">
          {schoolFlow && !isRegularUser && (
            <SearchableSelect
              value={personType}
              onChange={(event) => setPersonType(event.target.value)}
              className="px-3 py-2 bg-white border border-slate-200 rounded-lg text-slate-700 font-medium"
              aria-label="Attendance person type"
            >
              <option value="student">{terminology.person} Attendance</option>
              <option value="faculty">{terminology.staff} Attendance</option>
            </SearchableSelect>
          )}
          <div className="relative">
            <button
              onClick={() => {
                const schedules = Array.isArray(filterOptions.shift_schedules) ? filterOptions.shift_schedules : [];
                const selectedSchedules = filters.shift
                  ? schedules.filter((schedule) => String(schedule.name || '').trim().toLowerCase() === String(filters.shift).trim().toLowerCase())
                  : schedules;
                const today = currentShiftOperationalDate(selectedSchedules.length ? selectedSchedules : schedules);
                setFilters({
                  ...filters,
                  startDate: today,
                  endDate: today,
                  name: ''
                });
              }}
              title="Show the current operational shift day"
              className="flex items-center space-x-2 px-4 py-2 bg-white border border-slate-200 rounded-lg text-slate-600 hover:bg-slate-50 font-medium transition-colors"
            >
              <Calendar size={18} />
              <span>Today</span>
            </button>
          </div>
          <button
            onClick={() => fetchLogs(false, true)}
            className="flex items-center space-x-2 px-4 py-2 bg-white border border-slate-200 rounded-lg text-slate-600 hover:bg-slate-50 font-medium transition-colors"
          >
            <RefreshCw size={18} className={isRefreshing ? "animate-spin" : ""} />
            <span>Refresh</span>
          </button>
          {!isRegularUser && (
            <button
              onClick={handleExport}
              className="flex items-center space-x-2 px-4 py-2 bg-white border border-slate-200 rounded-lg text-slate-600 hover:bg-slate-50 font-medium transition-colors"
            >
              <Download size={18} />
              <span>Export</span>
            </button>
          )}
        </div>
      </div>

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg flex items-center gap-2">
          <svg xmlns="http://www.w3.org/2000/svg" className="h-5 w-5" viewBox="0 0 20 20" fill="currentColor">
            <path fillRule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7 4a1 1 0 11-2 0 1 1 0 012 0zm-1-9a1 1 0 00-1 1v4a1 1 0 102 0V6a1 1 0 00-1-1z" clipRule="evenodd" />
          </svg>
          <span className="font-medium">{error}</span>
        </div>
      )}

      {paginationWarning && (
        <div className="bg-amber-50 border border-amber-200 text-amber-800 px-4 py-3 rounded-lg">
          {paginationWarning}
        </div>
      )}

      {dateRangeNotice && (
        <div className="bg-blue-50 border border-blue-200 text-blue-800 px-4 py-3 rounded-lg" role="status">
          {dateRangeNotice}
        </div>
      )}

      {checkoutMessage && (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-emerald-800" role="status">
          {checkoutMessage}
        </div>
      )}

      {canViewEveningRound && eveningRound?.enabled && (
        <section className="overflow-hidden rounded-2xl border border-indigo-200/80 bg-white shadow-sm" aria-live="polite">
          <div className="flex flex-col gap-3 border-b border-indigo-100 bg-gradient-to-r from-indigo-50 via-blue-50/60 to-white px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-base font-bold text-slate-900">
                  {eveningDays.length > 1 ? `Evening hostel rounds (${eveningDays.length} days)` : 'Evening hostel round'}
                </h2>
                {eveningRound.active_now ? (
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-1 text-xs font-semibold text-emerald-800">
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-600" /> LIVE
                  </span>
                ) : (
                  <span className="inline-flex items-center rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-600">
                    Window {eveningRound.start_time}–{eveningRound.end_time}
                  </span>
                )}
                {eveningSelection.roundDate && (
                  <button
                    type="button"
                    onClick={() => setEveningSelection({ roundDate: '', status: '' })}
                    className="inline-flex items-center gap-1.5 rounded-full bg-indigo-100 px-3 py-1 text-xs font-semibold text-indigo-800 hover:bg-indigo-200"
                  >
                    {formatOperationalDate(eveningSelection.roundDate)} · {eveningBadgeMeta[eveningSelection.status]?.label} ×
                  </button>
                )}
              </div>
              <p className="mt-1 text-xs text-slate-600">
                Click any card below to inspect those residents in the table · {eveningRound.start_time}–{eveningRound.end_time} ({eveningRound.timezone})
              </p>
            </div>
            <button
              type="button"
              onClick={() => fetchLogs(false, true)}
              className="inline-flex items-center justify-center gap-2 self-start rounded-xl bg-indigo-600 px-4 py-2 text-sm font-semibold text-white shadow-sm transition hover:bg-indigo-700 sm:self-auto"
            >
              <RefreshCw size={15} /> Refresh attendance
            </button>
          </div>
          <div className="space-y-4 p-4">
            {eveningDays.map((day) => {
              const isDaySelected = eveningSelection.roundDate === day.round_date;
              const cards = [
                ['verified', 'Verified this round', day.verified, 'text-emerald-700', 'bg-emerald-50/70 border-emerald-200', 'ring-emerald-400 border-emerald-400'],
                ['inside', 'Inside hostel', day.inside, 'text-indigo-700', 'bg-indigo-50/70 border-indigo-200', 'ring-indigo-400 border-indigo-400'],
                ['on_leave', 'On approved leave', day.on_leave, 'text-amber-700', 'bg-amber-50/70 border-amber-200', 'ring-amber-400 border-amber-400'],
                ['not_verified', 'Awaiting verification', day.not_verified, 'text-rose-700', 'bg-rose-50/70 border-rose-200', 'ring-rose-400 border-rose-400'],
              ];
              return (
                <div key={day.round_date} className={cn(
                  'rounded-2xl border p-3.5 transition',
                  isDaySelected ? 'border-indigo-300 bg-indigo-50/30' : 'border-slate-200/80 bg-slate-50/40'
                )}>
                  <div className="mb-2.5 flex items-center justify-between gap-2 px-1">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-bold text-slate-800">{formatOperationalDate(day.round_date)}</span>
                      <span className="text-xs text-slate-500">({day.round_date})</span>
                      {day.active_now && (
                        <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-semibold text-emerald-700">Live now</span>
                      )}
                    </div>
                    <span className="text-xs font-medium text-slate-500">{day.total} active residents</span>
                  </div>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    {cards.map(([statusKey, label, value, textColor, idleBg, activeRing]) => {
                      const active = isDaySelected && eveningSelection.status === statusKey;
                      return (
                        <button
                          key={statusKey}
                          type="button"
                          aria-pressed={active}
                          onClick={() => toggleEveningSelection(day.round_date, statusKey)}
                          className={cn(
                            'min-w-0 rounded-2xl border px-4 py-3 text-left shadow-sm transition hover:-translate-y-0.5 hover:shadow-md',
                            idleBg,
                            active ? `ring-2 ${activeRing} bg-white` : ''
                          )}
                        >
                          <div className={cn('text-2xl font-extrabold', textColor)}>{Number(value || 0).toLocaleString()}</div>
                          <div className="mt-0.5 whitespace-normal text-[11px] font-semibold uppercase leading-tight tracking-wide text-slate-600">{label}</div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Filters */}
      <div className="bg-white p-4 rounded-xl border border-slate-200 shadow-sm flex flex-col md:flex-row gap-4 items-end md:items-center flex-wrap">
        <div className="w-full md:w-auto">
          <input
            type="date"
            aria-label="Attendance start date"
            title={`Start date (maximum range: ${MAX_ATTENDANCE_RANGE_DAYS} days)`}
            value={filters.startDate}
            onChange={(e) => updateStartDate(e.target.value)}
            className="w-full px-3 py-2 bg-slate-50 border border-slate-200 rounded-lg text-slate-600 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/20"
          />
        </div>

        <div className="w-full md:w-auto">
          <input
            type="date"
            aria-label="Attendance end date"
            title={`End date (maximum range: ${MAX_ATTENDANCE_RANGE_DAYS} days)`}
            min={filters.startDate || undefined}
            max={filters.startDate ? shiftDateString(filters.startDate, MAX_ATTENDANCE_RANGE_DAYS - 1) : undefined}
            value={filters.endDate}
            onChange={(e) => updateEndDate(e.target.value)}
            className="w-full px-3 py-2 bg-slate-50 border border-slate-200 rounded-lg text-slate-600 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/20"
          />
        </div>

        {!isRegularUser && (
          <>
            <div className="w-full md:w-52">
              <SearchableSelect
                value={filters.deviceName || ''}
                onChange={(e) => setFilters({ ...filters, deviceName: e.target.value })}
                className="w-full px-3 py-2 bg-slate-50 border border-slate-200 rounded-lg text-slate-600 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/20"
              >
                <option value="">All Devices</option>
                {deviceOptions.map(opt => (
                  <option key={opt} value={opt}>{opt}</option>
                ))}
              </SearchableSelect>
            </div>

            {supportsAcademicSourceFilter && (
              <div className="w-full md:w-52">
                <SearchableSelect
                  value={effectiveSourceType}
                  onChange={(e) => setFilters({ ...filters, sourceType: e.target.value })}
                  aria-label="Attendance source"
                  className="w-full px-3 py-2 bg-slate-50 border border-slate-200 rounded-lg text-slate-600 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/20"
                >
                  <option value="">All Attendance Sources</option>
                  <option value="bulk">Class / Lecture Attendance</option>
                  <option value="standard">Device / Manual Attendance</option>
                </SearchableSelect>
              </div>
            )}

            {Object.entries(filterOptions.dynamic_filters || {}).map(([key, cfg]) => (
              <div key={key} className="w-full md:w-44">
                <SearchableSelect
                  value={filters[key] || ''}
                  onChange={(e) => setFilters({ ...filters, [key]: e.target.value })}
                  className="w-full px-3 py-2 bg-slate-50 border border-slate-200 rounded-lg text-slate-600 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500/20"
                >
                  <option value="">{`All ${cfg?.label || key}`}</option>
                  {(cfg?.options || []).map(opt => (
                    <option key={opt} value={opt}>{cfg?.option_labels?.[opt] || opt}</option>
                  ))}
                </SearchableSelect>
              </div>
            ))}
          </>
        )}

        <button
          onClick={handleSearch}
          className="p-2 bg-blue-600 text-white hover:bg-blue-700 transition-colors border border-transparent rounded-lg"
        >
          <Filter size={20} />
        </button>
      </div>

      {!isRegularUser && user?.features?.includes('shifts') && showShiftColumn && effectiveSourceType !== 'bulk' && completedShiftSummaries.length > 0 && (
        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm" aria-labelledby="completed-shift-heading">
          <div className="mb-3 flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 id="completed-shift-heading" className="font-semibold text-slate-800">Completed shift attendance</h2>
              <p className="text-sm text-slate-500">Ongoing shifts appear here only after their scheduled end time.</p>
            </div>
            {summarySelection.key && (
              <button
                type="button"
                onClick={() => { setSummarySelection({ key: '', status: 'all' }); setCurrentPage(1); }}
                className="self-start text-sm font-medium text-blue-600 hover:text-blue-700"
              >
                Show all attendance
              </button>
            )}
          </div>
          <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-3">
            {completedShiftSummaries.map((summary) => {
              const selected = summarySelection.key === summary.key;
              const selectSummary = (status) => {
                setSummarySelection(selected && summarySelection.status === status
                  ? { key: '', status: 'all' }
                  : { key: summary.key, status });
                setCurrentPage(1);
                setExpandedRow(null);
              };
              return (
                <div key={summary.key} className={cn("rounded-lg border p-3", selected ? "border-blue-300 bg-blue-50/40" : "border-slate-200")}>
                  <div className="mb-3 flex items-start justify-between gap-3">
                    <div>
                      <p className="font-semibold text-slate-800">{summary.shiftName}</p>
                      <p className="text-xs text-slate-500">
                        {formatOperationalDate(summary.attendanceDate)} · {summary.schedule.start_time}–{summary.schedule.end_time}
                      </p>
                    </div>
                    <span className="rounded-full bg-slate-100 px-2 py-1 text-xs font-medium text-slate-600">Completed</span>
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    {[
                      ['check_in', 'Checked In', summary.checkedIn, 'text-emerald-700'],
                      ['check_out', 'Checked Out', summary.checkedOut, 'text-blue-700'],
                      ['missing_checkout', 'Not Checked Out', summary.missingCheckout, 'text-amber-700'],
                    ].map(([status, label, count, color]) => (
                      <button
                        key={status}
                        type="button"
                        onClick={() => selectSummary(status)}
                        aria-pressed={selected && summarySelection.status === status}
                        className={cn(
                          "rounded-lg border px-2 py-2 text-left transition-colors hover:bg-slate-50",
                          selected && summarySelection.status === status ? "border-blue-400 bg-white ring-2 ring-blue-100" : "border-slate-200 bg-white"
                        )}
                      >
                        <span className={cn("block text-lg font-bold", color)}>{count}</span>
                        <span className="block text-[11px] font-medium text-slate-500">{label}</span>
                      </button>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Table */}
      <div className="bg-white border border-slate-200 rounded-xl shadow-sm overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse">
            <thead>
              <tr className="bg-slate-50 border-b border-slate-200">
                <th className="w-10 px-6 py-4"></th>
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">{personLabel}</th>
                {showShiftColumn && (
                  <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Shift</th>
                )}
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Date</th>
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Time</th>
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">{isHostel ? 'Movement' : 'Activity'}</th>
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Place</th>
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Status</th>
                <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Confidence</th>
                {showManualCheckoutColumn && (
                  <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">
                    {summarySelection.status === 'check_out' ? 'Edit checkout' : 'Set checkout'}
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {(loading || (isRefreshing && visibleGroups.length === 0)) ? (
                <tr>
                  <td colSpan={tableColumnCount} className="p-8 text-center text-slate-500">
                    <div className="flex items-center justify-center space-x-2">
                      <RefreshCw className="animate-spin text-blue-500 inline mr-2" size={18} />
                      <span>Loading logs...</span>
                    </div>
                  </td>
                </tr>
              ) : visibleGroups.length === 0 ? (
                <tr><td colSpan={tableColumnCount} className="p-8 text-center text-slate-500">No attendance records found.</td></tr>
              ) : (
                paginatedGroups.map((group) => {
                  const log = group.latestLog; // Show latest log in summary
                  const status = log._syntheticBadge || getStatus(log);
                  const isExpanded = expandedRow === group.key;
                  const editableCheckout = group.logs.find((item) => (
                    item.status === 'CHECK_OUT' && item.manual_checkout_editable
                  ));
                  const hasCheckoutDraft = Object.prototype.hasOwnProperty.call(checkoutTimes, group.key);
                  const checkoutValue = hasCheckoutDraft
                    ? checkoutTimes[group.key]
                    : (editableCheckout ? checkoutInputTime(editableCheckout.timestamp) : '');

                  return (
                    <Fragment key={group.key}>
                      <tr
                        className={cn(
                          "hover:bg-slate-50/80 transition-colors cursor-pointer",
                          isExpanded ? "bg-slate-50" : ""
                        )}
                        onClick={() => setExpandedRow(isExpanded ? null : group.key)}
                      >
                        <td className="px-6 py-4">
                          {isExpanded ? <ChevronDown size={16} className="text-slate-400" /> : <ChevronRight size={16} className="text-slate-400" />}
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap">
                          <div className="flex items-center space-x-3">
                            {log.captured_image ? (
                              <img
                                src={imageSource(log.captured_image)}
                                alt="Captured"
                                className="h-10 w-10 rounded-full object-cover border border-slate-200"
                              />
                            ) : (
                              <div className="h-10 w-10 rounded-full bg-slate-100 flex items-center justify-center text-slate-400">
                                <User size={20} />
                              </div>
                            )}
                            <div>
                              <span className="font-medium text-slate-900 block">{log.name}</span>
                              {user?.role === 'super_admin' && log.vendor_id && (
                                <span className="text-xs text-slate-400 block">Vendor #{log.vendor_id}</span>
                              )}
                              <span className="text-xs text-slate-500">{group.logs.length} Records</span>
                            </div>
                          </div>
                        </td>
                        {showShiftColumn && (
                          <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-600">
                            {log.shift || <span className="text-slate-400 italic">None</span>}
                          </td>
                        )}
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-600">
                          {formatOperationalDate(group.attendanceDate)}
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm font-mono text-slate-700">
                          {log.timestamp ? parseDate(log.timestamp).toLocaleTimeString() : '—'}
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-600">
                          <span className="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium bg-blue-50 text-blue-700 border border-blue-100">
                            {log.activity || (isHostel ? 'Hostel Movement' : 'Work')}{log.activity === 'Lecture' && log.subject ? `: ${log.subject}` : ''}
                          </span>
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-600">
                          {log.device_name ? (
                            <span className="inline-flex items-center gap-1">
                              <MapPin size={14} className="text-slate-400" />
                              <span className="font-medium">{log.device_name}</span>
                            </span>
                          ) : (
                            <span className="text-slate-400 italic">-</span>
                          )}
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap">
                          <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${status.color}`}>
                            {status.label}
                          </span>
                        </td>
                        <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-600">
                          <div className="flex items-center space-x-2">
                            <div className="w-16 h-1.5 bg-slate-200 rounded-full overflow-hidden">
                              <div className="h-full bg-green-500 rounded-full" style={{ width: '98%' }}></div>
                            </div>
                            <span>98%</span>
                          </div>
                        </td>
                        {showManualCheckoutColumn && (
                          <td className="px-6 py-4" onClick={(event) => event.stopPropagation()}>
                            {summarySelection.status === 'check_out' && !editableCheckout ? (
                              <p className="min-w-[180px] text-xs text-slate-400">
                                Device-recorded checkout
                              </p>
                            ) : (
                              <form
                                className="min-w-[230px]"
                                onSubmit={(event) => {
                                  event.preventDefault();
                                  handleManualCheckout(group, editableCheckout || null);
                                }}
                              >
                                <div className="flex items-center gap-2">
                                  <input
                                    type="time"
                                    step="60"
                                    value={checkoutValue}
                                    onChange={(event) => setCheckoutTimes((current) => ({
                                      ...current,
                                      [group.key]: event.target.value,
                                    }))}
                                    aria-label={`${editableCheckout ? 'Updated checkout' : 'Checkout'} time for ${group.name}`}
                                    className="rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-sm text-slate-700 focus:border-blue-400 focus:outline-none focus:ring-2 focus:ring-blue-100"
                                    required
                                  />
                                  <button
                                    type="submit"
                                    disabled={checkoutSavingKey === group.key}
                                    className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white transition-colors hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-60"
                                  >
                                    <Save size={15} />
                                    {checkoutSavingKey === group.key
                                      ? 'Saving…'
                                      : editableCheckout ? 'Update checkout' : 'Save checkout'}
                                  </button>
                                </div>
                                {editableCheckout && (
                                  <p className="mt-1.5 text-xs text-slate-400">
                                    Only administrator-set checkout times can be edited.
                                  </p>
                                )}
                                {checkoutErrors[group.key] && (
                                  <p className="mt-1.5 max-w-[300px] text-xs text-red-600" role="alert">
                                    {checkoutErrors[group.key]}
                                  </p>
                                )}
                              </form>
                            )}
                          </td>
                        )}
                      </tr>
                      {isExpanded && (
                        <tr className="bg-slate-50/50">
                          <td colSpan={tableColumnCount} className="px-6 py-4 pl-12">
                            <div className="rounded-lg border border-slate-200 bg-white overflow-hidden">
                              <table className="w-full text-left">
                                <thead className="bg-slate-50 border-b border-slate-100">
                                  <tr>
                                    <th className="px-4 py-2 text-xs font-semibold text-slate-500 uppercase">Image</th>
                                    <th className="px-4 py-2 text-xs font-semibold text-slate-500 uppercase">Time</th>
                                    <th className="px-4 py-2 text-xs font-semibold text-slate-500 uppercase">Date</th>
                                    <th className="px-4 py-2 text-xs font-semibold text-slate-500 uppercase">Place</th>
                                    <th className="px-4 py-2 text-xs font-semibold text-slate-500 uppercase">Status</th>
                                  </tr>
                                </thead>
                                <tbody className="divide-y divide-slate-50">
                                  {group.logs.map((historyLog, hIdx) => (
                                    <tr key={hIdx} className="hover:bg-slate-50">
                                      <td className="px-4 py-2">
                                        {historyLog.captured_image ? (
                                          <img
                                            src={imageSource(historyLog.captured_image)}
                                            alt="Thumb"
                                            className="h-12 w-12 rounded-md object-cover border border-slate-200"
                                          />
                                        ) : (
                                          <div className="h-12 w-12 rounded-md bg-slate-100 flex items-center justify-center text-slate-400">
                                            <User size={16} />
                                          </div>
                                        )}
                                      </td>
                                      <td className="px-4 py-2 text-sm font-mono text-slate-700">
                                        {parseDate(historyLog.timestamp).toLocaleTimeString()}
                                      </td>
                                      <td className="px-4 py-2 text-sm text-slate-600">
                                        {parseDate(historyLog.timestamp).toLocaleDateString()}
                                      </td>
                                      <td className="px-4 py-2 text-sm text-slate-600">
                                        {historyLog.device_name ? historyLog.device_name : <span className="text-slate-400 italic">-</span>}
                                      </td>
                                      <td className="px-4 py-2">
                                        <span className={`inline-flex items-center px-2 py-0.5 rounded text-xs font-medium ${getStatus(historyLog).color}`}>
                                          {getStatus(historyLog).label}
                                          {historyLog.activity && historyLog.activity !== 'Work' && ` (${historyLog.activity})`}
                                        </span>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
        {visibleGroups.length > 0 && (
          <div className="flex flex-col sm:flex-row items-center justify-between gap-3 border-t border-slate-200 px-6 py-4">
            <p className="text-sm text-slate-500">
              Showing {pageStart + 1}–{Math.min(pageStart + groupsPerPage, visibleGroups.length)} of {visibleGroups.length} employee-shift records
            </p>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => changePage(visiblePage - 1)}
                disabled={visiblePage === 1}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600 transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ChevronLeft size={16} /> Previous
              </button>
              <span className="px-2 text-sm font-medium text-slate-600">
                Page {visiblePage} of {totalPages}
              </span>
              <button
                type="button"
                onClick={() => changePage(visiblePage + 1)}
                disabled={visiblePage === totalPages}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-3 py-2 text-sm font-medium text-slate-600 transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
              >
                Next <ChevronRight size={16} />
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export default Attendance;
