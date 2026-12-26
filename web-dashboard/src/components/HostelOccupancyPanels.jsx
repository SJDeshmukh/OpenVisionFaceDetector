import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import {
  AlertTriangle, BellRing, CalendarClock, Download, History,
  Loader2, MessageCircle, RefreshCw, RotateCcw, Send,
} from 'lucide-react';
import { API_URL } from '../config';

const apiErr = (err) => err?.response?.data?.error || err?.message || 'Request failed';

export function HostelCycleControlPanel({ requestConfig, showToast, onAfterChange }) {
  const [cycles, setCycles] = useState([]);
  const [activeCycle, setActiveCycle] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [sendingEvent, setSendingEvent] = useState('');
  const [resetOpen, setResetOpen] = useState(false);
  const [form, setForm] = useState({
    academic_year: '',
    selection_enabled: true,
    opens_at: '',
    closes_at: '',
    hold_duration_seconds: 300,
    notify_students: true,
  });
  const [resetForm, setResetForm] = useState({
    academic_year: '',
    opens_at: '',
    closes_at: '',
    hold_duration_seconds: 300,
    selection_enabled: true,
    notify_students: true,
    reason: 'Annual academic year reset',
  });

  const loadCycles = useCallback(async () => {
    setLoading(true);
    try {
      const res = await axios.get(`${API_URL}/hostel-management/cycles`, requestConfig);
      const active = res.data?.active_cycle || null;
      setCycles(res.data?.cycles || []);
      setActiveCycle(active);
      if (active) {
        setForm({
          academic_year: active.academic_year || '',
          selection_enabled: Boolean(active.selection_enabled),
          opens_at: active.opens_at ? String(active.opens_at).slice(0, 16) : '',
          closes_at: active.closes_at ? String(active.closes_at).slice(0, 16) : '',
          hold_duration_seconds: active.hold_duration_seconds || 300,
          notify_students: false,
        });
      }
    } catch (err) {
      showToast(apiErr(err), 'error');
    } finally {
      setLoading(false);
    }
  }, [requestConfig, showToast]);

  useEffect(() => { loadCycles(); }, [loadCycles]);

  const handleSaveCycle = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      if (activeCycle?.id && form.academic_year.trim().toLowerCase() === String(activeCycle.academic_year || '').trim().toLowerCase()) {
        await axios.put(`${API_URL}/hostel-management/cycles/${activeCycle.id}`, { ...form, is_active: true }, requestConfig);
        showToast(`Cycle ${form.academic_year} updated`);
      } else {
        await axios.post(`${API_URL}/hostel-management/cycles`, { ...form, is_active: true }, requestConfig);
        showToast(`Cycle ${form.academic_year} activated`);
      }
      await loadCycles();
      onAfterChange?.();
    } catch (err) {
      showToast(apiErr(err), 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleBroadcast = async (eventType) => {
    setSendingEvent(eventType);
    try {
      await axios.post(`${API_URL}/hostel-management/notifications/announce`, { event_type: eventType }, requestConfig);
      showToast(eventType === 'deadline_reminder' ? 'Deadline reminders queued via WhatsApp.' : 'Opening announcements queued via WhatsApp.');
      await loadCycles();
    } catch (err) {
      showToast(apiErr(err), 'error');
    } finally {
      setSendingEvent('');
    }
  };

  const handleResetOccupancy = async (e) => {
    e.preventDefault();
    setSaving(true);
    try {
      const res = await axios.post(`${API_URL}/hostel-management/cycles/reset`, resetForm, requestConfig);
      showToast(`Reset complete! Archived ${res.data?.archived_count || 0} allocations to ${res.data?.previous_academic_year} and opened ${res.data?.cycle?.academic_year}.`);
      setResetOpen(false);
      await loadCycles();
      onAfterChange?.();
    } catch (err) {
      showToast(apiErr(err), 'error');
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="flex items-center justify-center rounded-3xl border border-slate-200 bg-white p-12 text-slate-500">
        <Loader2 className="mr-2 animate-spin" size={18} /> Loading academic year configuration…
      </div>
    );
  }

  return (
    <div className="grid gap-5 lg:grid-cols-2">
      {/* Active Cycle & Window Form */}
      <section className="rounded-3xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="mb-4 flex items-center justify-between gap-2">
          <div>
            <h2 className="flex items-center gap-2 text-lg font-bold text-slate-900">
              <CalendarClock className="text-indigo-600" size={20} /> Academic Year &amp; Selection Window
            </h2>
            <p className="text-xs text-slate-500">Enable self-selection, configure open/close timings, and set temporary bed hold duration.</p>
          </div>
          {activeCycle && (
            <span className={`rounded-full px-3 py-1 text-xs font-bold ${
              activeCycle.window_open ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-200 text-slate-700'
            }`}>
              {activeCycle.window_open ? 'Open' : 'Closed'}
            </span>
          )}
        </div>

        <form onSubmit={handleSaveCycle} className="space-y-4">
          <label className="block text-sm font-medium text-slate-700">
            Academic Year
            <input
              required
              value={form.academic_year}
              onChange={(e) => setForm({ ...form, academic_year: e.target.value })}
              placeholder="e.g. 2026-2027"
              className="mt-1 w-full rounded-xl border border-slate-300 p-2.5 text-sm"
            />
          </label>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block text-sm font-medium text-slate-700">
              Opens At (optional)
              <input
                type="datetime-local"
                value={form.opens_at}
                onChange={(e) => setForm({ ...form, opens_at: e.target.value })}
                className="mt-1 w-full rounded-xl border border-slate-300 p-2.5 text-sm"
              />
            </label>
            <label className="block text-sm font-medium text-slate-700">
              Closes At (optional)
              <input
                type="datetime-local"
                value={form.closes_at}
                onChange={(e) => setForm({ ...form, closes_at: e.target.value })}
                className="mt-1 w-full rounded-xl border border-slate-300 p-2.5 text-sm"
              />
            </label>
          </div>
          <label className="block text-sm font-medium text-slate-700">
            Temporary Bed Hold Lock (seconds)
            <input
              type="number"
              min={60}
              max={3600}
              value={form.hold_duration_seconds}
              onChange={(e) => setForm({ ...form, hold_duration_seconds: Number(e.target.value) || 300 })}
              className="mt-1 w-full rounded-xl border border-slate-300 p-2.5 text-sm"
            />
            <span className="mt-1 block text-xs text-slate-500">Default: 300s (5 min). Automatically releases unpaid/unconfirmed holds.</span>
          </label>
          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm font-semibold text-slate-800">
            <span>Enable Student Self-Selection (FCFS)</span>
            <input
              type="checkbox"
              checked={form.selection_enabled}
              onChange={(e) => setForm({ ...form, selection_enabled: e.target.checked })}
              className="h-4 w-4 accent-indigo-600"
            />
          </label>
          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm text-slate-700">
            <span>Send WhatsApp alert when opening window</span>
            <input
              type="checkbox"
              checked={form.notify_students}
              onChange={(e) => setForm({ ...form, notify_students: e.target.checked })}
              className="h-4 w-4 accent-indigo-600"
            />
          </label>
          <button
            type="submit"
            disabled={saving}
            className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-bold text-white shadow-sm hover:bg-indigo-700 disabled:opacity-60"
          >
            {saving && <Loader2 size={16} className="animate-spin" />}
            Save Occupancy Cycle
          </button>
        </form>
      </section>

      {/* Automated WhatsApp & Reset Card */}
      <div className="space-y-5">
        <section className="rounded-3xl border border-emerald-200 bg-gradient-to-br from-emerald-50/80 to-white p-6 shadow-sm">
          <h2 className="flex items-center gap-2 text-lg font-bold text-emerald-950">
            <MessageCircle className="text-emerald-600" size={20} /> Automated WhatsApp Communications
          </h2>
          <p className="mt-1 text-xs text-emerald-800">
            Confirmation and admin-change alerts are sent automatically. Use these controls to broadcast announcements or reminders.
          </p>
          <div className="mt-4 flex flex-wrap gap-3">
            <button
              type="button"
              disabled={!activeCycle || Boolean(sendingEvent)}
              onClick={() => handleBroadcast('window_announcement')}
              className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              {sendingEvent === 'window_announcement' ? <Loader2 size={15} className="animate-spin" /> : <Send size={15} />}
              Send Opening Announcement
            </button>
            <button
              type="button"
              disabled={!activeCycle || Boolean(sendingEvent)}
              onClick={() => handleBroadcast('deadline_reminder')}
              className="inline-flex items-center gap-2 rounded-xl border border-emerald-300 bg-white px-4 py-2.5 text-sm font-bold text-emerald-800 hover:bg-emerald-50 disabled:opacity-50"
            >
              {sendingEvent === 'deadline_reminder' ? <Loader2 size={15} className="animate-spin" /> : <BellRing size={15} />}
              Send Deadline Reminders
            </button>
          </div>
          {activeCycle?.announcement_sent_at && (
            <p className="mt-3 text-xs text-emerald-700">
              Last announcement sent: {String(activeCycle.announcement_sent_at)}
            </p>
          )}
        </section>

        <section className="rounded-3xl border border-rose-200 bg-gradient-to-br from-rose-50/70 to-white p-6 shadow-sm">
          <h2 className="flex items-center gap-2 text-lg font-bold text-rose-950">
            <RotateCcw className="text-rose-600" size={20} /> Reset Hostel Occupancy
          </h2>
          <p className="mt-1 text-xs text-rose-800">
            Archives all current bed allocations into historical records (nothing is deleted), frees every bed, retains branch/floor/room configurations, and opens the upcoming academic year cycle.
          </p>
          <button
            type="button"
            onClick={() => setResetOpen(true)}
            className="mt-4 inline-flex items-center gap-2 rounded-xl bg-rose-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-rose-700"
          >
            <RotateCcw size={15} /> Reset Hostel Occupancy
          </button>
        </section>

        {/* Past Cycles */}
        <section className="rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
          <h3 className="mb-3 flex items-center gap-1.5 text-xs font-bold uppercase tracking-wide text-slate-500">
            <History size={14} /> Configured Cycles
          </h3>
          {cycles.length === 0 ? (
            <p className="text-xs text-slate-400">No academic year cycles created yet.</p>
          ) : (
            <div className="space-y-2">
              {cycles.map((c) => (
                <div key={c.id} className="flex items-center justify-between rounded-xl border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
                  <div>
                    <strong className="text-slate-900">{c.academic_year}</strong>
                    <div className="text-slate-500">{c.opens_at || 'Immediate'} → {c.closes_at || 'Open'}</div>
                  </div>
                  <span className={`rounded-full px-2.5 py-0.5 font-bold uppercase ${
                    c.is_active ? 'bg-indigo-100 text-indigo-800' : 'bg-slate-200 text-slate-700'
                  }`}>
                    {c.is_active ? 'Active' : c.status}
                  </span>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>

      {resetOpen && (
        <div className="fixed inset-0 z-[90] grid place-items-center bg-slate-950/60 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-lg rounded-3xl bg-white p-6 shadow-2xl">
            <div className="flex items-start gap-3">
              <AlertTriangle className="mt-0.5 shrink-0 text-rose-600" size={24} />
              <div>
                <h2 className="text-lg font-bold text-slate-900">Reset Hostel Occupancy</h2>
                <p className="text-xs text-slate-500">Current allocations will be archived safely. All beds become vacant for the new year.</p>
              </div>
            </div>
            <form onSubmit={handleResetOccupancy} className="mt-4 space-y-3">
              <label className="block text-sm font-medium">
                Upcoming Academic Year *
                <input required value={resetForm.academic_year} onChange={(e) => setResetForm({ ...resetForm, academic_year: e.target.value })} placeholder="e.g. 2027-2028" className="mt-1 w-full rounded-xl border p-2.5 text-sm" />
              </label>
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="block text-sm font-medium">
                  Opens At
                  <input type="datetime-local" value={resetForm.opens_at} onChange={(e) => setResetForm({ ...resetForm, opens_at: e.target.value })} className="mt-1 w-full rounded-xl border p-2.5 text-sm" />
                </label>
                <label className="block text-sm font-medium">
                  Closes At
                  <input type="datetime-local" value={resetForm.closes_at} onChange={(e) => setResetForm({ ...resetForm, closes_at: e.target.value })} className="mt-1 w-full rounded-xl border p-2.5 text-sm" />
                </label>
              </div>
              <label className="block text-sm font-medium">
                Archive Reason
                <input value={resetForm.reason} onChange={(e) => setResetForm({ ...resetForm, reason: e.target.value })} className="mt-1 w-full rounded-xl border p-2.5 text-sm" />
              </label>
              <label className="flex items-center justify-between rounded-xl border bg-slate-50 p-3 text-sm">
                <span>Activate student self-selection immediately</span>
                <input type="checkbox" checked={resetForm.selection_enabled} onChange={(e) => setResetForm({ ...resetForm, selection_enabled: e.target.checked })} className="h-4 w-4 accent-indigo-600" />
              </label>
              <label className="flex items-center justify-between rounded-xl border bg-slate-50 p-3 text-sm">
                <span>Broadcast WhatsApp announcement to eligible students</span>
                <input type="checkbox" checked={resetForm.notify_students} onChange={(e) => setResetForm({ ...resetForm, notify_students: e.target.checked })} className="h-4 w-4 accent-indigo-600" />
              </label>
              <div className="flex gap-2 pt-2">
                <button type="button" onClick={() => setResetOpen(false)} className="flex-1 rounded-xl border px-4 py-2.5 text-sm font-semibold">Cancel</button>
                <button type="submit" disabled={saving} className="flex flex-1 items-center justify-center gap-2 rounded-xl bg-rose-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-rose-700">
                  {saving && <Loader2 size={15} className="animate-spin" />}
                  Archive &amp; Reset
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

export function HostelOccupancyDashboardPanel({ requestConfig, showToast, canExport }) {
  const [dashboard, setDashboard] = useState(null);
  const [loading, setLoading] = useState(true);
  const [section, setSection] = useState('branch');
  const [archiveYear, setArchiveYear] = useState('');

  const load = useCallback(async (year = archiveYear) => {
    setLoading(true);
    try {
      const res = await axios.get(`${API_URL}/hostel-management/dashboard`, {
        ...requestConfig,
        params: year ? { academic_year: year } : {},
      });
      setDashboard(res.data);
    } catch (err) {
      showToast(apiErr(err), 'error');
    } finally {
      setLoading(false);
    }
  }, [archiveYear, requestConfig, showToast]);

  useEffect(() => { load(); }, [load]);

  const downloadCsv = async (reportType) => {
    try {
      const res = await axios.get(`${API_URL}/hostel-management/reports/${reportType}.csv`, {
        ...requestConfig,
        params: archiveYear && reportType === 'archive' ? { academic_year: archiveYear } : {},
        responseType: 'blob',
      });
      const url = URL.createObjectURL(res.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `hostel-${reportType}-report.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      showToast(apiErr(err), 'error');
    }
  };

  if (loading || !dashboard) {
    return (
      <div className="flex items-center justify-center rounded-3xl border border-slate-200 bg-white p-12 text-slate-500">
        <Loader2 className="mr-2 animate-spin" size={18} /> Loading occupancy analytics…
      </div>
    );
  }

  const t = dashboard.totals || {};

  return (
    <div className="space-y-5">
      {/* KPIs */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        {[
          ['Total Capacity', t.total || 0, 'text-slate-900 bg-white border-slate-200'],
          ['Occupied Beds', t.occupied || 0, 'text-indigo-800 bg-indigo-50 border-indigo-200'],
          ['Vacant Beds', t.available || 0, 'text-emerald-800 bg-emerald-50 border-emerald-200'],
          ['Held / Reserved', t.reserved || 0, 'text-amber-800 bg-amber-50 border-amber-200'],
          ['Unavailable', t.unavailable || 0, 'text-slate-700 bg-slate-100 border-slate-200'],
          ['Occupancy Rate', `${t.occupancy_rate || 0}%`, 'text-violet-800 bg-violet-50 border-violet-200'],
        ].map(([label, val, cls]) => (
          <div key={label} className={`rounded-2xl border p-4 shadow-sm ${cls}`}>
            <div className="text-2xl font-extrabold">{val}</div>
            <div className="text-[10px] font-bold uppercase tracking-wide opacity-75">{label}</div>
          </div>
        ))}
      </div>

      {/* Sub-navigation + Exports */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white p-3 shadow-sm">
        <div className="flex flex-wrap gap-1.5">
          {[
            ['branch', 'Branch Stats'],
            ['floor', 'Floor & Room Report'],
            ['student', 'Student Allocations'],
            ['requests', `FCFS Requests (${dashboard.requests?.length || 0})`],
            ['archive', `Historical Archive (${dashboard.archives?.length || 0})`],
            ['notifications', 'WhatsApp Logs'],
          ].map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => setSection(key)}
              className={`rounded-xl px-3 py-1.5 text-xs font-bold transition ${
                section === key ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-700 hover:bg-slate-200'
              }`}
            >
              {label}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" onClick={() => load()} className="inline-flex items-center gap-1 rounded-xl border px-3 py-1.5 text-xs font-semibold hover:bg-slate-50">
            <RefreshCw size={13} /> Refresh
          </button>
          {canExport && ['branch', 'room', 'student', 'requests', 'archive'].includes(section === 'floor' ? 'room' : section) && (
            <button type="button" onClick={() => downloadCsv(section === 'floor' ? 'room' : section)} className="inline-flex items-center gap-1 rounded-xl bg-emerald-600 px-3 py-1.5 text-xs font-bold text-white hover:bg-emerald-700">
              <Download size={13} /> Export CSV
            </button>
          )}
        </div>
      </div>

      {/* Content */}
      <section className="overflow-x-auto rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
        {section === 'branch' && (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b text-xs uppercase text-slate-500">
                <th className="py-2 pr-4">Branch</th>
                <th className="py-2 px-3">Total</th>
                <th className="py-2 px-3">Occupied</th>
                <th className="py-2 px-3">Vacant</th>
                <th className="py-2 px-3">Reserved</th>
                <th className="py-2 px-3">Fill Rate</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {(dashboard.branch_stats || []).map((row) => {
                const pct = row.total ? Math.round((row.occupied / row.total) * 100) : 0;
                return (
                  <tr key={row.branch}>
                    <td className="py-2.5 pr-4 font-semibold text-slate-900">{row.branch}</td>
                    <td className="py-2.5 px-3">{row.total}</td>
                    <td className="py-2.5 px-3 font-semibold text-indigo-700">{row.occupied}</td>
                    <td className="py-2.5 px-3 font-semibold text-emerald-700">{row.available}</td>
                    <td className="py-2.5 px-3 text-amber-700">{row.reserved}</td>
                    <td className="py-2.5 px-3">
                      <div className="flex items-center gap-2">
                        <div className="h-2 w-24 overflow-hidden rounded-full bg-slate-200">
                          <div className="h-full bg-indigo-600" style={{ width: `${pct}%` }} />
                        </div>
                        <span className="text-xs font-bold">{pct}%</span>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}

        {section === 'floor' && (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b text-xs uppercase text-slate-500">
                <th className="py-2 pr-3">Building</th>
                <th className="py-2 px-3">Floor</th>
                <th className="py-2 px-3">Room</th>
                <th className="py-2 px-3">Branches</th>
                <th className="py-2 px-3">Occupied / Total</th>
                <th className="py-2 px-3">Vacant</th>
                <th className="py-2 px-3">Held</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {(dashboard.room_stats || []).map((rm) => (
                <tr key={rm.id}>
                  <td className="py-2 pr-3 font-medium">{rm.building_name}</td>
                  <td className="py-2 px-3">{rm.floor_name}</td>
                  <td className="py-2 px-3 font-bold">Room {rm.room_number}</td>
                  <td className="py-2 px-3 text-xs text-slate-600">{rm.branches?.length ? rm.branches.join(', ') : 'All Branches'}</td>
                  <td className="py-2 px-3">{rm.occupied} / {rm.total}</td>
                  <td className="py-2 px-3 font-semibold text-emerald-700">{rm.available}</td>
                  <td className="py-2 px-3 text-amber-700">{rm.reserved}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {section === 'student' && (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b text-xs uppercase text-slate-500">
                <th className="py-2 pr-3">Student</th>
                <th className="py-2 px-3">ID</th>
                <th className="py-2 px-3">Branch</th>
                <th className="py-2 px-3">Location</th>
                <th className="py-2 px-3">Year</th>
                <th className="py-2 px-3">Source</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {(dashboard.student_allocations || []).map((s) => (
                <tr key={s.person_id}>
                  <td className="py-2 pr-3 font-semibold">{s.student_name}</td>
                  <td className="py-2 px-3 text-xs">{s.resident_id}</td>
                  <td className="py-2 px-3 text-xs">{s.branch || '—'}</td>
                  <td className="py-2 px-3 text-xs">{s.building_name} · {s.floor_name} · Room {s.room_number} · {s.bed_label}</td>
                  <td className="py-2 px-3 text-xs">{s.academic_year || '—'}</td>
                  <td className="py-2 px-3">
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase ${
                      s.allocation_source === 'student_fcfs' ? 'bg-emerald-100 text-emerald-800' : 'bg-indigo-100 text-indigo-800'
                    }`}>
                      {s.allocation_source === 'student_fcfs' ? 'FCFS' : 'Manual'}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {section === 'requests' && (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b text-xs uppercase text-slate-500">
                <th className="py-2 pr-3">Queue #</th>
                <th className="py-2 px-3">Student</th>
                <th className="py-2 px-3">Branch</th>
                <th className="py-2 px-3">Bed</th>
                <th className="py-2 px-3">Status</th>
                <th className="py-2 px-3">Reason</th>
                <th className="py-2 px-3">Time</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {(dashboard.requests || []).map((r) => (
                <tr key={r.id}>
                  <td className="py-2 pr-3 font-mono text-xs">{r.queue_position || '—'}</td>
                  <td className="py-2 px-3 font-semibold">{r.student_name || `#${r.person_id}`}</td>
                  <td className="py-2 px-3 text-xs">{r.branch || '—'}</td>
                  <td className="py-2 px-3 text-xs">{r.room_number ? `Room ${r.room_number} · ${r.bed_label}` : `#${r.bed_id}`}</td>
                  <td className="py-2 px-3">
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase ${
                      r.status === 'confirmed' ? 'bg-emerald-100 text-emerald-800'
                        : r.status === 'failed' ? 'bg-rose-100 text-rose-800'
                          : r.status === 'expired' ? 'bg-amber-100 text-amber-800'
                            : 'bg-blue-100 text-blue-800'
                    }`}>{r.status}</span>
                  </td>
                  <td className="py-2 px-3 text-xs text-slate-600">{r.failure_reason || '—'}</td>
                  <td className="py-2 px-3 text-xs text-slate-400">{r.created_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {section === 'archive' && (
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <label className="text-xs font-bold text-slate-600">Filter by Academic Year:</label>
              <select
                value={archiveYear}
                onChange={(e) => setArchiveYear(e.target.value)}
                className="rounded-lg border px-2.5 py-1.5 text-xs"
              >
                <option value="">All archived years</option>
                {(dashboard.archive_years || []).map((yr) => <option key={yr} value={yr}>{yr}</option>)}
              </select>
            </div>
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b text-xs uppercase text-slate-500">
                  <th className="py-2 pr-3">Year</th>
                  <th className="py-2 px-3">Student</th>
                  <th className="py-2 px-3">Branch</th>
                  <th className="py-2 px-3">Location</th>
                  <th className="py-2 px-3">Source</th>
                  <th className="py-2 px-3">Archived At</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {(dashboard.archives || []).map((a) => (
                  <tr key={a.id}>
                    <td className="py-2 pr-3 font-bold">{a.academic_year}</td>
                    <td className="py-2 px-3">{a.student_name} <span className="text-xs text-slate-400">({a.student_id_code})</span></td>
                    <td className="py-2 px-3 text-xs">{a.branch || '—'}</td>
                    <td className="py-2 px-3 text-xs">{a.building_name} · {a.floor_name} · Room {a.room_number} · {a.bed_label}</td>
                    <td className="py-2 px-3 text-xs capitalize">{a.allocation_source === 'student_fcfs' ? 'FCFS' : 'Manual'}</td>
                    <td className="py-2 px-3 text-xs text-slate-400">{a.archived_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {section === 'notifications' && (
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b text-xs uppercase text-slate-500">
                <th className="py-2 pr-3">Event</th>
                <th className="py-2 px-3">Phone</th>
                <th className="py-2 px-3">Status</th>
                <th className="py-2 px-3">Error</th>
                <th className="py-2 px-3">Timestamp</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {(dashboard.notifications || []).map((n) => (
                <tr key={n.id}>
                  <td className="py-2 pr-3 font-semibold text-xs uppercase">{String(n.event_type || '').replaceAll('_', ' ')}</td>
                  <td className="py-2 px-3 font-mono text-xs">{n.recipient_phone || '—'}</td>
                  <td className="py-2 px-3">
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase ${
                      n.status === 'sent' ? 'bg-emerald-100 text-emerald-800'
                        : n.status === 'failed' ? 'bg-rose-100 text-rose-800'
                          : 'bg-slate-200 text-slate-700'
                    }`}>{n.status}</span>
                  </td>
                  <td className="py-2 px-3 text-xs text-slate-500">{n.error || '—'}</td>
                  <td className="py-2 px-3 text-xs text-slate-400">{n.sent_at || n.created_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
