import { useCallback, useState, useEffect } from 'react';
import { Shield, CheckCircle, XCircle, Clock, Search, RefreshCw, Check } from 'lucide-react';
import { API_URL } from '../config';
import axios from 'axios';
import { confirmDialog, showAlert } from '../lib/dialogService';
import { useRealtimeRefresh } from '../hooks/useRealtimeRefresh';

const FaceResetRequests = () => {
    const [requests, setRequests] = useState([]);
    const [loading, setLoading] = useState(true);
    const [searchTerm, setSearchTerm] = useState('');
    const [processingId, setProcessingId] = useState(null);

    const fetchRequests = useCallback(async () => {
        setLoading(true);
        try {
            const response = await axios.get(`${API_URL}/admin/face-reset-requests`);
            if (response.data.status === 'success') {
                setRequests(response.data.requests);
            }
        } catch (error) {
            console.error('Error fetching requests:', error);
        } finally {
            setLoading(false);
        }
    }, []);

    useRealtimeRefresh(fetchRequests, ['face-reset', 'faces']);

    useEffect(() => {
        fetchRequests();
    }, [fetchRequests]);

    const handleAction = async (requestId, action) => {
        const approving = action === 'approved';
        const actionLabel = approving ? 'Approve' : 'Reject';
        if (!(await confirmDialog(
            approving
                ? 'This permanently removes the current parent face. The parent must complete a new live registration before reviewing leave requests.'
                : 'The current registered parent face will remain active.',
            { title: `${actionLabel} face reset?`, confirmLabel: actionLabel, tone: approving ? 'danger' : 'info' }
        ))) return;

        setProcessingId(requestId);
        try {
            const response = await axios.post(`${API_URL}/admin/handle-face-reset`, {
                request_id: requestId,
                action: action
            });

            if (response.data.status === 'success') {
                await showAlert(response.data.message, { title: approving ? 'Face reset approved' : 'Request rejected', tone: 'success' });
                await fetchRequests();
            }
        } catch (error) {
            await showAlert(error.response?.data?.error || 'Unable to process this request. Please try again.', { title: 'Request not processed', tone: 'error' });
        } finally {
            setProcessingId(null);
        }
    };

    const filteredRequests = requests.filter(req => 
        req.parent_username?.toLowerCase().includes(searchTerm.toLowerCase()) ||
        req.student_number?.toLowerCase().includes(searchTerm.toLowerCase()) ||
        req.reason?.toLowerCase().includes(searchTerm.toLowerCase())
    );

    return (
        <div className="app-content min-h-screen bg-[var(--bg-body)] p-4 text-[var(--text-main)] lg:p-8">
            <div className="max-w-7xl mx-auto">
                <div className="flex flex-col md:flex-row md:items-center justify-between gap-4 mb-8">
                    <div>
                        <h1 className="text-2xl font-bold text-[var(--text-primary)]">Face Reset Requests</h1>
                        <p className="text-[var(--text-secondary)]">Review parent requests to replace their registered face</p>
                    </div>
                    <button 
                        onClick={fetchRequests}
                        className="flex items-center rounded-lg border border-[var(--border-card)] bg-[var(--bg-card)] px-4 py-2 text-[var(--text-secondary)] shadow-sm transition-colors hover:bg-[var(--bg-input)]"
                    >
                        <RefreshCw size={18} className={`mr-2 ${loading ? 'animate-spin' : ''}`} />
                        Refresh
                    </button>
                </div>

                <div className="overflow-hidden rounded-xl border border-[var(--border-card)] bg-[var(--bg-card)] shadow-[var(--shadow-card)]">
                    <div className="border-b border-[var(--border-card)] bg-[var(--bg-input)] p-4">
                        <div className="relative max-w-md">
                            <Search className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" size={18} />
                            <input
                                type="text"
                                placeholder="Search by username, student ID or reason..."
                                className="w-full rounded-lg border border-[var(--border-input)] bg-[var(--bg-card)] py-2 pl-10 pr-4 text-sm text-[var(--text-primary)] transition-all focus:border-violet-500 focus:outline-none focus:ring-2 focus:ring-violet-500/20"
                                value={searchTerm}
                                onChange={(e) => setSearchTerm(e.target.value)}
                            />
                        </div>
                    </div>

                    <div className="overflow-x-auto">
                        <table className="w-full text-left">
                            <thead className="bg-[var(--bg-input)] text-xs font-semibold uppercase text-[var(--text-tertiary)]">
                                <tr>
                                    <th className="px-6 py-4">Parent / Username</th>
                                    <th className="px-6 py-4">Student ID</th>
                                    <th className="px-6 py-4">Reason</th>
                                    <th className="px-6 py-4">Requested On</th>
                                    <th className="px-6 py-4 text-right">Actions</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-[var(--border-card)]">
                                {loading && requests.length === 0 ? (
                                    <tr>
                                        <td colSpan="5" className="px-6 py-12 text-center text-[var(--text-tertiary)]">
                                            <RefreshCw className="animate-spin mx-auto mb-2" size={24} />
                                            Loading requests...
                                        </td>
                                    </tr>
                                ) : filteredRequests.length === 0 ? (
                                    <tr>
                                        <td colSpan="5" className="px-6 py-12 text-center text-[var(--text-tertiary)]">
                                            {searchTerm ? 'No requests match your search' : 'No pending face reset requests'}
                                        </td>
                                    </tr>
                                ) : (
                                    filteredRequests.map((req) => (
                                        <tr key={req.id} className="transition-colors hover:bg-[var(--bg-input)]">
                                            <td className="px-6 py-4">
                                                <div className="flex items-center">
                                                    <div className="mr-3 flex h-8 w-8 items-center justify-center rounded-full bg-violet-500/10 text-xs font-bold text-violet-500">
                                                        {req.parent_username?.charAt(0).toUpperCase()}
                                                    </div>
                                                    <div><span className="font-medium text-[var(--text-primary)]">{req.parent_username}</span>{req.student_name && <p className="mt-0.5 text-xs text-[var(--text-tertiary)]">Parent of {req.student_name}</p>}</div>
                                                </div>
                                            </td>
                                            <td className="px-6 py-4 font-mono text-sm text-[var(--text-secondary)]">{req.student_number}</td>
                                            <td className="max-w-xs truncate px-6 py-4 text-sm text-[var(--text-secondary)]">{req.reason || 'No reason provided'}</td>
                                            <td className="text-nowrap px-6 py-4 text-xs text-[var(--text-tertiary)]">
                                                {new Date(req.created_at).toLocaleString()}
                                            </td>
                                            <td className="px-6 py-4 text-right">
                                                <div className="flex justify-end space-x-2">
                                                    <button
                                                        onClick={() => handleAction(req.id, 'approved')}
                                                        disabled={processingId === req.id}
                                                        className="p-2 text-green-600 hover:bg-green-50 rounded-lg transition-colors disabled:opacity-50"
                                                        title="Approve and reset face"
                                                        aria-label="Approve and reset face"
                                                    >
                                                        <Check size={20} />
                                                    </button>
                                                    <button
                                                        onClick={() => handleAction(req.id, 'rejected')}
                                                        disabled={processingId === req.id}
                                                        className="p-2 text-red-600 hover:bg-red-50 rounded-lg transition-colors disabled:opacity-50"
                                                        title="Reject face reset request"
                                                        aria-label="Reject face reset request"
                                                    >
                                                        <XCircle size={20} />
                                                    </button>
                                                </div>
                                            </td>
                                        </tr>
                                    ))
                                )}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div className="mt-8 rounded-xl border border-violet-500/20 bg-violet-500/10 p-6">
                    <div className="flex items-start">
                        <Shield className="text-blue-600 mt-1 mr-4" size={24} />
                        <div>
                            <h3 className="mb-1 text-lg font-bold text-[var(--text-primary)]">Security note</h3>
                            <p className="text-sm text-[var(--text-secondary)]">
                                Approving a request permanently removes the parent's current face data.
                                The parent must then complete a new live face registration in the Parent Portal before approving or rejecting leave requests.
                                Approve only after confirming that the request is legitimate.
                            </p>
                        </div>
                    </div>
                </div>
            </div>
        </div>
    );
};

export default FaceResetRequests;
