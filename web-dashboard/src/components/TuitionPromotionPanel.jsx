import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import {
  AlertTriangle, ArrowRight, BookOpen, CheckCircle2,
  GraduationCap, History, Loader2, RefreshCw, RotateCcw, Users, X,
} from 'lucide-react';
import { API_URL } from '../config';
import { confirmDialog } from '../lib/dialogService';
import SearchableSelect from './SearchableSelect';

const apiErr = (err) => err?.response?.data?.error || err?.message || 'Request failed';

const defaultAcademicCycle = () => {
  const year = new Date().getFullYear();
  return `${year}-${year + 1}`;
};

export default function TuitionPromotionPanel({ onChanged, showToast }) {
  const [programs, setPrograms] = useState([]);
  const [batches, setBatches] = useState([]);
  const [loading, setLoading] = useState(true);
  const [promoForm, setPromoForm] = useState({
    academic_cycle: defaultAcademicCycle(),
    program_id: 'ALL',
    notes: '',
  });
  const [preview, setPreview] = useState(null);
  const [previewing, setPreviewing] = useState(false);
  const [executing, setExecuting] = useState(false);
  const [undoingId, setUndoingId] = useState(null);
  const [inlineError, setInlineError] = useState('');

  const notify = useCallback((msg, type = 'success') => {
    if (showToast) showToast(msg, type);
  }, [showToast]);

  const loadData = useCallback(async () => {
    setLoading(true);
    setInlineError('');
    try {
      const [pRes, hRes] = await Promise.all([
        axios.get(`${API_URL}/academic/tuition/programs-summary`),
        axios.get(`${API_URL}/academic/tuition/promotions/history`),
      ]);
      setPrograms(pRes.data?.programs || []);
      setBatches(hRes.data?.batches || []);
    } catch (err) {
      setInlineError(apiErr(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const latestAppliedBatchId = useMemo(() => {
    const found = batches.find((b) => String(b.status || '').toLowerCase() === 'applied');
    return found ? Number(found.id) : null;
  }, [batches]);

  const handlePreview = async (e) => {
    if (e) e.preventDefault();
    if (!promoForm.academic_cycle.trim()) {
      setInlineError('Academic cycle is required (e.g. 2026-2027)');
      return;
    }
    setPreviewing(true);
    setInlineError('');
    try {
      const res = await axios.post(`${API_URL}/academic/tuition/promotions/preview`, {
        academic_cycle: promoForm.academic_cycle.trim(),
        program_id: promoForm.program_id === 'ALL' ? null : promoForm.program_id,
      });
      setPreview(res.data);
    } catch (err) {
      setPreview(null);
      setInlineError(apiErr(err));
      notify(apiErr(err), 'error');
    } finally {
      setPreviewing(false);
    }
  };

  const handleExecute = async () => {
    if (!preview || preview.already_promoted) return;
    if ((preview.promoted_count || 0) + (preview.completed_count || 0) === 0) return;
    const scopeLabel = preview.program_filter === 'ALL' ? 'all configured programs' : preview.program_filter;
    const ok = await confirmDialog({
      title: `Apply Promotion for ${preview.academic_cycle}?`,
      message: `Promotes ${preview.promoted_count} student(s) by one year and marks ${preview.completed_count} final-year student(s) as Alumni/Completed (login stays active to view attendance history, year cleared) across ${scopeLabel}. You can undo the latest batch afterwards.`,
      confirmText: 'Confirm & Promote',
      variant: 'primary',
    });
    if (!ok) return;
    setExecuting(true);
    setInlineError('');
    try {
      const res = await axios.post(`${API_URL}/academic/tuition/promotions/execute`, {
        academic_cycle: promoForm.academic_cycle.trim(),
        program_id: promoForm.program_id === 'ALL' ? null : promoForm.program_id,
        notes: promoForm.notes.trim(),
      });
      setBatches(res.data?.batches || []);
      setPreview(null);
      setPromoForm((prev) => ({ ...prev, notes: '' }));
      notify(`Promotion applied: ${res.data.promoted_count} promoted, ${res.data.completed_count} completed.`);
      await loadData();
      onChanged?.();
    } catch (err) {
      setInlineError(apiErr(err));
      notify(apiErr(err), 'error');
    } finally {
      setExecuting(false);
    }
  };

  const handleUndo = async (batch) => {
    const ok = await confirmDialog({
      title: `Undo promotion batch #${batch.id}?`,
      message: `Restores previous academic year, status, enrollment, and login settings for ${batch.promoted_count + batch.completed_count} student(s) from cycle "${batch.academic_cycle}" (${batch.program_filter}).`,
      confirmText: 'Undo & Rollback',
      variant: 'danger',
    });
    if (!ok) return;
    setUndoingId(batch.id);
    setInlineError('');
    try {
      const res = await axios.post(`${API_URL}/academic/tuition/promotions/${batch.id}/undo`);
      setBatches(res.data?.batches || []);
      setPreview(null);
      notify(`Reverted batch #${batch.id}: restored ${res.data.restored_count} student(s).`);
      await loadData();
      onChanged?.();
    } catch (err) {
      setInlineError(apiErr(err));
      notify(apiErr(err), 'error');
    } finally {
      setUndoingId(null);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 pb-3">
        <div>
          <h3 className="text-sm font-bold text-slate-800 flex items-center gap-2">
            <BookOpen size={15} className="text-indigo-600" />
            Configured Programs / Branches ({programs.length})
          </h3>
          <p className="text-xs text-slate-500">
            Uses your existing Academic Programs from the Batches page as the single source of truth for duration years.
          </p>
        </div>
        <button
          type="button"
          onClick={loadData}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-slate-600 bg-white border border-slate-200 rounded-lg hover:bg-slate-50 disabled:opacity-50"
        >
          <RefreshCw size={13} className={loading ? 'animate-spin' : ''} /> Refresh
        </button>
      </div>

      {inlineError && (
        <div className="flex items-start gap-2.5 p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs font-medium">
          <AlertTriangle size={15} className="shrink-0 mt-0.5 text-rose-600" />
          <span className="flex-1">{inlineError}</span>
          <button type="button" onClick={() => setInlineError('')} className="text-rose-500 hover:text-rose-800">
            <X size={14} />
          </button>
        </div>
      )}

      {loading && programs.length === 0 ? (
        <div className="py-10 flex flex-col items-center justify-center text-slate-400 text-sm gap-2">
          <Loader2 size={24} className="animate-spin text-indigo-600" />
          <span>Loading programs and promotion history...</span>
        </div>
      ) : (
        <>
          {/* Program / Branch summary cards */}
          {programs.length === 0 ? (
            <div className="p-6 text-center bg-slate-50 border border-dashed border-slate-300 rounded-2xl text-xs text-slate-600">
              No programs configured yet. Add programs with their duration in years under <strong>Batches → Academic Setup</strong>.
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {programs.map((prog) => {
                const years = Array.isArray(prog.years) ? prog.years : Array.from({ length: Number(prog.duration_years) || 3 }, (_, i) => i + 1);
                return (
                  <div key={prog.id} className="p-3.5 bg-white border border-slate-200 rounded-2xl shadow-sm space-y-2.5">
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2 flex-wrap">
                          <h4 className="font-bold text-slate-800 text-sm">{prog.name || prog.code}</h4>
                          {prog.code && (
                            <span className="px-2 py-0.5 text-[10px] font-bold bg-slate-100 text-slate-600 rounded-md uppercase">
                              {prog.code}
                            </span>
                          )}
                        </div>
                        <p className="text-[11px] text-slate-500">
                          Duration: <strong className="text-slate-700">{prog.duration_years} {Number(prog.duration_years) === 1 ? 'Year' : 'Years'}</strong>
                          {prog.structure === 'SEMESTER' ? ` · ${prog.semesters_per_year || 2} sems/yr` : ' · Annual'}
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5 text-[11px] shrink-0">
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 font-semibold">
                          <Users size={11} /> {prog.active_students || 0}
                        </span>
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200 font-semibold">
                          <GraduationCap size={11} /> {prog.graduated_students || 0}
                        </span>
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1.5 pt-2 border-t border-slate-100">
                      {years.map((yr) => (
                        <span key={yr} className="px-2 py-0.5 rounded-lg bg-slate-50 border border-slate-200 text-[11px] font-medium text-slate-600">
                          Year {yr}: <strong className="text-slate-800">{prog.year_counts?.[String(yr)] || 0}</strong>
                        </span>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* Dry-Run & Promotion Controls */}
          <form onSubmit={handlePreview} className="p-4 bg-slate-50 border border-slate-200 rounded-2xl space-y-3">
            <div>
              <h3 className="text-sm font-bold text-slate-800">Dry-Run & Automatic Year Promotion</h3>
              <p className="text-xs text-slate-500 mt-0.5">
                Preview every student transition before applying. Final-year students move to <strong className="text-slate-700">Alumni/Completed</strong> with academic year cleared and login kept active so they can view attendance history.
              </p>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-end">
              <div className="sm:col-span-4">
                <label className="block text-[11px] font-bold text-slate-600 uppercase tracking-wide mb-1">
                  Academic Cycle *
                </label>
                <input
                  type="text"
                  required
                  value={promoForm.academic_cycle}
                  onChange={(e) => {
                    setPromoForm((p) => ({ ...p, academic_cycle: e.target.value }));
                    setPreview(null);
                  }}
                  placeholder="e.g. 2026-2027"
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
                />
              </div>
              <div className="sm:col-span-4">
                <label className="block text-[11px] font-bold text-slate-600 uppercase tracking-wide mb-1">
                  Program / Branch Scope
                </label>
                <SearchableSelect
                  value={promoForm.program_id}
                  onChange={(e) => {
                    setPromoForm((p) => ({ ...p, program_id: e.target.value }));
                    setPreview(null);
                  }}
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
                >
                  <option value="ALL">All Configured Programs</option>
                  {programs.map((p) => (
                    <option key={p.id} value={String(p.id)}>
                      {p.code ? `${p.code} · ` : ''}{p.name} ({p.duration_years} yrs)
                    </option>
                  ))}
                </SearchableSelect>
              </div>
              <div className="sm:col-span-4">
                <button
                  type="submit"
                  disabled={previewing || programs.length === 0}
                  className="w-full inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-bold shadow-sm disabled:opacity-60"
                >
                  {previewing ? <Loader2 size={15} className="animate-spin" /> : <ArrowRight size={15} />}
                  <span>Preview Promotion</span>
                </button>
              </div>
            </div>
            <input
              type="text"
              value={promoForm.notes}
              onChange={(e) => setPromoForm((p) => ({ ...p, notes: e.target.value }))}
              placeholder="Optional audit note (e.g. New batch year rollover)"
              className="w-full px-3 py-1.5 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
            />
          </form>

          {/* Preview Results */}
          {preview && (
            <div className="p-4 bg-white border border-indigo-200 rounded-2xl shadow-sm space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h4 className="text-sm font-bold text-slate-800">
                    Dry-Run Preview · {preview.academic_cycle} ({preview.program_filter})
                  </h4>
                  <p className="text-xs text-slate-500">No changes have been saved yet.</p>
                </div>
                <button
                  type="button"
                  onClick={handleExecute}
                  disabled={
                    executing ||
                    preview.already_promoted ||
                    (preview.promoted_count || 0) + (preview.completed_count || 0) === 0
                  }
                  className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold shadow-sm disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {executing ? <Loader2 size={14} className="animate-spin" /> : <CheckCircle2 size={14} />}
                  <span>Confirm & Promote</span>
                </button>
              </div>

              {preview.already_promoted && (
                <div className="flex items-start gap-2.5 p-3 rounded-xl bg-amber-50 border border-amber-200 text-amber-800 text-xs font-medium">
                  <AlertTriangle size={15} className="shrink-0 mt-0.5 text-amber-600" />
                  <span>
                    Duplicate-promotion safeguard: promotion for <strong>{preview.academic_cycle}</strong> ({preview.program_filter}) has already been applied. Undo the active batch below if you need to re-run it.
                  </span>
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div className="p-3 rounded-xl bg-blue-50 border border-blue-200">
                  <div className="text-[11px] font-bold uppercase text-blue-700">To Promote</div>
                  <div className="text-2xl font-extrabold text-blue-900 mt-0.5">{preview.promoted_count || 0}</div>
                  <div className="text-[11px] text-blue-700">Year incremented by +1</div>
                </div>
                <div className="p-3 rounded-xl bg-indigo-50 border border-indigo-200">
                  <div className="text-[11px] font-bold uppercase text-indigo-700">To Complete (Alumni)</div>
                  <div className="text-2xl font-extrabold text-indigo-900 mt-0.5">{preview.completed_count || 0}</div>
                  <div className="text-[11px] text-indigo-700">Year cleared · login stays active</div>
                </div>
                <div className="p-3 rounded-xl bg-amber-50 border border-amber-200">
                  <div className="text-[11px] font-bold uppercase text-amber-700">Skipped</div>
                  <div className="text-2xl font-extrabold text-amber-900 mt-0.5">{preview.skipped_count || 0}</div>
                  <div className="text-[11px] text-amber-700">Missing program/year</div>
                </div>
              </div>

              {Array.isArray(preview.transitions) && preview.transitions.length > 0 && (
                <div className="flex flex-wrap gap-2">
                  {preview.transitions.map((t) => (
                    <span key={t.label} className="px-2.5 py-1 rounded-lg bg-slate-100 border border-slate-200 text-xs font-semibold text-slate-700">
                      {t.label}: <span className="text-slate-900">{t.count}</span>
                    </span>
                  ))}
                </div>
              )}

              {(preview.to_promote?.length > 0 || preview.to_complete?.length > 0 || preview.skipped?.length > 0) && (
                <div className="max-h-56 overflow-y-auto border border-slate-200 rounded-xl divide-y divide-slate-100 text-xs">
                  {(preview.to_promote || []).map((item) => (
                    <div key={`p-${item.person_id}`} className="px-3 py-2 flex items-center justify-between gap-2">
                      <div>
                        <span className="font-semibold text-slate-800">{item.name}</span>
                        <span className="text-slate-400 ml-2">{item.program_name}</span>
                      </div>
                      <span className="px-2 py-0.5 rounded-full bg-blue-50 text-blue-700 font-semibold whitespace-nowrap">
                        Year {item.previous_year} → Year {item.new_year}
                      </span>
                    </div>
                  ))}
                  {(preview.to_complete || []).map((item) => (
                    <div key={`c-${item.person_id}`} className="px-3 py-2 flex items-center justify-between gap-2 bg-indigo-50/30">
                      <div>
                        <span className="font-semibold text-slate-800">{item.name}</span>
                        <span className="text-slate-400 ml-2">{item.program_name}</span>
                      </div>
                      <span className="px-2 py-0.5 rounded-full bg-indigo-100 text-indigo-800 font-semibold whitespace-nowrap">
                        Year {item.previous_year} → Alumni (Login Active)
                      </span>
                    </div>
                  ))}
                  {(preview.skipped || []).map((item) => (
                    <div key={`s-${item.person_id}`} className="px-3 py-2 flex items-center justify-between gap-2 bg-amber-50/40">
                      <div>
                        <span className="font-semibold text-slate-800">{item.name}</span>
                        {item.branch && <span className="text-slate-400 ml-2">{item.branch}</span>}
                      </div>
                      <span className="text-amber-800 font-medium">{item.reason}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* Promotion History & Rollback */}
          <div className="space-y-2.5">
            <div className="flex items-center gap-2 text-sm font-bold text-slate-800">
              <History size={16} className="text-slate-500" />
              <span>Promotion History & Rollback</span>
            </div>
            {batches.length === 0 ? (
              <div className="p-6 text-center bg-white border border-dashed border-slate-200 rounded-2xl text-xs text-slate-500">
                No tuition year promotions have been applied yet.
              </div>
            ) : (
              <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                {batches.map((batch) => {
                  const isApplied = String(batch.status || '').toLowerCase() === 'applied';
                  const canUndo = isApplied && Number(batch.id) === latestAppliedBatchId;
                  return (
                    <div
                      key={batch.id}
                      className="p-3 bg-white border border-slate-200 rounded-xl flex flex-wrap items-center justify-between gap-3 text-xs"
                    >
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2 flex-wrap">
                          <span className="font-bold text-slate-800">#{batch.id} · {batch.academic_cycle}</span>
                          <span className="px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 font-semibold">
                            {batch.program_filter}
                          </span>
                          <span
                            className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                              isApplied ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : 'bg-slate-100 text-slate-500 border border-slate-200'
                            }`}
                          >
                            {batch.status}
                          </span>
                        </div>
                        <div className="text-slate-500">
                          Promoted: <strong className="text-slate-700">{batch.promoted_count}</strong> · Completed: <strong className="text-slate-700">{batch.completed_count}</strong> · Skipped: <strong className="text-slate-700">{batch.skipped_count}</strong>
                          {batch.promoted_by ? ` · By ${batch.promoted_by}` : ''}
                        </div>
                        {batch.notes && <div className="text-[11px] text-slate-400 italic">{batch.notes}</div>}
                        {batch.reverted_by && (
                          <div className="text-[11px] text-slate-400">
                            Reverted by {batch.reverted_by}{batch.reverted_at ? ` at ${batch.reverted_at}` : ''}
                          </div>
                        )}
                      </div>
                      {canUndo && (
                        <button
                          type="button"
                          onClick={() => handleUndo(batch)}
                          disabled={undoingId === batch.id}
                          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 border border-rose-200 text-rose-700 font-bold disabled:opacity-50"
                        >
                          {undoingId === batch.id ? <Loader2 size={13} className="animate-spin" /> : <RotateCcw size={13} />}
                          <span>Undo / Rollback</span>
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
