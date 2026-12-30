import React, { useCallback, useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import { API_URL } from '../config';
import { confirmDialog } from '../lib/dialogService';

const emptyForm = { id: null, name: '', email: '', role: '', pin: '', department: '' };

export default function LeaveStaffSetup({ workflow, isHostel }) {
  const [staff, setStaff] = useState([]);
  const [branches, setBranches] = useState([]);
  const [form, setForm] = useState(emptyForm);
  const [newBranch, setNewBranch] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const roles = useMemo(() => (workflow?.stages || []).filter((stage, index, stages) =>
    stage.actor_type === 'staff' && stages.findIndex(item => item.actor_type === 'staff' && item.role_key === stage.role_key) === index
  ), [workflow]);
  const selectedRole = roles.find(stage => stage.role_key === form.role);
  const requiresBranch = !!selectedRole && Boolean(selectedRole.department_scoped);

  const load = useCallback(async () => {
    setError('');
    try {
      const [staffResponse, deptResponse, branchResponse] = await Promise.allSettled([
        axios.get(`${API_URL}/leave/admin/staff`),
        axios.get(`${API_URL}/leave/admin/departments`),
        isHostel ? axios.get(`${API_URL}/hostel-management/configured-branches`) : Promise.resolve(null),
      ]);
      if (staffResponse.status !== 'fulfilled') throw staffResponse.reason;
      if (deptResponse.status !== 'fulfilled' || branchResponse.status !== 'fulfilled') {
        throw new Error('Could not load the branch list. Please refresh before assigning a branch.');
      }
      setStaff(staffResponse.value.data.staff || []);
      const names = (isHostel
        ? (branchResponse.value?.data?.branches || []).filter(branch => branch.is_active).map(branch => branch.name)
        : (deptResponse.value.data.departments || [])
      ).filter(Boolean);
      setBranches([...new Map(names.map(name => [name.trim().toLowerCase(), name.trim()])).values()].sort());
    } catch (err) {
      setError(err.response?.data?.error || err.message || 'Could not load staff setup.');
    }
  }, [isHostel]);

  useEffect(() => { load(); }, [load]);

  const save = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      const data = { ...form, department: requiresBranch ? form.department : '' };
      if (form.id && !data.pin) delete data.pin;
      if (form.id) await axios.put(`${API_URL}/leave/admin/staff`, data);
      else await axios.post(`${API_URL}/leave/admin/staff`, data);
      setForm(emptyForm);
      await load();
    } catch (err) {
      setError(err.response?.data?.error || 'Could not save the staff member.');
    } finally {
      setBusy(false);
    }
  };

  const remove = async (member) => {
    if (!(await confirmDialog(`Remove ${member.name} as a leave approver?`, { title: 'Remove approver?', confirmLabel: 'Remove', tone: 'danger' }))) return;
    setBusy(true);
    try {
      await axios.delete(`${API_URL}/leave/admin/staff`, { params: { id: member.id } });
      if (form.id === member.id) setForm(emptyForm);
      await load();
    } catch (err) {
      setError(err.response?.data?.error || 'Could not remove the staff member.');
    } finally {
      setBusy(false);
    }
  };

  const addBranch = async () => {
    const name = newBranch.trim();
    if (!name) return;
    setBusy(true);
    setError('');
    try {
      await axios.post(`${API_URL}/leave/admin/departments`, { name });
      setForm(previous => ({ ...previous, department: name }));
      setNewBranch('');
      await load();
    } catch (err) {
      setError(err.response?.data?.error || 'Could not add the branch.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="border-t border-slate-200 pt-6 space-y-4">
      <div><h3 className="font-bold text-slate-900">Leave approvers</h3>
        <p className="text-sm text-slate-500">Register the approvers defined in your workflow. A branch-scoped approver receives requests for the matching student branch.</p>
      </div>
      {error && <p role="alert" className="rounded-lg bg-red-50 p-3 text-sm text-red-700">{error}</p>}
      <form onSubmit={save} className="grid grid-cols-1 md:grid-cols-2 gap-3 rounded-xl bg-slate-50 p-4">
        <label className="text-sm">Name <input required value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 p-2" /></label>
        <label className="text-sm">Email (optional) <input type="email" value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 p-2" /></label>
        <label className="text-sm">Workflow role <select required value={form.role} onChange={e => setForm({ ...form, role: e.target.value, department: '' })} className="mt-1 w-full rounded-lg border border-slate-300 p-2"><option value="">Select role</option>{roles.map(role => <option key={role.role_key} value={role.role_key}>{role.display_name}</option>)}</select></label>
        <label className="text-sm">{form.id ? 'New PIN (leave blank to keep current)' : 'Four-digit PIN'} <input required={!form.id} type="password" inputMode="numeric" pattern="[0-9]{4}" maxLength={4} value={form.pin} onChange={e => setForm({ ...form, pin: e.target.value.replace(/\D/g, '') })} className="mt-1 w-full rounded-lg border border-slate-300 p-2" /></label>
        {requiresBranch && <div className="text-sm"><label>Branch / department <select required value={form.department} onChange={e => setForm({ ...form, department: e.target.value })} className="mt-1 w-full rounded-lg border border-slate-300 p-2"><option value="">Select branch</option>{form.department && !branches.includes(form.department) && <option value={form.department}>{form.department} (existing)</option>}{branches.map(branch => <option key={branch} value={branch}>{branch}</option>)}</select></label><span className="block text-xs text-slate-500 mt-1">{isHostel ? 'Configure branches in Residents before assigning approvers. Existing legacy assignments remain visible.' : 'Use the same department assigned to students.'}</span>{!isHostel && <div className="mt-2 flex gap-2"><input aria-label="New branch name" placeholder="Add an existing department" value={newBranch} onChange={e => setNewBranch(e.target.value)} className="min-w-0 flex-1 rounded-lg border border-slate-300 p-2" /><button type="button" disabled={busy || !newBranch.trim()} onClick={addBranch} className="rounded-lg border border-slate-300 px-3 disabled:opacity-50">Add</button></div>}</div>}
        <div className="flex items-end gap-2"><button disabled={busy || !roles.length} className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-bold text-white disabled:opacity-50">{form.id ? 'Save changes' : 'Add approver'}</button>{form.id && <button type="button" onClick={() => setForm(emptyForm)} className="rounded-lg border px-4 py-2 text-sm">Cancel</button>}</div>
      </form>
      {!roles.length && <p className="text-sm text-amber-700">Save a workflow with a staff stage before adding approvers.</p>}
      <div className="divide-y divide-slate-100">{staff.map(member => <div key={member.id} className="flex flex-wrap items-center justify-between gap-2 py-3"><div><p className="font-medium text-slate-800">{member.name}</p><p className="text-xs text-slate-500">{member.role}{member.department ? ` · ${member.department}` : ''}{member.email ? ` · ${member.email}` : ''}</p></div><div className="flex gap-3 text-sm"><button type="button" onClick={() => setForm({ id: member.id, name: member.name || '', email: member.email || '', role: member.role || '', pin: '', department: member.department || '' })} className="text-blue-700">Edit</button><button type="button" disabled={busy} onClick={() => remove(member)} className="text-red-700">Remove</button></div></div>)}</div>
      {!staff.length && <p className="text-sm text-slate-500">No leave approvers configured yet.</p>}
    </section>
  );
}
