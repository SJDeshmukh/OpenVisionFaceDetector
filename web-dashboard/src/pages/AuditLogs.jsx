import SearchableSelect from "../components/SearchableSelect";
import React, { useState, useEffect } from 'react';
import axios from 'axios';
import { Shield, Clock, Search, Filter, Download, Loader2 } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { API_URL } from '../config';
import { useRealtimeRefresh } from '../hooks/useRealtimeRefresh';

const AuditLogs = () => {
  const { user } = useAuth();
  const [logs, setLogs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [searchTerm, setSearchTerm] = useState('');
  const [actionFilter, setActionFilter] = useState('all');
  const [roleFilter, setRoleFilter] = useState('all');
  const [moduleFilter, setModuleFilter] = useState('all');
  const [statusFilter, setStatusFilter] = useState('all');
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [vendors, setVendors] = useState([]);
  const [vendorFilter, setVendorFilter] = useState('');
  const [exporting, setExporting] = useState(false);

  useRealtimeRefresh(() => fetchLogs(), []);

  useEffect(() => {
    if (user?.role === 'super_admin') {
      axios.get(`${API_URL}/admin/vendors`, {
        headers: { Authorization: `Bearer ${user?.token}` },
      }).then(res => {
        const list = res.data?.vendors || [];
        setVendors(list);
        if (list.length > 0) {
          setVendorFilter(prev => prev || String(list[0].id));
        } else {
          setLoading(false);
        }
      }).catch(() => setLoading(false));
    } else {
      fetchLogs();
    }
  }, [user?.role]);

  useEffect(() => {
    if (user?.role === 'super_admin' && vendorFilter) {
      fetchLogs(vendorFilter);
    }
  }, [user?.role, vendorFilter]);

  const fetchLogs = async (explicitVendorId = vendorFilter) => {
    if (user?.role === 'super_admin' && !explicitVendorId) {
      setLogs([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const endpoint = user?.role === 'super_admin' ? '/admin/audit-logs' : '/audit-logs';
      const response = await axios.get(`${API_URL}${endpoint}`, {
        headers: { Authorization: `Bearer ${user?.token}` },
        params: {
          limit: 500,
          ...(user?.role === 'super_admin' && explicitVendorId ? { vendor_id: explicitVendorId } : {}),
          ...(actionFilter !== 'all' ? { action: actionFilter } : {}),
          ...(roleFilter !== 'all' ? { role: roleFilter } : {}),
          ...(moduleFilter !== 'all' ? { module: moduleFilter } : {}),
          ...(statusFilter !== 'all' ? { status: statusFilter } : {}),
          ...(startDate ? { start_date: startDate } : {}),
          ...(endDate ? { end_date: endDate } : {}),
        },
      });
      setLogs(response.data.logs || []);
    } catch (error) {
      console.error("Error fetching audit logs:", error);
    } finally {
      setLoading(false);
    }
  };

  const filteredLogs = logs.filter(log => {
    const matchesSearch =
      (log.actor_username?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (log.action?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (log.target_vendor_id?.toString() || '').includes(searchTerm);

    const matchesAction = actionFilter === 'all' || log.action === actionFilter;

    return matchesSearch && matchesAction;
  });

  const uniqueActions = [...new Set(logs.map(log => log.action))];
  const uniqueRoles = [...new Set(logs.map(log => log.actor_role).filter(Boolean))];
  const uniqueModules = [...new Set(logs.map(log => log.module).filter(Boolean))];
  const exportCsv = async () => {
    if (user?.role === 'super_admin') return;
    setExporting(true);
    try {
      const response = await axios.get(`${API_URL}/audit-logs`, {
        responseType: 'blob',
        params: {
          format: 'csv', limit: 5000,
          ...(actionFilter !== 'all' ? { action: actionFilter } : {}),
          ...(roleFilter !== 'all' ? { role: roleFilter } : {}),
          ...(moduleFilter !== 'all' ? { module: moduleFilter } : {}),
          ...(statusFilter !== 'all' ? { status: statusFilter } : {}),
          ...(startDate ? { start_date: startDate } : {}),
          ...(endDate ? { end_date: endDate } : {}),
        },
      });
      const url = URL.createObjectURL(response.data);
      const link = document.createElement('a'); link.href = url; link.download = 'audit_logs.csv'; link.click();
      URL.revokeObjectURL(url);
    } finally { setExporting(false); }
  };
  const actionHeading = (log) => {
    if (log?.details && typeof log.details === 'object' && log.details.heading) return log.details.heading;
    return String(log?.action || 'Activity recorded').replaceAll('_', ' ').replace(/\b\w/g, letter => letter.toUpperCase());
  };
  const detailSummary = (details) => {
    if (!details) return 'No additional details';
    const parsed = typeof details === 'string' ? (() => { try { return JSON.parse(details); } catch { return { message: details }; } })() : details;
    return Object.entries(parsed)
      .filter(([key]) => !['heading', 'status'].includes(key))
      .map(([key, value]) => `${key.replaceAll('_', ' ')}: ${value}`)
      .join(' · ') || parsed.status || 'Completed';
  };
  const displayTimestamp = (value) => {
    const raw = String(value || '');
    const normalized = raw && !/[zZ]|[+-]\d\d:?\d\d$/.test(raw) ? `${raw.replace(' ', 'T')}Z` : raw;
    const parsed = new Date(normalized);
    return Number.isNaN(parsed.getTime()) ? raw || '—' : parsed.toLocaleString();
  };

  return (
    <div className="space-y-6 p-6">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-start">
        <div>
          <h1 className="text-2xl font-bold text-slate-800">Audit Logs</h1>
          <p className="text-slate-500">Vendor-specific rolling 10-day history of administrative creates, edits, transfers and deletions (older logs auto-prune daily).</p>
        </div>
        {user?.role !== 'super_admin' && <button type="button" onClick={exportCsv} disabled={exporting} className="flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 font-semibold text-slate-700 disabled:opacity-50">{exporting ? <Loader2 size={17} className="animate-spin" /> : <Download size={17} />}Export CSV</button>}
      </div>

      {/* Filters */}
      <div className="grid grid-cols-1 gap-3 rounded-xl border border-slate-200 bg-white p-4 shadow-sm md:grid-cols-2 xl:grid-cols-4">
        {user?.role === 'super_admin' && (
          <label className="text-xs font-semibold text-slate-600 xl:col-span-2">Organization / Vendor
            <SearchableSelect className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" value={vendorFilter} onChange={(e) => setVendorFilter(e.target.value)}>
              <option value="">Select vendor...</option>
              {vendors.map(v => <option key={v.id} value={String(v.id)}>{v.company_name || `Vendor #${v.id}`}</option>)}
            </SearchableSelect>
          </label>
        )}
        <label className="text-xs font-semibold text-slate-600 xl:col-span-2">Search activity<span className="relative mt-1 block">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 transform text-slate-400" size={20} />
          <input
            type="text"
            placeholder="Search actor, action, or vendor ID..."
            className="w-full rounded-lg border border-slate-200 py-2 pl-10 pr-4 font-normal focus:outline-none focus:ring-2 focus:ring-blue-500"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
          />
        </span></label>
        <label className="text-xs font-semibold text-slate-600">Action<SearchableSelect className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" value={actionFilter} onChange={(e) => setActionFilter(e.target.value)}><option value="all">All actions</option>{uniqueActions.map(action => <option key={action} value={action}>{actionHeading({ action })}</option>)}</SearchableSelect></label>
        <label className="text-xs font-semibold text-slate-600">Actor role<SearchableSelect className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" value={roleFilter} onChange={event => setRoleFilter(event.target.value)}><option value="all">All roles</option>{uniqueRoles.map(role => <option key={role} value={role}>{role.replaceAll('_', ' ')}</option>)}</SearchableSelect></label>
        <label className="text-xs font-semibold text-slate-600">Module<SearchableSelect className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" value={moduleFilter} onChange={event => setModuleFilter(event.target.value)}><option value="all">All modules</option>{uniqueModules.map(module => <option key={module} value={module}>{module.replaceAll('_', ' ')}</option>)}</SearchableSelect></label>
        <label className="text-xs font-semibold text-slate-600">Operation result<SearchableSelect className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" value={statusFilter} onChange={event => setStatusFilter(event.target.value)}><option value="all">Success and failed</option><option value="success">Successful</option><option value="failed">Failed</option></SearchableSelect></label>
        <label className="text-xs font-semibold text-slate-600">From date<input type="date" value={startDate} onChange={event => setStartDate(event.target.value)} className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" /></label>
        <label className="text-xs font-semibold text-slate-600">To date<input type="date" min={startDate || undefined} value={endDate} onChange={event => setEndDate(event.target.value)} className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 font-normal" /></label>
        <button type="button" onClick={() => fetchLogs()} className="flex items-center justify-center gap-2 rounded-lg bg-violet-600 px-4 py-2 font-semibold text-white"><Filter size={17} />Apply Filters</button>
      </div>

      <div className="bg-white border border-slate-200 rounded-xl shadow-sm overflow-hidden">
        <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="bg-slate-50 border-b border-slate-200">
              <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Timestamp</th>
              <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Actor</th>
              <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Action</th>
              <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Module / Result</th>
              <th className="px-6 py-4 text-xs font-semibold text-slate-500 uppercase tracking-wider">Details</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {loading ? (
                <tr><td colSpan="5" className="text-center py-8">Loading logs...</td></tr>
            ) : filteredLogs.length === 0 ? (
                <tr><td colSpan="5" className="text-center py-8 text-slate-500">No logs found matching your criteria.</td></tr>
            ) : (
                filteredLogs.map((log) => (
                <tr key={log.id} className="hover:bg-slate-50 transition-colors">
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-600 font-mono">
                    <div className="flex items-center">
                        <Clock size={14} className="mr-2 text-slate-400" />
                        {displayTimestamp(log.timestamp)}
                    </div>
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm font-medium text-slate-900">
                    <div className="flex items-center">
                        <Shield size={14} className="mr-2 text-blue-500" />
                        {log.actor_username}
                    </div>
                    </td>
                    <td className="px-6 py-4 text-sm text-slate-700 font-semibold">
                    {actionHeading(log)}
                    </td>
                    <td className="px-6 py-4 whitespace-nowrap text-sm text-slate-500"><div className="capitalize">{log.module || 'system'}</div><span className={`mt-1 inline-flex rounded-full px-2 py-0.5 text-xs font-semibold ${log.status === 'failed' ? 'bg-rose-50 text-rose-700' : 'bg-emerald-50 text-emerald-700'}`}>{log.status || 'success'}</span></td>
                    <td className="max-w-xl px-6 py-4 text-xs text-slate-500">
                      <details><summary className="cursor-pointer font-medium text-slate-700">{detailSummary(log.details)}</summary><div className="mt-3 space-y-2 rounded-lg bg-slate-50 p-3"><div><span className="font-semibold">Before:</span><pre className="mt-1 whitespace-pre-wrap font-mono">{JSON.stringify(log.before_values, null, 2) || '—'}</pre></div><div><span className="font-semibold">After:</span><pre className="mt-1 whitespace-pre-wrap font-mono">{JSON.stringify(log.after_values, null, 2) || '—'}</pre></div><div className="break-all font-mono text-[10px] text-slate-400">Event hash: {log.event_hash || 'Legacy event (not hashed)'}</div></div></details>
                    </td>
                </tr>
                ))
            )}
          </tbody>
        </table>
        </div>
      </div>
    </div>
  );
};

export default AuditLogs;
