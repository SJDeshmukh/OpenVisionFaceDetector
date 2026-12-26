import { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import {
  AlertTriangle, ArrowRight, CheckCircle2, Edit2, GitBranch,
  GraduationCap, History, Loader2, Plus, RefreshCw, RotateCcw, Trash2, Users, X,
} from 'lucide-react';
import { API_URL } from '../config';
import { confirmDialog } from '../lib/dialogService';
import SearchableSelect from './SearchableSelect';

const apiErr = (err) => err?.response?.data?.error || err?.message || 'Request failed';

const defaultAcademicCycle = () => {
  const year = new Date().getFullYear();
  return `${year}-${year + 1}`;
};

export default function HostelBranchPromotionPanel({ onChanged, showToast }) {
  const [subTab, setSubTab] = useState('branches'); // 'branches' | 'promotion'
  const [branches, setBranches] = useState([]);
  const [batches, setBatches] = useState([]);
  const [loading, setLoading] = useState(true);
  const [savingBranch, setSavingBranch] = useState(false);
  const [editingBranchId, setEditingBranchId] = useState(null);
  const [branchForm, setBranchForm] = useState({ name: '', code: '', duration_years: 4 });

  const [promoForm, setPromoForm] = useState({
    academic_cycle: defaultAcademicCycle(),
    branch: 'ALL',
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
      const [bRes, hRes] = await Promise.all([
        axios.get(`${API_URL}/hostel-management/configured-branches`),
        axios.get(`${API_URL}/hostel-management/promotions/history`),
      ]);
      setBranches(bRes.data?.branches || []);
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

  const resetBranchForm = () => {
    setEditingBranchId(null);
    setBranchForm({ name: '', code: '', duration_years: 4 });
  };

  const handleSaveBranch = async (e) => {
    e.preventDefault();
    if (!branchForm.name.trim()) {
      setInlineError('Branch name is required');
      return;
    }
    setSavingBranch(true);
    setInlineError('');
    try {
      const payload = {
        name: branchForm.name.trim(),
        code: branchForm.code.trim(),
        duration_years: Number(branchForm.duration_years) || 4,
      };
      if (editingBranchId) {
        const res = await axios.put(`${API_URL}/hostel-management/configured-branches/${editingBranchId}`, payload);
        setBranches(res.data?.branches || []);
        notify(`Updated branch "${payload.name}"`);
      } else {
        const res = await axios.post(`${API_URL}/hostel-management/configured-branches`, payload);
        setBranches(res.data?.branches || []);
        notify(`Added branch "${payload.name}"`);
      }
      resetBranchForm();
      setPreview(null);
      onChanged?.();
    } catch (err) {
      setInlineError(apiErr(err));
      notify(apiErr(err), 'error');
    } finally {
      setSavingBranch(false);
    }
  };

  const handleDeleteBranch = async (branch) => {
    const ok = await confirmDialog({
      title: `Delete "${branch.name}"?`,
      message: 'Branches with registered residents cannot be deleted. Move or delete those residents first.',
      confirmText: 'Delete Branch',
      variant: 'danger',
    });
    if (!ok) return;
    setInlineError('');
    try {
      const res = await axios.delete(`${API_URL}/hostel-management/configured-branches/${branch.id}`);
      setBranches(res.data?.branches || []);
      if (editingBranchId === branch.id) resetBranchForm();
      setPreview(null);
      notify(`Deleted branch "${branch.name}"`);
      onChanged?.();
    } catch (err) {
      setInlineError(apiErr(err));
      notify(apiErr(err), 'error');
    }
  };

  const handlePreview = async (e) => {
    if (e) e.preventDefault();
    if (!promoForm.academic_cycle.trim()) {
      setInlineError('Academic cycle is required (e.g. 2026-2027)');
      return;
    }
    setPreviewing(true);
    setInlineError('');
    try {
      const res = await axios.post(`${API_URL}/hostel-management/promotions/preview`, {
        academic_cycle: promoForm.academic_cycle.trim(),
        branch: promoForm.branch || 'ALL',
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

  const handleExecutePromotion = async () => {
    if (!preview || preview.already_promoted) return;
    const totalAffected = (preview.promoted_count || 0) + (preview.completed_count || 0);
    if (totalAffected === 0) return;
    const scopeLabel = promoForm.branch === 'ALL' ? 'all configured branches' : promoForm.branch;
    const ok = await confirmDialog({
      title: `Apply Promotion for ${preview.academic_cycle}?`,
      message: `This will promote ${preview.promoted_count} student(s) and mark ${preview.completed_count} final-year student(s) as Alumni/Completed (login kept active, year cleared) across ${scopeLabel}. You can undo the latest batch afterwards.`,
      confirmText: 'Confirm & Promote',
      variant: 'primary',
    });
    if (!ok) return;
    setExecuting(true);
    setInlineError('');
    try {
      const res = await axios.post(`${API_URL}/hostel-management/promotions/execute`, {
        academic_cycle: promoForm.academic_cycle.trim(),
        branch: promoForm.branch || 'ALL',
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

  const handleUndoBatch = async (batch) => {
    const ok = await confirmDialog({
      title: `Undo promotion batch #${batch.id}?`,
      message: `Restores previous academic year, status, and login settings for ${batch.promoted_count + batch.completed_count} student(s) from cycle "${batch.academic_cycle}" (${batch.branch_filter}).`,
      confirmText: 'Undo & Rollback',
      variant: 'danger',
    });
    if (!ok) return;
    setUndoingId(batch.id);
    setInlineError('');
    try {
      const res = await axios.post(`${API_URL}/hostel-management/promotions/${batch.id}/undo`);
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
      {/* Sub-navigation tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 pb-3">
        <div className="flex items-center gap-2 bg-slate-100 p-1 rounded-xl">
          <button
            type="button"
            onClick={() => { setSubTab('branches'); setInlineError(''); }}
            className={`flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-bold transition-all ${
              subTab === 'branches' ? 'bg-white text-blue-700 shadow-sm' : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            <GitBranch size={14} /> Branches & Duration ({branches.length})
          </button>
          <button
            type="button"
            onClick={() => { setSubTab('promotion'); setInlineError(''); }}
            className={`flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-bold transition-all ${
              subTab === 'promotion' ? 'bg-white text-indigo-700 shadow-sm' : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            <GraduationCap size={14} /> Automatic Year Promotion
          </button>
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

      {loading && branches.length === 0 ? (
        <div className="py-12 flex flex-col items-center justify-center text-slate-400 text-sm gap-2">
          <Loader2 size={24} className="animate-spin text-blue-600" />
          <span>Loading branch configuration...</span>
        </div>
      ) : subTab === 'branches' ? (
        <div className="space-y-5">
          {/* Add / Edit Branch Form */}
          <form onSubmit={handleSaveBranch} className="p-4 bg-slate-50 border border-slate-200 rounded-2xl space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-bold text-slate-800">
                {editingBranchId ? 'Edit Branch Configuration' : 'Add Hostel Branch'}
              </h3>
              {editingBranchId && (
                <button
                  type="button"
                  onClick={resetBranchForm}
                  className="text-xs font-semibold text-slate-500 hover:text-slate-800 underline"
                >
                  Cancel edit
                </button>
              )}
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-12 gap-3 items-end">
              <div className="sm:col-span-5">
                <label className="block text-[11px] font-bold text-slate-600 uppercase tracking-wide mb-1">
                  Branch Name *
                </label>
                <input
                  type="text"
                  required
                  value={branchForm.name}
                  onChange={(e) => setBranchForm((p) => ({ ...p, name: e.target.value }))}
                  placeholder="e.g. Computer Engineering"
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                />
              </div>
              <div className="sm:col-span-3">
                <label className="block text-[11px] font-bold text-slate-600 uppercase tracking-wide mb-1">
                  Code (Optional)
                </label>
                <input
                  type="text"
                  value={branchForm.code}
                  onChange={(e) => setBranchForm((p) => ({ ...p, code: e.target.value }))}
                  placeholder="e.g. CSE"
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                />
              </div>
              <div className="sm:col-span-2">
                <label className="block text-[11px] font-bold text-slate-600 uppercase tracking-wide mb-1">
                  Max Years *
                </label>
                <input
                  type="number"
                  min={1}
                  max={10}
                  required
                  value={branchForm.duration_years}
                  onChange={(e) => setBranchForm((p) => ({ ...p, duration_years: e.target.value }))}
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-blue-500/20 focus:border-blue-500"
                />
              </div>
              <div className="sm:col-span-2">
                <button
                  type="submit"
                  disabled={savingBranch}
                  className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-sm font-bold shadow-sm disabled:opacity-60"
                >
                  {savingBranch ? <Loader2 size={15} className="animate-spin" /> : editingBranchId ? <CheckCircle2 size={15} /> : <Plus size={15} />}
                  <span>{editingBranchId ? 'Save' : 'Add'}</span>
                </button>
              </div>
            </div>
            <p className="text-[11px] text-slate-500">
              Configured branches power the Bulk Import selector, resident filters, and automatic year promotion. Final-year students graduate cleanly to Alumni status (login kept active, year cleared).
            </p>
          </form>

          {/* Configured Branches List */}
          {branches.length === 0 ? (
            <div className="p-10 text-center bg-white border border-dashed border-slate-300 rounded-2xl text-slate-500 text-sm">
              No hostel branches configured yet. Add your first branch above (e.g. Computer Engineering — 4 years).
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {branches.map((branch) => {
                const years = Array.isArray(branch.years) && branch.years.length > 0
                  ? branch.years
                  : Array.from({ length: Number(branch.duration_years) || 4 }, (_, i) => i + 1);
                return (
                  <div
                    key={branch.id}
                    className="p-4 bg-white border border-slate-200 rounded-2xl shadow-sm hover:border-blue-300 transition-colors flex flex-col gap-3"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="flex items-center gap-2 flex-wrap">
                          <h4 className="font-bold text-slate-800 text-sm">{branch.name}</h4>
                          {branch.code && (
                            <span className="px-2 py-0.5 text-[10px] font-bold bg-slate-100 text-slate-600 rounded-md uppercase">
                              {branch.code}
                            </span>
                          )}
                        </div>
                        <p className="text-xs text-slate-500 mt-0.5">
                          Duration: <strong className="text-slate-700">{branch.duration_years} {Number(branch.duration_years) === 1 ? 'Year' : 'Years'}</strong>
                        </p>
                      </div>
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          onClick={() => {
                            setEditingBranchId(branch.id);
                            setBranchForm({
                              name: branch.name || '',
                              code: branch.code || '',
                              duration_years: branch.duration_years || 4,
                            });
                          }}
                          className="p-1.5 rounded-lg text-slate-500 hover:text-blue-700 hover:bg-blue-50"
                          title="Edit branch"
                        >
                          <Edit2 size={14} />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDeleteBranch(branch)}
                          className="p-1.5 rounded-lg text-slate-500 hover:text-rose-700 hover:bg-rose-50"
                          title="Delete branch"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 font-semibold">
                        <Users size={11} /> {branch.active_students || 0} Active
                      </span>
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200 font-semibold">
                        <GraduationCap size={11} /> {branch.graduated_students || 0} Alumni
                      </span>
                    </div>

                    <div className="flex flex-wrap gap-1.5 pt-2 border-t border-slate-100">
                      {years.map((yr) => (
                        <span
                          key={yr}
                          className="px-2 py-0.5 rounded-lg bg-slate-50 border border-slate-200 text-[11px] font-medium text-slate-600"
                        >
                          Year {yr}: <strong className="text-slate-800">{branch.year_counts?.[String(yr)] || 0}</strong>
                        </span>
                      ))}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-5">
          {/* Promotion Controls */}
          <form onSubmit={handlePreview} className="p-4 bg-slate-50 border border-slate-200 rounded-2xl space-y-3">
            <div>
              <h3 className="text-sm font-bold text-slate-800">Dry-Run & Automatic Year Promotion</h3>
              <p className="text-xs text-slate-500 mt-0.5">
                Preview every promotion before applying. Active students increment by one year; final-year students move to <strong className="text-slate-700">Alumni/Completed</strong> with their academic year cleared and login kept active.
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
                  Branch Scope
                </label>
                <SearchableSelect
                  value={promoForm.branch}
                  onChange={(e) => {
                    setPromoForm((p) => ({ ...p, branch: e.target.value }));
                    setPreview(null);
                  }}
                  className="w-full px-3 py-2 text-sm bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
                >
                  <option value="ALL">All Configured Branches</option>
                  {branches.map((b) => (
                    <option key={b.id} value={b.name}>
                      {b.name} ({b.duration_years} yrs)
                    </option>
                  ))}
                </SearchableSelect>
              </div>
              <div className="sm:col-span-4">
                <button
                  type="submit"
                  disabled={previewing}
                  className="w-full inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-bold shadow-sm disabled:opacity-60"
                >
                  {previewing ? <Loader2 size={15} className="animate-spin" /> : <ArrowRight size={15} />}
                  <span>Preview Promotion</span>
                </button>
              </div>
            </div>
            <div>
              <input
                type="text"
                value={promoForm.notes}
                onChange={(e) => setPromoForm((p) => ({ ...p, notes: e.target.value }))}
                placeholder="Optional audit note (e.g. Annual end-of-semester rollover)"
                className="w-full px-3 py-1.5 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-500"
              />
            </div>
          </form>

          {/* Dry-Run Preview Results */}
          {preview && (
            <div className="p-4 bg-white border border-indigo-200 rounded-2xl shadow-sm space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h4 className="text-sm font-bold text-slate-800">
                    Dry-Run Preview · {preview.academic_cycle} ({preview.branch_filter})
                  </h4>
                  <p className="text-xs text-slate-500">No changes have been saved yet.</p>
                </div>
                <button
                  type="button"
                  onClick={handleExecutePromotion}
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
                    Duplicate-promotion safeguard: promotion for <strong>{preview.academic_cycle}</strong> ({preview.branch_filter}) has already been applied. Undo the active batch below if you need to re-run it.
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
                  <div className="text-[11px] text-indigo-700">Year set to NULL · login stays active</div>
                </div>
                <div className="p-3 rounded-xl bg-amber-50 border border-amber-200">
                  <div className="text-[11px] font-bold uppercase text-amber-700">Skipped</div>
                  <div className="text-2xl font-extrabold text-amber-900 mt-0.5">{preview.skipped_count || 0}</div>
                  <div className="text-[11px] text-amber-700">Missing branch/year or unconfigured</div>
                </div>
              </div>

              {Array.isArray(preview.transitions) && preview.transitions.length > 0 && (
                <div className="space-y-1.5">
                  <div className="text-[11px] font-bold uppercase tracking-wide text-slate-500">Transition Summary</div>
                  <div className="flex flex-wrap gap-2">
                    {preview.transitions.map((t) => (
                      <span
                        key={t.label}
                        className="px-2.5 py-1 rounded-lg bg-slate-100 border border-slate-200 text-xs font-semibold text-slate-700"
                      >
                        {t.label}: <span className="text-slate-900">{t.count}</span>
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {(preview.to_promote?.length > 0 || preview.to_complete?.length > 0 || preview.skipped?.length > 0) && (
                <div className="max-h-56 overflow-y-auto border border-slate-200 rounded-xl divide-y divide-slate-100 text-xs">
                  {(preview.to_promote || []).map((item) => (
                    <div key={`p-${item.person_id}`} className="px-3 py-2 flex items-center justify-between gap-2">
                      <div>
                        <span className="font-semibold text-slate-800">{item.name}</span>
                        <span className="text-slate-400 ml-2">{item.branch}</span>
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
                        <span className="text-slate-400 ml-2">{item.branch}</span>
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
                No year promotions have been executed yet.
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
                            {batch.branch_filter}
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
                          onClick={() => handleUndoBatch(batch)}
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
        </div>
      )}
    </div>
  );
}
