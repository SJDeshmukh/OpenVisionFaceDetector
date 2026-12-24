import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { BellRing, CheckCircle2, MessageCircle, Save, Settings, ShieldCheck } from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';

const TEMPLATE_FIELDS = [
  '{student_name}', '{status}', '{subject}', '{lecture_date}', '{lecture_time}',
  '{class_name}', '{faculty_name}', '{college_name}',
];

const exampleValues = {
  student_name: 'Aarav Sharma',
  status: 'Absent',
  subject: 'Data Structures',
  lecture_date: '21 Dec 2026',
  lecture_time: '10:30 AM',
  class_name: 'CSE · Year 2 · A',
  faculty_name: 'Prof. Manisha Patil',
  college_name: 'Your Institution',
};

const Toggle = ({ checked, onChange, disabled = false }) => (
  <button
    type="button"
    role="switch"
    aria-checked={checked}
    disabled={disabled}
    onClick={() => onChange(!checked)}
    className={`relative h-7 w-12 rounded-full transition ${checked ? 'bg-violet-600' : 'bg-slate-300'} disabled:cursor-not-allowed disabled:opacity-60`}
  >
    <span className={`absolute top-1 h-5 w-5 rounded-full bg-white shadow transition ${checked ? 'left-6' : 'left-1'}`} />
  </button>
);

const LectureParentNotifications = () => {
  const { user } = useAuth();
  const [settings, setSettings] = useState({
    enabled: false,
    statuses: ['present', 'absent'],
    template: '',
    gateway_status: 'disconnected',
    gateway_phone: '',
  });
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState('');
  const auth = user?.token ? { headers: { Authorization: `Bearer ${user.token}` } } : {};

  const load = async () => {
    setLoading(true);
    setMessage('');
    try {
      const response = await axios.get(`${API_URL}/whatsapp/lecture-settings`, auth);
      setSettings(response.data?.settings || settings);
    } catch (error) {
      setMessage(error.response?.data?.error || 'Unable to load parent notification settings.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, [user?.token]); // eslint-disable-line react-hooks/exhaustive-deps

  const setStatus = (status, enabled) => {
    setSettings((current) => ({
      ...current,
      statuses: enabled
        ? [...new Set([...(current.statuses || []), status])]
        : (current.statuses || []).filter((value) => value !== status),
    }));
  };

  const insertField = (field) => {
    setSettings((current) => ({ ...current, template: `${current.template || ''}${field}` }));
  };

  const preview = useMemo(() => {
    let value = settings.template || '';
    Object.entries(exampleValues).forEach(([key, replacement]) => {
      value = value.split(`{${key}}`).join(replacement);
    });
    return value;
  }, [settings.template]);

  const save = async () => {
    if (settings.enabled && !(settings.statuses || []).length) {
      setMessage('Select Present, Absent, or both before enabling notifications.');
      return;
    }
    setSaving(true);
    setMessage('');
    try {
      const response = await axios.post(`${API_URL}/whatsapp/lecture-settings`, {
        enabled: settings.enabled,
        statuses: settings.statuses,
        template: settings.template,
      }, auth);
      setSettings(response.data?.settings || settings);
      setMessage('Academic attendance WhatsApp settings saved successfully.');
    } catch (error) {
      setMessage(error.response?.data?.error || 'Unable to save notification settings.');
    } finally {
      setSaving(false);
    }
  };

  if (loading) return <div className="p-8 text-sm text-slate-500">Loading parent notification settings…</div>;

  const connected = settings.gateway_status === 'connected';
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6 lg:p-8">
      <div>
        <h1 className="text-2xl font-bold text-slate-900">Parent WhatsApp Notifications</h1>
        <p className="mt-1 text-sm text-slate-500">Configure one institution-wide message policy for class, practical and examination attendance marked through Bulk Attendance.</p>
      </div>

      {message && <div className="rounded-xl border border-violet-200 bg-violet-50 px-4 py-3 text-sm text-violet-800">{message}</div>}

      <section className="rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 p-5">
          <div className="flex items-start gap-3">
            <div className="rounded-xl bg-violet-100 p-2.5 text-violet-700"><BellRing size={20} /></div>
            <div>
              <h2 className="font-semibold text-slate-900">Academic attendance alerts</h2>
              <p className="mt-1 text-sm text-slate-500">This master switch applies to every branch, year, subject and faculty member.</p>
            </div>
          </div>
          <Toggle checked={Boolean(settings.enabled)} onChange={(enabled) => setSettings((current) => ({ ...current, enabled }))} />
        </div>

        <div className="grid gap-6 p-5 lg:grid-cols-2">
          <div className="space-y-5">
            <div>
              <h3 className="text-sm font-semibold text-slate-800">Send a message when a student is</h3>
              <p className="mt-1 text-xs text-slate-500">Present and Absent are enabled by default. You can turn either status off for this institution.</p>
              <div className="mt-3 grid grid-cols-2 gap-3">
                {['absent', 'present'].map((status) => (
                  <label key={status} className="flex items-center gap-3 rounded-xl border border-slate-200 p-3 text-sm font-medium capitalize text-slate-700">
                    <input type="checkbox" checked={(settings.statuses || []).includes(status)} onChange={(event) => setStatus(status, event.target.checked)} className="h-4 w-4 accent-violet-600" />
                    {status}
                  </label>
                ))}
              </div>
            </div>

            <div className={`rounded-xl border p-4 ${connected ? 'border-emerald-200 bg-emerald-50' : 'border-amber-200 bg-amber-50'}`}>
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-800">
                {connected ? <CheckCircle2 size={17} className="text-emerald-600" /> : <MessageCircle size={17} className="text-amber-600" />}
                WhatsApp gateway: {connected ? 'Connected' : 'Not connected'}
              </div>
              <p className="mt-1 text-xs text-slate-600">{connected ? `Messages will be sent from +${settings.gateway_phone || 'the linked institution number'}.` : 'Connect the institution WhatsApp account before enabling live delivery.'}</p>
              {!connected && <Link to="/settings" className="mt-3 inline-flex items-center gap-1 text-sm font-semibold text-violet-700"><Settings size={15} /> Open gateway settings</Link>}
            </div>

            <div className="rounded-xl border border-slate-200 bg-slate-50 p-4 text-xs leading-5 text-slate-600">
              <div className="flex items-center gap-2 font-semibold text-slate-800"><ShieldCheck size={16} /> Delivery safeguards</div>
              <p className="mt-1">Only the registered parent/guardian number is used. Re-saving the same lecture or examination status does not send duplicates, and failed deliveries are retried at most three times.</p>
            </div>
          </div>

          <div>
            <label htmlFor="lecture-parent-template" className="text-sm font-semibold text-slate-800">WhatsApp message template</label>
            <p className="mt-1 text-xs text-slate-500">Use the fields below to personalize each attendance message. Examination notifications map subject, date, time, room and invigilator into the same fields.</p>
            <div className="mt-3 flex flex-wrap gap-2">
              {TEMPLATE_FIELDS.map((field) => <button type="button" key={field} onClick={() => insertField(field)} className="rounded-full border border-violet-200 bg-violet-50 px-2.5 py-1 text-xs font-medium text-violet-700">{field}</button>)}
            </div>
            <textarea id="lecture-parent-template" value={settings.template || ''} onChange={(event) => setSettings((current) => ({ ...current, template: event.target.value }))} rows={12} maxLength={4000} className="mt-3 w-full rounded-xl border border-slate-300 p-3 text-sm leading-6 text-slate-800 outline-none focus:border-violet-500 focus:ring-2 focus:ring-violet-100" />
            <div className="mt-1 text-right text-xs text-slate-400">{(settings.template || '').length}/4000</div>
          </div>
        </div>
      </section>

      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
        <h2 className="text-sm font-semibold text-slate-900">Message preview</h2>
        <div className="mt-3 max-w-2xl whitespace-pre-wrap rounded-2xl rounded-tl-sm bg-emerald-50 p-4 text-sm leading-6 text-slate-700 shadow-inner">{preview || 'Your configured message will appear here.'}</div>
      </section>

      <div className="flex justify-end">
        <button type="button" onClick={save} disabled={saving} className="inline-flex items-center gap-2 rounded-xl bg-violet-600 px-5 py-3 text-sm font-semibold text-white shadow-sm hover:bg-violet-700 disabled:opacity-60"><Save size={17} /> {saving ? 'Saving…' : 'Save notification settings'}</button>
      </div>
    </div>
  );
};

export default LectureParentNotifications;
