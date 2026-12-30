import SearchableSelect from "../components/SearchableSelect";
import {
  Users,
  UserCheck,
  UserX,
  Clock,
  CreditCard,
  Calendar,
  Shield,
  AlertTriangle,
  LayoutDashboard,
  Battery,
  Zap,
  Smartphone
} from 'lucide-react';
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
  BarChart,
  Bar
} from 'recharts';
import { useState, useEffect } from 'react';
import { useNavigate } from 'react-router-dom';
import axios from 'axios';
import { API_URL } from '../config';
import ActivityDashboard from '../components/ActivityDashboard';
import CountUpNumber from '../components/CountUpNumber';
import { useAuth } from '../context/AuthContext';
import { useSocket } from '../context/SocketContext';
import { getBusinessTerminology, usesStudentRecords, isHostelVertical } from '../lib/businessTerminology';

const KpiCard = ({ title, value, subtext, icon: Icon, color }) => (
  <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm flex flex-col justify-between h-32 relative overflow-hidden group hover:shadow-md transition-shadow">
    <div className="flex justify-between items-start z-10">
      <div>
        <p className="text-sm font-medium text-slate-500 mb-1">{title}</p>
        <h3 className="text-3xl font-bold text-slate-800"><CountUpNumber value={value} /></h3>
      </div>
      <div className={`p-3 rounded-lg ${color}`}>
        <Icon size={22} className="text-white" />
      </div>
    </div>
    <div className="flex items-center mt-2 z-10">
      <span className="text-xs text-slate-400">{subtext}</span>
    </div>
    <Icon size={100} className="absolute -right-4 -bottom-4 text-slate-50 opacity-10 group-hover:scale-110 transition-transform" />
  </div>
);

const shiftKey = (shift) => shift?.key || [
  shift?.id || '',
  String(shift?.name || '').toLowerCase(),
  shift?.start_time || '',
  shift?.end_time || '',
  shift?.timezone || '',
].join('|');

const clockMinutesForShift = (shift, now) => {
  try {
    const parts = new Intl.DateTimeFormat('en-GB', {
      timeZone: shift?.timezone || 'Asia/Kolkata',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(now);
    const value = (type) => Number(parts.find((part) => part.type === type)?.value);
    const hour = value('hour');
    const minute = value('minute');
    return Number.isFinite(hour) && Number.isFinite(minute) ? hour * 60 + minute : null;
  } catch {
    return now.getHours() * 60 + now.getMinutes();
  }
};

const timeToMinutes = (value) => {
  const [hour, minute] = String(value || '').split(':').map(Number);
  return Number.isFinite(hour) && Number.isFinite(minute) ? hour * 60 + minute : null;
};

const isShiftActiveAt = (shift, now) => {
  const current = clockMinutesForShift(shift, now);
  const start = timeToMinutes(shift?.start_time);
  const end = timeToMinutes(shift?.end_time);
  if (current === null || start === null || end === null) return false;
  return shift?.is_cross_midnight
    ? current >= start || current <= end
    : current >= start && current <= end;
};

const shiftDurationMinutes = (shift) => {
  const start = timeToMinutes(shift?.start_time);
  const end = timeToMinutes(shift?.end_time);
  if (start === null || end === null) return Number.MAX_SAFE_INTEGER;
  const duration = end - start;
  return duration > 0 ? duration : duration + 24 * 60;
};

const Dashboard = () => {
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const { socket, joinVendor } = useSocket();
  const [activeTab, setActiveTab] = useState('overview');
  const terminology = getBusinessTerminology(user?.vertical);
  const schoolFlow = usesStudentRecords(user?.vertical);
  const isHostel = isHostelVertical(user?.vertical);
  const lateMarkEnabled = user?.features?.includes('late_mark');
  const personLabel = terminology.person;
  const peopleLabel = terminology.people;
  const [stats, setStats] = useState({
    total: 0,
    present: 0,
    absent: 0,
    late: 0,
    activeCameras: 1
  });
  const [recentActivity, setRecentActivity] = useState([]);
  const [chartData, setChartData] = useState([]);
  const [deptData, setDeptData] = useState([]);
  const [shiftSummary, setShiftSummary] = useState([]);
  const [shiftSelection, setShiftSelection] = useState('auto');
  const eveningAttendanceEnabled = isHostel
    && user?.features?.includes('hostel_evening_attendance')
    && ['super_admin', 'vendor_admin', 'admin', 'owner'].includes(user?.role);
  const [eveningStats, setEveningStats] = useState(null);
  const [dashboardNow, setDashboardNow] = useState(() => new Date());
  const [subscription, setSubscription] = useState(null);
  const [error, setError] = useState(null);
  const [activeDevices, setActiveDevices] = useState([]);
  const hasMultipleShifts = shiftSummary.length > 1;

  const autoShift = shiftSummary
    .filter((shift) => isShiftActiveAt(shift, dashboardNow))
    .sort((left, right) => shiftDurationMinutes(left) - shiftDurationMinutes(right))[0] || null;
  const selectedShift = schoolFlow || isHostel || shiftSelection === 'all'
    ? null
    : shiftSelection === 'auto'
      ? autoShift
      : shiftSummary.find((shift) => shiftKey(shift) === shiftSelection) || autoShift;
  const workforceStats = selectedShift ? {
    ...stats,
    total: selectedShift.total,
    present: selectedShift.present,
    absent: selectedShift.absent,
    late: selectedShift.late,
  } : stats;
  const workforceChartData = selectedShift && Array.isArray(selectedShift.bar_data)
    ? selectedShift.bar_data
    : chartData;
  const workforceScope = selectedShift?.name || 'All shifts';

  const isOnline = (lastActiveAt) => {
    if (!lastActiveAt) return false;
    const last = new Date(lastActiveAt);
    const now = new Date();
    return (now - last) < 5 * 60 * 1000;
  };

  useEffect(() => {
    const timer = window.setInterval(() => setDashboardNow(new Date()), 30_000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    // Load initial data from localStorage for instant loading
    const cachedData = localStorage.getItem(`dashboard_cache_${user?.vendor_id}_${schoolFlow ? 'student' : 'people'}`);
    if (cachedData) {
      try {
        const parsed = JSON.parse(cachedData);
        setStats(parsed.stats);
        setChartData(parsed.chartData);
        setDeptData(parsed.deptData);
        setRecentActivity(parsed.recentActivity);
        setShiftSummary(parsed.shiftSummary || []);
      } catch (e) {
        console.error("Error parsing dashboard cache:", e);
      }
    }

    const fetchData = async () => {
      try {
        const [analyticsRes, attendanceRes] = await Promise.all([
          axios.get(`${API_URL}/reports/analytics`, {
            params: schoolFlow ? { person_type: 'student' } : {},
            headers: { 'Cache-Control': 'no-cache' }
          }),
          axios.get(`${API_URL}/attendance`, { params: { limit: 5, ...(schoolFlow ? { person_type: 'student' } : {}) } })
        ]);

        setError(null);
        const { summary, bar_data, dept_data } = analyticsRes.data;
        const attendance = attendanceRes.data.attendance || [];

        const newStats = {
          total: schoolFlow ? (summary.total_students ?? summary.total_users) : summary.total_users,
          present: summary.present_today,
          absent: summary.absent_today,
          late: summary.late_today,
          inside_today: summary.inside_today ?? summary.present_today ?? 0,
          outside_today: summary.outside_today ?? summary.absent_today ?? 0,
          pending_leaves_count: summary.pending_leaves_count || 0,
          approved_leaves_count: summary.approved_leaves_count || 0,
          rejected_leaves_count: summary.rejected_leaves_count || 0,
          overdue_leaves_count: summary.overdue_leaves_count || 0,
          activeCameras: 1
        };

        setStats(newStats);
        setChartData(bar_data || []);
        setDeptData(dept_data || []);
        setShiftSummary(summary.shift_summary || []);
        setRecentActivity(attendance.slice(0, 5));

        // Save to cache
        localStorage.setItem(`dashboard_cache_${user?.vendor_id}_${schoolFlow ? 'student' : 'people'}`, JSON.stringify({
          stats: newStats,
          chartData: bar_data || [],
          deptData: dept_data || [],
          shiftSummary: summary.shift_summary || [],
          recentActivity: attendance.slice(0, 5)
        }));

      } catch (error) {
        console.error("Error fetching data:", error);
        if (error.response && error.response.status === 403) {
          const msg = error.response.data?.error || "Access Denied";
          setError(msg);
          const suspended = msg.includes("Subscription Expired") || msg.includes("Account Suspended") || msg.includes("Service Suspended");
          if (suspended) {
            setTimeout(() => logout(), 3000);
          } else {
            // Feature missing or other 403: do not logout
            // UI will be gated by updated features from AuthContext interceptor
          }
        }
      }
    };

    fetchData();
    const fetchActiveDevices = async () => {
      try {
        const res = await axios.get(`${API_URL}/vendor/device-health`);
        setActiveDevices(res.data.devices || []);
      } catch (e) {
        console.error("Error fetching active devices:", e);
      }
    };

    fetchActiveDevices();
    if (!socket) return;

    const handleAttendanceUpdated = (ev) => {
      if (!user?.vendor_id || String(ev.vendor_id) === String(user.vendor_id)) {
        fetchData();
      }
    };

    const handleDeviceHealthUpdate = (data) => {
      if (!user?.vendor_id || String(data.vendor_id) === String(user.vendor_id)) {
        setActiveDevices(prev => {
          const exists = prev.find(d => d.device_id === data.device_id);
          if (exists) {
            return prev.map(d => d.device_id === data.device_id ? { ...d, last_seen: data.last_active_at, battery_level: data.battery_level, online: true } : d);
          } else {
            return [...prev, { device_id: data.device_id, last_seen: data.last_active_at, battery_level: data.battery_level, online: true, device_name: data.device_name || `Device ${data.device_id}` }];
          }
        });
      }
    };

    socket.on('attendance_updated', handleAttendanceUpdated);
    socket.on('device_health_update', handleDeviceHealthUpdate);

    return () => {
      socket.off('attendance_updated', handleAttendanceUpdated);
      socket.off('device_health_update', handleDeviceHealthUpdate);
    };
  }, [logout, user, socket]);

  useEffect(() => {
    if (!eveningAttendanceEnabled) { setEveningStats(null); return undefined; }
    let active = true;
    const refresh = () => axios.get(`${API_URL}/hostel-evening/summary`)
      .then((response) => { if (active) setEveningStats(response.data); })
      .catch((requestError) => console.warn('Unable to refresh evening attendance summary', requestError));
    refresh();
    const timer = window.setInterval(refresh, 30000);
    const onRoundUpdated = (event) => {
      if (String(event?.vendor_id) === String(user?.vendor_id)) refresh();
    };
    socket?.on('hostel_evening_updated', onRoundUpdated);
    return () => {
      active = false;
      window.clearInterval(timer);
      socket?.off('hostel_evening_updated', onRoundUpdated);
    };
  }, [eveningAttendanceEnabled, socket, user?.vendor_id]);

  useEffect(() => {
    if (activeTab === 'plan') {
      axios.get(`${API_URL}/vendor/subscription`)
        .then(res => setSubscription(res.data))
        .catch(err => console.error("Error fetching subscription:", err));
    }
  }, [activeTab]);

  return (
    <div className="space-y-8">
      <div className="flex justify-between items-center">
        <div>
          <h1 className="text-2xl font-bold text-slate-800">{isHostel ? "Hostel Operations Dashboard" : "Dashboard"}</h1>
          <p className="text-slate-500">{isHostel ? "Live resident movement, leave tracking & occupancy overview." : "Welcome back, here's your overview."}</p>
        </div>

        {/* Tabs */}
        <div className="flex bg-slate-100 p-1 rounded-lg">
          <button
            onClick={() => setActiveTab('overview')}
            className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${activeTab === 'overview' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600 hover:text-slate-800'}`}
          >
            <div className="flex items-center gap-2">
              <LayoutDashboard size={16} />
              Overview
            </div>
          </button>
          <button
            onClick={() => setActiveTab('plan')}
            className={`px-4 py-2 rounded-md text-sm font-medium transition-colors ${activeTab === 'plan' ? 'bg-white text-blue-600 shadow-sm' : 'text-slate-600 hover:text-slate-800'}`}
          >
            <div className="flex items-center gap-2">
              <CreditCard size={16} />
              My Plan
            </div>
          </button>
        </div>
      </div>

      {error && (
        <div className="bg-red-50 border border-red-200 text-red-700 px-4 py-3 rounded-lg flex items-center gap-2">
          <AlertTriangle size={20} />
          <span className="font-medium">{error} - Logging out...</span>
        </div>
      )}

      {user?.features?.includes('leave_management') && stats.overdue_leaves_count > 0 && (
        <div className="bg-amber-50 border border-amber-200 text-amber-800 px-6 py-4 rounded-xl flex flex-col md:flex-row justify-between items-start md:items-center gap-4 animate-in fade-in slide-in-from-top-4 duration-500 shadow-sm">
          <div className="flex items-center gap-4">
            <div className="p-3 bg-amber-500 text-white rounded-full shadow-lg shadow-amber-200">
              <AlertTriangle size={24} />
            </div>
            <div>
              <h3 className="font-bold text-lg">{isHostel ? "Overdue Return Alerts" : "Leave Return Alerts"}</h3>
              <p className="text-sm text-amber-700/80">
                {stats.overdue_leaves_count} {stats.overdue_leaves_count === 1 ? personLabel : peopleLabel} {stats.overdue_leaves_count === 1 ? 'has' : 'have'} {isHostel ? 'not returned to hostel after their approved leave ended.' : 'not returned after their approved leave ended.'}
              </p>
            </div>
          </div>
          <button
            onClick={() => navigate('/leave-management?tab=tracking')}
            className="flex items-center gap-2 px-6 py-2.5 bg-amber-600 text-white rounded-lg font-bold hover:bg-amber-700 transition-all shadow-md shadow-amber-100 whitespace-nowrap"
          >
            Track Returns <Zap size={16} />
          </button>
        </div>
      )}

      {eveningAttendanceEnabled && eveningStats?.enabled && (
        <section className="rounded-xl border border-indigo-200 bg-indigo-50/70 p-5 shadow-sm" aria-live="polite">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <h2 className="font-semibold text-slate-900">Evening hostel attendance</h2>
              <p className="text-sm text-slate-600">{eveningStats.active_now ? 'Round is open' : 'Scheduled round'} · {eveningStats.start_time}–{eveningStats.end_time} · {eveningStats.timezone} · {eveningStats.round_date}</p>
            </div>
            <button type="button" onClick={() => navigate('/attendance')} className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700">View attendance</button>
          </div>
          <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
            {[['Verified', eveningStats.verified], ['Inside now', eveningStats.inside], ['On approved leave', eveningStats.on_leave], ['Not yet verified', eveningStats.not_verified]].map(([label, value]) => (
              <div key={label} className="rounded-lg border border-indigo-100 bg-white p-3">
                <div className="text-xs text-slate-500">{label}</div><div className="mt-1 text-xl font-bold text-slate-900">{value}</div>
              </div>
            ))}
          </div>
        </section>
      )}

      {activeTab === 'overview' ? (
        <>
          {/* KPI Cards */}
          {isHostel ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-6">
              <KpiCard
                title="Total Residents"
                value={stats.total}
                subtext="Registered in hostel"
                icon={Users}
                color="bg-indigo-600"
              />
              <KpiCard
                title="Inside Hostel"
                value={stats.inside_today ?? stats.present}
                subtext={`${(((stats.inside_today ?? stats.present) / (stats.total || 1)) * 100).toFixed(0)}% in premises`}
                icon={UserCheck}
                color="bg-emerald-600"
              />
              <KpiCard
                title="Outside Hostel"
                value={stats.outside_today ?? stats.absent}
                subtext="Off-campus / On leave"
                icon={UserX}
                color="bg-sky-600"
              />
              <KpiCard
                title="Leave Pending"
                value={stats.pending_leaves_count || 0}
                subtext="Awaiting admin approval"
                icon={Clock}
                color="bg-amber-500"
              />
              <KpiCard
                title="Overdue Return"
                value={stats.overdue_leaves_count || 0}
                subtext="Exceeded expected return"
                icon={AlertTriangle}
                color="bg-rose-600"
              />
            </div>
          ) : (
            <div className={`grid grid-cols-1 md:grid-cols-2 ${lateMarkEnabled ? 'lg:grid-cols-4' : 'lg:grid-cols-3'} gap-6`}>
              <KpiCard
                title={schoolFlow || !hasMultipleShifts ? `Total ${peopleLabel}` : `${peopleLabel} in ${workforceScope}`}
                value={schoolFlow ? stats.total : workforceStats.total}
                subtext={schoolFlow || !hasMultipleShifts || !selectedShift ? "Registered in system" : "Assigned to this shift"}
                icon={Users}
                color="bg-blue-600"
              />
              <KpiCard
                title={schoolFlow ? "Present Today" : !hasMultipleShifts ? "Present This Shift" : selectedShift ? `Present — ${selectedShift.name}` : "Present Across Shifts"}
                value={schoolFlow ? stats.present : workforceStats.present}
                subtext={`${(((schoolFlow ? stats.present : workforceStats.present) / ((schoolFlow ? stats.total : workforceStats.total) || 1)) * 100).toFixed(0)}% attendance rate`}
                icon={UserCheck}
                color="bg-green-500"
              />
              <KpiCard
                title={schoolFlow ? "Absent Today" : !hasMultipleShifts ? "Absent This Shift" : selectedShift ? `Absent — ${selectedShift.name}` : "Absent Across Shifts"}
                value={schoolFlow ? stats.absent : workforceStats.absent}
                subtext="Unaccounted for"
                icon={UserX}
                color="bg-red-500"
              />
              {lateMarkEnabled && (
                <KpiCard
                  title="Late Arrivals"
                  value={schoolFlow ? stats.late : workforceStats.late}
                  subtext={schoolFlow || !hasMultipleShifts ? "Exceeded grace period" : workforceScope}
                  icon={Clock}
                  color="bg-amber-500"
                />
              )}
            </div>
          )}

          {!schoolFlow && !isHostel && shiftSummary.length > 0 && (
            <section className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
              <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 mb-5">
                <div>
                  <h3 className="text-lg font-bold text-slate-800">Live attendance by shift</h3>
                  <p className="text-sm text-slate-500">Overnight shifts stay on their starting date until the next shift begins.</p>
                </div>
                {hasMultipleShifts && (
                  <div className="flex flex-col sm:flex-row sm:items-center gap-2 self-start sm:self-auto">
                    <label className="flex items-center gap-2 text-xs font-semibold text-slate-600">
                      <span>Dashboard view</span>
                      <SearchableSelect
                        value={shiftSelection}
                        onChange={(event) => setShiftSelection(event.target.value)}
                        className="min-w-52 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-medium text-slate-700 outline-none focus:border-blue-500 focus:ring-2 focus:ring-blue-100"
                      >
                        <option value="auto">
                          Current Shift (Auto){autoShift ? ` — ${autoShift.name}` : ' — none active'}
                        </option>
                        <option value="all">All Shifts</option>
                        {shiftSummary.map((shift) => (
                          <option key={shiftKey(shift)} value={shiftKey(shift)}>{shift.name}</option>
                        ))}
                      </SearchableSelect>
                    </label>
                    <span className="text-xs font-semibold text-slate-500 bg-slate-100 rounded-full px-3 py-1">
                      {shiftSummary.length} shifts
                    </span>
                  </div>
                )}
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
                {shiftSummary.map((shift, index) => (
                  <button
                    type="button"
                    disabled={!hasMultipleShifts}
                    key={`${shift.id || shift.name}-${shift.start_time}-${index}`}
                    onClick={() => setShiftSelection(shiftKey(shift))}
                    aria-pressed={hasMultipleShifts && selectedShift ? shiftKey(selectedShift) === shiftKey(shift) : false}
                    className={`rounded-xl border p-4 text-left transition-all ${hasMultipleShifts && selectedShift && shiftKey(selectedShift) === shiftKey(shift) ? 'border-blue-500 bg-blue-50 ring-2 ring-blue-100' : hasMultipleShifts ? 'border-slate-200 bg-slate-50 hover:border-blue-300 hover:bg-blue-50/50' : 'border-slate-200 bg-slate-50 cursor-default'}`}
                  >
                    <div className="flex items-start justify-between gap-3 mb-4">
                      <div>
                        <p className="font-bold text-slate-800">{shift.name}</p>
                        <p className="text-xs text-slate-500 mt-1">
                          {shift.start_time} – {shift.end_time}{shift.is_cross_midnight ? ' next day' : ''}
                        </p>
                      </div>
                      <span className="text-xs font-medium text-blue-700 bg-blue-100 rounded-full px-2.5 py-1">
                        {shift.operational_date}
                      </span>
                    </div>
                    <div className="grid grid-cols-3 gap-2 text-center">
                      <div className="rounded-lg bg-white border border-slate-200 px-2 py-3">
                        <p className="text-xl font-bold text-slate-800">{shift.total}</p>
                        <p className="text-[11px] text-slate-500">Assigned</p>
                      </div>
                      <div className="rounded-lg bg-emerald-50 border border-emerald-100 px-2 py-3">
                        <p className="text-xl font-bold text-emerald-700">{shift.present}</p>
                        <p className="text-[11px] text-emerald-700">Present</p>
                      </div>
                      <div className="rounded-lg bg-rose-50 border border-rose-100 px-2 py-3">
                        <p className="text-xl font-bold text-rose-700">{shift.absent}</p>
                        <p className="text-[11px] text-rose-700">Absent</p>
                      </div>
                    </div>
                    <p className="text-xs text-slate-500 mt-3">
                      {shift.checked_out} checked out · {shift.late} late
                    </p>
                  </button>
                ))}
              </div>
            </section>
          )}

          {/* Charts Section */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div className="lg:col-span-2 bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
              <h3 className="text-lg font-bold text-slate-800 mb-6">
                {isHostel
                  ? "Hostel Occupancy & Movement Trend (Last 7 Days)"
                  : `Attendance Trend (Last 7 Days)${!schoolFlow && hasMultipleShifts ? ` — ${workforceScope}` : ''}`}
              </h3>
              <div className="w-full">
                <ResponsiveContainer width="100%" height={320}>
                  <AreaChart data={!schoolFlow && !isHostel ? workforceChartData : chartData} margin={{ top: 10, right: 30, left: 0, bottom: 0 }}>
                    <defs>
                      <linearGradient id="colorPresent" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="5%" stopColor="#2563eb" stopOpacity={0.1} />
                        <stop offset="95%" stopColor="#2563eb" stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <XAxis dataKey="name" axisLine={false} tickLine={false} tick={{ fill: '#64748b' }} />
                    <YAxis axisLine={false} tickLine={false} tick={{ fill: '#64748b' }} />
                    <CartesianGrid vertical={false} stroke="#e2e8f0" strokeDasharray="3 3" />
                    <Tooltip
                      contentStyle={{ backgroundColor: '#fff', borderRadius: '8px', border: '1px solid #e2e8f0', boxShadow: '0 4px 6px -1px rgb(0 0 0 / 0.1)' }}
                      itemStyle={{ color: '#1e293b' }}
                    />
                    <Area type="monotone" dataKey="present" stroke="#2563eb" strokeWidth={3} fillOpacity={1} fill="url(#colorPresent)" />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </div>

            <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
              <h3 className="text-lg font-bold text-slate-800 mb-6 flex items-center gap-2">
                <Smartphone size={20} className="text-blue-600" />
                Device Health
              </h3>
              <div className="space-y-4">
                {activeDevices.length === 0 ? (
                  <div className="text-center py-8 text-slate-400">
                    No registered mobile devices found.
                  </div>
                ) : activeDevices.map(cam => {
                  const online = cam.online ?? isOnline(cam.last_seen);
                  return (
                    <div key={cam.device_id} className="flex items-center justify-between p-3 bg-slate-50 rounded-lg border border-slate-100">
                      <div>
                        <p className="font-bold text-slate-800 text-sm">{cam.device_name || `Device ${cam.device_id}`}</p>
                        <p className="text-xs text-slate-500">{online ? 'Online' : cam.last_seen ? `Last active ${new Date(cam.last_seen).toLocaleString()}` : 'Never active'}</p>
                      </div>
                      <div className="flex flex-col items-end gap-1">
                        <div className={`w-2 h-2 rounded-full ${online ? 'bg-green-500 animate-pulse' : 'bg-slate-300'}`}></div>
                        {cam.battery_level !== undefined && (
                          <div className="flex items-center gap-1 text-xs">
                            <Battery size={12} className={cam.battery_level < 20 ? 'text-red-500' : 'text-slate-400'} />
                            <span className={cam.battery_level < 20 ? 'text-red-600 font-bold' : 'text-slate-600'}>
                              {Math.round(cam.battery_level)}%
                            </span>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
              <button onClick={() => window.location.hash = '#/cameras'} className="w-full mt-4 py-2 text-xs font-medium text-blue-600 hover:bg-blue-50 rounded-lg transition-colors border border-blue-100 uppercase tracking-wider">
                View All Cameras
              </button>
            </div>
          </div>

          {/* Recent Activity Feed */}
          <ActivityDashboard activities={recentActivity} />
        </>
      ) : (
        /* Plan Tab Content */
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
          {subscription ? (
            <>
              <div className="bg-white p-8 rounded-xl border border-slate-200 shadow-sm space-y-6">
                <div className="flex justify-between items-start">
                  <div>
                    <h2 className="text-2xl font-bold text-slate-800 mb-1">Current Subscription</h2>
                    <p className="text-slate-500">Manage your billing and plan details</p>
                  </div>
                  <span className={`px-3 py-1 rounded-full text-sm font-medium ${subscription.vendor_status === 'active' ? 'bg-green-100 text-green-700' : 'bg-red-100 text-red-700'}`}>
                    {subscription.vendor_status?.toUpperCase()}
                  </span>
                </div>

                <div className="p-4 bg-slate-50 rounded-lg border border-slate-100">
                  <div className="flex justify-between items-center mb-2">
                    <span className="text-sm text-slate-500">Current Plan</span>
                    <span className="font-bold text-slate-800 text-lg capitalize">{subscription.plan_type}</span>
                  </div>
                  <div className="flex justify-between items-center">
                    <span className="text-sm text-slate-500">Cost per Device</span>
                    <span className="font-bold text-slate-800">₹{Number(subscription.cost_per_user || 0)}</span>
                  </div>
                  <div className="flex justify-between items-center mt-1">
                    <span className="text-sm text-slate-500">Cost per {personLabel}</span>
                    <span className="font-bold text-slate-800">₹{Number(subscription.cost_per_employee || 0)}</span>
                  </div>
                </div>

                <div className="space-y-4">
                  <div>
                    <div className="flex justify-between text-sm mb-1">
                      <span className="text-slate-500">Subscription Period</span>
                      <span className="font-medium text-slate-700">{subscription.days_left} Days Left</span>
                    </div>
                    <div className="h-2 bg-slate-100 rounded-full overflow-hidden">
                      <div
                        className={`h-full rounded-full ${subscription.days_left <= 0 ? 'bg-red-500' : 'bg-blue-500'}`}
                        style={{ width: `${Math.min(100, Math.max(0, (subscription.days_left / 30) * 100))}%` }}
                      ></div>
                    </div>
                  </div>

                  <div className="grid grid-cols-2 gap-4">
                    <div className="p-3 border border-slate-200 rounded-lg">
                      <div className="flex items-center gap-2 text-slate-500 mb-1">
                        <Calendar size={16} />
                        <span className="text-xs">Start Date</span>
                      </div>
                      <p className="font-medium text-slate-800">{subscription.start_date}</p>
                    </div>
                    <div className="p-3 border border-slate-200 rounded-lg">
                      <div className="flex items-center gap-2 text-slate-500 mb-1">
                        <Calendar size={16} />
                        <span className="text-xs">End Date</span>
                      </div>
                      <p className="font-medium text-slate-800">{subscription.end_date}</p>
                    </div>
                  </div>
                </div>
              </div>

              <div className="bg-white p-8 rounded-xl border border-slate-200 shadow-sm space-y-6">
                <h2 className="text-xl font-bold text-slate-800">Payment & Usage</h2>

                <div className="space-y-4">
                  <div className="flex items-center justify-between p-4 border border-slate-200 rounded-lg hover:border-blue-300 transition-colors">
                    <div className="flex items-center gap-4">
                      <div className="p-3 bg-blue-50 text-blue-600 rounded-lg">
                        <CreditCard size={24} />
                      </div>
                      <div>
                        <p className="font-medium text-slate-800">Next Payment</p>
                        <p className="text-sm text-slate-500">Due on {subscription.end_date}</p>
                      </div>
                    </div>
                    <span className="font-bold text-slate-800 text-lg">
                      ₹{(
                        (Number(subscription.cost_per_user || 0) * Number(subscription.max_users || 0)) +
                        (Number(subscription.cost_per_employee || 0) * Number(subscription.max_employees || 0))
                      ).toLocaleString()}
                    </span>
                  </div>

                  <div className="p-4 border border-slate-200 rounded-lg">
                    <p className="font-medium text-slate-800 mb-3">Subscription Items</p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-sm">
                      <div className="flex items-center justify-between bg-slate-50 border border-slate-100 rounded-lg px-3 py-2">
                        <span className="text-slate-600">Max Phones (Devices)</span>
                        <span className="font-semibold text-slate-800">{subscription.max_users ?? 0}</span>
                      </div>
                      <div className="flex items-center justify-between bg-slate-50 border border-slate-100 rounded-lg px-3 py-2">
                        <span className="text-slate-600">Max {peopleLabel}</span>
                        <span className="font-semibold text-slate-800">{subscription.max_employees ?? 0}</span>
                      </div>
                      <div className="flex items-center justify-between bg-slate-50 border border-slate-100 rounded-lg px-3 py-2">
                        <span className="text-slate-600">Max Admin Web Sessions</span>
                        <span className="font-semibold text-slate-800">{Math.max(1, Number(subscription.max_web_sessions ?? 1))}</span>
                      </div>
                      <div className="flex items-center justify-between bg-slate-50 border border-slate-100 rounded-lg px-3 py-2">
                        <span className="text-slate-600">Cost Per Device</span>
                        <span className="font-semibold text-slate-800">₹{Number(subscription.cost_per_user || 0)}</span>
                      </div>
                      <div className="flex items-center justify-between bg-slate-50 border border-slate-100 rounded-lg px-3 py-2">
                        <span className="text-slate-600">Cost Per {personLabel}</span>
                        <span className="font-semibold text-slate-800">₹{Number(subscription.cost_per_employee || 0)}</span>
                      </div>
                    </div>
                  </div>

                  <div className="p-4 border border-slate-200 rounded-lg">
                    <p className="font-medium text-slate-800 mb-3">Included Features</p>
                    <div className="flex flex-wrap gap-2">
                      {Array.from(new Set((Array.isArray(subscription.features) ? subscription.features : [])
                        .filter(Boolean)
                        .map(String)
                        .filter(f => f.toLowerCase() !== 'registration_template')
                      )).map((f) => (
                        <span
                          key={f}
                          className="px-2.5 py-1 rounded-full text-xs font-medium bg-indigo-50 text-indigo-700 border border-indigo-100"
                          title={f}
                        >
                          {f.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())}
                        </span>
                      ))}
                    </div>
                  </div>

                  <div className={`${subscription.days_left <= 0 ? 'bg-amber-50 text-amber-800' : 'bg-blue-50 text-blue-800'} p-4 rounded-lg text-sm flex gap-3 items-start`}>
                    <Shield size={20} className="shrink-0 mt-0.5" />
                    <p>
                      {subscription.days_left <= 0
                        ? "Your subscription is expiring or has expired. Contact support to renew your plan."
                        : "Your subscription is active. Filters and reports are enabled based on your plan features."}
                    </p>
                  </div>
                </div>
              </div>
            </>
          ) : (
            <div className="col-span-2 text-center py-12 text-slate-400">
              <p>Loading subscription details...</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

export default Dashboard;
