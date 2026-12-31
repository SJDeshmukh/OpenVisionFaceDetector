import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import {
  AlertTriangle, BedDouble, Building2, CheckCircle2, Clock, History,
  Home, Layers, Loader2, Lock, RefreshCw, ShieldCheck, Timer, Unlock, X,
} from 'lucide-react';
import { API_URL } from '../config';
import PageLoader from '../components/PageLoader';
import { useRealtimeRefresh } from '../hooks/useRealtimeRefresh';

const formatCountdown = (seconds) => {
  const safe = Math.max(0, Math.floor(seconds));
  const m = String(Math.floor(safe / 60)).padStart(2, '0');
  const s = String(safe % 60).padStart(2, '0');
  return `${m}:${s}`;
};

const parseUtcMs = (value) => {
  if (!value) return NaN;
  const text = String(value).trim();
  if (!text) return NaN;
  // Treat naive timestamps (e.g. "2026-12-26 15:45:00" from Postgres TIMESTAMP) as UTC.
  const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(text);
  const iso = hasTz ? text : `${text.replace(' ', 'T')}Z`;
  return new Date(iso).getTime();
};

const apiError = (err) => err?.response?.data?.error || err?.message || 'Request failed';

export default function OccupancySelection() {
  const [data, setData] = useState(null);
  const [historyData, setHistoryData] = useState({ archives: [], requests: [] });
  const [loading, setLoading] = useState(true);
  const [busyBedId, setBusyBedId] = useState(null);
  const [confirming, setConfirming] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [error, setError] = useState('');
  const [toast, setToast] = useState(null);
  const [activeTab, setActiveTab] = useState('layout');
  const [selectedBuildingId, setSelectedBuildingId] = useState(null);
  const [selectedFloorId, setSelectedFloorId] = useState(null);
  const [nowMs, setNowMs] = useState(Date.now());

  const showToast = useCallback((message, type = 'success') => {
    setToast({ id: Date.now(), message, type });
  }, []);

  useEffect(() => {
    if (!toast) return undefined;
    const t = window.setTimeout(() => setToast(null), 5000);
    return () => window.clearTimeout(t);
  }, [toast]);

  const loadOverview = useCallback(async (quiet = false) => {
    if (!quiet) setLoading(true);
    try {
      const res = await axios.get(`${API_URL}/hostel-occupancy/student/overview`, {
        params: { _ts: Date.now() },
      });
      const payload = res.data;
      setData(payload);
      setError('');
      setSelectedBuildingId((prev) => {
        if (prev && payload.buildings?.some((b) => b.id === prev)) return prev;
        return payload.buildings?.[0]?.id || null;
      });
    } catch (err) {
      const msg = apiError(err);
      if (!quiet) setError(msg);
    } finally {
      if (!quiet) setLoading(false);
    }
  }, []);

  const loadHistory = useCallback(async () => {
    try {
      const res = await axios.get(`${API_URL}/hostel-occupancy/student/history`);
      setHistoryData({
        archives: res.data?.archives || [],
        requests: res.data?.requests || [],
      });
    } catch {
      // Non-blocking history panel
    }
  }, []);

  useRealtimeRefresh(() => {
    loadOverview(true);
    loadHistory();
  }, ['hostel-management', 'hostel-occupancy']);

  useEffect(() => {
    loadOverview(false);
    loadHistory();
  }, [loadOverview, loadHistory]);

  // Live availability polling every 8 seconds during room selection
  useEffect(() => {
    const id = window.setInterval(() => {
      if (document.visibilityState === 'visible') {
        loadOverview(true);
      }
    }, 8000);
    return () => window.clearInterval(id);
  }, [loadOverview]);

  // Countdown tick for active temporary hold
  useEffect(() => {
    if (!data?.active_hold?.reservation_expires_at) return undefined;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [data?.active_hold?.reservation_expires_at]);

  const buildings = useMemo(() => data?.buildings || [], [data?.buildings]);
  const activeBuilding = useMemo(
    () => buildings.find((b) => b.id === selectedBuildingId) || buildings[0] || null,
    [buildings, selectedBuildingId],
  );

  useEffect(() => {
    if (!activeBuilding) {
      setSelectedFloorId(null);
      return;
    }
    setSelectedFloorId((prev) => {
      if (prev && activeBuilding.floors?.some((f) => f.id === prev)) return prev;
      return activeBuilding.floors?.[0]?.id || null;
    });
  }, [activeBuilding]);

  const activeFloor = useMemo(
    () => activeBuilding?.floors?.find((f) => f.id === selectedFloorId) || activeBuilding?.floors?.[0] || null,
    [activeBuilding, selectedFloorId],
  );

  const cycle = data?.cycle || null;
  const allocation = data?.allocation || null;
  const activeHold = data?.active_hold || null;
  const windowOpen = Boolean(cycle?.window_open);
  const canSelect = windowOpen && !allocation;

  const holdSecondsLeft = useMemo(() => {
    if (!activeHold?.reservation_expires_at) return 0;
    const expiryMs = parseUtcMs(activeHold.reservation_expires_at);
    if (!Number.isFinite(expiryMs)) return 0;
    return Math.max(0, Math.round((expiryMs - nowMs) / 1000));
  }, [activeHold, nowMs]);

  useEffect(() => {
    if (activeHold && holdSecondsLeft === 0) {
      loadOverview(true);
    }
  }, [activeHold, holdSecondsLeft, loadOverview]);

  const handleHoldBed = async (room, bed) => {
    if (!canSelect) {
      showToast(allocation ? 'You already have a confirmed bed allocation.' : (cycle?.window_status_message || 'Room selection is currently closed.'), 'warning');
      return;
    }
    if (!room.eligible) {
      showToast(room.eligibility_message || 'You are not eligible for this room.', 'warning');
      return;
    }
    if (bed.held_by_me) return;
    if (bed.status !== 'available') {
      showToast(`This bed is ${bed.status}. Please pick an available bed.`, 'warning');
      return;
    }
    setBusyBedId(bed.id);
    try {
      await axios.post(`${API_URL}/hostel-occupancy/student/hold`, { bed_id: bed.id });
      showToast(`Held Room ${room.room_number} · ${bed.bed_label}. Confirm before the timer expires.`);
      await loadOverview(true);
    } catch (err) {
      showToast(apiError(err), 'error');
      await loadOverview(true);
    } finally {
      setBusyBedId(null);
    }
  };

  const handleReleaseHold = async () => {
    if (!activeHold) return;
    setReleasing(true);
    try {
      await axios.delete(`${API_URL}/hostel-occupancy/student/hold`, { data: { bed_id: activeHold.bed_id } });
      showToast('Temporary reservation released.');
      await loadOverview(true);
    } catch (err) {
      showToast(apiError(err), 'error');
    } finally {
      setReleasing(false);
    }
  };

  const handleConfirmAllocation = async () => {
    if (!activeHold) return;
    setConfirming(true);
    try {
      const res = await axios.post(`${API_URL}/hostel-occupancy/student/confirm`, { bed_id: activeHold.bed_id });
      const alloc = res.data?.allocation;
      showToast(`Confirmed! Room ${alloc?.room_number} · ${alloc?.bed_label} is now locked for ${res.data?.academic_year}.`);
      await Promise.all([loadOverview(true), loadHistory()]);
    } catch (err) {
      showToast(apiError(err), 'error');
      await Promise.all([loadOverview(true), loadHistory()]);
    } finally {
      setConfirming(false);
    }
  };

  if (loading) {
    return <PageLoader label="Loading occupancy selection" description="Fetching your branch hostel layout and live bed availability…" />;
  }

  return (
    <div className="mx-auto max-w-7xl space-y-5 pb-10">
      {toast && (
        <div
          className={`fixed right-4 top-20 z-[100] flex w-[min(92vw,390px)] items-start gap-3 rounded-2xl border p-4 shadow-2xl ${
            toast.type === 'error'
              ? 'border-rose-200 bg-rose-50 text-rose-800'
              : toast.type === 'warning'
                ? 'border-amber-200 bg-amber-50 text-amber-800'
                : 'border-emerald-200 bg-emerald-50 text-emerald-800'
          }`}
          role="status"
        >
          {toast.type === 'success' ? <CheckCircle2 size={20} className="mt-0.5 shrink-0" /> : <AlertTriangle size={20} className="mt-0.5 shrink-0" />}
          <p className="flex-1 text-sm font-medium">{toast.message}</p>
          <button type="button" onClick={() => setToast(null)} aria-label="Close notification"><X size={16} /></button>
        </div>
      )}

      {/* Header */}
      <div className="rounded-3xl border border-indigo-100 bg-gradient-to-br from-white via-indigo-50/60 to-violet-50/70 p-6 shadow-sm">
        <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="flex items-center gap-2 text-2xl font-bold text-slate-900">
                <BedDouble className="text-indigo-600" /> Occupancy Selection
              </h1>
              {cycle?.academic_year && (
                <span className="rounded-full border border-indigo-200 bg-indigo-100 px-3 py-0.5 text-xs font-bold text-indigo-800">
                  {cycle.academic_year}
                </span>
              )}
              <span className={`inline-flex items-center gap-1 rounded-full px-3 py-0.5 text-xs font-bold ${
                windowOpen ? 'bg-emerald-100 text-emerald-800' : 'bg-slate-200 text-slate-700'
              }`}>
                <span className={`h-2 w-2 rounded-full ${windowOpen ? 'bg-emerald-500 animate-pulse' : 'bg-slate-500'}`} />
                {windowOpen ? 'Selection Open (FCFS)' : 'Selection Closed'}
              </span>
            </div>
            <p className="mt-1 text-sm text-slate-600">
              {data?.student?.name} · ID {data?.student?.resident_id}
              {data?.student?.branch ? (
                <span className="ml-2 inline-flex items-center rounded-md bg-violet-100 px-2 py-0.5 text-xs font-semibold text-violet-800">
                  Branch: {data.student.branch}
                </span>
              ) : null}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => setActiveTab((prev) => (prev === 'layout' ? 'history' : 'layout'))}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 shadow-sm hover:bg-slate-50"
            >
              {activeTab === 'layout' ? <><History size={15} /> My History</> : <><Home size={15} /> Room Layout</>}
            </button>
            <button
              type="button"
              onClick={() => { loadOverview(true); loadHistory(); }}
              className="inline-flex items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 shadow-sm hover:bg-slate-50"
            >
              <RefreshCw size={15} /> Refresh Live
            </button>
          </div>
        </div>
        {!windowOpen && (
          <div className="mt-4 flex items-center gap-2 rounded-xl border border-amber-200 bg-amber-50 px-4 py-2.5 text-sm text-amber-800">
            <Clock size={16} className="shrink-0" />
            <span>
              {cycle?.window_status_message || 'No active occupancy selection cycle is open yet. Ask the hostel administrator to enable selection under Hostel Allocation → Cycle & Reset.'}
            </span>
          </div>
        )}
      </div>

      {error && (
        <div className="rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
          {error}
        </div>
      )}

      {/* Confirmed Allocation Card */}
      {allocation && (
        <section className="rounded-3xl border border-emerald-300 bg-gradient-to-r from-emerald-50 to-teal-50 p-5 shadow-sm">
          <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
            <div className="flex items-start gap-3">
              <div className="grid h-12 w-12 shrink-0 place-items-center rounded-2xl bg-emerald-600 text-white shadow-md">
                <ShieldCheck size={24} />
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-lg font-bold text-emerald-950">Bed Confirmed &amp; Locked</h2>
                  <span className="inline-flex items-center gap-1 rounded-full bg-emerald-200/80 px-2.5 py-0.5 text-[11px] font-bold uppercase text-emerald-900">
                    <Lock size={11} /> {allocation.academic_year || 'Active Session'}
                  </span>
                </div>
                <p className="mt-1 text-sm font-semibold text-emerald-900">
                  {allocation.building_name} · {allocation.floor_name} · Room {allocation.room_number} · {allocation.bed_label}
                </p>
                <p className="mt-0.5 text-xs text-emerald-700">
                  Allocated via {allocation.allocation_source === 'student_fcfs' ? 'Self-Selection (FCFS)' : 'Administrator Assignment'}
                  {allocation.allocated_at ? ` · ${allocation.allocated_at}` : ''}. Contact the hostel administrator if a change is needed.
                </p>
              </div>
            </div>
          </div>
        </section>
      )}

      {/* Active Temporary Hold Banner */}
      {activeHold && !allocation && (
        <section className="sticky top-20 z-30 rounded-2xl border-2 border-indigo-500 bg-white/95 p-4 shadow-xl backdrop-blur">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-3">
              <div className="grid h-11 w-11 shrink-0 place-items-center rounded-xl bg-indigo-100 text-indigo-700">
                <Timer size={22} />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm font-bold text-slate-900">
                    Temporary Hold: {activeHold.building_name} · {activeHold.floor_name} · Room {activeHold.room_number} · {activeHold.bed_label}
                  </span>
                  <span className="rounded-full bg-amber-100 px-2.5 py-0.5 font-mono text-xs font-bold text-amber-900">
                    {formatCountdown(holdSecondsLeft)} left
                  </span>
                </div>
                <p className="text-xs text-slate-500">
                  Confirm now to lock this bed for the academic year before your reservation expires.
                </p>
              </div>
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={releasing || confirming}
                onClick={handleReleaseHold}
                className="inline-flex items-center gap-1.5 rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-60"
              >
                {releasing ? <Loader2 size={15} className="animate-spin" /> : <Unlock size={15} />}
                Release
              </button>
              <button
                type="button"
                disabled={confirming || releasing}
                onClick={handleConfirmAllocation}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-bold text-white shadow-md hover:bg-indigo-700 disabled:opacity-60"
              >
                {confirming ? <Loader2 size={15} className="animate-spin" /> : <CheckCircle2 size={15} />}
                Confirm Bed Allocation
              </button>
            </div>
          </div>
        </section>
      )}

      {activeTab === 'history' ? (
        <div className="grid gap-5 lg:grid-cols-2">
          <section className="rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
            <h2 className="mb-3 text-base font-bold text-slate-900">Historical Allocations</h2>
            {historyData.archives.length === 0 ? (
              <p className="py-6 text-center text-sm text-slate-400">No archived academic-year allocations yet.</p>
            ) : (
              <div className="space-y-2">
                {historyData.archives.map((item, idx) => (
                  <div key={`${item.academic_year}-${idx}`} className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
                    <div className="flex items-center justify-between">
                      <strong className="text-slate-900">{item.academic_year}</strong>
                      <span className="rounded-full bg-slate-200 px-2 py-0.5 text-[10px] font-bold uppercase text-slate-700">
                        {item.allocation_source === 'student_fcfs' ? 'FCFS' : 'Admin'}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-700">
                      {item.building_name} · {item.floor_name} · Room {item.room_number} · {item.bed_label}
                    </p>
                    <p className="mt-0.5 text-xs text-slate-400">Archived: {item.archived_at}</p>
                  </div>
                ))}
              </div>
            )}
          </section>
          <section className="rounded-3xl border border-slate-200 bg-white p-5 shadow-sm">
            <h2 className="mb-3 text-base font-bold text-slate-900">My Selection Requests</h2>
            {historyData.requests.length === 0 ? (
              <p className="py-6 text-center text-sm text-slate-400">No selection requests submitted yet.</p>
            ) : (
              <div className="space-y-2">
                {historyData.requests.map((req) => (
                  <div key={req.id} className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-sm">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-slate-800">
                        {req.room_number ? `Room ${req.room_number} · ${req.bed_label}` : 'Bed Request'}
                        {req.queue_position ? ` (#${req.queue_position})` : ''}
                      </span>
                      <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase ${
                        req.status === 'confirmed'
                          ? 'bg-emerald-100 text-emerald-800'
                          : req.status === 'failed'
                            ? 'bg-rose-100 text-rose-800'
                            : req.status === 'expired'
                              ? 'bg-amber-100 text-amber-800'
                              : 'bg-blue-100 text-blue-800'
                      }`}>
                        {req.status}
                      </span>
                    </div>
                    {req.failure_reason && <p className="mt-1 text-xs text-rose-700">{req.failure_reason}</p>}
                    <p className="mt-0.5 text-xs text-slate-400">{req.academic_year} · {req.created_at}</p>
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      ) : buildings.length === 0 ? (
        <section className="rounded-3xl border border-dashed border-slate-300 bg-white p-12 text-center">
          <Building2 size={40} className="mx-auto mb-3 text-slate-400" />
          <h2 className="text-lg font-bold text-slate-800">No hostel rooms assigned to your branch yet</h2>
          <p className="mt-1 text-sm text-slate-500">
            {data?.student?.branch
              ? `We could not find any buildings/floors configured for branch "${data.student.branch}".`
              : 'Please ask your administrator to map your institutional branch on your student profile.'}
          </p>
        </section>
      ) : (
        <>
          {/* Legend */}
          <div className="flex flex-wrap items-center gap-4 rounded-2xl border border-slate-200 bg-white px-4 py-2.5 text-xs shadow-sm">
            <span className="font-bold text-slate-700">Live Status:</span>
            <span className="inline-flex items-center gap-1.5 font-semibold text-emerald-800"><span className="h-3 w-3 rounded-full bg-emerald-500" /> Available</span>
            <span className="inline-flex items-center gap-1.5 font-semibold text-amber-800"><span className="h-3 w-3 rounded-full bg-amber-400" /> Temporarily Reserved</span>
            <span className="inline-flex items-center gap-1.5 font-semibold text-rose-800"><span className="h-3 w-3 rounded-full bg-rose-500" /> Occupied</span>
            <span className="inline-flex items-center gap-1.5 font-semibold text-indigo-800"><span className="h-3 w-3 rounded-full bg-indigo-600" /> Your Selection</span>
            <span className="inline-flex items-center gap-1.5 font-medium text-slate-600"><span className="h-3 w-3 rounded-full bg-slate-400" /> Unavailable</span>
          </div>

          {/* Building Tabs */}
          <div className="flex flex-wrap gap-2">
            {buildings.map((b) => (
              <button
                key={b.id}
                type="button"
                onClick={() => setSelectedBuildingId(b.id)}
                className={`inline-flex items-center gap-2 rounded-2xl border px-4 py-2.5 text-sm font-bold transition ${
                  activeBuilding?.id === b.id
                    ? 'border-indigo-600 bg-indigo-600 text-white shadow-md'
                    : 'border-slate-200 bg-white text-slate-700 hover:border-indigo-300'
                }`}
              >
                <Building2 size={16} />
                <span>{b.name}</span>
                <span className={`rounded-full px-2 py-0.5 text-[11px] ${
                  activeBuilding?.id === b.id ? 'bg-white/20 text-white' : 'bg-emerald-100 text-emerald-800'
                }`}>
                  {b.summary.available} free
                </span>
              </button>
            ))}
          </div>

          {/* Floor Navigation + Pictorial Room Grid */}
          {activeBuilding && (
            <div className="grid gap-4 lg:grid-cols-[240px_1fr]">
              <aside className="rounded-3xl border border-slate-200 bg-white p-4 shadow-sm lg:sticky lg:top-24 lg:self-start">
                <h3 className="mb-3 flex items-center gap-1.5 text-xs font-bold uppercase tracking-wide text-slate-500">
                  <Layers size={14} /> Floors ({activeBuilding.floors.length})
                </h3>
                <div className="space-y-1.5">
                  {activeBuilding.floors.map((fl) => (
                    <button
                      key={fl.id}
                      type="button"
                      onClick={() => setSelectedFloorId(fl.id)}
                      className={`w-full rounded-xl border px-3 py-2.5 text-left transition ${
                        activeFloor?.id === fl.id
                          ? 'border-indigo-500 bg-indigo-50 text-indigo-950'
                          : 'border-transparent hover:bg-slate-50 text-slate-700'
                      }`}
                    >
                      <div className="flex items-center justify-between text-sm font-bold">
                        <span>{fl.name}</span>
                        <span className="text-xs text-emerald-700">{fl.summary.available} free</span>
                      </div>
                      <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
                        <div
                          className="h-full bg-indigo-500"
                          style={{ width: `${fl.summary.total ? Math.round((fl.summary.occupied / fl.summary.total) * 100) : 0}%` }}
                        />
                      </div>
                      <div className="mt-1 text-[10px] text-slate-500">
                        {fl.summary.occupied}/{fl.summary.total} occupied · {fl.summary.reserved} held
                      </div>
                    </button>
                  ))}
                </div>
              </aside>

              <main className="rounded-3xl border border-slate-200 bg-gradient-to-b from-slate-50 to-indigo-50/30 p-5 shadow-inner">
                {activeFloor && (
                  <>
                    <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h2 className="text-lg font-bold text-slate-900">
                          {activeBuilding.name} — {activeFloor.name}
                        </h2>
                        <p className="text-xs text-slate-500">
                          {activeFloor.summary.available} available · {activeFloor.summary.reserved} temporarily reserved · {activeFloor.summary.occupied} occupied
                        </p>
                      </div>
                    </div>

                    <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                      {activeFloor.rooms.map((room) => {
                        const occPct = room.summary.total
                          ? Math.round((room.summary.occupied / room.summary.total) * 100)
                          : 0;
                        return (
                          <article
                            key={room.id}
                            className={`rounded-2xl border-2 bg-white p-4 shadow-sm transition ${
                              room.summary.available > 0 && room.eligible
                                ? 'border-emerald-200'
                                : 'border-slate-200'
                            }`}
                          >
                            <div className="mb-2 flex items-start justify-between gap-2">
                              <div>
                                <h3 className="text-base font-bold text-slate-900">Room {room.room_number}</h3>
                                <p className="text-xs text-slate-500">{room.room_type} · {room.summary.total} beds</p>
                              </div>
                              <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${
                                room.summary.available > 0
                                  ? 'bg-emerald-100 text-emerald-800'
                                  : 'bg-rose-100 text-rose-800'
                              }`}>
                                {room.summary.available > 0 ? `${room.summary.available} free` : 'Full'}
                              </span>
                            </div>

                            <div className="mb-3 h-1.5 w-full overflow-hidden rounded-full bg-slate-100">
                              <div className="h-full bg-rose-400 transition-all" style={{ width: `${occPct}%` }} />
                            </div>

                            {!room.eligible && (
                              <p className="mb-2 rounded-lg bg-amber-50 px-2.5 py-1 text-[11px] font-medium text-amber-800">
                                {room.eligibility_message || 'Restricted by room eligibility'}
                              </p>
                            )}

                            <div className="grid grid-cols-2 gap-2">
                              {room.beds.map((bed) => {
                                const isMine = bed.is_mine || bed.held_by_me;
                                const style = isMine
                                  ? 'border-indigo-500 bg-indigo-50 text-indigo-950 ring-2 ring-indigo-300'
                                  : bed.status === 'available'
                                    ? 'border-emerald-300 bg-emerald-50 text-emerald-950 hover:border-emerald-500 hover:bg-emerald-100 cursor-pointer'
                                    : bed.status === 'reserved'
                                      ? 'border-amber-300 bg-amber-50 text-amber-900 opacity-85 cursor-not-allowed'
                                      : bed.status === 'occupied'
                                        ? 'border-rose-200 bg-rose-50 text-rose-800 opacity-80 cursor-not-allowed'
                                        : 'border-slate-300 bg-slate-100 text-slate-500 cursor-not-allowed';

                                return (
                                  <button
                                    key={bed.id}
                                    type="button"
                                    disabled={busyBedId === bed.id || (!canSelect && !isMine) || (bed.status !== 'available' && !bed.held_by_me) || (!room.eligible && !isMine)}
                                    onClick={() => handleHoldBed(room, bed)}
                                    className={`flex min-h-[62px] flex-col justify-between rounded-xl border p-2.5 text-left text-xs transition ${style}`}
                                  >
                                    <div className="flex items-center justify-between gap-1 font-bold">
                                      <span className="inline-flex items-center gap-1 truncate">
                                        <BedDouble size={14} className="shrink-0" />
                                        {bed.bed_label}
                                      </span>
                                      {busyBedId === bed.id && <Loader2 size={12} className="animate-spin shrink-0" />}
                                    </div>
                                    <span className="text-[10px] font-semibold uppercase tracking-wide opacity-80">
                                      {bed.is_mine
                                        ? 'Your Bed'
                                        : bed.held_by_me
                                          ? 'Held by You'
                                          : bed.status === 'available'
                                            ? 'Available'
                                            : bed.status === 'reserved'
                                              ? 'Reserved'
                                              : bed.status === 'occupied'
                                                ? 'Occupied'
                                                : 'Unavailable'}
                                    </span>
                                  </button>
                                );
                              })}
                            </div>
                          </article>
                        );
                      })}
                    </div>
                  </>
                )}
              </main>
            </div>
          )}
        </>
      )}
    </div>
  );
}
