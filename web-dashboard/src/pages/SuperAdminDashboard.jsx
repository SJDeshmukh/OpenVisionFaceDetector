import SearchableSelect from "../components/SearchableSelect";
import React, { useState, useEffect, useRef } from 'react';
import axios from 'axios';
import { Plus, Check, X, Shield, User, Users, Lock, DollarSign, Calendar, Pencil, ToggleLeft, ToggleRight, Search, Filter, ArrowLeft, ArrowRight, Eye, Settings, Trash2, Database, Download, RefreshCw, Layers, Upload, Activity, Battery, WifiOff, UploadCloud, Box, Mail, Send, Clock, AlertCircle, MapPin, MessageSquare, Camera, CloudSun } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { API_URL, FRONTEND_BUNDLES, BASE_URL } from '../config';
import { useSocket } from '../context/SocketContext';
import RegistrationConfigEditor from '../components/RegistrationConfigEditor';
import FleetMapTab from '../components/FleetMapTab';
import PageLoader from '../components/PageLoader';
import CountUpNumber from '../components/CountUpNumber';
import { DEFAULT_STAFF_NAV_KEYS, staffNavItemsForFeatures, toggleStaffNavKey } from '../lib/staffNavigation';
import { confirmDialog } from '../lib/dialogService';

const REPORT_DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const DEFAULT_REPORT_SCHEDULE = {
  enabled: false,
  recipient_email: '',
  timezone: 'Asia/Kolkata',
  send_time: '08:00',
  operational_day_cutoff: '07:00',
  grace_minutes: 30,
  frequencies: [],
  daily_days: ['Mon', 'Tue', 'Wed', 'Thu', 'Fri'],
  weekly_days: ['Sun'],
  monthly_mode: 'last_working_day',
  monthly_day: 1,
  report_types: ['attendance_detail', 'attendance_summary']
};

const toggleListValue = (items, value) => items.includes(value)
  ? items.filter(item => item !== value)
  : [...items, value];

const WEB_ONLY_BULK_VERTICALS = new Set([
  'school_college_bulk_attendance',
  'tuition_bulk_attendance',
]);

const vendorNeedsKioskLogin = vendor => (
  !vendor?.features?.includes('bulk_image_attendance')
  && !WEB_ONLY_BULK_VERTICALS.has(String(vendor?.vertical || '').trim().toLowerCase())
);

const StaffNavigationPicker = ({ value, onChange, features }) => (
  <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
    {staffNavItemsForFeatures(features).map(item => {
      const checked = (value || DEFAULT_STAFF_NAV_KEYS).includes(item.key);
      return (
        <label key={item.key} className={`flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition ${checked ? 'border-indigo-300 bg-indigo-50 text-indigo-800' : 'border-slate-200 bg-white text-slate-500'} ${item.required ? 'cursor-not-allowed opacity-80' : 'cursor-pointer'}`}>
          <input
            type="checkbox"
            checked={checked}
            disabled={item.required}
            onChange={() => onChange(toggleStaffNavKey(value, item.key))}
            className="h-4 w-4 accent-indigo-600"
          />
          <span>{item.label}{item.required ? ' · Required' : ''}</span>
        </label>
      );
    })}
  </div>
);

const ReportScheduleEditor = ({ schedule, setSchedule, vendorEmail, smtpConfigured, canTest, testing, onTest, onRefresh, nightShiftEnabled, deliveries = [] }) => {
  const selected = (key, value) => (schedule[key] || []).includes(value);
  const updateList = (key, value) => setSchedule(prev => ({ ...prev, [key]: toggleListValue(prev[key] || [], value) }));
  const cutoffLabel = nightShiftEnabled ? 'Night-shift operational cutoff' : 'Operational day cutoff';

  return (
    <section className="mt-5 overflow-hidden rounded-2xl border border-indigo-200 bg-gradient-to-br from-indigo-50 via-white to-sky-50 shadow-sm">
      <div className="flex flex-col gap-4 border-b border-indigo-100 p-5 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-start gap-3">
          <div className="rounded-xl bg-indigo-600 p-2.5 text-white shadow-sm"><Mail size={20} /></div>
          <div>
            <h3 className="font-semibold text-slate-900">Automated report email</h3>
            <p className="mt-0.5 text-xs leading-5 text-slate-500">Reports are sent the morning after the selected operational day, keeping overnight shifts together.</p>
          </div>
        </div>
        <label className="flex cursor-pointer items-center gap-3 rounded-full border border-indigo-200 bg-white px-4 py-2 shadow-sm">
          <span className="text-sm font-medium text-slate-700">{schedule.enabled ? 'Active' : 'Inactive'}</span>
          <input type="checkbox" className="h-4 w-4 accent-indigo-600" checked={!!schedule.enabled} onChange={e => setSchedule(prev => ({ ...prev, enabled: e.target.checked }))} />
        </label>
      </div>

      <div className="space-y-5 p-5">
        {!smtpConfigured && canTest && (
          <div className="flex gap-2 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs text-amber-800">
            <AlertCircle size={16} className="mt-0.5 shrink-0" /> Gmail SMTP credentials are not configured on the backend. You can save the schedule, but delivery will fail until the app password is added.
          </div>
        )}
        <div className="grid gap-4 md:grid-cols-2">
          <label className="block text-sm font-medium text-slate-700">Recipient email
            <input type="email" value={schedule.recipient_email || ''} placeholder={vendorEmail || 'reports@example.com'} onChange={e => setSchedule(prev => ({ ...prev, recipient_email: e.target.value }))} className="mt-1.5 w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 outline-none transition focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100" />
          </label>
          <label className="block text-sm font-medium text-slate-700">Timezone
            <SearchableSelect value={schedule.timezone} onChange={e => setSchedule(prev => ({ ...prev, timezone: e.target.value }))} className="mt-1.5 w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100">
              <option value="Asia/Kolkata">Asia/Kolkata (IST)</option>
              <option value="UTC">UTC</option>
              <option value="Asia/Dubai">Asia/Dubai</option>
              <option value="Asia/Singapore">Asia/Singapore</option>
            </SearchableSelect>
          </label>
        </div>

        <div>
          <div className="mb-2 text-sm font-medium text-slate-700">Frequency <span className="font-normal text-slate-400">(multi-select)</span></div>
          <div className="grid gap-3 sm:grid-cols-3">
            {[['daily', 'Daily', 'Selected operational days'], ['weekly', 'Weekly', 'Seven-day period'], ['monthly', 'Monthly', 'Calendar month']].map(([key, title, caption]) => (
              <button key={key} type="button" onClick={() => updateList('frequencies', key)} className={`rounded-xl border p-3 text-left transition ${selected('frequencies', key) ? 'border-indigo-500 bg-indigo-600 text-white shadow-md shadow-indigo-100' : 'border-slate-200 bg-white text-slate-700 hover:border-indigo-300'}`}>
                <div className="flex items-center justify-between"><span className="font-semibold">{title}</span>{selected('frequencies', key) && <Check size={16} />}</div>
                <div className={`mt-1 text-xs ${selected('frequencies', key) ? 'text-indigo-100' : 'text-slate-400'}`}>{caption}</div>
              </button>
            ))}
          </div>
        </div>

        {selected('frequencies', 'daily') && <DayPicker title="Daily report days" values={schedule.daily_days} onToggle={day => updateList('daily_days', day)} />}
        {selected('frequencies', 'weekly') && <DayPicker title="Weekly period ends on" values={schedule.weekly_days} onToggle={day => updateList('weekly_days', day)} />}

        {selected('frequencies', 'monthly') && (
          <div className="rounded-xl border border-slate-200 bg-white p-4">
            <div className="mb-3 text-sm font-medium text-slate-700">Monthly period end</div>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className={`cursor-pointer rounded-lg border p-3 ${schedule.monthly_mode === 'last_working_day' ? 'border-indigo-400 bg-indigo-50' : 'border-slate-200'}`}><input type="radio" className="mr-2 accent-indigo-600" checked={schedule.monthly_mode === 'last_working_day'} onChange={() => setSchedule(prev => ({ ...prev, monthly_mode: 'last_working_day' }))} />Last working day</label>
              <label className={`cursor-pointer rounded-lg border p-3 ${schedule.monthly_mode === 'day_of_month' ? 'border-indigo-400 bg-indigo-50' : 'border-slate-200'}`}><input type="radio" className="mr-2 accent-indigo-600" checked={schedule.monthly_mode === 'day_of_month'} onChange={() => setSchedule(prev => ({ ...prev, monthly_mode: 'day_of_month' }))} />Specific day
                {schedule.monthly_mode === 'day_of_month' && <input type="number" min="1" max="31" value={schedule.monthly_day || 1} onChange={e => setSchedule(prev => ({ ...prev, monthly_day: Number(e.target.value) }))} className="ml-3 w-16 rounded border border-slate-300 px-2 py-1" />}
              </label>
            </div>
          </div>
        )}

        <div className="grid gap-4 rounded-xl border border-slate-200 bg-white p-4 md:grid-cols-3">
          <label className="text-sm font-medium text-slate-700"><Clock size={14} className="mr-1 inline" />Send time
            <input type="time" value={schedule.send_time} onChange={e => setSchedule(prev => ({ ...prev, send_time: e.target.value }))} className="mt-1.5 w-full rounded-lg border border-slate-200 px-3 py-2" />
          </label>
          <label className="text-sm font-medium text-slate-700">{cutoffLabel}
            <input type="time" value={schedule.operational_day_cutoff} onChange={e => setSchedule(prev => ({ ...prev, operational_day_cutoff: e.target.value }))} className="mt-1.5 w-full rounded-lg border border-slate-200 px-3 py-2" />
          </label>
          <label className="text-sm font-medium text-slate-700">Closeout grace (minutes)
            <input type="number" min="0" max="720" value={schedule.grace_minutes} onChange={e => setSchedule(prev => ({ ...prev, grace_minutes: Number(e.target.value) }))} className="mt-1.5 w-full rounded-lg border border-slate-200 px-3 py-2" />
          </label>
        </div>
        <p className="text-xs leading-5 text-slate-500">Example: a Monday 10 PM–Tuesday 6 AM shift is included in Monday’s report. With a 7 AM cutoff and 30-minute grace period, it is ready for the 8 AM email.</p>

        <div className="flex flex-col gap-3 border-t border-indigo-100 pt-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex gap-4 text-sm text-slate-600">
            {[['attendance_detail', 'Detailed CSV'], ['attendance_summary', 'Summary CSV']].map(([key, label]) => <label key={key} className="flex items-center gap-2"><input type="checkbox" className="accent-indigo-600" checked={selected('report_types', key)} onChange={() => updateList('report_types', key)} />{label}</label>)}
          </div>
          <button type="button" disabled={!canTest || testing} onClick={onTest} className="inline-flex items-center justify-center gap-2 rounded-xl border border-indigo-200 bg-white px-4 py-2 text-sm font-semibold text-indigo-700 transition hover:bg-indigo-50 disabled:cursor-not-allowed disabled:opacity-50"><Send size={15} />{testing ? 'Queueing…' : 'Send test report'}</button>
        </div>
        {deliveries.length > 0 && (
          <div className="rounded-xl border border-slate-200 bg-white p-4">
            <div className="mb-3 flex items-center justify-between gap-3">
              <div className="text-sm font-semibold text-slate-700">Recent deliveries</div>
              <button type="button" onClick={onRefresh} className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-xs text-indigo-600 hover:bg-indigo-50"><RefreshCw size={13} /> Refresh</button>
            </div>
            <div className="space-y-2">{deliveries.slice(0, 4).map(item => (
              <div key={item.id} className="rounded-lg bg-slate-50 px-3 py-2 text-xs">
                <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:justify-between">
                  <span className="text-slate-600">{String(item.frequency || '').startsWith('test-') ? 'Test report' : `${item.frequency} · ${item.period_start} to ${item.period_end}`}</span>
                  <span className={`w-fit rounded-full px-2 py-0.5 font-semibold ${item.status === 'sent' ? 'bg-emerald-100 text-emerald-700' : item.status === 'failed' ? 'bg-rose-100 text-rose-700' : 'bg-amber-100 text-amber-700'}`}>{item.status}</span>
                </div>
                <div className="mt-1 break-all text-[11px] text-slate-500">To: {item.recipient_email || 'Unknown recipient'}</div>
                {item.sent_at && <div className="mt-0.5 text-[11px] text-slate-400">SMTP accepted: {new Date(item.sent_at).toLocaleString()}</div>}
                {item.error && <div className="mt-1 break-words rounded-md bg-rose-50 px-2 py-1 text-[11px] text-rose-700">{item.error}</div>}
              </div>
            ))}</div>
          </div>
        )}
      </div>
    </section>
  );
};

const DayPicker = ({ title, values = [], onToggle }) => (
  <div className="rounded-xl border border-slate-200 bg-white p-4">
    <div className="mb-3 text-sm font-medium text-slate-700">{title}</div>
    <div className="flex flex-wrap gap-2">{REPORT_DAYS.map(day => <button key={day} type="button" onClick={() => onToggle(day)} className={`h-10 min-w-10 rounded-lg border px-2 text-xs font-semibold transition ${values.includes(day) ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-slate-200 text-slate-500 hover:border-indigo-300'}`}>{day}</button>)}</div>
  </div>
);

const InvoiceKeyValueEditor = ({ title, value = [], onChange }) => (
  <div className="rounded-xl border border-slate-200 p-4">
    <div className="mb-3 flex items-center justify-between">
      <h4 className="text-sm font-semibold text-slate-800">{title}</h4>
      <button type="button" onClick={() => onChange([...value, { key: '', value: '' }])} className="text-xs font-semibold text-indigo-600 hover:text-indigo-800">+ Add field</button>
    </div>
    <div className="space-y-2">
      {value.map((item, index) => (
        <div key={`${title}-${index}`} className="grid grid-cols-[minmax(100px,0.7fr)_minmax(160px,1.6fr)_auto] gap-2">
          <input value={item.key || ''} onChange={e => onChange(value.map((row, i) => i === index ? { ...row, key: e.target.value } : row))} placeholder="Field name" className="rounded-lg border border-slate-200 px-3 py-2 text-sm" />
          <input value={item.value || ''} onChange={e => onChange(value.map((row, i) => i === index ? { ...row, value: e.target.value } : row))} placeholder="Value" className="rounded-lg border border-slate-200 px-3 py-2 text-sm" />
          <button type="button" onClick={() => onChange(value.filter((_, i) => i !== index))} className="rounded-lg p-2 text-red-500 hover:bg-red-50" aria-label={`Remove ${item.key || 'field'}`}><Trash2 size={16} /></button>
        </div>
      ))}
    </div>
  </div>
);

const invoiceInputClass = 'mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100';
const invoiceSubtotal = draft => (draft?.line_items || []).reduce((sum, item) => sum + Number(item.qty || 0) * Number(item.unit_price || 0), 0);
const invoiceTaxTotal = draft => (draft?.tax_lines || []).reduce((sum, tax) => sum + Number(tax.amount || 0), 0);

const SuperAdminDashboard = () => {
  const { user } = useAuth();
  const [vendors, setVendors] = useState([]);
  const [loading, setLoading] = useState(true);
  const [weatherThemeEnabled, setWeatherThemeEnabled] = useState(false);
  const [weatherThemeLoading, setWeatherThemeLoading] = useState(true);
  const [weatherThemeSaving, setWeatherThemeSaving] = useState(false);
  const [showModal, setShowModal] = useState(false);
  const [passwordModal, setPasswordModal] = useState({ show: false, username: '' });
  const [deleteModal, setDeleteModal] = useState({ show: false, vendor: null });
  const [invoiceModal, setInvoiceModal] = useState({ show: false, vendor: null, invoices: [] });
  const [invoiceEditor, setInvoiceEditor] = useState({ loading: false, saving: false, generating: false, template: null, draft: null, periods: [], selectedPeriodId: '' });
  const [newInvoicePeriod, setNewInvoicePeriod] = useState({ name: '', start_date: '', end_date: '' });
  const [editingInvoicePeriodId, setEditingInvoicePeriodId] = useState(null);
  const [newPassword, setNewPassword] = useState('');
  const [newVendor, setNewVendor] = useState({
    company_name: '', contact_person: '', phone: '', email: '',
    start_date: '', end_date: '',
    cost_per_user: '', cost_per_employee: '', // Explicit costs
    max_users: '', max_employees: '',
    max_staff_users: '', max_active_students: '', max_face_profiles: '',
    max_web_sessions: '',
    xchat_billing_mode: 'payg', xchat_token_limit: '1000000', xchat_tokens_used: 0,
    xchat_input_tokens: 0, xchat_output_tokens: 0, xchat_tokens_billed: 0,
    xchat_price_per_1k_tokens: '0', xchat_reset_usage: false,
    registration_template: '',
    admin_username: '', admin_password: '',
    user_username: '', user_password: '',
    frontend_bundle_id: 'default_attendance',
    backend_service_id: 'default_api',
    features: [],
    vertical: '',
    attendance_type: 'total_time',
    retention_days: '90', // Default to 90 days
    threshold: 0.60,
    cooldown: 30,
    max_faces_per_frame: 5,
    attendance_action_mode: 'automatic',
    tuition_attendance_mode: 'lecture_wise',
    web_auth_mode: 'both',
    kiosk_pin: '8888',
    owners: []
  });
  const needsKioskLogin = vendorNeedsKioskLogin(newVendor);
  const [businessTypes, setBusinessTypes] = useState([
    {
      value: 'school_college_bulk_attendance', label: 'School / College Bulk Attendance', default_frontend_bundle_id: 'attendx_academic_bulk_ui', default_registration_config: [
        { field: 'student_id', label: 'Admission Number', type: 'text', required: true, options: [] },
        { field: 'email', label: 'Student Email', type: 'email', required: true, options: [] },
        { field: 'phone', label: 'Student Mobile Number', type: 'text', required: true, options: [] },
        { field: 'class_id', label: 'Class / Division', type: 'class_select', required: true, options: [] }
      ], default_features: ['reports', 'report_detailed', 'enable_attendance', 'bulk_image_attendance', 'classes', 'academic_management', 'lecture_wise_reports']
    },
    {
      value: 'tuition_bulk_attendance', label: 'Tuition / Coaching Bulk Attendance', default_frontend_bundle_id: 'attendx_tuition_bulk_ui', default_registration_config: [
        { field: 'student_id', label: 'Student ID', type: 'text', required: true, options: [] },
        { field: 'email', label: 'Student Email', type: 'email', required: true, options: [] },
        { field: 'phone', label: 'Student Mobile Number', type: 'text', required: false, options: [] },
        { field: 'parent_name', label: 'Parent / Guardian Name', type: 'text', required: false, options: [] },
        { field: 'parent_phone', label: 'Parent / Guardian WhatsApp Number', type: 'text', required: false, options: [] },
        { field: 'class_id', label: 'Batch', type: 'class_select', required: true, options: [] }
      ], default_features: ['reports', 'report_detailed', 'enable_attendance', 'bulk_image_attendance', 'classes', 'lecture_wise_reports']
    },
    {
      value: 'school', label: 'School / College', default_frontend_bundle_id: 'tapinx_ui', default_registration_config: [
        { field: 'student_id', label: 'Student ID', type: 'text', required: true, options: [] },
        { field: 'email', label: 'Student Email', type: 'email', required: true, options: [] },
        { field: 'student_phone', label: 'Phone Number of Student', type: 'text', required: true, options: [] }
      ], default_features: ['reports', 'report_detailed', 'mobile_app', 'live_attendance', 'cameras', 'enable_attendance', 'checkin_checkout']
    },
    {
      value: 'hostel', label: 'Hostel', default_frontend_bundle_id: 'tapinx_ui', default_registration_config: [
        { field: 'student_id', label: 'Resident ID', type: 'text', required: true, options: [] },
        { field: 'email', label: 'Resident Email', type: 'email', required: true, options: [] },
        { field: 'student_phone', label: 'Phone Number of Resident', type: 'text', required: true, options: [] },
        { field: 'parent_name', label: 'Parent / Guardian Name', type: 'text', required: false, options: [] },
        { field: 'parent_phone', label: 'Parent / Guardian WhatsApp Number', type: 'text', required: false, options: [] },
        { field: 'class_id', label: 'Room/Block', type: 'class_select', required: false, options: [] }
      ], default_features: ['reports', 'report_detailed', 'mobile_app', 'live_attendance', 'cameras', 'enable_attendance', 'checkin_checkout', 'hostel_allocation']
    },
    {
      value: 'daily_wages', label: 'Daily Wages', default_frontend_bundle_id: 'tapinx_ui', default_registration_config: [
        { field: 'employee_id', label: 'Employee ID', type: 'text', required: true, options: [] },
        { field: 'email', label: 'Employee Email', type: 'email', required: true, options: [] },
        { field: 'phone', label: 'Contact Mobile', type: 'text', required: false, options: [] },
        { field: 'department', label: 'Department', type: 'text', required: false, options: [] }
      ], default_features: ['reports', 'report_detailed', 'report_payroll', 'payroll', 'shifts', 'payable_hours', 'mobile_app', 'live_attendance', 'cameras', 'enable_attendance', 'checkin_checkout']
    },
    { value: 'enterprise', label: 'Enterprise (Custom)', default_frontend_bundle_id: 'enterprise_custom_ui', default_registration_config: [], default_features: [] }
  ]);
  const [registrationConfig, setRegistrationConfig] = useState([]);

  const refreshRegistrationConfig = async (vendorId) => {
    if (!vendorId) return;
    try {
      const response = await axios.get(`${API_URL}/admin/vendors/${vendorId}/registration-config`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setRegistrationConfig(response.data.config || []);
    } catch (e) {
      console.error("Error refreshing registration config:", e);
    }
  };
  const [editingVendor, setEditingVendor] = useState(null);
  const [reportSchedule, setReportSchedule] = useState({ ...DEFAULT_REPORT_SCHEDULE });
  const [smtpConfigured, setSmtpConfigured] = useState(false);
  const [testingReportEmail, setTestingReportEmail] = useState(false);
  const [reportDeliveries, setReportDeliveries] = useState([]);

  const fetchReportDeliveries = async (vendorId) => {
    if (!vendorId) {
      setReportDeliveries([]);
      return [];
    }
    try {
      const response = await axios.get(`${API_URL}/admin/vendors/${vendorId}/automated-report-deliveries`, {
        params: { limit: 10 }, headers: { Authorization: `Bearer ${user?.token}` }
      });
      const deliveries = response.data.deliveries || [];
      setReportDeliveries(deliveries);
      return deliveries;
    } catch (_) {
      setReportDeliveries([]);
      return [];
    }
  };

  const waitForReportDelivery = async (vendorId, deliveryId) => {
    for (let attempt = 0; attempt < 30; attempt += 1) {
      await new Promise(resolve => window.setTimeout(resolve, 2000));
      const deliveries = await fetchReportDeliveries(vendorId);
      const delivery = deliveries.find(item => String(item.id) === String(deliveryId));
      if (delivery && ['sent', 'failed', 'skipped'].includes(delivery.status)) return delivery;
    }
    return null;
  };

  const fetchReportSchedule = async (vendorId, fallbackEmail = '') => {
    if (!vendorId) {
      setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE, recipient_email: fallbackEmail });
      return;
    }
    try {
      const response = await axios.get(`${API_URL}/admin/vendors/${vendorId}/automated-report-schedule`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE, ...(response.data.schedule || {}) });
      setSmtpConfigured(!!response.data.smtp_configured);
      await fetchReportDeliveries(vendorId);
    } catch (error) {
      console.error('Error fetching automated report schedule:', error);
      setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE, recipient_email: fallbackEmail });
    }
  };

  const saveReportSchedule = async (vendorId) => {
    if (!vendorId || !(newVendor.features || []).includes('automated_email_reports')) return;
    await axios.put(`${API_URL}/admin/vendors/${vendorId}/automated-report-schedule`, {
      ...reportSchedule,
      recipient_email: reportSchedule.recipient_email || newVendor.email
    }, { headers: { Authorization: `Bearer ${user?.token}` } });
  };

  const handleTestReportEmail = async () => {
    if (!editingVendor?.id) return;
    setTestingReportEmail(true);
    try {
      await saveReportSchedule(editingVendor.id);
      const response = await axios.post(`${API_URL}/admin/vendors/${editingVendor.id}/automated-report-test`, {
        recipient_email: reportSchedule.recipient_email || newVendor.email
      }, { headers: { Authorization: `Bearer ${user?.token}` } });
      const delivery = await waitForReportDelivery(editingVendor.id, response.data.delivery_id);
      if (delivery?.status === 'sent') {
        alert(`Gmail SMTP accepted the test report for ${delivery.recipient_email}. Check Inbox, Spam, Promotions, and All Mail.`);
      } else if (delivery) {
        alert(`Test report ${delivery.status}: ${delivery.error || 'No additional error was returned.'}`);
      } else {
        alert('The test report is still processing after 60 seconds. Check Recent deliveries or the Celery worker logs.');
      }
    } catch (error) {
      alert('Unable to queue test report: ' + (error.response?.data?.error || error.message));
    } finally {
      setTestingReportEmail(false);
    }
  };

  // Features Config
  const [availableFeatures, setAvailableFeatures] = useState([
    'reports', 'report_detailed', 'report_payroll', 'automated_email_reports', 'email_notifications', 'employee_reports', 'xchat_ai', 'mobile_app', 'payroll', 'shifts',
    'live_attendance', 'cameras', 'add_shift', 'payable_hours', 'enable_attendance',
    'night_shift_logic', 'geofencing', 'whatsapp_alerts', 'hostel_attendance_alerts', 'hostel_allocation', 'api_access', 'white_labeling',
    'late_mark', 'bulk_image_attendance', 'classes', 'academic_management', 'leave_management', 'hostel_evening_attendance', 'parent_login',
    'lecture_wise_reports', 'parent_alerts', 'checkin_checkout'
  ]);
  const [bundleConfig, setBundleConfig] = useState({
    'attendance_ui': ['reports', 'report_detailed', 'mobile_app', 'live_attendance', 'cameras', 'enable_attendance', 'geofencing'],
    'attendance_payroll_ui': ['reports', 'report_detailed', 'report_payroll', 'mobile_app', 'payroll', 'shifts', 'live_attendance', 'cameras', 'add_shift', 'payable_hours', 'enable_attendance', 'night_shift_logic', 'geofencing', 'whatsapp_alerts'],
    'enterprise_custom_ui': ['reports', 'report_detailed', 'report_payroll', 'mobile_app', 'payroll', 'shifts', 'live_attendance', 'cameras', 'add_shift', 'payable_hours', 'enable_attendance', 'night_shift_logic', 'geofencing', 'whatsapp_alerts', 'api_access', 'white_labeling', 'employee_reports'],
    'default_attendance': ['reports', 'report_detailed', 'report_payroll', 'mobile_app', 'payroll', 'shifts', 'live_attendance', 'cameras', 'add_shift', 'payable_hours', 'enable_attendance', 'night_shift_logic', 'geofencing'],
    'class_attendance_ui': ['reports', 'report_detailed', 'bulk_image_attendance', 'live_attendance', 'cameras', 'enable_attendance', 'classes'],
    'attendx_bulk_ui': ['reports', 'report_detailed', 'report_payroll', 'bulk_image_attendance', 'live_attendance', 'cameras', 'enable_attendance', 'classes', 'payroll', 'parent_login', 'lecture_wise_reports'],
    'attendx_academic_bulk_ui': ['reports', 'report_detailed', 'bulk_image_attendance', 'live_attendance', 'cameras', 'enable_attendance', 'classes', 'academic_management', 'parent_login', 'parent_alerts', 'lecture_wise_reports'],
    'attendx_tuition_bulk_ui': ['reports', 'report_detailed', 'bulk_image_attendance', 'live_attendance', 'cameras', 'enable_attendance', 'classes', 'shifts', 'parent_login', 'parent_alerts', 'lecture_wise_reports'],
    'tapinx_ui': ['reports', 'report_detailed', 'mobile_app', 'live_attendance', 'cameras', 'enable_attendance', 'geofencing', 'parent_alerts', 'checkin_checkout', 'parent_login']
  });
  const [featureDependencies, setFeatureDependencies] = useState({
    report_detailed: ['reports'], report_payroll: ['reports'],
    automated_email_reports: ['reports', 'report_detailed'],
    employee_reports: ['reports', 'report_detailed'],
    payroll: ['reports', 'report_payroll'], payable_hours: ['payroll'],
    add_shift: ['shifts'], night_shift_logic: ['shifts'], geofencing: ['mobile_app'],
    whatsapp_alerts: ['reports'], hostel_attendance_alerts: ['whatsapp_alerts'],
    late_mark: ['enable_attendance'], lecture_wise_reports: ['reports', 'classes'],
    parent_alerts: ['parent_login'], checkin_checkout: ['enable_attendance', 'mobile_app']
  });
  const [registrationTemplates, setRegistrationTemplates] = useState({
     "school": [
         {"field": "student_id", "label": "Student ID", "enabled": true},
         {"field": "student_phone", "label": "Phone Number of Student", "enabled": true}
     ],
     "hostel": [
         {"field": "student_id", "label": "Resident ID", "enabled": true},
         {"field": "student_phone", "label": "Phone Number of Resident", "enabled": true},
         {"field": "parent_name", "label": "Parent / Guardian Name", "enabled": true},
         {"field": "parent_phone", "label": "Parent / Guardian WhatsApp Number", "enabled": true},
         {"field": "class_id", "label": "Room/Block", "enabled": true}
     ],
     "daily_wages": [
         {"field": "employee_id", "label": "Employee ID", "enabled": true},
         {"field": "phone", "label": "Contact Mobile", "enabled": true},
         {"field": "department", "label": "Department", "enabled": true}
     ],
     "class_attendance": [
         {"field": "student_id", "label": "Student ID", "enabled": true},
         {"field": "class_section", "label": "Class/Section", "enabled": true},
         {"field": "phone", "label": "Parent Mobile Number", "enabled": false}
     ],
     "factory": [
         {"field": "phone", "label": "Phone", "enabled": true},
         {"field": "department", "label": "Department", "enabled": true}
     ],
     "bulk_attendance_attendx": [
         {"field": "student_number", "label": "Student/Employee Number", "enabled": true},
         {"field": "class_section", "label": "Class/Department", "enabled": true},
         {"field": "daily_wage", "label": "Daily Wage", "enabled": true},
         {"field": "phone", "label": "Parent/Contact Mobile", "enabled": true}
     ],
     "school_college_bulk_attendance": [
         {"field": "student_id", "label": "Admission Number", "enabled": true},
         {"field": "phone", "label": "Student Mobile Number", "enabled": true},
         {"field": "class_id", "label": "Class / Division", "enabled": true}
     ],
     "tuition_bulk_attendance": [
         {"field": "student_id", "label": "Student ID", "enabled": true},
         {"field": "phone", "label": "Student Mobile Number", "enabled": true},
         {"field": "parent_name", "label": "Parent / Guardian Name", "enabled": true},
         {"field": "parent_phone", "label": "Parent / Guardian WhatsApp Number", "enabled": true},
         {"field": "class_id", "label": "Batch", "enabled": true}
     ],
     "checkin_checkout_tapinx": [
         {"field": "student_id", "label": "Student ID", "enabled": true},
         {"field": "phone", "label": "Parent Mobile Number", "enabled": true},
         {"field": "class_section", "label": "Class/Section", "enabled": true}
     ]
   });
   const [vendorEmployees, setVendorEmployees] = useState([]);
   const [vendorStudentLogins, setVendorStudentLogins] = useState([]);
   const [vendorFacultyLogins, setVendorFacultyLogins] = useState([]);
   const [vendorParents, setVendorParents] = useState([]);
   const [vendorDevices, setVendorDevices] = useState([]);
   const [deviceEdits, setDeviceEdits] = useState({});
   const [deviceSlots, setDeviceSlots] = useState([]);
   const [newSlotName, setNewSlotName] = useState('');
   const [geofenceModal, setGeofenceModal] = useState({
     show: false,
     device: null,
     vendorId: null,
     radius: '',
     lat: '',
     lng: '',
     resetAnchor: false
   });

   // --- Bulk Attendance Configuration State ---
   const [showBulkAttendanceConfigModal, setShowBulkAttendanceConfigModal] = useState(false);
   const [bulkAttendanceCustomFields, setBulkAttendanceCustomFields] = useState([]);
   const [loadingBulkConfig, setLoadingBulkConfig] = useState(false);
   const [newBulkField, setNewBulkField] = useState({ name: '', label: '', type: 'text', required: false, options: '' });
   const [isEditingBulkField, setIsEditingBulkField] = useState(false);
   const [savingBulkConfig, setSavingBulkConfig] = useState(false);
   const [bulkConfigStatus, setBulkConfigStatus] = useState({ type: '', message: '' });

   // --- Leave Management Configuration State ---
   const [showLeaveConfigModal, setShowLeaveConfigModal] = useState(false);
   const [leaveDepts, setLeaveDepts] = useState([]);
   const [leaveStaff, setLeaveStaff] = useState([]);
   const [leaveStudents, setLeaveStudents] = useState([]);
   const [leaveWorkflow, setLeaveWorkflow] = useState(null);
   const [savingLeaveWorkflow, setSavingLeaveWorkflow] = useState(false);
   const [loadingLeaveData, setLoadingLeaveData] = useState(false);
   const [newDept, setNewDept] = useState('');
   const [newStaff, setNewStaff] = useState({ name: '', email: '', role: 'rector', pin: '', department: '', navbar_items: DEFAULT_STAFF_NAV_KEYS });
   const [staffEditor, setStaffEditor] = useState({ staffId: null, name: '', email: '', role: '', pin: '', department: '', items: [], saving: false });
   const [selectedVendorEmailLogs, setSelectedVendorEmailLogs] = useState(null);
   const [configLoading, setConfigLoading] = useState(false);

   // Use the live feature toggles from the vendor edit form when it is open,
   // otherwise fall back to the saved vendor features. This keeps the staff
   // navbar picker in sync with features the super admin just toggled but has
   // not saved yet.
   const effectiveFeatures = showModal && editingVendor ? (newVendor.features || []) : (editingVendor?.features || []);

   // Stats State
   const [stats, setStats] = useState({
     total_vendors: 0,
     active_vendors: 0,
     total_employees: 0,
     total_devices: 0,
     active_streaming_devices: 0,
     monthly_recurring_revenue: 0
   });

   // Filter States
   const [searchTerm, setSearchTerm] = useState('');
   const [statusFilter, setStatusFilter] = useState('all');
   const [subscriptionFilter, setSubscriptionFilter] = useState('all');
   const [selectedVendorIds, setSelectedVendorIds] = useState([]);
  const normalizePositiveInt = (value, fallback) => {
    const n = Number(value);
    if (!Number.isFinite(n) || n < 1) return fallback;
    return Math.floor(n);
  };
  const normalizeOptionalLimit = value => {
    if (value == null || String(value).trim() === '') return null;
    const parsed = Number.parseInt(value, 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
  };

  // --- New Tab & Details State ---
  const [activeTab, setActiveTab] = useState('overview'); // 'overview' | 'vendor_details'
  const [detailViewMode, setDetailViewMode] = useState('list'); // 'list' | 'vendor' | 'employee'
  const [selectedVendorForDetail, setSelectedVendorForDetail] = useState(null);
  const [selectedEmployeeForDetail, setSelectedEmployeeForDetail] = useState(null);
  const [employeeReport, setEmployeeReport] = useState(null);
  const [reportDateRange, setReportDateRange] = useState({
    start: new Date(new Date().getFullYear(), new Date().getMonth(), 1).toISOString().split('T')[0],
    end: new Date().toISOString().split('T')[0]
  });
  const [serverSubEcho, setServerSubEcho] = useState(null);

  // --- APK OTA Updates State ---
  const [apkReleases, setApkReleases] = useState([]);
  const [apkDeviceStatuses, setApkDeviceStatuses] = useState([]);
  const [apkDeviceSummary, setApkDeviceSummary] = useState({});
  const [latestApkRelease, setLatestApkRelease] = useState(null);
  const [isLoadingApkReleases, setIsLoadingApkReleases] = useState(false);
  const [isUploadingApk, setIsUploadingApk] = useState(false);
  const [apkUploadProgress, setApkUploadProgress] = useState(0);
  const [isBroadcastingUpdate, setIsBroadcastingUpdate] = useState(false);
  const [broadcastStatus, setBroadcastStatus] = useState(null);
  const [apkFormData, setApkFormData] = useState({
    version_code: '',
    version_name: '',
    release_notes: '',
    force_update: false,
    file: null
  });

  const fetchApkReleases = async () => {
    setIsLoadingApkReleases(true);
    try {
      const res = await axios.get(`${API_URL}/admin/app-releases`);
      setApkReleases(res.data?.releases || []);
      setLatestApkRelease(res.data?.latest_release || null);
      if (res.data?.latest_release?.version_code) {
        fetchApkDeviceStatuses(res.data.latest_release.version_code);
      }
    } catch (err) {
      console.error('Failed to fetch APK releases:', err);
    } finally {
      setIsLoadingApkReleases(false);
    }
  };

  const fetchApkDeviceStatuses = async (versionCode = latestApkRelease?.version_code) => {
    try {
      const params = versionCode ? { version_code: versionCode } : {};
      const res = await axios.get(`${API_URL}/admin/app-releases/device-status`, { params });
      setApkDeviceStatuses(res.data?.devices || []);
      setApkDeviceSummary(res.data?.summary || {});
    } catch (err) {
      console.error('Failed to fetch APK device statuses:', err);
    }
  };

  const handleUploadApk = async (e) => {
    e.preventDefault();
    if (!apkFormData.file) {
      alert('Please select an .apk file to upload.');
      return;
    }
    setIsUploadingApk(true);
    setApkUploadProgress(0);

    const formData = new FormData();
    formData.append('apk_file', apkFormData.file);
    if (apkFormData.version_code) formData.append('version_code', apkFormData.version_code);
    if (apkFormData.version_name) formData.append('version_name', apkFormData.version_name);
    formData.append('release_notes', apkFormData.release_notes);
    formData.append('force_update', apkFormData.force_update ? 'true' : 'false');

    try {
      const res = await axios.post(`${API_URL}/admin/app-releases`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        onUploadProgress: (progressEvent) => {
          if (progressEvent.total) {
            const percent = Math.round((progressEvent.loaded * 100) / progressEvent.total);
            setApkUploadProgress(percent);
          }
        }
      });
      alert(res.data?.message || 'APK Release uploaded and activated successfully!');
      setApkFormData({ version_code: '', version_name: '', release_notes: '', force_update: false, file: null });
      fetchApkReleases();
    } catch (err) {
      alert(err.response?.data?.error || 'Failed to upload APK release.');
    } finally {
      setIsUploadingApk(false);
      setApkUploadProgress(0);
    }
  };

  const handleBroadcastUpdate = async () => {
    if (!latestApkRelease) {
      alert('No active APK release to broadcast. Upload a release first.');
      return;
    }
    if (!(await confirmDialog(
      `Version ${latestApkRelease.version_name} (code ${latestApkRelease.version_code}) will be sent to all connected kiosk devices.`,
      { title: 'Broadcast app update?', confirmLabel: 'Broadcast' },
    ))) return;

    setIsBroadcastingUpdate(true);
    setBroadcastStatus(null);
    try {
      const res = await axios.post(`${API_URL}/admin/app-releases/broadcast`);
      setBroadcastStatus({ type: 'success', message: res.data?.message || 'Update broadcasted to all connected kiosks!' });
      setTimeout(() => fetchApkDeviceStatuses(latestApkRelease.version_code), 1500);
      setTimeout(() => setBroadcastStatus(null), 6000);
    } catch (err) {
      setBroadcastStatus({ type: 'error', message: err.response?.data?.error || 'Failed to broadcast update.' });
    } finally {
      setIsBroadcastingUpdate(false);
    }
  };

  const handleActivateRelease = async (releaseId) => {
    try {
      await axios.post(`${API_URL}/admin/app-releases/${releaseId}/activate`);
      fetchApkReleases();
    } catch (err) {
      alert(err.response?.data?.error || 'Failed to activate release.');
    }
  };

  const handleDeleteRelease = async (releaseId, versionName) => {
    if (!(await confirmDialog(
      `Version ${versionName || releaseId} and its APK file will be permanently removed from the server.`,
      { title: 'Delete app release?', confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/admin/app-releases/${releaseId}`);
      fetchApkReleases();
    } catch (err) {
      alert(err.response?.data?.error || 'Failed to delete release.');
    }
  };


  const fetchBusinessTypes = async () => {
    try {
      const res = await axios.get(`${API_URL}/public/business-types`);
      const raw = res?.data?.business_types || [];
      const normalized = (Array.isArray(raw) ? raw : [])
        .filter(x => x && typeof x.value === 'string')
        .map(x => ({
          value: x.value,
          label: x.label || x.value,
          default_frontend_bundle_id: x.default_frontend_bundle_id,
          default_registration_config: Array.isArray(x.default_registration_config) ? x.default_registration_config : [],
          registration_template: x.registration_template || '',
          registration_templates: Array.isArray(x.registration_templates) ? x.registration_templates : [],
          default_features: Array.isArray(x.default_features) ? x.default_features : [],
          allowed_features: Array.isArray(x.allowed_features) ? x.allowed_features : [],
          allowed_frontend_bundle_ids: Array.isArray(x.allowed_frontend_bundle_ids)
            ? x.allowed_frontend_bundle_ids
            : []
        }));
      if (normalized.length) setBusinessTypes(normalized);
    } catch (e) { }
  };

  const fetchWeatherThemeSetting = async () => {
    setWeatherThemeLoading(true);
    try {
      const { data } = await axios.get(`${API_URL}/admin/weather-theme`);
      setWeatherThemeEnabled(Boolean(data?.enabled));
    } catch (error) {
      console.error('Unable to load weather theme setting:', error);
    } finally {
      setWeatherThemeLoading(false);
    }
  };

  const toggleWeatherThemes = async () => {
    if (weatherThemeSaving || weatherThemeLoading) return;
    const enabled = !weatherThemeEnabled;
    setWeatherThemeSaving(true);
    try {
      const { data } = await axios.put(`${API_URL}/admin/weather-theme`, { enabled });
      const savedEnabled = Boolean(data?.enabled);
      setWeatherThemeEnabled(savedEnabled);
      window.dispatchEvent(new CustomEvent('tapinx:weather-theme-setting', {
        detail: { enabled: savedEnabled },
      }));
    } catch (error) {
      alert(error.response?.data?.error || 'Unable to update weather themes.');
    } finally {
      setWeatherThemeSaving(false);
    }
  };

  const { socket, joinSuperAdmin } = useSocket();
  const maxUsersRef = useRef(null);
  const maxEmployeesRef = useRef(null);
  const maxWebSessionsRef = useRef(null);
  useEffect(() => {
    if (!user || user.role !== 'super_admin') return;

    fetchVendors();
    fetchFeatures();
    fetchStats();
    fetchTemplates();
    fetchBusinessTypes();
    fetchWeatherThemeSetting();

    if (!socket) return;
    const doJoin = () => joinSuperAdmin();
    if (socket.connected) {
      doJoin();
    }
    socket.on('connect', doJoin);

    socket.on('vendor_updated', (data) => {
      console.log("Vendor Updated:", data);
      fetchVendors();
      fetchStats();
      if (selectedVendorForDetail?.id) {
        fetchVendorEmployees(selectedVendorForDetail.id);
        fetchVendorStudentLogins(selectedVendorForDetail.id);
        fetchVendorParents(selectedVendorForDetail.id);
        if (detailViewMode === 'employee' && selectedEmployeeForDetail) {
          fetchEmployeeReport(selectedVendorForDetail.id, selectedEmployeeForDetail);
        }
      }
      try {
        const vid = data && data.vendor_id;
        if (editingVendor?.id && vid === editingVendor.id) {
          axios.get(`${API_URL}/admin/vendors/${editingVendor.id}/subscription`, {
            headers: { Authorization: `Bearer ${user?.token}` }
          }).then(resp => setServerSubEcho(resp.data || null)).catch(() => { });
        }
      } catch (_) { }
    });

    socket.on('device_health_update', (data) => {
      console.log("Device Health Update:", data);
      if (selectedVendorForDetail?.id === data.vendor_id) {
        setVendorDevices(prev => {
          const exists = prev.find(d => d.device_id === data.device_id);
          if (exists) {
            return prev.map(d =>
              d.device_id === data.device_id
                ? { ...d, last_active_at: data.last_active_at, battery_level: data.battery_level, online: data.online }
                : d
            );
          } else {
            // New device discovered in real-time
            const newDev = {
              device_id: data.device_id,
              device_name: `Mobile ${data.device_id.substring(0, 6)}`,
              last_active_at: data.last_active_at,
              battery_level: data.battery_level,
              online: data.online,
              registered_at: new Date().toISOString()
            };
            return [newDev, ...prev];
          }
        });
      }
    });

    socket.on('active_devices_update', (data) => {
      console.log("Active Devices Update:", data);
      setStats(prev => ({
        ...prev,
        active_streaming_devices: data.count
      }));
    });

    return () => {
      socket.off('connect', doJoin);
      socket.off('vendor_updated');
      socket.off('device_health_update');
      socket.off('active_devices_update');
    };
  }, [socket, user, selectedVendorForDetail?.id, detailViewMode, selectedEmployeeForDetail, reportDateRange, editingVendor?.id]);

  const isOnline = (lastActiveAt) => {
    if (!lastActiveAt) return false;
    const last = new Date(lastActiveAt);
    const now = new Date();
    return (now - last) < 5 * 60 * 1000; // 5 minutes threshold
  };

  const fetchStats = async () => {
    try {
      const response = await axios.get(`${API_URL}/admin/stats`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setStats(response.data);
    } catch (error) {
      console.error("Error fetching stats:", error);
    }
  };

  const fetchTemplates = async () => {
    try {
      const res = await axios.get(`${API_URL}/admin/registration/templates`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      const templates = res.data.templates || {};
      setRegistrationTemplates(templates);

      if (Object.keys(templates).length > 0) {
        localStorage.setItem('admin_registration_templates', JSON.stringify(templates));
      }
    } catch (e) {
      console.error("Error fetching templates:", e);
      const cachedTemplates = localStorage.getItem('admin_registration_templates');
      if (cachedTemplates) setRegistrationTemplates(JSON.parse(cachedTemplates));
    }
  };

  const fetchVendorStudentLogins = async (vendorId) => {
    try {
      const resp = await axios.get(`${API_URL}/leave/admin/vendors/${vendorId}/student-logins`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setVendorStudentLogins(resp.data.logins || []);
    } catch (e) { console.error(e); }
  };

  const fetchVendorFacultyLogins = async (vendorId) => {
    try {
      const resp = await axios.get(`${API_URL}/leave/admin/vendors/${vendorId}/faculty-logins`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setVendorFacultyLogins(resp.data.logins || []);
    } catch (e) { console.error(e); }
  };

  const fetchVendorParents = async (vendorId) => {
    try {
      const resp = await axios.get(`${API_URL}/leave/admin/vendors/${vendorId}/parents`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setVendorParents(resp.data.parents || []);
    } catch (e) { console.error(e); }
  };

  const handleAddDept = async (vendorId) => {
    if (!newDept.trim()) return;
    try {
      await axios.post(`${API_URL}/leave/admin/departments?vendor_id=${vendorId}`, {
        name: newDept.trim()
      }, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setNewDept('');
      await fetchVendorDepts(vendorId);
      refreshRegistrationConfig(vendorId);
    } catch (e) { alert(e.response?.data?.error || e.message); }
  };

  const handleDeleteDept = async (vendorId, dept) => {
    if (!(await confirmDialog(
      `The department “${dept}” will be permanently deleted.`,
      { title: 'Delete department?', confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/leave/admin/departments`, {
        params: { vendor_id: vendorId, name: dept },
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      await fetchVendorDepts(vendorId);
      await fetchLeaveStaff(vendorId);
      refreshRegistrationConfig(vendorId);
    } catch (e) { alert(e.response?.data?.error || e.message); }
  };

  const handleDeleteStaff = async (vendorId, staffId) => {
    if (!(await confirmDialog(
      'This staff member will be permanently deleted.',
      { title: 'Delete staff member?', confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/leave/admin/staff`, {
        params: { vendor_id: vendorId, id: staffId },
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      fetchLeaveStaff(vendorId);
    } catch (e) { alert(e.response?.data?.error || e.message); }
  };

  const fetchVendorDevices = async (vendorId) => {
    try {
      const res = await axios.get(`${API_URL}/admin/vendors/${vendorId}/devices`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      const list = res?.data?.devices || [];
      setVendorDevices(list);
      const edits = {};
      list.forEach(d => { edits[d.device_id] = d.device_name || ''; });
      setDeviceEdits(edits);
    } catch (e) {
      console.error("Error fetching devices:", e?.response?.data || e);
      setVendorDevices([]);
    }
  };

  const fetchVendorDeviceSlots = async (vendorId) => {
    try {
      const res = await axios.get(`${API_URL}/admin/vendors/${vendorId}/device-slots`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setDeviceSlots(res?.data?.slots || []);
    } catch (e) {
      setDeviceSlots([]);
    }
  };

  const saveDeviceSlots = async (vendorId, slots) => {
    try {
      await axios.put(`${API_URL}/admin/vendors/${vendorId}/device-slots`,
        { slots },
        { headers: { Authorization: `Bearer ${user?.token}` } }
      );
      fetchVendorDeviceSlots(vendorId);
    } catch (e) {
      alert("Failed to save device slots");
    }
  };

  const saveDeviceName = async (vendorId, deviceId, labelOverride) => {
    const newName = (labelOverride != null ? String(labelOverride) : (deviceEdits?.[deviceId] ?? '')).trim();
    try {
      await axios.put(`${API_URL}/admin/vendors/${vendorId}/devices/${encodeURIComponent(deviceId)}`,
        { device_name: newName },
        { headers: { Authorization: `Bearer ${user?.token}` } }
      );
      // Reflect change locally
      setVendorDevices(prev => prev.map(d => d.device_id === deviceId ? { ...d, device_name: newName } : d));
      try {
        if (selectedVendorForDetail?.id === vendorId) {
          fetchVendorDeviceSlots(vendorId);
        }
      } catch (_) { }
    } catch (e) {
      const msg = e?.response?.data?.error || e.message || "Failed to update device name";
      alert(msg);
    }
  };

  const logoutVendorDevice = async (vendorId, deviceId) => {
    if (!(await confirmDialog(
      `Device ${deviceId} will be signed out and its current mobile session will stop working.`,
      { title: 'Sign out this device?', confirmLabel: 'Sign out', tone: 'danger' },
    ))) return;
    try {
      await axios.post(`${API_URL}/admin/vendors/${vendorId}/devices/${encodeURIComponent(deviceId)}/logout`, {}, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      alert("Device logged out");
    } catch (e) {
      const msg = e?.response?.data?.error || e.message || "Failed to logout device";
      alert(msg);
    }
  };

  const deleteVendorDevice = async (vendorId, deviceId) => {
    if (!(await confirmDialog(
      `Device ${deviceId} will be removed from the records and its assigned place will become available.`,
      { title: 'Delete device?', confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      await axios.delete(`${API_URL}/admin/vendors/${vendorId}/devices/${encodeURIComponent(deviceId)}`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      alert("Device deleted successfully");
      // Refresh local state
      await fetchVendorDevices(vendorId);
      await fetchVendorDeviceSlots(vendorId);
      await fetchStats(); // Refresh dashboard cards
    } catch (e) {
      const msg = e?.response?.data?.error || e.message || "Failed to delete device";
      alert(msg);
    }
  };

  const adminAssignDeviceSlot = async (vendorId, deviceId, slotName) => {
    try {
      await axios.post(`${API_URL}/admin/vendors/${vendorId}/devices/${encodeURIComponent(deviceId)}/assign-slot`,
        { slot_name: slotName },
        { headers: { Authorization: `Bearer ${user?.token}` } }
      );
      await fetchVendorDevices(vendorId);
      await fetchVendorDeviceSlots(vendorId);
    } catch (e) {
      const msg = e?.response?.data?.error || e.message || "Failed to assign place";
      alert(msg);
    }
  };

  const updateDeviceGeofence = async (vendorId, deviceId, params, resetAnchor = false) => {
    try {
      const payload = (typeof params === 'object' && params !== null)
        ? params
        : { radius_meters: params, reset_anchor: resetAnchor };
      await axios.put(`${API_URL}/admin/vendors/${vendorId}/devices/${encodeURIComponent(deviceId)}/geofence`,
        payload,
        { headers: { Authorization: `Bearer ${user?.token}` } }
      );
      if (payload.reset_anchor) {
        alert("Geofence anchor cleared. Keep the device online with Location enabled; its next fresh heartbeat will become the new anchor. Reinstalling the app is not required.");
      } else if (!payload.radius_meters) {
        alert("Geofence disabled for this device.");
      } else {
        alert("Geofence saved successfully.");
      }
      setGeofenceModal(prev => ({ ...prev, show: false }));
      await fetchVendorDevices(vendorId);
    } catch (e) {
      const msg = e?.response?.data?.error || e.message || "Failed to update geofence";
      alert(msg);
    }
  };

  const fetchLeaveStaff = async (vendorId) => {
    try {
      const res = await axios.get(`${API_URL}/leave/admin/staff`, {
        params: { vendor_id: vendorId },
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setLeaveStaff(res.data.staff || []);
    } catch (e) {
      console.error("Error fetching staff:", e);
    }
  };

  const fetchLeaveWorkflow = async (vendorId) => {
    try {
      const res = await axios.get(`${API_URL}/leave/admin/workflow`, {
        params: { vendor_id: vendorId },
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      const next = res.data.workflow || null;
      setLeaveWorkflow(next);
      const firstStaffRole = next?.stages?.find(stage => stage.actor_type === 'staff')?.role_key || 'rector';
      setNewStaff(prev => ({ ...prev, role: firstStaffRole }));
    } catch (e) {
      console.error("Error fetching leave workflow:", e);
      setLeaveWorkflow(null);
    }
  };

  const saveLeaveWorkflow = async (vendorId) => {
    if (!leaveWorkflow?.stages?.length) return alert('Add at least one approval stage.');
    if (!(await confirmDialog(
      'New leave requests will use this hierarchy. Existing requests will keep their current approval path.',
      { title: 'Save leave hierarchy?', confirmLabel: 'Save hierarchy' },
    ))) return;
    setSavingLeaveWorkflow(true);
    try {
      const res = await axios.put(`${API_URL}/leave/admin/workflow?vendor_id=${vendorId}`, {
        name: leaveWorkflow.name,
        stages: leaveWorkflow.stages
      }, { headers: { Authorization: `Bearer ${user?.token}` } });
      setLeaveWorkflow(res.data.workflow);
      const staffRoles = (res.data.workflow?.stages || []).filter(stage => stage.actor_type === 'staff');
      setNewStaff(prev => staffRoles.some(stage => stage.role_key === prev.role)
        ? prev
        : { ...prev, role: staffRoles[0]?.role_key || '', department: '' });
      alert(res.data.message || 'Workflow saved.');
    } catch (e) {
      alert(e.response?.data?.error || e.message);
    } finally {
      setSavingLeaveWorkflow(false);
    }
  };

  const fetchVendorDepts = async (vendorId) => {
    try {
      const res = await axios.get(`${API_URL}/leave/admin/departments`, {
        params: { vendor_id: vendorId },
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setLeaveDepts(res.data.departments || []);
    } catch (e) {
      console.error("Error fetching depts:", e);
    }
  };
  const fetchLeaveStudents = async (vendorId) => {
    try {
      const res = await axios.get(`${API_URL}/admin/vendors/${vendorId}/leave/students`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setLeaveStudents(res.data.students || []);
    } catch (e) {
      console.error("Error fetching leave students:", e);
    }
  };

  const handleOpenLeaveConfig = async (vendor) => {
    setEditingVendor(vendor);
    setShowLeaveConfigModal(true);
    setLoadingLeaveData(true);
    setNewStaff({ name: '', role: 'rector', pin: '', department: '', navbar_items: DEFAULT_STAFF_NAV_KEYS });
    setStaffEditor({ staffId: null, name: '', role: '', pin: '', department: '', items: [], saving: false });
    setNewDept('');
    try {
      await Promise.all([
        fetchVendorDepts(vendor.id),
        fetchLeaveStaff(vendor.id),
        fetchLeaveStudents(vendor.id),
        fetchLeaveWorkflow(vendor.id)
      ]);
    } finally {
      setLoadingLeaveData(false);
    }
  };

  const handleOpenBulkAttendanceConfig = async (vendor) => {
    setEditingVendor(vendor);
    setShowBulkAttendanceConfigModal(true);
    setLoadingBulkConfig(true);
    try {
      const res = await axios.get(`${API_URL}/bulk-attendance/config?vendor_id=${vendor.id}`);
      setBulkAttendanceCustomFields(res.data.custom_fields || []);
    } catch (e) {
      setBulkAttendanceCustomFields([]);
    } finally {
      setLoadingBulkConfig(false);
    }
  };

  const handleSaveBulkAttendanceConfig = async (vendorId) => {
    if (savingBulkConfig) return;
    setSavingBulkConfig(true);
    setBulkConfigStatus({ type: '', message: '' });

    // Auto-commit any unsaved form data before saving
    let fieldsToSave = bulkAttendanceCustomFields;
    const pendingName = newBulkField.name.trim().replace(/\s+/g, '_').toLowerCase();
    if (pendingName) {
      const parsedOptions = newBulkField.type === 'select'
        ? (typeof newBulkField.options === 'string' ? newBulkField.options.split(',').map(o => o.trim()).filter(Boolean) : (newBulkField.options || []))
        : [];
      const pendingField = { ...newBulkField, name: pendingName, label: newBulkField.label || pendingName, options: parsedOptions };
      if (fieldsToSave.some(f => f.name === pendingName)) {
        fieldsToSave = fieldsToSave.map(f => f.name === pendingName ? pendingField : f);
      } else {
        fieldsToSave = [...fieldsToSave, pendingField];
      }
      setBulkAttendanceCustomFields(fieldsToSave);
      setNewBulkField({ name: '', label: '', type: 'text', required: false, options: '' });
      setIsEditingBulkField(false);
    }

    try {
      await axios.put(`${API_URL}/bulk-attendance/config`, {
        vendor_id: vendorId,
        custom_fields: fieldsToSave
      });
      setBulkConfigStatus({ type: 'success', message: 'Configuration saved successfully!' });
      // Clear status after 3 seconds
      setTimeout(() => setBulkConfigStatus({ type: '', message: '' }), 3000);
    } catch (e) {
      setBulkConfigStatus({ type: 'error', message: e.response?.data?.error || 'Failed to save configuration.' });
    } finally {
      setSavingBulkConfig(false);
    }
  };

  const handleAddBulkField = () => {
    const name = newBulkField.name.trim().replace(/\s+/g, '_').toLowerCase();
    if (!name) return;

    // Parse options if it's a select type
    const parsedOptions = newBulkField.type === 'select'
      ? (typeof newBulkField.options === 'string' ? newBulkField.options.split(',').map(o => o.trim()).filter(Boolean) : newBulkField.options)
      : [];

    if (isEditingBulkField) {
      setBulkAttendanceCustomFields(prev => prev.map(f =>
        f.name === name ? { ...newBulkField, name, label: newBulkField.label || name, options: parsedOptions } : f
      ));
      setIsEditingBulkField(false);
    } else {
      if (bulkAttendanceCustomFields.some(f => f.name === name)) {
        // Update existing field instead of silently ignoring
        setBulkAttendanceCustomFields(prev => prev.map(f =>
          f.name === name ? { ...newBulkField, name, label: newBulkField.label || name, options: parsedOptions } : f
        ));
      } else {
        setBulkAttendanceCustomFields(prev => [...prev, {
          ...newBulkField,
          name,
          label: newBulkField.label || name,
          options: parsedOptions
        }]);
      }
    }
    setNewBulkField({ name: '', label: '', type: 'text', required: false, options: '' });
  };

  const handleEditBulkField = (field) => {
    setNewBulkField({
      ...field,
      options: Array.isArray(field.options) ? field.options.join(', ') : (field.options || '')
    });
    setIsEditingBulkField(true);
  };

  const handleCancelEdit = () => {
    setNewBulkField({ name: '', label: '', type: 'text', required: false, options: '' });
    setIsEditingBulkField(false);
  };

  const handleRemoveBulkField = (name) => {
    if (isEditingBulkField && newBulkField.name === name) {
      handleCancelEdit();
    }
    setBulkAttendanceCustomFields(prev => prev.filter(f => f.name !== name));
  };

  const handleCreateStaff = async (vendorId) => {
    try {
      const allowedNavKeys = new Set(staffNavItemsForFeatures(effectiveFeatures).map(item => item.key));
      const filteredNav = (Array.isArray(newStaff.navbar_items) ? newStaff.navbar_items : DEFAULT_STAFF_NAV_KEYS)
        .filter(key => allowedNavKeys.has(key));
      await axios.post(`${API_URL}/leave/admin/staff?vendor_id=${vendorId}`,
        { ...newStaff, navbar_items: filteredNav.length ? filteredNav : ['dashboard'] },
        { headers: { Authorization: `Bearer ${user?.token}` } }
      );
      fetchLeaveStaff(vendorId);
      setNewStaff({
        name: '',
        email: '',
        role: leaveWorkflow?.stages?.find(stage => stage.actor_type === 'staff')?.role_key || 'rector',
        pin: '',
        department: '',
        navbar_items: DEFAULT_STAFF_NAV_KEYS
      });
    } catch (e) {
      alert(e.response?.data?.error || "Failed to create staff");
    }
  };

  const saveStaffMember = async (vendorId) => {
    if (!staffEditor.staffId) return;
    setStaffEditor(prev => ({ ...prev, saving: true }));
    try {
      const allowedNavKeys = new Set(staffNavItemsForFeatures(effectiveFeatures).map(item => item.key));
      const filteredNav = (Array.isArray(staffEditor.items) ? staffEditor.items : DEFAULT_STAFF_NAV_KEYS)
        .filter(key => allowedNavKeys.has(key));
      await axios.put(`${API_URL}/leave/admin/staff?vendor_id=${vendorId}`, {
        id: staffEditor.staffId,
        name: staffEditor.name,
        email: staffEditor.email,
        role: staffEditor.role,
        pin: staffEditor.pin,
        department: staffEditor.department,
        navbar_items: filteredNav.length ? filteredNav : ['dashboard'],
      }, { headers: { Authorization: `Bearer ${user?.token}` } });
      await fetchLeaveStaff(vendorId);
      setStaffEditor({ staffId: null, name: '', email: '', role: '', pin: '', department: '', items: [], saving: false });
    } catch (e) {
      alert(e.response?.data?.error || 'Failed to save staff member');
      setStaffEditor(prev => ({ ...prev, saving: false }));
    }
  };

  const handleViewEmailLogs = async (vendor) => {
    setSelectedVendorEmailLogs({ vendor, logs: [], loading: true });
    try {
      const res = await axios.get(`${API_URL}/vendors/${vendor.id}/email-logs?limit=50`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setSelectedVendorEmailLogs({ vendor, logs: res.data.logs || [], loading: false, total_sent: res.data.total_sent || 0 });
    } catch (err) {
      alert("Failed to load email logs: " + (err.response?.data?.error || err.message));
      setSelectedVendorEmailLogs(null);
    }
  };


  const deletePlaceSlot = async (vendorId, slotName) => {
    if (!slotName) return;
    if (!(await confirmDialog(
      `The place “${slotName}” will be deleted and any device using it will be unassigned.`,
      { title: 'Delete place?', confirmLabel: 'Delete', tone: 'danger' },
    ))) return;
    try {
      const slotObj = (deviceSlots || []).find(s => s.slot_name === slotName);

      // 1) Unassign device if this slot is currently occupied
      if (slotObj && slotObj.assigned_device_id) {
        await adminAssignDeviceSlot(vendorId, slotObj.assigned_device_id, '');
        // fetchVendorDeviceSlots is already called by adminAssignDeviceSlot,
        // but we'll still proceed to save the new remaining list
      }

      const impacted = (vendorDevices || []).filter(d => (d.device_name || '').trim() === slotName);
      // Clean up legacy device_name logic just in case
      await Promise.all(
        impacted.map(d => {
          setDeviceEdits(prev => ({ ...prev, [d.device_id]: '' }));
          return saveDeviceName(vendorId, d.device_id, '');
        })
      );

      // 2) Now remove the slot from the list
      const remaining = (deviceSlots || [])
        .filter(x => x.slot_name !== slotName)
        .map(x => x.slot_name);
      await saveDeviceSlots(vendorId, remaining);
    } catch (e) {
      alert("Failed to delete place");
    }
  };

  const toggleSelected = (id, checked) => {
    setSelectedVendorIds(prev => {
      const set = new Set(prev);
      if (checked) set.add(id); else set.delete(id);
      return Array.from(set);
    });
  };

  const runBulkAction = async (payload) => {
    try {
      await axios.post(`${API_URL}/admin/vendors/bulk_action`, payload, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      fetchVendors();
      setSelectedVendorIds([]);
    } catch (e) {
      alert("Bulk action failed");
    }
  };

  const handleBulkSuspend = () => runBulkAction({ vendor_ids: selectedVendorIds, action: 'suspend' });
  const handleBulkActivate = () => runBulkAction({ vendor_ids: selectedVendorIds, action: 'activate' });
  const handleBulkToggleFeature = (feature, enabled) => runBulkAction({ vendor_ids: selectedVendorIds, action: 'toggle_feature', feature, enabled });
  const handleBulkUpdateWebSessions = (n) => runBulkAction({ vendor_ids: selectedVendorIds, action: 'update_web_sessions', max_web_sessions: n });

  const fetchFeatures = async () => {
    try {
      const response = await axios.get(`${API_URL}/admin/features`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      const features = response.data.features || [];
      const bundles = response.data.bundles || {};
      const dependencies = response.data.dependencies || {};
      setAvailableFeatures(features);
      setBundleConfig(bundles);
      setFeatureDependencies(dependencies);

      // Persist to local storage as fallback
      if (features.length > 0) {
        localStorage.setItem('admin_available_features', JSON.stringify(features));
      }
      if (Object.keys(bundles).length > 0) {
        localStorage.setItem('admin_bundle_config', JSON.stringify(bundles));
      }
      if (Object.keys(dependencies).length > 0) {
        localStorage.setItem('admin_feature_dependencies', JSON.stringify(dependencies));
      }
    } catch (error) {
      console.error("Error fetching features:", error);
      // Try to load from local storage fallback
      const cachedFeatures = localStorage.getItem('admin_available_features');
      const cachedBundles = localStorage.getItem('admin_bundle_config');
      const cachedDependencies = localStorage.getItem('admin_feature_dependencies');
      if (cachedFeatures) setAvailableFeatures(JSON.parse(cachedFeatures));
      if (cachedBundles) setBundleConfig(JSON.parse(cachedBundles));
      if (cachedDependencies) setFeatureDependencies(JSON.parse(cachedDependencies));
    }
  };

  const filteredVendors = vendors.filter(vendor => {
    const matchesSearch =
      (vendor.company_name?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (vendor.contact_person?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (vendor.email?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (vendor.phone?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (vendor.admin_username?.toLowerCase() || '').includes(searchTerm.toLowerCase()) ||
      (vendor.user_username?.toLowerCase() || '').includes(searchTerm.toLowerCase());

    const matchesStatus = statusFilter === 'all' || vendor.status === statusFilter;

    const matchesSubscription = subscriptionFilter === 'all' ||
      (subscriptionFilter === 'Active' && vendor.subscription_status === 'Active') ||
      (subscriptionFilter === 'Expired' && vendor.subscription_status === 'Expired');

    return matchesSearch && matchesStatus && matchesSubscription;
  });
  const vendorSerialNumber = vendorId => {
    const index = vendors.findIndex(vendor => String(vendor.id) === String(vendorId));
    return index >= 0 ? index + 1 : '-';
  };

  const fetchVendors = async () => {
    try {
      const response = await axios.get(`${API_URL}/admin/vendors`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setVendors(response.data.vendors);
    } catch (error) {
      console.error('Error fetching vendors:', error);
    } finally {
      setLoading(false);
    }
  };

  const handleCreateVendor = async (e) => {
    e.preventDefault();

    // Validation
    const validEmail = (value) => /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(String(value || '').trim());
    if (!validEmail(newVendor.email)) {
      alert("Enter a valid company email address");
      return;
    }
    if (!validEmail(newVendor.admin_username)) {
      alert("Admin login must be a valid email address");
      return;
    }
    if (needsKioskLogin && !validEmail(newVendor.user_username)) {
      alert("User/Kiosk login must be a valid email address");
      return;
    }
    if (needsKioskLogin && newVendor.admin_username.trim().toLowerCase() === newVendor.user_username.trim().toLowerCase()) {
      alert("Admin and User/Kiosk login emails must be different");
      return;
    }
    if (newVendor.start_date && newVendor.end_date) {
      if (new Date(newVendor.end_date) < new Date(newVendor.start_date)) {
        alert("End Date cannot be before Start Date");
        return;
      }
    }

    try {
      if (editingVendor) {
        const liveMaxUsers = maxUsersRef.current ? maxUsersRef.current.value : newVendor.max_users;
        const liveMaxEmployees = maxEmployeesRef.current ? maxEmployeesRef.current.value : newVendor.max_employees;
        const liveMaxWeb = maxWebSessionsRef.current ? maxWebSessionsRef.current.value : newVendor.max_web_sessions;
        // Update Mode
        await axios.put(`${API_URL}/admin/vendors/${editingVendor.id}`, {
          company_name: newVendor.company_name,
          contact_person: newVendor.contact_person,
          phone: newVendor.phone,
          email: newVendor.email,
          admin_username: newVendor.admin_username,
          admin_password: newVendor.admin_password,
          ...(needsKioskLogin ? {
            features: newVendor.features,
            user_username: newVendor.user_username,
            user_password: newVendor.user_password,
            kiosk_pin: newVendor.kiosk_pin || '8888',
          } : {}),
          frontend_bundle_id: newVendor.frontend_bundle_id,
          backend_service_id: newVendor.backend_service_id,
          vertical: newVendor.vertical,
          attendance_type: newVendor.attendance_type,
          retention_days: normalizePositiveInt(newVendor.retention_days, 90),
          threshold: newVendor.threshold != null ? parseFloat(newVendor.threshold) : 0.60,
          cooldown: newVendor.cooldown != null ? parseInt(newVendor.cooldown, 10) : 30,
          max_faces_per_frame: Math.max(1, Math.min(10, parseInt(newVendor.max_faces_per_frame, 10) || 5)),
          attendance_action_mode: newVendor.attendance_action_mode === 'manual' ? 'manual' : 'automatic',
          tuition_attendance_mode: newVendor.tuition_attendance_mode === 'daily' ? 'daily' : 'lecture_wise',
          web_auth_mode: newVendor.web_auth_mode || 'both',
          owners: newVendor.owners || []
        }, {
          headers: { Authorization: `Bearer ${user?.token}` }
        });

        await axios.put(`${API_URL}/admin/vendors/${editingVendor.id}/subscription`, {
          start_date: newVendor.start_date,
          end_date: newVendor.end_date,
          cost_per_user: newVendor.cost_per_user,
          cost_per_employee: newVendor.cost_per_employee,
          max_users: normalizePositiveInt(liveMaxUsers, 1),
          max_mobile_devices: normalizePositiveInt(liveMaxUsers, 1),
          max_employees: normalizePositiveInt(liveMaxEmployees, 1),
          max_web_sessions: normalizePositiveInt(liveMaxWeb, 1),
          max_staff_users: normalizeOptionalLimit(newVendor.max_staff_users),
          max_active_students: normalizeOptionalLimit(newVendor.max_active_students),
          max_face_profiles: normalizeOptionalLimit(newVendor.max_face_profiles),
          plan_type: 'custom',
          features: newVendor.features,
          xchat_billing_mode: newVendor.xchat_billing_mode || 'payg',
          xchat_token_limit: Math.max(0, Number.parseInt(newVendor.xchat_token_limit || 0, 10)),
          xchat_price_per_1k_tokens: Math.max(0, Number.parseFloat(newVendor.xchat_price_per_1k_tokens || 0)),
          ...(newVendor.xchat_reset_usage ? { xchat_tokens_used: 0 } : {})
        }, {
          headers: { Authorization: `Bearer ${user?.token}` }
        });
        try {
          const subResp = await axios.get(`${API_URL}/admin/vendors/${editingVendor.id}/subscription`, {
            headers: { Authorization: `Bearer ${user?.token}` }
          });
          const sub = subResp.data || {};
          setNewVendor(prev => ({
            ...prev,
            max_users: sub.max_users != null ? String(sub.max_users) : prev.max_users,
            max_employees: sub.max_employees != null ? String(sub.max_employees) : prev.max_employees,
            max_staff_users: sub.max_staff_users != null ? String(sub.max_staff_users) : '',
            max_active_students: sub.max_active_students != null ? String(sub.max_active_students) : '',
            max_face_profiles: sub.max_face_profiles != null ? String(sub.max_face_profiles) : '',
            max_web_sessions: sub.max_web_sessions != null ? String(sub.max_web_sessions) : prev.max_web_sessions,
            cost_per_user: sub.cost_per_user != null ? sub.cost_per_user : prev.cost_per_user,
            cost_per_employee: sub.cost_per_employee != null ? sub.cost_per_employee : prev.cost_per_employee,
            xchat_billing_mode: sub.xchat_billing_mode || prev.xchat_billing_mode,
            xchat_token_limit: sub.xchat_token_limit != null ? String(sub.xchat_token_limit) : prev.xchat_token_limit,
            xchat_tokens_used: sub.xchat_tokens_used ?? prev.xchat_tokens_used,
            xchat_input_tokens: sub.xchat_input_tokens ?? prev.xchat_input_tokens,
            xchat_output_tokens: sub.xchat_output_tokens ?? prev.xchat_output_tokens,
            xchat_tokens_billed: sub.xchat_tokens_billed ?? prev.xchat_tokens_billed,
            xchat_price_per_1k_tokens: sub.xchat_price_per_1k_tokens != null ? String(sub.xchat_price_per_1k_tokens) : prev.xchat_price_per_1k_tokens,
            xchat_reset_usage: false
          }));
          setVendors(prev => prev.map(v => v.id === editingVendor.id ? {
            ...v,
            max_users: sub.max_users ?? v.max_users,
            max_employees: sub.max_employees ?? v.max_employees,
            max_staff_users: sub.max_staff_users ?? null,
            max_active_students: sub.max_active_students ?? null,
            max_face_profiles: sub.max_face_profiles ?? null,
            max_web_sessions: sub.max_web_sessions ?? v.max_web_sessions,
            cost_per_user: sub.cost_per_user ?? v.cost_per_user,
            cost_per_employee: sub.cost_per_employee ?? v.cost_per_employee,
            max_mobile_devices: sub.max_mobile_devices ?? v.max_mobile_devices,
            xchat_billing_mode: sub.xchat_billing_mode || v.xchat_billing_mode,
            xchat_token_limit: sub.xchat_token_limit ?? v.xchat_token_limit,
            xchat_tokens_used: sub.xchat_tokens_used ?? v.xchat_tokens_used,
            xchat_input_tokens: sub.xchat_input_tokens ?? v.xchat_input_tokens,
            xchat_output_tokens: sub.xchat_output_tokens ?? v.xchat_output_tokens,
            xchat_tokens_billed: sub.xchat_tokens_billed ?? v.xchat_tokens_billed,
            xchat_price_per_1k_tokens: sub.xchat_price_per_1k_tokens ?? v.xchat_price_per_1k_tokens
          } : v));
          fetchVendors();
        } catch (_) { }

        // Save Registration Config
        await axios.put(`${API_URL}/admin/vendors/${editingVendor.id}/registration-config`, {
          config: registrationConfig
        }, {
          headers: { Authorization: `Bearer ${user?.token}` }
        });

        await saveReportSchedule(editingVendor.id);

        alert("Vendor Updated Successfully!");
      } else {
        const liveMaxUsers = maxUsersRef.current ? maxUsersRef.current.value : newVendor.max_users;
        const liveMaxEmployees = maxEmployeesRef.current ? maxEmployeesRef.current.value : newVendor.max_employees;
        const liveMaxWeb = maxWebSessionsRef.current ? maxWebSessionsRef.current.value : newVendor.max_web_sessions;
        // Create Mode
        const vendorPayload = { ...newVendor };
        if (!needsKioskLogin) {
          delete vendorPayload.user_username;
          delete vendorPayload.user_password;
          delete vendorPayload.kiosk_pin;
        }
        const response = await axios.post(`${API_URL}/admin/vendors`, {
          ...vendorPayload,
          max_users: normalizePositiveInt(liveMaxUsers, 5),
          max_mobile_devices: normalizePositiveInt(liveMaxUsers, 5),
          max_employees: normalizePositiveInt(liveMaxEmployees, 50),
          max_web_sessions: normalizePositiveInt(liveMaxWeb, 1),
          max_staff_users: normalizeOptionalLimit(newVendor.max_staff_users),
          max_active_students: normalizeOptionalLimit(newVendor.max_active_students),
          max_face_profiles: normalizeOptionalLimit(newVendor.max_face_profiles),
          retention_days: normalizePositiveInt(newVendor.retention_days, 90),
          owners: newVendor.owners || []
        }, {
          headers: { Authorization: `Bearer ${user?.token}` }
        });

        const newVendorId = response.data.vendor_id;
        try {
          const subResp = await axios.get(`${API_URL}/admin/vendors/${newVendorId}/subscription`, {
            headers: { Authorization: `Bearer ${user?.token}` }
          });
          const sub = subResp.data || {};
          setVendors(prev => prev.map(v => v.id === newVendorId ? {
            ...v,
            max_users: sub.max_users ?? v.max_users,
            max_employees: sub.max_employees ?? v.max_employees,
            max_web_sessions: sub.max_web_sessions ?? v.max_web_sessions,
            cost_per_user: sub.cost_per_user ?? v.cost_per_user,
            cost_per_employee: sub.cost_per_employee ?? v.cost_per_employee,
            max_mobile_devices: sub.max_mobile_devices ?? v.max_mobile_devices
          } : v));
          fetchVendors();
        } catch (_) { }

        // Save Registration Config for new vendor
        if (registrationConfig.length > 0) {
          await axios.put(`${API_URL}/admin/vendors/${newVendorId}/registration-config`, {
            config: registrationConfig
          }, {
            headers: { Authorization: `Bearer ${user?.token}` }
          });
        }

        await saveReportSchedule(newVendorId);

        alert(response.data.kiosk_login_created
          ? `Vendor Created!\nAdmin: ${response.data.admin_credentials.username}\nKiosk: ${response.data.user_credentials.username}`
          : `Vendor Created!\nAdmin: ${response.data.admin_credentials.username}\nNo separate kiosk login is required for bulk attendance.`);
      }

      setShowModal(false);
      setEditingVendor(null);
      setNewVendor({
        company_name: '', contact_person: '', phone: '', email: '',
        start_date: '', end_date: '',
        cost_per_user: '', cost_per_employee: '',
        max_users: '', max_employees: '',
        max_staff_users: '', max_active_students: '', max_face_profiles: '',
        max_web_sessions: '',
        xchat_billing_mode: 'payg', xchat_token_limit: '1000000', xchat_tokens_used: 0,
        xchat_input_tokens: 0, xchat_output_tokens: 0, xchat_tokens_billed: 0,
        xchat_price_per_1k_tokens: '0', xchat_reset_usage: false,
        registration_template: '',
        admin_username: '', admin_password: '',
        user_username: '', user_password: '',
        features: [],
        vertical: '',
        frontend_bundle_id: 'default_attendance',
        backend_service_id: 'default_api',
        attendance_type: 'total_time',
        retention_days: '90',
        threshold: 0.60,
        cooldown: 30,
        max_faces_per_frame: 5,
        attendance_action_mode: 'automatic',
        web_auth_mode: 'both',
        kiosk_pin: '8888',
        owners: []
      });
      setRegistrationConfig([]);
      setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE });
      setReportDeliveries([]);
      fetchVendors();
    } catch (error) {
      alert("Error: " + (error.response?.data?.error || error.message));
    }
  };

  const handleEditClick = (vendor) => {
    setEditingVendor(vendor);

    // 1. Immediately populate newVendor from vendor object (already loaded in memory)
    const initialFormState = {
      company_name: vendor.company_name || '',
      contact_person: vendor.contact_person || '',
      phone: vendor.phone || '',
      email: vendor.email || '',
      start_date: vendor.start_date ? new Date(vendor.start_date).toISOString().split('T')[0] : '',
      end_date: vendor.end_date ? new Date(vendor.end_date).toISOString().split('T')[0] : '',
      cost_per_user: vendor.cost_per_user != null ? vendor.cost_per_user : '',
      cost_per_employee: vendor.cost_per_employee != null ? vendor.cost_per_employee : '',
      max_users: vendor.max_users != null ? String(vendor.max_users) : '',
      max_employees: vendor.max_employees != null ? String(vendor.max_employees) : '',
      max_staff_users: vendor.max_staff_users != null ? String(vendor.max_staff_users) : '',
      max_active_students: vendor.max_active_students != null ? String(vendor.max_active_students) : '',
      max_face_profiles: vendor.max_face_profiles != null ? String(vendor.max_face_profiles) : '',
      max_web_sessions: String(normalizePositiveInt(vendor.max_web_sessions, 1)),
      xchat_billing_mode: vendor.xchat_billing_mode || 'payg',
      xchat_token_limit: String(vendor.xchat_token_limit != null ? vendor.xchat_token_limit : 0),
      xchat_tokens_used: vendor.xchat_tokens_used != null ? vendor.xchat_tokens_used : 0,
      xchat_input_tokens: vendor.xchat_input_tokens != null ? vendor.xchat_input_tokens : 0,
      xchat_output_tokens: vendor.xchat_output_tokens != null ? vendor.xchat_output_tokens : 0,
      xchat_tokens_billed: vendor.xchat_tokens_billed != null ? vendor.xchat_tokens_billed : 0,
      xchat_price_per_1k_tokens: String(vendor.xchat_price_per_1k_tokens != null ? vendor.xchat_price_per_1k_tokens : 0),
      xchat_reset_usage: false,
      registration_template: businessTypes.find(item => item.value === vendor.vertical)?.registration_template
        || (registrationTemplates[vendor.vertical] ? vendor.vertical : ''),
      admin_username: vendor.admin_username || '',
      admin_password: '',
      user_username: vendor.user_username || '',
      user_password: '',
      frontend_bundle_id: vendor.frontend_bundle_id || 'default_attendance',
      backend_service_id: vendor.backend_service_id || 'default_api',
      features: vendor.features || [],
      vertical: vendor.vertical || '',
      attendance_type: vendor.attendance_type || 'total_time',
      retention_days: String(vendor.retention_days || 90),
      threshold: vendor.threshold != null ? parseFloat(vendor.threshold) : 0.60,
      cooldown: vendor.cooldown != null ? parseInt(vendor.cooldown, 10) : 30,
      max_faces_per_frame: Math.max(1, Math.min(10, parseInt(vendor.max_faces_per_frame, 10) || 5)),
      attendance_action_mode: vendor.attendance_action_mode === 'manual' ? 'manual' : 'automatic',
      tuition_attendance_mode: vendor.tuition_attendance_mode === 'daily' ? 'daily' : 'lecture_wise',
      web_auth_mode: vendor.web_auth_mode || 'both',
      kiosk_pin: vendor.kiosk_pin || '8888',
      owners: vendor.owners || []
    };

    setNewVendor(initialFormState);
    setRegistrationConfig([]);
    setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE, recipient_email: vendor.email || '' });
    setReportDeliveries([]);

    // 2. Open modal INSTANTLY (0 ms latency)
    setShowModal(true);

    // 3. Fetch secondary details in the background (consolidated endpoint with parallel fallback)
    const token = user?.token;
    axios.get(`${API_URL}/admin/vendors/${vendor.id}/edit-details`, {
      headers: { Authorization: `Bearer ${token}` }
    }).then(res => {
      const data = res.data || {};
      if (data.registration_config) setRegistrationConfig(data.registration_config);
      if (data.report_schedule) setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE, ...data.report_schedule });
      if (data.smtp_configured != null) setSmtpConfigured(!!data.smtp_configured);
      if (data.report_deliveries) setReportDeliveries(data.report_deliveries);
      if (data.subscription) {
        const sub = data.subscription;
        setNewVendor(prev => ({
          ...prev,
          start_date: sub.start_date ? new Date(sub.start_date).toISOString().split('T')[0] : prev.start_date,
          end_date: sub.end_date ? new Date(sub.end_date).toISOString().split('T')[0] : prev.end_date,
          cost_per_user: sub.cost_per_user != null ? sub.cost_per_user : prev.cost_per_user,
          cost_per_employee: sub.cost_per_employee != null ? sub.cost_per_employee : prev.cost_per_employee,
          max_users: sub.max_users != null ? String(sub.max_users) : prev.max_users,
          max_employees: sub.max_employees != null ? String(sub.max_employees) : prev.max_employees,
          max_staff_users: sub.max_staff_users != null ? String(sub.max_staff_users) : '',
          max_active_students: sub.max_active_students != null ? String(sub.max_active_students) : '',
          max_face_profiles: sub.max_face_profiles != null ? String(sub.max_face_profiles) : '',
          max_web_sessions: sub.max_web_sessions != null ? String(sub.max_web_sessions) : prev.max_web_sessions,
          xchat_billing_mode: sub.xchat_billing_mode || prev.xchat_billing_mode,
          xchat_token_limit: String(sub.xchat_token_limit != null ? sub.xchat_token_limit : prev.xchat_token_limit),
          xchat_tokens_used: sub.xchat_tokens_used != null ? sub.xchat_tokens_used : prev.xchat_tokens_used,
          xchat_input_tokens: sub.xchat_input_tokens != null ? sub.xchat_input_tokens : prev.xchat_input_tokens,
          xchat_output_tokens: sub.xchat_output_tokens != null ? sub.xchat_output_tokens : prev.xchat_output_tokens,
          xchat_tokens_billed: sub.xchat_tokens_billed != null ? sub.xchat_tokens_billed : prev.xchat_tokens_billed,
          xchat_price_per_1k_tokens: String(sub.xchat_price_per_1k_tokens != null ? sub.xchat_price_per_1k_tokens : prev.xchat_price_per_1k_tokens)
        }));
      }
    }).catch(() => {
      // Fallback: Parallel requests if edit-details is unavailable
      Promise.allSettled([
        axios.get(`${API_URL}/admin/vendors/${vendor.id}/registration-config`, { headers: { Authorization: `Bearer ${token}` } }),
        axios.get(`${API_URL}/admin/vendors/${vendor.id}/automated-report-schedule`, { headers: { Authorization: `Bearer ${token}` } }),
        axios.get(`${API_URL}/admin/vendors/${vendor.id}/subscription`, { headers: { Authorization: `Bearer ${token}` } })
      ]).then(([regRes, schedRes, subRes]) => {
        if (regRes.status === 'fulfilled') setRegistrationConfig(regRes.value.data?.config || []);
        if (schedRes.status === 'fulfilled') {
          setReportSchedule(prev => ({ ...prev, ...(schedRes.value.data?.schedule || {}) }));
          setSmtpConfigured(!!schedRes.value.data?.smtp_configured);
          fetchReportDeliveries(vendor.id);
        }
        if (subRes.status === 'fulfilled' && subRes.value.data) {
          const sub = subRes.value.data;
          setNewVendor(prev => ({
            ...prev,
            start_date: sub.start_date ? new Date(sub.start_date).toISOString().split('T')[0] : prev.start_date,
            end_date: sub.end_date ? new Date(sub.end_date).toISOString().split('T')[0] : prev.end_date,
            cost_per_user: sub.cost_per_user != null ? sub.cost_per_user : prev.cost_per_user,
            cost_per_employee: sub.cost_per_employee != null ? sub.cost_per_employee : prev.cost_per_employee,
            max_users: sub.max_users != null ? String(sub.max_users) : prev.max_users,
            max_employees: sub.max_employees != null ? String(sub.max_employees) : prev.max_employees,
            max_staff_users: sub.max_staff_users != null ? String(sub.max_staff_users) : '',
            max_active_students: sub.max_active_students != null ? String(sub.max_active_students) : '',
            max_face_profiles: sub.max_face_profiles != null ? String(sub.max_face_profiles) : '',
            max_web_sessions: sub.max_web_sessions != null ? String(sub.max_web_sessions) : prev.max_web_sessions,
            xchat_billing_mode: sub.xchat_billing_mode || prev.xchat_billing_mode,
            xchat_token_limit: String(sub.xchat_token_limit != null ? sub.xchat_token_limit : prev.xchat_token_limit),
            xchat_tokens_used: sub.xchat_tokens_used != null ? sub.xchat_tokens_used : prev.xchat_tokens_used,
            xchat_input_tokens: sub.xchat_input_tokens != null ? sub.xchat_input_tokens : prev.xchat_input_tokens,
            xchat_output_tokens: sub.xchat_output_tokens != null ? sub.xchat_output_tokens : prev.xchat_output_tokens,
            xchat_tokens_billed: sub.xchat_tokens_billed != null ? sub.xchat_tokens_billed : prev.xchat_tokens_billed,
            xchat_price_per_1k_tokens: String(sub.xchat_price_per_1k_tokens != null ? sub.xchat_price_per_1k_tokens : prev.xchat_price_per_1k_tokens)
          }));
        }
      });
    });
  };

  const handleRestoreDatabase = async (file) => {
    if (!file) return;
    if (!(await confirmDialog(
      `Records from “${file.name}” will be merged into the current system. Existing data will remain.`,
      { title: 'Restore database backup?', confirmLabel: 'Restore data' },
    ))) return;

    setLoading(true);
    const formData = new FormData();
    formData.append('file', file);

    try {
      const response = await axios.post(`${API_URL}/admin/database/restore`, formData, {
        headers: {
          Authorization: `Bearer ${user?.token}`,
          'Content-Type': 'multipart/form-data'
        }
      });
      alert(response.data.message || "Database restored successfully!");
      fetchVendors();
      fetchStats();
    } catch (error) {
      alert("Restoration failed: " + (error.response?.data?.error || error.message));
    } finally {
      setLoading(false);
    }
  };

  const handleDownloadFullBackup = async () => {
    try {
      setLoading(true);
      const response = await axios.get(`${API_URL}/admin/database/backup`, {
        headers: { Authorization: `Bearer ${user?.token}` },
        responseType: 'blob'
      });

      const url = window.URL.createObjectURL(new Blob([response.data]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', 'full_system_backup.db');
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (error) {
      alert("Backup failed: " + (error.response?.data?.error || error.message));
    } finally {
      setLoading(false);
    }
  };

  const handlePasswordReset = async (e) => {
    e.preventDefault();
    try {
      await axios.put(`${API_URL}/admin/users/password`, {
        username: passwordModal.username,
        new_password: newPassword
      }, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      alert(`Password for ${passwordModal.username} updated successfully!`);
      setPasswordModal({ show: false, username: '' });
      setNewPassword('');
    } catch (error) {
      alert("Error: " + (error.response?.data?.error || error.message));
    }
  };

  const handleSuspend = async (id, currentStatus) => {
    const action = currentStatus === 'suspended' ? 'activate' : 'suspend';
    if (!(await confirmDialog(
      `This vendor account will be ${action === 'suspend' ? 'suspended and access will be paused' : 'activated again'}.`,
      { title: `${action === 'suspend' ? 'Suspend' : 'Activate'} vendor?`, confirmLabel: action === 'suspend' ? 'Suspend' : 'Activate', tone: action === 'suspend' ? 'danger' : 'info' },
    ))) return;

    try {
      await axios.post(`${API_URL}/admin/vendors/${id}/suspend`, { action }, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      fetchVendors();
    } catch (error) {
      alert("Error updating status");
    }
  };

  const handleToggleWebLogin = async (vendor) => {
    const newStatus = vendor.web_login_enabled === 0; // Toggle
    try {
      await axios.post(`${API_URL}/admin/vendors/${vendor.id}/toggle_web_login`, { enabled: newStatus }, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      // Optimistic update or refetch
      setVendors(vendors.map(v => v.id === vendor.id ? { ...v, web_login_enabled: newStatus ? 1 : 0 } : v));
    } catch (error) {
      alert("Error updating web login status");
    }
  };

  const handleDeleteVendor = (vendor) => {
    setDeleteModal({ show: true, vendor });
  };

  const confirmDeleteVendor = async () => {
    const vendor = deleteModal.vendor;
    if (!vendor) return;
    setDeleteModal({ show: false, vendor: null });
    try {
      await axios.delete(`${API_URL}/admin/vendors/${vendor.id}`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setVendors(prev => prev.filter(v => v.id !== vendor.id));
      fetchStats();
    } catch (error) {
      alert("Error deleting vendor: " + (error.response?.data?.error || error.message));
    }
  };

  const handlePortableExport = async (vendor) => {
    try {
      const response = await axios.get(`${API_URL}/admin/vendors/${vendor.id}/portable-export`, {
        headers: { Authorization: `Bearer ${user?.token}` },
        responseType: 'blob'
      });
      const url = window.URL.createObjectURL(new Blob([response.data]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', `vendor_${vendor.id}_${vendor.company_name.replace(/\s+/g, '_')}_portable.gz`);
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch (err) {
      alert("Failed to export vendor data: " + (err.response?.data?.error || err.message));
    }
  };

  const handlePortableImport = async (e) => {
    const file = e.target.files[0];
    if (!file) return;

    const formData = new FormData();
    formData.append('file', file);

    try {
      const response = await axios.post(`${API_URL}/admin/vendors/portable-import`, formData, {
        headers: {
          'Content-Type': 'multipart/form-data',
          Authorization: `Bearer ${user?.token}`
        }
      });
      alert(`Success! Vendor imported with ID: ${response.data.vendor_id}. Total faces: ${response.data.faces_imported}`);
      fetchVendors();
      fetchStats();
    } catch (err) {
      alert("Failed to import vendor data: " + (err.response?.data?.error || err.message));
    } finally {
      e.target.value = '';
    }
  };
  const handleViewInvoices = async (vendor) => {
    setEditingInvoicePeriodId(null);
    setNewInvoicePeriod({ name: '', start_date: '', end_date: '' });
    setInvoiceModal({ show: true, vendor: vendor, invoices: [] });
    setInvoiceEditor(prev => ({ ...prev, loading: true }));
    try {
      const headers = { Authorization: `Bearer ${user?.token}` };
      const [response, configResponse] = await Promise.all([
        axios.get(`${API_URL}/admin/vendors/${vendor.id}/invoices`, { headers }),
        axios.get(`${API_URL}/admin/vendors/${vendor.id}/invoice-config`, { headers })
      ]);
      setInvoiceModal({ show: true, vendor: vendor, invoices: response.data.invoices || [] });
      setInvoiceEditor({
        loading: false,
        saving: false,
        generating: false,
        template: configResponse.data.template,
        draft: configResponse.data.draft,
        periods: configResponse.data.periods || [],
        selectedPeriodId: ''
      });
    } catch (error) {
      setInvoiceEditor(prev => ({ ...prev, loading: false }));
      alert("Error fetching invoices: " + (error.response?.data?.error || error.message));
    }
  };

  const updateInvoiceDraft = (key, value) => setInvoiceEditor(prev => ({ ...prev, draft: { ...prev.draft, [key]: value } }));
  const updateInvoiceTemplate = (key, value) => setInvoiceEditor(prev => {
    const template = { ...prev.template, [key]: value };
    const draftUpdates = key === 'recipient_email' ? { recipient_email: value } : {};
    if (key === 'number_prefix' && prev.draft?.invoice_number) {
      const safePrefix = value.replace(/[^a-zA-Z0-9_-]/g, '').slice(0, 20) || 'TPX';
      const numberParts = prev.draft.invoice_number.split('/');
      if (numberParts.length >= 3) draftUpdates.invoice_number = `${safePrefix}/${numberParts.slice(1).join('/')}`;
    }
    const draft = prev.draft
      ? { ...prev.draft, template, ...draftUpdates }
      : prev.draft;
    return { ...prev, template, draft };
  });

  const handleSaveInvoiceTemplate = async () => {
    if (!invoiceModal.vendor || !invoiceEditor.template) return;
    setInvoiceEditor(prev => ({ ...prev, saving: true }));
    try {
      const response = await axios.put(`${API_URL}/admin/vendors/${invoiceModal.vendor.id}/invoice-config`, { template: invoiceEditor.template }, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setInvoiceEditor(prev => ({
        ...prev,
        saving: false,
        template: response.data.template,
        draft: {
          ...prev.draft,
          template: response.data.template,
          recipient_email: response.data.template.recipient_email || prev.draft?.recipient_email || ''
        }
      }));
      alert('Invoice defaults saved. They will prefill future invoices.');
    } catch (error) {
      setInvoiceEditor(prev => ({ ...prev, saving: false }));
      alert("Error: " + (error.response?.data?.error || error.message));
    }
  };

  const handleCreateInvoicePeriod = async () => {
    if (!invoiceModal.vendor) return;
    try {
      const url = editingInvoicePeriodId
        ? `${API_URL}/admin/vendors/${invoiceModal.vendor.id}/invoice-periods/${editingInvoicePeriodId}`
        : `${API_URL}/admin/vendors/${invoiceModal.vendor.id}/invoice-periods`;
      await axios({ method: editingInvoicePeriodId ? 'put' : 'post', url, data: newInvoicePeriod, headers: { Authorization: `Bearer ${user?.token}` } });
      setEditingInvoicePeriodId(null);
      setNewInvoicePeriod({ name: '', start_date: '', end_date: '' });
      handleViewInvoices(invoiceModal.vendor);
    } catch (error) {
      alert("Error: " + (error.response?.data?.error || error.message));
    }
  };

  const handleEditInvoicePeriod = (period) => {
    setEditingInvoicePeriodId(period.id);
    setNewInvoicePeriod({ name: period.name, start_date: period.start_date, end_date: period.end_date });
  };

  const handleCancelInvoicePeriodEdit = () => {
    setEditingInvoicePeriodId(null);
    setNewInvoicePeriod({ name: '', start_date: '', end_date: '' });
  };

  const handleDeleteInvoicePeriod = async (periodId) => {
    if (!invoiceModal.vendor || !window.confirm('Delete this billing-period preset? Existing invoices will keep their saved snapshot.')) return;
    try {
      await axios.delete(`${API_URL}/admin/vendors/${invoiceModal.vendor.id}/invoice-periods/${periodId}`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      if (editingInvoicePeriodId === periodId) handleCancelInvoicePeriodEdit();
      setInvoiceEditor(prev => ({ ...prev, periods: prev.periods.filter(period => period.id !== periodId), selectedPeriodId: String(prev.selectedPeriodId) === String(periodId) ? '' : prev.selectedPeriodId }));
    } catch (error) {
      alert("Error: " + (error.response?.data?.error || error.message));
    }
  };

  const handleSelectInvoicePeriod = (periodId) => {
    const period = invoiceEditor.periods.find(item => String(item.id) === String(periodId));
    setInvoiceEditor(prev => ({
      ...prev,
      selectedPeriodId: periodId,
      draft: prev.draft ? { ...prev.draft, reference: period ? `${period.name}: ${period.start_date} to ${period.end_date}` : prev.draft.reference } : prev.draft
    }));
  };

  const handleGenerateInvoice = async () => {
    if (!invoiceModal.vendor || !invoiceEditor.draft) return;
    setInvoiceEditor(prev => ({ ...prev, generating: true }));
    try {
      const headers = { Authorization: `Bearer ${user?.token}` };
      const response = await axios.post(`${API_URL}/admin/vendors/${invoiceModal.vendor.id}/invoices/generate`, {
        period_id: invoiceEditor.selectedPeriodId || null,
        invoice: { ...invoiceEditor.draft, template: invoiceEditor.template }
      }, { headers });
      const invoiceNumber = response.data.invoice_number || '';
      let deliveryStatus = response.data.email_delivery || 'queued';
      for (let attempt = 0; attempt < 12 && !['sent', 'failed'].includes(deliveryStatus); attempt += 1) {
        await new Promise(resolve => window.setTimeout(resolve, 1000));
        try {
          const invoicesResponse = await axios.get(`${API_URL}/admin/vendors/${invoiceModal.vendor.id}/invoices`, { headers });
          const invoices = invoicesResponse.data.invoices || [];
          setInvoiceModal(prev => ({ ...prev, invoices }));
          const generatedInvoice = invoices.find(item => item.invoice_number === invoiceNumber);
          deliveryStatus = generatedInvoice?.email_delivery?.status || deliveryStatus;
        } catch {
          break;
        }
      }
      const delivery = deliveryStatus === 'sent'
        ? `Email sent successfully to ${invoiceEditor.draft.recipient_email}.`
        : deliveryStatus === 'failed'
          ? 'Invoice generated, but the email could not be sent. Check Email Logs for the reason.'
          : 'Invoice generated and the email is still being delivered. Its live status is shown in the invoice table.';
      alert(`Invoice ${response.data.invoice_number || ''} generated. Amount: ₹${response.data.amount}. ${delivery}`);
      handleViewInvoices(invoiceModal.vendor); // Refresh list
    } catch (error) {
      setInvoiceEditor(prev => ({ ...prev, generating: false }));
      alert("Error: " + (error.response?.data?.error || error.message));
    }
  };

  const handleDownloadInvoice = async (invoice) => {
    try {
      const response = await axios.get(`${API_URL}/admin/invoices/${invoice.id}/pdf`, {
        headers: { Authorization: `Bearer ${user?.token}` }, responseType: 'blob'
      });
      const url = URL.createObjectURL(response.data);
      const link = document.createElement('a');
      link.href = url;
      link.download = `TapInX_Invoice_${(invoice.invoice_number || invoice.id).replace(/[^a-zA-Z0-9_-]+/g, '-')}.pdf`;
      document.body.appendChild(link); link.click(); link.remove(); URL.revokeObjectURL(url);
    } catch (error) {
      alert("PDF download failed: " + (error.response?.data?.error || error.message));
    }
  };

  const handleMarkPaid = async (invoiceId) => {
    try {
      await axios.put(`${API_URL}/admin/invoices/${invoiceId}/status`, { status: 'paid' }, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      handleViewInvoices(invoiceModal.vendor); // Refresh
    } catch (error) {
      alert("Error updating status");
    }
  };

  const calculateDaysLeft = (endDate) => {
    if (!endDate) return null;
    const end = new Date(endDate);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    end.setHours(0, 0, 0, 0);
    const diffTime = end - today;
    const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24));
    return diffDays;
  };

  const normalizeLimit = (value, { min = 1 } = {}) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return null;
    if (n === 0) return null;
    const v = Math.abs(Math.trunc(n));
    if (min != null && v < min) return min;
    return v;
  };

  const resolveBusinessView = (vendor) => {
    const features = Array.isArray(vendor?.features) ? vendor.features : [];
    if (['school', 'college', 'school_college_bulk_attendance', 'tuition_bulk_attendance', 'tuition'].includes(vendor?.vertical)) return 'school';
    if (features.includes('report_payroll') || features.includes('payroll')) return 'payroll';
    return 'attendance';
  };

  // --- New Helper Functions for Vendor Details Tab ---
  const fetchVendorEmployees = async (vendorId) => {
    setLoading(true);
    try {
      const response = await axios.get(`${API_URL}/admin/vendors/${vendorId}/employees`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      setVendorEmployees(response.data.employees || []);
      setDetailViewMode('vendor');
    } catch (error) {
      alert("Error fetching employees: " + (error.response?.data?.error || error.message));
    } finally {
      setLoading(false);
    }
  };

  const fetchEmployeeReport = async (vendorId, employee) => {
    setLoading(true);
    try {
      const view = resolveBusinessView(selectedVendorForDetail);
      if (view !== 'payroll') {
        const att = await axios.get(`${API_URL}/attendance`, {
          params: {
            start_date: reportDateRange.start,
            end_date: reportDateRange.end,
            person_id: employee.id,
            vendor_id: vendorId
          },
          headers: { Authorization: `Bearer ${user?.token}` }
        });
        setEmployeeReport({ name: employee.name, attendance: att.data.attendance || [] });
        setSelectedEmployeeForDetail(employee);
        setDetailViewMode('employee');
        return;
      }
      const response = await axios.get(`${API_URL}/reports/payroll`, {
        params: {
          start_date: reportDateRange.start,
          end_date: reportDateRange.end,
          vendor_id: vendorId
        },
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      const report = response.data.payroll.find(p => String(p.person_id) === String(employee.id));
      setEmployeeReport(report);
      setSelectedEmployeeForDetail(employee);
      setDetailViewMode('employee');
    } catch (error) {
      if (error.response && error.response.status === 403) {
        try {
          const att = await axios.get(`${API_URL}/attendance`, {
            params: {
              start_date: reportDateRange.start,
              end_date: reportDateRange.end,
              person_id: employee.id,
              vendor_id: vendorId
            },
            headers: { Authorization: `Bearer ${user?.token}` }
          });
          setEmployeeReport({ name: employee.name, attendance: att.data.attendance || [] });
          setSelectedEmployeeForDetail(employee);
          setDetailViewMode('employee');
        } catch (e2) {
          alert("Error fetching report");
        }
      } else {
        alert("Error fetching report");
      }
    } finally {
      setLoading(false);
    }
  };

  const handleExportEmployees = async () => {
    if (!selectedVendorForDetail) return;
    try {
      const res = await axios.get(`${API_URL}/admin/vendors/${selectedVendorForDetail.id}/employees/export`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      const blob = new Blob([res.data], { type: 'text/csv;charset=utf-8;' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${selectedVendorForDetail.company_name}_employees.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      alert("Export failed");
    }
  };

  const handleImportEmployees = async (file) => {
    if (!selectedVendorForDetail || !file) return;
    try {
      const text = await file.text();
      await axios.post(`${API_URL}/admin/vendors/${selectedVendorForDetail.id}/employees/import`, {
        csv_data: text
      }, { headers: { Authorization: `Bearer ${user?.token}` } });
      fetchVendorEmployees(selectedVendorForDetail.id);
      alert("Import succeeded");
    } catch (e) {
      alert("Import failed");
    }
  };

  const handleManualArchival = async () => {
    if (!(await confirmDialog(
      'Old records will be moved to the backup database now.',
      { title: 'Run data archival?', confirmLabel: 'Run archival' },
    ))) return;
    try {
      setLoading(true);
      await axios.post(`${API_URL}/admin/archival/run`, {}, { headers: { Authorization: `Bearer ${user?.token}` } });
      alert("Archival process triggered successfully.");
    } catch (e) {
      alert("Archival trigger failed: " + (e.response?.data?.error || e.message));
    } finally {
      setLoading(false);
    }
  };

  const handleDownloadArchivalBackup = async () => {
    try {
      setLoading(true);
      const res = await axios.get(`${API_URL}/admin/archival/download`, {
        headers: { Authorization: `Bearer ${user?.token}` },
        responseType: 'blob'
      });
      const url = window.URL.createObjectURL(new Blob([res.data]));
      const link = document.createElement('a');
      link.href = url;
      link.setAttribute('download', 'backup_faces.db');
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch (e) {
      alert("Backup download failed: " + (e.response?.data?.error || e.message));
    } finally {
      setLoading(false);
    }
  };

  const handleWipeVendorArchivedData = async (vendorId, companyName) => {
    if (!(await confirmDialog(
      `All archived backup data for ${companyName} will be permanently deleted.`,
      { title: 'Delete archived data?', confirmLabel: 'Delete permanently', tone: 'danger' },
    ))) return;
    try {
      setLoading(true);
      await axios.delete(`${API_URL}/admin/archival/vendors/${vendorId}`, {
        headers: { Authorization: `Bearer ${user?.token}` }
      });
      alert(`Archived data for ${companyName} wiped successfully.`);
    } catch (e) {
      alert("Wipe failed: " + (e.response?.data?.error || e.message));
    } finally {
      setLoading(false);
    }
  };

  const selectedBusiness = businessTypes.find(item => item.value === newVendor.vertical);
  const businessTemplateKeys = selectedBusiness
    ? (selectedBusiness.registration_templates?.length
        ? selectedBusiness.registration_templates
        : (selectedBusiness.value !== 'enterprise' && registrationTemplates[selectedBusiness.value]
            ? [selectedBusiness.value]
            : []))
    : [];
  const businessAllowedFeatures = selectedBusiness
    ? (Array.isArray(selectedBusiness.allowed_features)
        ? selectedBusiness.allowed_features
        : (bundleConfig[selectedBusiness.default_frontend_bundle_id] || []))
    : [];
  const visibleBusinessFeatures = availableFeatures.filter(feature => businessAllowedFeatures.includes(feature));
  const businessDefaultFeatures = Array.isArray(selectedBusiness?.default_features)
    ? selectedBusiness.default_features
    : (bundleConfig[selectedBusiness?.default_frontend_bundle_id] || []);
  const businessBundleIds = selectedBusiness
    ? (selectedBusiness.allowed_frontend_bundle_ids?.length
        ? selectedBusiness.allowed_frontend_bundle_ids
        : [selectedBusiness.default_frontend_bundle_id].filter(Boolean))
    : [];

  if (loading) return <PageLoader label="Loading vendor workspace" description="Preparing subscriptions, features and operational status…" />;

  return (
    <div className="p-3 sm:p-6 bg-slate-50 min-h-screen min-w-0">
      <div className="flex flex-col gap-3 sm:flex-row sm:justify-between sm:items-center mb-4">
        <div>
          <h1 className="text-2xl font-bold text-slate-800">Super Admin Dashboard</h1>
          <p className="text-slate-500">Manage Vendors & Subscriptions</p>
        </div>
        <div className="flex flex-col sm:flex-row gap-3">
          <button
            onClick={() => setPasswordModal({ show: true, username: user.username })}
            className="bg-white border border-slate-300 hover:bg-slate-50 text-slate-700 px-4 py-2 rounded-lg flex items-center gap-2"
          >
            <Lock size={18} /> Change My Password
          </button>
          <div className="flex flex-col sm:flex-row gap-2">
            <label className="bg-white border border-slate-200 hover:bg-slate-50 text-slate-600 px-4 py-2 rounded-lg flex items-center gap-2 cursor-pointer shadow-sm transition-all active:scale-95">
              <UploadCloud size={18} /> Import Portable Vendor
              <input type="file" className="hidden" accept=".gz,.json" onChange={handlePortableImport} />
            </label>
            <button
              onClick={() => {
                setEditingVendor(null);
                setNewVendor({
                  company_name: '', contact_person: '', phone: '', email: '',
                  start_date: '', end_date: '',
                  cost_per_user: '', cost_per_employee: '',
                  max_users: '', max_employees: '',
                  max_staff_users: '', max_active_students: '', max_face_profiles: '',
                  max_web_sessions: '',
                  xchat_billing_mode: 'payg', xchat_token_limit: '1000000', xchat_tokens_used: 0,
                  xchat_input_tokens: 0, xchat_output_tokens: 0, xchat_tokens_billed: 0,
                  xchat_price_per_1k_tokens: '0', xchat_reset_usage: false,
                  registration_template: '',
                  admin_username: '', admin_password: '',
                  user_username: '', user_password: '',
                  features: [],
                  vertical: '',
                  frontend_bundle_id: 'default_attendance',
                  backend_service_id: 'default_api',
                  attendance_type: 'total_time',
                  retention_days: '90',
                  threshold: 0.60,
                  cooldown: 30,
                  max_faces_per_frame: 5,
                  attendance_action_mode: 'automatic',
                  web_auth_mode: 'both',
                  kiosk_pin: '8888',
                  owners: []
                });
                setRegistrationConfig([]);
                setReportSchedule({ ...DEFAULT_REPORT_SCHEDULE });
                setSmtpConfigured(false);
                setReportDeliveries([]);
                setShowModal(true);
              }}
              className="bg-indigo-600 hover:bg-indigo-700 text-white px-4 py-2 rounded-lg flex items-center gap-2"
            >
              <Plus size={18} /> Add New Vendor
            </button>
          </div>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex gap-6 mb-6 border-b border-slate-200 overflow-x-auto whitespace-nowrap touch-pan-x">
        <button
          className={`pb-3 px-2 font-medium transition-colors ${activeTab === 'overview' ? 'border-b-2 border-indigo-600 text-indigo-600' : 'text-slate-500 hover:text-slate-700'}`}
          onClick={() => setActiveTab('overview')}
        >
          Attendance / Overview
        </button>
        <button
          className={`pb-3 px-2 font-medium transition-colors ${activeTab === 'vendor_details' ? 'border-b-2 border-indigo-600 text-indigo-600' : 'text-slate-500 hover:text-slate-700'}`}
          onClick={() => {
            setActiveTab('vendor_details');
            setDetailViewMode('list');
            setSelectedVendorForDetail(null);
          }}
        >
          Details of Vendors
        </button>
        <button
          className={`pb-3 px-2 font-medium transition-colors ${activeTab === 'maintenance' ? 'border-b-2 border-indigo-600 text-indigo-600' : 'text-slate-500 hover:text-slate-700'}`}
          onClick={() => setActiveTab('maintenance')}
        >
          System Maintenance
        </button>
        <button
          className={`pb-3 px-2 font-medium transition-colors ${activeTab === 'fleet_map' ? 'border-b-2 border-indigo-600 text-indigo-600' : 'text-slate-500 hover:text-slate-700'}`}
          onClick={() => setActiveTab('fleet_map')}
        >
          Live Fleet Map
        </button>
        <button
          className={`pb-3 px-2 font-medium transition-colors ${activeTab === 'app_updates' ? 'border-b-2 border-indigo-600 text-indigo-600' : 'text-slate-500 hover:text-slate-700'}`}
          onClick={() => {
            setActiveTab('app_updates');
            fetchApkReleases();
            fetchApkDeviceStatuses();
          }}
        >
          App Releases (OTA)
        </button>
      </div>

      {activeTab === 'overview' && (
        <>
          <section className="weather-theme-admin-card mb-5 overflow-hidden rounded-2xl border border-sky-200/70 bg-gradient-to-r from-sky-50 via-white to-violet-50 shadow-sm">
            <div className="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:justify-between sm:p-5">
              <div className="flex min-w-0 items-start gap-3.5">
                <div className="grid h-11 w-11 shrink-0 place-items-center rounded-2xl bg-gradient-to-br from-sky-500 to-violet-600 text-white shadow-lg shadow-sky-200/60">
                  <CloudSun size={22} />
                </div>
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="font-bold text-slate-900">Weather-based dynamic themes</h2>
                    <span className={`rounded-full px-2.5 py-1 text-[10px] font-bold uppercase tracking-wider ${weatherThemeEnabled ? 'bg-emerald-100 text-emerald-700' : 'bg-slate-100 text-slate-500'}`}>
                      {weatherThemeLoading ? 'Loading' : weatherThemeEnabled ? 'Live' : 'Off'}
                    </span>
                  </div>
                  <p className="mt-1 max-w-3xl text-sm leading-5 text-slate-500">
                    XChat infers the normal Indian seasonal condition from the current date and region, then applies Summer, Rainy, Winter, Autumn or Snow across TapInX. Turning it off restores Day/Night mode.
                  </p>
                </div>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={weatherThemeEnabled}
                aria-label="Enable weather-based dynamic themes globally"
                disabled={weatherThemeLoading || weatherThemeSaving}
                onClick={toggleWeatherThemes}
                className={`group inline-flex min-w-32 shrink-0 items-center justify-between gap-3 rounded-full border px-3 py-2 text-sm font-bold transition-all duration-300 disabled:cursor-wait disabled:opacity-60 ${weatherThemeEnabled ? 'border-emerald-300 bg-emerald-50 text-emerald-700 shadow-sm shadow-emerald-100' : 'border-slate-200 bg-white text-slate-500'}`}
              >
                <span>{weatherThemeSaving ? 'Saving…' : weatherThemeEnabled ? 'Enabled' : 'Disabled'}</span>
                <span className={`relative h-6 w-11 rounded-full transition-colors duration-300 ${weatherThemeEnabled ? 'bg-emerald-500' : 'bg-slate-300'}`} aria-hidden="true">
                  <span className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow-sm transition-transform duration-300 ${weatherThemeEnabled ? 'translate-x-5' : 'translate-x-0.5'}`} />
                </span>
              </button>
            </div>
          </section>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4 mb-4">
            <StatCard label="Total Vendors" value={stats.total_vendors} icon={<Shield className="text-blue-600" size={24} />} />
            <StatCard label="Active Vendors" value={stats.active_vendors} icon={<Check className="text-green-600" size={24} />} />
            <StatCard label="Total Employees" value={stats.total_employees} icon={<User className="text-purple-600" size={24} />} />
            <StatCard label="Monthly Revenue" value={stats.monthly_recurring_revenue || 0} prefix="₹" icon={<DollarSign className="text-emerald-600" size={24} />} />
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 mb-8">
            <StatCard label="Live Streams" value={stats.active_streaming_devices} icon={<Activity className="text-orange-600" size={24} />} />
            <StatCard
              label="Offline Devices"
              value={stats.offline_devices}
              icon={<WifiOff className="text-slate-400" size={24} />}
              color={stats.offline_devices > 0 ? "text-amber-600" : ""}
            />
            <StatCard
              label="Low Battery"
              value={stats.low_battery_devices}
              icon={<Battery className="text-red-500" size={24} />}
              color={stats.low_battery_devices > 0 ? "text-red-600" : ""}
            />
          </div>

          {/* Filters Section */}
          <div className="bg-white p-4 rounded-xl shadow-sm border border-slate-200 mb-6 flex flex-wrap gap-4 items-center">
            <div className="flex-1 min-w-[200px] relative">
              <Search className="absolute left-3 top-1/2 transform -translate-y-1/2 text-slate-400" size={18} />
              <input
                type="text"
                placeholder="Search vendors, contacts, emails..."
                className="w-full pl-10 pr-4 py-2 border border-slate-300 rounded-lg focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 outline-none"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
              />
            </div>

            <div className="flex items-center gap-2">
              <Filter size={18} className="text-slate-500" />
              <SearchableSelect
                className="p-2 border border-slate-300 rounded-lg focus:ring-2 focus:ring-indigo-500 outline-none text-slate-600 bg-white"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
              >
                <option value="all">All Status</option>
                <option value="active">Active</option>
                <option value="suspended">Suspended</option>
              </SearchableSelect>

              <SearchableSelect
                className="p-2 border border-slate-300 rounded-lg focus:ring-2 focus:ring-indigo-500 outline-none text-slate-600 bg-white"
                value={subscriptionFilter}
                onChange={(e) => setSubscriptionFilter(e.target.value)}
              >
                <option value="all">All Subscriptions</option>
                <option value="Active">Active</option>
                <option value="Expired">Expired</option>
              </SearchableSelect>
            </div>

            <div className="text-sm text-slate-500 ml-auto">
              Showing {filteredVendors.length} of {vendors.length} vendors
            </div>
          </div>

          <div className="bg-white rounded-xl shadow-sm border border-slate-200 min-w-0">
            <div className="p-3 border-b border-slate-100 flex flex-wrap gap-2 items-center">
              <span className="text-sm text-slate-600">Selected: {selectedVendorIds.length}</span>
              <button onClick={handleBulkSuspend} className="text-xs bg-red-50 text-red-600 px-2 py-1 rounded">Suspend</button>
              <button onClick={handleBulkActivate} className="text-xs bg-green-50 text-green-600 px-2 py-1 rounded">Activate</button>
              <button onClick={() => handleBulkToggleFeature('report_payroll', true)} className="text-xs bg-blue-50 text-blue-600 px-2 py-1 rounded">Enable Payroll</button>
              <button onClick={() => handleBulkToggleFeature('report_payroll', false)} className="text-xs bg-slate-50 text-slate-600 px-2 py-1 rounded">Disable Payroll</button>
              <button onClick={() => handleBulkUpdateWebSessions(1)} className="text-xs bg-indigo-50 text-indigo-600 px-2 py-1 rounded">Set Web Sessions = 1</button>
            </div>
            <div
              className="w-full max-w-full overflow-x-auto overscroll-x-contain touch-pan-x"
              style={{ WebkitOverflowScrolling: 'touch' }}
              role="region"
              aria-label="Vendor attendance and overview table"
              tabIndex={0}
            >
            <table className="min-w-[1100px] w-full text-left">
              <thead className="bg-slate-50 border-b border-slate-200">
                <tr>
                  <th className="p-4 font-semibold text-slate-600">
                    <input type="checkbox" onChange={e => {
                      if (e.target.checked) setSelectedVendorIds(filteredVendors.map(v => v.id));
                      else setSelectedVendorIds([]);
                    }} />
                  </th>
                  <th className="p-4 font-semibold text-slate-600">Company</th>
                  <th className="p-4 font-semibold text-slate-600">Architecture</th>
                  <th className="p-4 font-semibold text-slate-600">Contact</th>
                  <th className="p-4 font-semibold text-slate-600">Status</th>
                  <th className="p-4 font-semibold text-slate-600">Plan & Cost</th>
                  <th className="p-4 font-semibold text-slate-600">Usage / Limits</th>
                  <th className="p-4 font-semibold text-slate-600">Duration</th>
                  <th className="p-4 font-semibold text-slate-600">Logins (Admin/User)</th>
                  <th className="p-4 font-semibold text-slate-600">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filteredVendors.length === 0 ? (
                  <tr>
                    <td colSpan="9" className="p-8 text-center text-slate-500">
                      No vendors found matching your filters.
                    </td>
                  </tr>
                ) : (
                  filteredVendors.map(vendor => (
                    <tr key={vendor.id} className="border-b border-slate-100 hover:bg-slate-50">
                      <td className="p-4">
                        <input type="checkbox" checked={selectedVendorIds.includes(vendor.id)} onChange={e => toggleSelected(vendor.id, e.target.checked)} />
                      </td>
                      <td className="p-4 font-medium text-slate-800">{vendor.company_name}</td>
                      <td className="p-4 text-xs">
                        <div className="flex flex-col gap-1">
                          <span className="bg-purple-50 text-purple-700 px-2 py-1 rounded border border-purple-100 whitespace-nowrap" title="Frontend Bundle">
                            UI: {vendor.frontend_bundle_id?.replace('_', ' ') || 'Default'}
                          </span>
                          <span className="bg-orange-50 text-orange-700 px-2 py-1 rounded border border-orange-100 whitespace-nowrap" title="Backend Service">
                            API: {vendor.backend_service_id?.replace('_', ' ') || 'Default'}
                          </span>
                        </div>
                      </td>
                      <td className="p-4 text-slate-600">
                        <div>{vendor.contact_person}</div>
                        <div className="text-xs text-slate-400">{vendor.phone}</div>
                        {vendor.features?.includes('whatsapp_alerts') ? (
                          vendor.whatsapp_status === 'connected' ? (
                            <div className="mt-1.5 inline-flex items-center gap-1.5 px-2 py-0.5 rounded text-[11px] font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200" title="WhatsApp Gateway Connected">
                              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse"></span>
                              WA: +{vendor.whatsapp_phone || vendor.phone}
                            </div>
                          ) : (
                            <div className="mt-1 text-[10px] text-slate-400 flex items-center gap-1">
                              <span className="w-1.5 h-1.5 rounded-full bg-slate-300"></span>
                              WA: Disconnected
                            </div>
                          )
                        ) : null}
                      </td>
                      <td className="p-4">
                        <StatusBadge status={vendor.status} />
                      </td>
                      <td className="p-4">
                        <div className="flex flex-col items-start gap-1">
                          <span className="capitalize px-2 py-1 bg-blue-50 text-blue-700 rounded text-xs font-medium border border-blue-100">
                            {vendor.plan_type || 'None'}
                          </span>
                          <div className="flex flex-col">
                            <span className="text-sm font-bold text-slate-700">₹{vendor.cost_per_user || 0}<span className="text-xs font-normal text-slate-400">/user</span></span>
                            <span className="text-xs text-slate-500">Total: ₹{(vendor.cost_per_user || 0) * (vendor.max_users || 0)}</span>
                          </div>
                          {vendor.vertical && (
                            <span className="mt-1 text-xs bg-purple-50 text-purple-700 px-2 py-1 rounded border border-purple-100">
                              Business: {vendor.vertical}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="p-4">
                        <div className="flex flex-col gap-2 text-sm">
                          <div className="flex justify-between items-center min-w-[120px]">
                            <span className="text-slate-500">Employees:</span>
                            <span className={`font-mono font-bold ${(vendor.employee_count || 0) > (vendor.max_employees || 0) ? 'text-red-600' : 'text-slate-700'}`}>
                              {vendor.employee_count || 0} / {vendor.max_employees || '∞'}
                            </span>
                          </div>
                          <div className="flex justify-between items-center min-w-[120px]">
                            <span className="text-slate-500">Phones:</span>
                            <div className="flex flex-col items-end">
                              {(() => {
                                const limit = normalizeLimit(vendor.max_mobile_devices) ?? normalizeLimit(vendor.max_users);
                                const used = Number(vendor.device_count || 0);
                                const over = limit != null ? used > limit : false;
                                return (
                                  <span className={`font-mono font-bold ${over ? 'text-red-600' : 'text-slate-700'}`}>
                                    {used} / {limit ?? '∞'}
                                  </span>
                                );
                              })()}
                              {(vendor.active_device_count || 0) > 0 && (
                                <span className="text-xs text-green-600 font-medium flex items-center gap-1">
                                  <div className="w-2 h-2 rounded-full bg-green-500 animate-pulse"></div>
                                  {vendor.active_device_count} Active
                                </span>
                              )}
                            </div>
                          </div>
                          <div className="flex justify-between items-center min-w-[120px] pt-1.5 border-t border-slate-100">
                            <span className="text-slate-500 flex items-center gap-1 text-xs">
                              <Mail size={12} className="text-indigo-500" />
                              Emails Sent:
                            </span>
                            <button
                              type="button"
                              onClick={() => handleViewEmailLogs(vendor)}
                              className="font-mono font-bold text-xs bg-indigo-50 hover:bg-indigo-100 text-indigo-700 px-2 py-0.5 rounded-md transition-colors"
                              title="Click to view automated email dispatch logs"
                            >
                              {vendor.email_count || 0}
                            </button>
                          </div>
                        </div>
                      </td>
                      <td className="p-4 text-slate-600 text-sm">
                        <div className="flex flex-col">
                          <span className="text-xs text-slate-500">From: {vendor.start_date || '?'}</span>
                          <span className={`text-xs ${vendor.subscription_status === 'Expired' ? 'text-red-600 font-bold' : 'text-slate-500'}`}>
                            {vendor.subscription_status === 'Expired' ? 'Expired: ' : 'Next Bill: '}{vendor.end_date || '-'}
                          </span>
                          {vendor.end_date && (
                            <span className={`text-xs font-medium mt-1 ${calculateDaysLeft(vendor.end_date) < 7 ? 'text-red-600' : 'text-blue-600'}`}>
                              {calculateDaysLeft(vendor.end_date)} Days Left
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="p-4 text-slate-600">
                        <div className="flex flex-col gap-1">
                          {vendor.admin_username && (
                            <div className="flex items-center gap-1 text-xs bg-indigo-50 text-indigo-700 px-2 py-1 rounded border border-indigo-100 w-fit" title="Admin Username">
                              <Shield size={12} />
                              <span className="font-mono">{vendor.admin_username}</span>
                            </div>
                          )}
                          {vendor.user_username && (
                            <div className="flex items-center gap-1 text-xs bg-green-50 text-green-700 px-2 py-1 rounded border border-green-100 w-fit" title="User Username">
                              <User size={12} />
                              <span className="font-mono">{vendor.user_username}</span>
                            </div>
                          )}
                          <div className="flex items-center gap-2 mt-1 cursor-pointer hover:opacity-80" onClick={() => handleToggleWebLogin(vendor)} title="Toggle Web Dashboard Access">
                            <span className="text-xs text-slate-500">Web Access:</span>
                            {vendor.web_login_enabled !== 0 ? <ToggleRight className="text-green-500" size={20} /> : <ToggleLeft className="text-slate-400" size={20} />}
                          </div>
                          <div className="flex items-center gap-1.5 mt-1 text-[11px] text-slate-500" title="Face Engine: Confidence Threshold / Duplicate Cooldown">
                            <Camera size={12} className="text-indigo-500" />
                            <span className="font-mono font-semibold text-slate-700 bg-slate-100 px-1.5 py-0.5 rounded border border-slate-200">
                              {((vendor.threshold != null ? parseFloat(vendor.threshold) : 0.60) * 100).toFixed(0)}%
                            </span>
                            <span className="text-slate-300">/</span>
                            <span className="font-mono font-semibold text-slate-700 bg-slate-100 px-1.5 py-0.5 rounded border border-slate-200">
                              {vendor.cooldown != null ? vendor.cooldown : 30}s
                            </span>
                          </div>
                        </div>
                      </td>
                      <td className="p-4">
                        <div className="flex gap-2">
                          {vendor.features?.includes('bulk_image_attendance') && (
                            <button
                              onClick={() => handleOpenBulkAttendanceConfig(vendor)}
                              className="p-1.5 rounded hover:bg-slate-200 text-emerald-600"
                              title="Bulk Attendance Field Configuration"
                            >
                              <Settings size={16} />
                            </button>
                          )}
                          {vendor.features?.includes('leave_management') && (
                            <button
                              onClick={() => handleOpenLeaveConfig(vendor)}
                              className="p-1.5 rounded hover:bg-slate-200 text-indigo-600"
                              title="Leave Management Configuration"
                            >
                              <Shield size={16} />
                            </button>
                          )}
                          <button
                            onClick={() => handleEditClick(vendor)}
                            className="p-1.5 rounded hover:bg-slate-200 text-slate-600"
                            title="Edit Vendor Details"
                          >
                            <Pencil size={16} />
                          </button>
                          <button
                            onClick={() => handleSuspend(vendor.id, vendor.status)}
                            className={`p-1.5 rounded hover:bg-slate-200 ${vendor.status === 'suspended' ? 'text-green-600' : 'text-red-600'}`}
                            title={vendor.status === 'suspended' ? 'Activate' : 'Suspend'}
                          >
                            {vendor.status === 'suspended' ? <Check size={16} /> : <X size={16} />}
                          </button>
                          <button
                            onClick={() => handleViewInvoices(vendor)}
                            className="p-1.5 rounded hover:bg-slate-200 text-blue-600"
                            title="View Invoices"
                          >
                            <DollarSign size={16} />
                          </button>
                          {vendor.admin_username && (
                            <button
                              onClick={() => setPasswordModal({ show: true, username: vendor.admin_username })}
                              className="p-1.5 rounded hover:bg-slate-200 text-slate-600"
                              title={`Reset Password for ${vendor.admin_username}`}
                            >
                              <Lock size={16} />
                            </button>
                          )}
                          <button
                            onClick={() => handlePortableExport(vendor)}
                            className="p-1.5 rounded hover:bg-slate-200 text-indigo-600"
                            title="Portable Export (JSON + Biometrics)"
                          >
                            <Box size={16} />
                          </button>
                          <button
                            onClick={() => handleDeleteVendor(vendor)}
                            className="p-1.5 rounded hover:bg-slate-200 text-red-600"
                            title="Delete Vendor"
                          >
                            <Trash2 size={16} />
                          </button>
                        </div>
                      </td>
                    </tr>
                  )))}
              </tbody>
            </table>
            </div>
          </div>
        </>
      )}

      {activeTab === 'vendor_details' && (
        <div className="bg-white rounded-xl shadow-sm border border-slate-200 p-6">
          {detailViewMode === 'list' && (
            <div>
              <h2 className="text-xl font-bold mb-6 text-slate-800">Select a Vendor to View Details</h2>
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                {vendors.map(vendor => (
                  <div key={vendor.id}
                    onClick={() => {
                      setSelectedVendorForDetail(vendor);
                      fetchVendorEmployees(vendor.id);
                      fetchVendorStudentLogins(vendor.id);
                      fetchVendorFacultyLogins(vendor.id);
                      fetchVendorParents(vendor.id);
                      fetchVendorDevices(vendor.id);
                      fetchVendorDeviceSlots(vendor.id);
                    }}
                    className="p-5 border border-slate-200 rounded-xl cursor-pointer hover:border-indigo-500 hover:shadow-md transition-all group bg-white"
                  >
                    <div className="flex items-start gap-4 mb-3">
                      <div className="w-12 h-12 rounded-full bg-indigo-50 flex items-center justify-center text-indigo-600 font-bold text-lg border border-indigo-100">
                        {vendor.company_name.substring(0, 2).toUpperCase()}
                      </div>
                      <div>
                        <h3 className="font-bold text-slate-800 text-lg group-hover:text-indigo-600 transition-colors">{vendor.company_name}</h3>
                        <p className="text-sm text-slate-500">Serial No. {vendorSerialNumber(vendor.id)} · {vendor.contact_person}</p>
                      </div>
                    </div>
                    <div className="pt-3 border-t border-slate-100 flex justify-between items-center">
                      <span className="text-sm text-slate-500">Employees: <span className="font-semibold text-slate-700">{vendor.employee_count || 0}</span></span>
                      <span className="flex items-center gap-1 text-indigo-600 font-medium text-sm group-hover:translate-x-1 transition-transform">View Details <ArrowRight size={16} /></span>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {detailViewMode === 'vendor' && selectedVendorForDetail && (
            <div>
              <button onClick={() => setDetailViewMode('list')} className="mb-6 flex items-center gap-2 text-slate-500 hover:text-slate-800 font-medium transition-colors">
                <ArrowLeft size={18} /> Back to Vendor List
              </button>
              <div className="flex justify-between items-center mb-8 pb-4 border-b border-slate-100">
                <div>
                  <h2 className="text-2xl font-bold text-slate-800">{selectedVendorForDetail.company_name}</h2>
                  <p className="text-slate-500">Employee Directory</p>
                </div>
                <div className="flex items-center gap-2">
                  <div className="bg-indigo-50 text-indigo-700 px-4 py-2 rounded-lg font-mono text-sm">
                    Serial No: {vendorSerialNumber(selectedVendorForDetail.id)}
                  </div>
                  {selectedVendorForDetail.features?.includes('whatsapp_alerts') && (
                    selectedVendorForDetail.whatsapp_status === 'connected' ? (
                      <div className="bg-emerald-50 text-emerald-700 border border-emerald-200 px-3 py-2 rounded-lg text-xs font-semibold flex items-center gap-1.5 shadow-sm">
                        <span className="w-2 h-2 rounded-full bg-emerald-500 animate-pulse"></span>
                        WhatsApp: +{selectedVendorForDetail.whatsapp_phone || selectedVendorForDetail.phone}
                      </div>
                    ) : (
                      <div className="bg-slate-50 text-slate-500 border border-slate-200 px-3 py-2 rounded-lg text-xs font-medium flex items-center gap-1.5">
                        <span className="w-2 h-2 rounded-full bg-slate-300"></span>
                        WhatsApp: Disconnected
                      </div>
                    )
                  )}
                </div>
              </div>

              {/* Devices Panel */}
              <div className="mb-8 bg-white border border-slate-200 rounded-xl shadow-sm">
                <div className="flex items-center justify-between p-4 border-b border-slate-200">
                  <div>
                    <h3 className="font-bold text-slate-800">Mobile Devices</h3>
                    <p className="text-slate-500 text-sm">Name and track devices for this vendor</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      onClick={() => fetchVendorDevices(selectedVendorForDetail.id)}
                      className="text-xs bg-slate-50 hover:bg-slate-100 border border-slate-200 text-slate-700 px-3 py-1.5 rounded"
                    >
                      Refresh
                    </button>
                  </div>
                </div>
                <div className="p-4">
                  {/* Slot Configuration */}
                  <div className="mb-5">
                    <div className="flex items-center justify-between mb-2">
                      <h4 className="font-semibold text-slate-700">Predefined Places (Slots)</h4>
                      <div className="text-xs text-slate-500">
                        Configure labels shown to mobiles on first login
                        {(() => {
                          const limit = normalizeLimit(selectedVendorForDetail?.max_mobile_devices) ?? normalizeLimit(selectedVendorForDetail?.max_users);
                          const used = (deviceSlots || []).length;
                          return (
                            <span className="ml-3 font-mono text-slate-600">
                              {used} / {limit ?? '∞'}
                            </span>
                          );
                        })()}
                      </div>
                    </div>
                    {(() => {
                      const limit = normalizeLimit(selectedVendorForDetail?.max_mobile_devices) ?? normalizeLimit(selectedVendorForDetail?.max_users);
                      const over = limit != null && (deviceSlots || []).length > limit;
                      if (!over) return null;
                      return (
                        <div className="mb-3 p-3 rounded-lg border border-red-200 bg-red-50 text-red-700 text-sm flex items-center justify-between">
                          <span>Over limit. Reduce places to match plan.</span>
                          <button
                            onClick={async () => {
                              const limit2 = normalizeLimit(selectedVendorForDetail?.max_mobile_devices) ?? normalizeLimit(selectedVendorForDetail?.max_users);
                              const slots = Array.from(deviceSlots || []);
                              const unassigned = slots.filter(s => !s.assigned_device_id);
                              const assigned = slots.filter(s => s.assigned_device_id);
                              const extra = slots.length - (limit2 || 0);
                              const removeList = [];
                              for (let i = 0; i < unassigned.length && removeList.length < extra; i++) removeList.push(unassigned[i]);
                              for (let i = 0; i < assigned.length && removeList.length < extra; i++) removeList.push(assigned[i]);
                              for (const s of removeList) {
                                if (s.assigned_device_id) {
                                  await adminAssignDeviceSlot(selectedVendorForDetail.id, s.assigned_device_id, '');
                                }
                              }
                              const keep = slots.filter(s => !removeList.find(r => (r.slot_name === s.slot_name)));
                              const nextNames = keep.slice(0, limit2).map(s => s.slot_name);
                              await saveDeviceSlots(selectedVendorForDetail.id, nextNames);
                              await fetchVendorDeviceSlots(selectedVendorForDetail.id);
                            }}
                            className="text-xs bg-red-600 text-white px-3 py-1.5 rounded border border-red-600 hover:bg-red-700"
                          >
                            Trim to Limit
                          </button>
                        </div>
                      );
                    })()}
                    <div className="flex gap-2 mb-3">
                      <input
                        className="flex-1 p-2 border rounded text-sm"
                        placeholder="Add place e.g., Office"
                        value={newSlotName}
                        onChange={e => setNewSlotName(e.target.value)}
                      />
                      <button
                        onClick={() => {
                          const name = (newSlotName || '').trim();
                          if (!name) return;
                          const limit = normalizeLimit(selectedVendorForDetail?.max_mobile_devices) ?? normalizeLimit(selectedVendorForDetail?.max_users);
                          const current = (deviceSlots || []).length;
                          if (limit != null && current >= limit) {
                            alert(`You have reached the maximum number of places (${limit}) allowed for this vendor.`);
                            return;
                          }
                          const next = Array.from(new Set([...(deviceSlots || []).map(s => s.slot_name), name]));
                          const trimmed = (limit != null && next.length > limit) ? next.slice(0, limit) : next;
                          saveDeviceSlots(selectedVendorForDetail.id, trimmed);
                          setNewSlotName('');
                        }}
                        className="text-xs bg-indigo-600 text-white px-3 py-1.5 rounded border border-indigo-600 hover:bg-indigo-700"
                      >
                        Add
                      </button>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {(deviceSlots || []).map((s) => (
                        <div key={s.id || s.slot_name} className="flex items-center gap-2 border rounded px-2 py-1 text-sm">
                          <span className="font-mono">{s.slot_name}</span>
                          {s.assigned_device_id && (
                            <span className="text-xs text-green-600">assigned</span>
                          )}
                          <button
                            className="text-xs text-red-600 cursor-pointer hover:opacity-80"
                            title="Delete this place"
                            onClick={() => deletePlaceSlot(selectedVendorForDetail.id, s.slot_name)}
                          >
                            delete
                          </button>
                        </div>
                      ))}
                      {(deviceSlots || []).length === 0 && (
                        <div className="text-slate-400 text-sm">No slots configured</div>
                      )}
                    </div>
                  </div>
                  {/* No manual device entry; devices appear after first mobile login and place selection */}
                  <div className="overflow-x-auto">
                    <table className="min-w-full text-sm">
                      <thead>
                        <tr className="text-left text-slate-500">
                          <th className="p-2">Device ID</th>
                          <th className="p-2">Place</th>
                          <th className="p-2">Status</th>
                          <th className="p-2">Battery</th>
                          <th className="p-2">Geofence (m)</th>
                          <th className="p-2">Registered</th>
                          <th className="p-2">Last Active</th>
                          <th className="p-2"></th>
                        </tr>
                      </thead>
                      <tbody>
                        {vendorDevices.length === 0 ? (
                          <tr>
                            <td colSpan="7" className="p-3 text-slate-400">No devices discovered yet.</td>
                          </tr>
                        ) : vendorDevices.map(d => {
                          const online = isOnline(d.last_active_at);
                          return (
                            <tr key={d.id || d.device_id} className="border-t border-slate-100">
                              <td className="p-2 font-mono">{d.device_id}</td>
                              <td className="p-2">
                                <div className="w-full p-2 border rounded text-sm bg-slate-50 text-slate-700">{d.device_name || '-'}</div>
                              </td>
                              <td className="p-2">
                                <div className={`flex items-center gap-1.5 px-2 py-1 rounded-full text-xs font-medium w-fit ${online ? 'bg-green-50 text-green-700 border border-green-100' : 'bg-slate-50 text-slate-500 border border-slate-100'}`}>
                                  <div className={`w-1.5 h-1.5 rounded-full ${online ? 'bg-green-500 animate-pulse' : 'bg-slate-300'}`}></div>
                                  {online ? 'Online' : 'Offline'}
                                </div>
                              </td>
                              <td className="p-2">
                                {d.battery_level !== null && d.battery_level !== undefined ? (
                                  <div className="flex items-center gap-1 text-slate-600">
                                    <Battery size={14} className={d.battery_level < 20 ? 'text-red-500' : 'text-slate-400'} />
                                    <span className={d.battery_level < 20 ? 'text-red-600 font-bold' : ''}>{Math.round(d.battery_level)}%</span>
                                  </div>
                                ) : '-'}
                              </td>
                              <td className="p-2">
                                <button
                                  onClick={() => {
                                    setGeofenceModal({
                                      show: true,
                                      device: d,
                                      vendorId: selectedVendorForDetail.id,
                                      radius: d.geofence_radius || '',
                                      lat: d.geofence_lat != null ? d.geofence_lat : '',
                                      lng: d.geofence_lng != null ? d.geofence_lng : '',
                                      resetAnchor: false
                                    });
                                  }}
                                  className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-all ${
                                    d.geofence_radius && d.geofence_radius > 0
                                      ? 'bg-blue-50 text-blue-700 border-blue-200 hover:bg-blue-100 hover:border-blue-300'
                                      : 'bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100'
                                  }`}
                                  title="Click to configure geofencing for this device"
                                >
                                  <MapPin size={13} className={d.geofence_radius && d.geofence_radius > 0 ? 'text-blue-600' : 'text-slate-400'} />
                                  {d.geofence_radius && d.geofence_radius > 0 ? (
                                    <span>{d.geofence_radius}m {d.geofence_lat != null ? `(${Number(d.geofence_lat).toFixed(3)}, ${Number(d.geofence_lng).toFixed(3)})` : '(Auto)'}</span>
                                  ) : (
                                    <span>Configure</span>
                                  )}
                                </button>
                              </td>
                              <td className="p-2 text-slate-500">{d.registered_at || '-'}</td>
                              <td className="p-2 text-slate-500" title={d.last_active_at || d.last_login_at}>
                                {d.last_active_at ? new Date(d.last_active_at).toLocaleTimeString() : (d.last_login_at || '-')}
                              </td>
                              <td className="p-2">
                                <div className="flex items-center gap-2">
                                  <button
                                    onClick={() => adminAssignDeviceSlot(selectedVendorForDetail.id, d.device_id, '')}
                                    className="text-xs px-3 py-1.5 rounded border bg-white text-slate-700 border-slate-300 hover:bg-slate-50"
                                    title="Clear place"
                                  >
                                    Clear
                                  </button>
                                  <button
                                    onClick={() => logoutVendorDevice(selectedVendorForDetail.id, d.device_id)}
                                    className="text-xs px-3 py-1.5 rounded border bg-white text-amber-700 border-amber-200 hover:bg-amber-50"
                                    title="Logout this device"
                                  >
                                    Logout
                                  </button>
                                  <button
                                    onClick={() => deleteVendorDevice(selectedVendorForDetail.id, d.device_id)}
                                    className="text-xs px-3 py-1.5 rounded border bg-white text-red-600 border-red-200 hover:bg-red-50"
                                    title="Delete this device"
                                  >
                                    Delete
                                  </button>
                                  <SearchableSelect
                                    value=""
                                    onChange={(e) => {
                                      const name = (e.target.value || '').trim();
                                      if (!name) return;
                                      adminAssignDeviceSlot(selectedVendorForDetail.id, d.device_id, name);
                                    }}
                                    className="text-xs px-2 py-1.5 border rounded bg-white text-slate-700 border-slate-300"
                                    title="Assign from predefined places"
                                  >
                                    <option value="">Assign to…</option>
                                    {(deviceSlots || []).map(s => (
                                      <option key={s.slot_name} value={s.slot_name}>{s.slot_name}</option>
                                    ))}
                                  </SearchableSelect>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              </div>

              {vendorEmployees.length === 0 ? (
                <div className="text-center py-12 text-slate-400 bg-slate-50 rounded-xl border border-dashed border-slate-200">
                  No employees found for this vendor.
                </div>
              ) : (
                <>
                  <div className="flex justify-end gap-3 mb-3">
                    <button onClick={handleExportEmployees} className="text-xs bg-blue-50 text-blue-600 px-3 py-1.5 rounded border border-blue-200">Export CSV</button>
                    <label className="text-xs bg-slate-50 text-slate-700 px-3 py-1.5 rounded border border-slate-200 cursor-pointer">
                      Import CSV
                      <input type="file" accept=".csv,text/csv" className="hidden" onChange={e => handleImportEmployees(e.target.files?.[0])} />
                    </label>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-3 lg:grid-cols-4 gap-6">
                    {vendorEmployees.map(emp => (
                      <div key={emp.id}
                        onClick={() => fetchEmployeeReport(selectedVendorForDetail.id, emp)}
                        className="bg-white rounded-xl overflow-hidden border border-slate-200 cursor-pointer hover:shadow-lg hover:border-indigo-300 transition-all group"
                      >
                        <div className="h-48 bg-slate-100 w-full overflow-hidden relative">
                          {emp.face_image ? (
                            <img src={emp.face_image.startsWith('data:') ? emp.face_image : `data:image/jpeg;base64,${emp.face_image}`} alt={emp.name} className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-500" />
                          ) : (
                            <div className="w-full h-full flex flex-col items-center justify-center text-slate-400">
                              <User size={48} className="mb-2 opacity-20" />
                              <span className="text-xs uppercase tracking-wide">No Photo</span>
                            </div>
                          )}
                          <div className="absolute inset-0 bg-gradient-to-t from-black/50 to-transparent opacity-0 group-hover:opacity-100 transition-opacity flex items-end justify-center pb-4">
                            <span className="text-white font-medium text-sm flex items-center gap-2"><Eye size={14} /> View Report</span>
                          </div>
                        </div>
                        <div className="p-4">
                          <h3 className="font-bold text-lg text-slate-800 mb-1">{emp.name}</h3>
                          <p className="text-sm text-slate-500 mb-2">{emp.designation || 'No Designation'}</p>
                          <span className="text-xs bg-slate-100 text-slate-600 px-2 py-1 rounded-full border border-slate-200">{emp.department || 'General'}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </>
              )}

              <div className="mt-12 pt-8 border-t border-slate-200">
                <div className="flex items-center justify-between mb-6">
                  <div>
                    <h3 className="text-xl font-bold text-slate-800 flex items-center gap-2">
                      <Users size={20} className="text-indigo-600" />
                      Faculty Logins
                    </h3>
                    <p className="text-sm text-slate-500 mt-1">Faculty accounts created via Excel upload (bulk_attendance feature)</p>
                  </div>
                  <button
                    onClick={() => fetchVendorFacultyLogins(selectedVendorForDetail.id)}
                    className="flex items-center gap-2 px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg border border-slate-200 transition-all font-medium text-sm"
                  >
                    <RefreshCw size={14} /> Refresh
                  </button>
                </div>

                {vendorFacultyLogins.length === 0 ? (
                  <div className="text-center py-10 text-slate-400 bg-slate-50/50 rounded-2xl border border-dashed border-slate-200">
                    <Users size={40} className="mx-auto mb-3 opacity-20" />
                    <p className="text-sm">No faculty logins yet. Upload a teacher Excel from People Management.</p>
                  </div>
                ) : (
                  <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-sm">
                        <thead>
                          <tr className="bg-slate-50/50 text-slate-600 border-b border-slate-200">
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Email (Username)</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Initial Password</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Last Login</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Status</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {vendorFacultyLogins.map((login, idx) => (
                            <tr key={idx} className="hover:bg-indigo-50/30 transition-colors">
                              <td className="p-4">
                                <span className="font-mono font-bold text-indigo-600 bg-indigo-50 px-2 py-1 rounded text-xs">{login.username}</span>
                              </td>
                              <td className="p-4">
                                <code className="bg-amber-50 text-amber-700 px-2 py-1 rounded font-mono font-bold text-xs border border-amber-100">
                                  {login.password_plain || '••••••••'}
                                </code>
                              </td>
                              <td className="p-4 text-slate-500 font-mono text-xs">{login.last_login || 'Never'}</td>
                              <td className="p-4">
                                {login.status === 'DEFAULT' ? (
                                  <span className="flex items-center gap-1.5 text-amber-600 text-xs font-bold">
                                    <div className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse"></div>
                                    First Login Pending
                                  </span>
                                ) : (
                                  <span className="flex items-center gap-1.5 text-green-600 text-xs font-bold">
                                    <div className="w-1.5 h-1.5 rounded-full bg-green-500"></div>
                                    Password Set
                                  </span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>

              <div className="mt-12 pt-8 border-t border-slate-200">
                <div className="flex items-center justify-between mb-6">
                  <div>
                    <h3 className="text-xl font-bold text-slate-800 flex items-center gap-2">
                      <Lock size={20} className="text-blue-600" />
                      Student Web Logins
                    </h3>
                    <p className="text-sm text-slate-500 mt-1">View and manage student credentials (plain-text passwords visible here)</p>
                  </div>
                  <button
                    onClick={() => fetchVendorStudentLogins(selectedVendorForDetail.id)}
                    className="flex items-center gap-2 px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg border border-slate-200 transition-all font-medium text-sm"
                  >
                    <RefreshCw size={14} /> Refresh Logins
                  </button>
                </div>

                {vendorStudentLogins.length === 0 ? (
                  <div className="text-center py-16 text-slate-400 bg-slate-50/50 rounded-2xl border border-dashed border-slate-200">
                    <User size={48} className="mx-auto mb-3 opacity-20" />
                    <p>No student logins generated yet for this vendor.</p>
                  </div>
                ) : (
                  <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-sm">
                        <thead>
                          <tr className="bg-slate-50/50 text-slate-600 border-b border-slate-200">
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Student ID</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Full Name</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Initial Password</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Last Login</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Status</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {vendorStudentLogins.map((login, idx) => (
                            <tr key={idx} className="hover:bg-blue-50/30 transition-colors group">
                              <td className="p-4">
                                <span className="font-mono font-bold text-blue-600 bg-blue-50 px-2 py-1 rounded">{login.username}</span>
                              </td>
                              <td className="p-4 font-medium text-slate-700">{login.full_name || '-'}</td>
                              <td className="p-4">
                                <div className="flex items-center gap-2">
                                  <code className="bg-amber-50 text-amber-700 px-2 py-1 rounded font-mono font-bold text-xs border border-amber-100">
                                    {login.password_plain || '********'}
                                  </code>
                                </div>
                              </td>
                              <td className="p-4 text-slate-500 font-mono text-xs">{login.last_login || 'Never'}</td>
                              <td className="p-4">
                                {login.password_plain ? (
                                  <span className="flex items-center gap-1.5 text-amber-600 text-xs font-bold">
                                    <div className="w-1.5 h-1.5 rounded-full bg-amber-500 animate-pulse"></div>
                                    First Login Pending
                                  </span>
                                ) : (
                                  <span className="flex items-center gap-1.5 text-green-600 text-xs font-bold">
                                    <div className="w-1.5 h-1.5 rounded-full bg-green-500"></div>
                                    Password Changed
                                  </span>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>

              <div className="mt-12 pt-8 border-t border-slate-200">
                <div className="flex items-center justify-between mb-6">
                  <div>
                    <h3 className="text-xl font-bold text-slate-800 flex items-center gap-2">
                      <Users size={20} className="text-indigo-600" />
                      Registered Parents
                    </h3>
                    <p className="text-sm text-slate-500 mt-1">View parents who have registered their faces for leave validation</p>
                  </div>
                  <button
                    onClick={() => fetchVendorParents(selectedVendorForDetail.id)}
                    className="flex items-center gap-2 px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg border border-slate-200 transition-all font-medium text-sm"
                  >
                    <RefreshCw size={14} /> Refresh Parents
                  </button>
                </div>

                {vendorParents.length === 0 ? (
                  <div className="text-center py-16 text-slate-400 bg-slate-50/50 rounded-2xl border border-dashed border-slate-200">
                    <Users size={48} className="mx-auto mb-3 opacity-20" />
                    <p>No parents registered yet for this vendor.</p>
                  </div>
                ) : (
                  <div className="bg-white border border-slate-200 rounded-2xl shadow-sm overflow-hidden">
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-sm">
                        <thead>
                          <tr className="bg-slate-50/50 text-slate-600 border-b border-slate-200">
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Parent Name</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Student Linked</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Contact Phone</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Registration Date</th>
                            <th className="p-4 font-bold uppercase tracking-wider text-[10px]">Photo</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {vendorParents.map((parent, idx) => (
                            <tr key={idx} className="hover:bg-indigo-50/30 transition-colors group">
                              <td className="p-4">
                                <span className="font-medium text-slate-700">{parent.username}</span>
                              </td>
                              <td className="p-4">
                                <div className="flex flex-col">
                                  <span className="font-bold text-slate-800">{parent.student_name || 'Unknown'}</span>
                                  <span className="text-xs text-slate-500 font-mono">{parent.student_number}</span>
                                </div>
                              </td>
                              <td className="p-4 text-slate-600">{parent.contact_phone || '-'}</td>
                              <td className="p-4 text-slate-500 font-mono text-xs">{parent.created_at || '-'}</td>
                              <td className="p-4">
                                {parent.face_image ? (
                                  <div className="w-10 h-10 rounded-lg overflow-hidden border border-slate-200">
                                    <img src={parent.face_image} alt={parent.username} className="w-full h-full object-cover" />
                                  </div>
                                ) : (
                                  <div className="w-10 h-10 rounded-lg bg-slate-100 flex items-center justify-center text-slate-400">
                                    <User size={16} />
                                  </div>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          {detailViewMode === 'employee' && selectedEmployeeForDetail && (
            <div>
              <button onClick={() => setDetailViewMode('vendor')} className="mb-6 flex items-center gap-2 text-slate-500 hover:text-slate-800 font-medium transition-colors">
                <ArrowLeft size={18} /> Back to {selectedVendorForDetail.company_name}
              </button>

              <div className="flex flex-col lg:flex-row gap-6">
                {/* Employee Profile Card */}
                <div className="w-full lg:w-1/3 bg-white border border-slate-200 rounded-xl p-6 h-fit shadow-sm">
                  <div className="aspect-square rounded-xl overflow-hidden bg-slate-100 mb-6 border border-slate-100">
                    {selectedEmployeeForDetail.face_image ? (
                      <img src={selectedEmployeeForDetail.face_image.startsWith('data:') ? selectedEmployeeForDetail.face_image : `data:image/jpeg;base64,${selectedEmployeeForDetail.face_image}`} alt={selectedEmployeeForDetail.name} className="w-full h-full object-cover" />
                    ) : (
                      <div className="flex items-center justify-center h-full text-slate-400 bg-slate-50">
                        <User size={64} className="opacity-20" />
                      </div>
                    )}
                  </div>
                  {(() => {
                    try {
                      const custom = typeof selectedEmployeeForDetail.custom_data === 'string'
                        ? JSON.parse(selectedEmployeeForDetail.custom_data)
                        : selectedEmployeeForDetail.custom_data || {};
                      const imgs = custom && custom.face_images_list && Array.isArray(custom.face_images_list) ? custom.face_images_list : [];
                      if (imgs.length === 0) return null;
                      return (
                        <div className="grid grid-cols-2 gap-3 mb-6">
                          {imgs.slice(0, 2).map((b64, idx) => (
                            <div key={idx} className="aspect-square rounded-lg overflow-hidden bg-slate-100 border border-slate-100">
                              <img src={`data:image/jpeg;base64,${b64}`} alt={`side ${idx + 1}`} className="w-full h-full object-cover" />
                            </div>
                          ))}
                        </div>
                      );
                    } catch (e) { return null; }
                  })()}
                  <h2 className="text-2xl font-bold text-slate-800 mb-1">{selectedEmployeeForDetail.name}</h2>
                  <p className="text-slate-500 mb-6 font-medium">{selectedEmployeeForDetail.designation}</p>

                  <div className="space-y-4">
                    {(() => {
                      let reg = [];
                      try {
                        reg = Array.isArray(selectedVendorForDetail.registration_config)
                          ? selectedVendorForDetail.registration_config
                          : JSON.parse(selectedVendorForDetail.registration_config || '[]');
                      } catch (e) { reg = []; }
                      return reg && reg.length > 0 ? (
                        reg
                          .filter(field => field.enabled !== false && field.field !== 'student_id')
                          .map((field, index) => {
                            const val = (() => {
                              let custom = {};
                              try {
                                custom = typeof selectedEmployeeForDetail.custom_data === 'string'
                                  ? JSON.parse(selectedEmployeeForDetail.custom_data)
                                  : selectedEmployeeForDetail.custom_data || {};
                              } catch (e) { }

                              if (custom[field.field]) return custom[field.field];
                              if (selectedEmployeeForDetail[field.field]) return selectedEmployeeForDetail[field.field];
                              return '-';
                            })();

                            return (
                              <div key={index} className="flex justify-between items-center border-b border-slate-100 pb-3">
                                <span className="text-slate-500 text-sm">{field.label || field.field}</span>
                                <span className="font-semibold text-slate-700">{val}</span>
                              </div>
                            );
                          })
                      ) : (
                        <>
                          <div className="flex justify-between items-center border-b border-slate-100 pb-3">
                            <span className="text-slate-500 text-sm">Department</span>
                            <span className="font-semibold text-slate-700">{selectedEmployeeForDetail.department}</span>
                          </div>
                          <div className="flex justify-between items-center border-b border-slate-100 pb-3">
                            <span className="text-slate-500 text-sm">Phone</span>
                            <span className="font-semibold text-slate-700">{selectedEmployeeForDetail.phone || 'N/A'}</span>
                          </div>
                          <div className="flex justify-between items-center border-b border-slate-100 pb-3">
                            <span className="text-slate-500 text-sm">Daily Wage</span>
                            <span className="font-semibold text-slate-700">₹{selectedEmployeeForDetail.daily_wage || 0}</span>
                          </div>
                        </>
                      );
                    })()}
                    <div className="mt-4 pt-4 border-t border-slate-100">
                      <h4 className="text-xs font-bold text-slate-400 uppercase tracking-wider mb-3">Student Login Credentials</h4>
                      <div className="space-y-3">
                        <div className="flex justify-between items-center">
                          <span className="text-slate-500 text-sm">Student ID (Username)</span>
                          <span className="font-mono font-bold text-blue-700 bg-blue-100 px-3 py-1 rounded border border-blue-200 shadow-sm">
                            {selectedEmployeeForDetail.student_username || '-'}
                          </span>
                        </div>
                        <div className="flex justify-between items-center">
                          <span className="text-slate-500 text-sm">Password (Visible)</span>
                          <span className="font-mono font-bold text-amber-700 bg-amber-100 px-3 py-1 rounded border border-amber-200 shadow-sm">
                            {selectedEmployeeForDetail.password_plain || '-'}
                          </span>
                        </div>
                        <div className="flex justify-between items-center">
                          <span className="text-slate-500 text-sm">Mobile Number</span>
                          <span className="font-semibold text-slate-700 text-sm">{selectedEmployeeForDetail.phone || '-'}</span>
                        </div>
                      </div>
                    </div>

                    {/* Parent Section */}
                    {selectedEmployeeForDetail.parent_face && (
                      <div className="mt-4 pt-4 border-t border-slate-100">
                        <h4 className="text-xs font-bold text-slate-400 uppercase tracking-wider mb-3">Parent/Guardian Face</h4>
                        <div className="flex gap-4 items-center">
                          <div className="w-24 h-24 rounded-xl overflow-hidden bg-slate-100 border border-slate-100 shadow-sm">
                            <img
                              src={selectedEmployeeForDetail.parent_face.startsWith('data:') ? selectedEmployeeForDetail.parent_face : `data:image/jpeg;base64,${selectedEmployeeForDetail.parent_face}`}
                              alt="Parent"
                              className="w-full h-full object-cover"
                            />
                          </div>
                          <div className="space-y-1">
                            <div className="text-xs text-slate-400 font-bold uppercase tracking-tight">Name</div>
                            <div className="font-bold text-slate-800">{selectedEmployeeForDetail.parent_name || 'N/A'}</div>
                            <div className="text-xs text-slate-400 font-bold uppercase tracking-tight mt-1">Phone</div>
                            <div className="text-sm font-medium text-slate-600">{selectedEmployeeForDetail.parent_phone || 'N/A'}</div>
                          </div>
                        </div>
                      </div>
                    )}

                    <div className="mt-4 pt-4 border-t border-slate-100">
                      <div className="flex justify-between items-center pb-1">
                        <span className="text-slate-500 text-sm">Vendor Name</span>
                        <span className="font-semibold text-slate-700">{selectedVendorForDetail.company_name}</span>
                      </div>
                    </div>
                  </div>
                </div>

                {/* Report Section */}
                <div className="flex-1">
                  <div className="bg-slate-800 text-white rounded-xl p-6 mb-6">
                    <h3 className="text-lg font-bold mb-4 flex justify-between items-center">
                      Performance Report
                    </h3>
                    <div className="flex items-center gap-4 bg-slate-700/50 p-3 rounded-lg border border-slate-600">
                      <div className="flex items-center gap-2">
                        <Calendar size={16} className="text-slate-400" />
                        <input
                          type="date"
                          value={reportDateRange.start}
                          onChange={(e) => {
                            setReportDateRange(prev => ({ ...prev, start: e.target.value }));
                            // Trigger refetch if needed or let user click a button.
                            // For better UX, we can add a "Update" button or use useEffect.
                            // Since fetch is manual, we'll add an update button.
                          }}
                          className="bg-transparent text-sm text-white focus:outline-none [&::-webkit-calendar-picker-indicator]:invert"
                        />
                      </div>
                      <span className="text-slate-500">-</span>
                      <div className="flex items-center gap-2">
                        <input
                          type="date"
                          value={reportDateRange.end}
                          onChange={(e) => setReportDateRange(prev => ({ ...prev, end: e.target.value }))}
                          className="bg-transparent text-sm text-white focus:outline-none [&::-webkit-calendar-picker-indicator]:invert"
                        />
                      </div>
                      <button
                        onClick={() => fetchEmployeeReport(selectedVendorForDetail.id, selectedEmployeeForDetail)}
                        className="ml-auto bg-indigo-500 hover:bg-indigo-600 text-white text-xs px-3 py-1.5 rounded-md transition-colors font-medium"
                      >
                        Update Report
                      </button>
                    </div>
                  </div>

                  {employeeReport ? (
                    <div className="grid grid-cols-2 gap-4">
                      {['school', 'college', 'school_college_bulk_attendance', 'tuition_bulk_attendance', 'tuition'].includes(selectedVendorForDetail?.vertical) ? (
                        <>
                          <div className="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                            <div className="text-slate-500 text-sm mb-1">Days Present</div>
                            <div className="text-3xl font-bold text-green-600">
                              {(() => {
                                const att = employeeReport.attendance || [];
                                const days = new Set(att.map(l => new Date((l.timestamp || '').replace(' ', 'T')).toDateString()));
                                return days.size;
                              })()}
                            </div>
                            <div className="text-xs text-slate-400 mt-2">Days with activity</div>
                          </div>
                          <div className="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                            <div className="text-slate-500 text-sm mb-1">Late Marks</div>
                            <div className="text-3xl font-bold text-orange-500">
                              {(() => {
                                const att = employeeReport.attendance || [];
                                return att.filter(l => l.is_late === 1 || l.is_late === true || l.is_late === '1').length;
                              })()}
                            </div>
                            <div className="text-xs text-slate-400 mt-2">Check-ins after grace period</div>
                          </div>
                        </>
                      ) : (
                        <>
                          <div className="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                            <div className="text-slate-500 text-sm mb-1">Total Hours Worked</div>
                            <div className="text-3xl font-bold text-indigo-600">{employeeReport.total_hours_str}</div>
                            <div className="text-xs text-slate-400 mt-2">Recorded duration</div>
                          </div>
                          <div className="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                            <div className="text-slate-500 text-sm mb-1">Days Present</div>
                            <div className="text-3xl font-bold text-green-600">{employeeReport.days_present}</div>
                            <div className="text-xs text-slate-400 mt-2">Days with activity</div>
                          </div>
                          <div className="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                            <div className="text-slate-500 text-sm mb-1">Late Marks</div>
                            <div className="text-3xl font-bold text-orange-500">{employeeReport.late_marks_count}</div>
                            <div className="text-xs text-slate-400 mt-2">Check-ins after grace period</div>
                          </div>
                          <div className="bg-white p-6 rounded-xl shadow-sm border border-slate-200">
                            <div className="text-slate-500 text-sm mb-1">Estimated Payout</div>
                            <div className="text-3xl font-bold text-slate-800">₹{employeeReport.final_payout}</div>
                            <div className="text-xs text-slate-400 mt-2">Based on daily wage</div>
                          </div>
                        </>
                      )}
                      <div className="col-span-2 bg-blue-50 p-4 rounded-xl border border-blue-100 mt-2">
                        <div className="flex gap-2 items-start">
                          <div className="p-1 bg-blue-100 rounded text-blue-600 mt-0.5">
                            <Shield size={16} />
                          </div>
                          <div>
                            <h4 className="font-bold text-blue-800 text-sm">Super Admin View</h4>
                            <p className="text-blue-600 text-xs mt-1">
                              This report is generated using the vendor's context. You are seeing exactly what the vendor sees in their dashboard.
                            </p>
                          </div>
                        </div>
                      </div>
                    </div>
                  ) : (
                    <div className="bg-white rounded-xl shadow-sm border border-slate-200 p-12 text-center">
                      <div className="animate-spin w-8 h-8 border-4 border-indigo-500 border-t-transparent rounded-full mx-auto mb-4"></div>
                      <p className="text-slate-500">Generating Report...</p>
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {activeTab === 'maintenance' && (
        <div className="space-y-6">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
              <div className="flex items-center gap-4 mb-4">
                <div className="p-3 bg-indigo-50 rounded-lg text-indigo-600">
                  <Database size={24} />
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-800">Global Data Archival</h3>
                  <p className="text-slate-500 text-sm">Manage storage by moving old records to the backup database.</p>
                </div>
              </div>
              <div className="space-y-4">
                <div className="flex items-center justify-between p-4 bg-slate-50 rounded-lg border border-slate-100">
                  <div>
                    <div className="font-bold text-slate-700">Manual Archive Trigger</div>
                    <div className="text-xs text-slate-500">Force the archival process to run across all vendors now.</div>
                  </div>
                  <button
                    onClick={handleManualArchival}
                    className="flex items-center gap-2 bg-indigo-600 hover:bg-indigo-700 text-white px-4 py-2 rounded-lg text-sm font-medium transition-colors"
                  >
                    <RefreshCw size={16} /> Run Archival
                  </button>
                </div>
                <div className="flex items-center justify-between p-4 bg-slate-50 rounded-lg border border-slate-100">
                  <div>
                    <div className="font-bold text-slate-700">Download Backup DB</div>
                    <div className="text-xs text-slate-500">Download the entire backup database file (SQLite format).</div>
                  </div>
                  <button
                    onClick={handleDownloadArchivalBackup}
                    className="flex items-center gap-2 bg-green-600 hover:bg-green-700 text-white px-4 py-2 rounded-lg text-sm font-medium transition-colors"
                  >
                    <Download size={16} /> Download .db
                  </button>
                </div>
              </div>
            </div>

            <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
              <div className="flex items-center gap-4 mb-4">
                <div className="p-3 bg-red-50 rounded-lg text-red-600">
                  <Trash2 size={24} />
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-800">Archive Cleanup</h3>
                  <p className="text-slate-500 text-sm">Permanently wipe archived data for specific vendors.</p>
                </div>
              </div>
              <div className="overflow-hidden border border-slate-100 rounded-lg">
                <div className="max-h-[300px] overflow-auto">
                  <table className="w-full text-left text-sm">
                    <thead className="bg-slate-50 text-slate-600 sticky top-0 border-b border-slate-100">
                      <tr>
                        <th className="p-3 font-semibold">Vendor</th>
                        <th className="p-3 font-semibold text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {vendors.map(v => (
                        <tr key={v.id} className="border-b border-slate-50 last:border-0 hover:bg-slate-50 transition-colors">
                          <td className="p-3 font-medium text-slate-700">{v.company_name}</td>
                          <td className="p-3 text-right">
                            <button
                              onClick={() => handleWipeVendorArchivedData(v.id, v.company_name)}
                              className="text-red-600 hover:text-red-700 font-medium text-xs bg-red-50 hover:bg-red-100 px-3 py-1.5 rounded transition-colors"
                            >
                              Wipe Archive
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            <div className="bg-white p-6 rounded-xl border border-slate-200 shadow-sm">
              <div className="flex items-center gap-4 mb-4">
                <div className="p-3 bg-amber-50 rounded-lg text-amber-600">
                  <Upload size={24} />
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-800">Disaster Recovery (Restore)</h3>
                  <p className="text-slate-500 text-sm">Upload a backup SQLite database to merge its data into the primary system.</p>
                </div>
              </div>

              {/* Full System Backup Section */}
              <div className="bg-slate-50 p-4 rounded-lg border border-slate-200 mb-4 flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <div className="p-2 bg-indigo-100 rounded-lg text-indigo-600">
                    <Download size={20} />
                  </div>
                  <div>
                    <h4 className="font-bold text-slate-800 text-sm">Full System Backup</h4>
                    <p className="text-slate-500 text-xs">Download a complete copy of all vendors, employees, and settings.</p>
                  </div>
                </div>
                <button
                  onClick={handleDownloadFullBackup}
                  disabled={loading}
                  className="px-4 py-2 bg-indigo-600 text-white rounded-lg text-sm font-medium hover:bg-indigo-700 transition-colors flex items-center gap-2 shadow-sm"
                >
                  <Download size={16} />
                  Download .db
                </button>
              </div>

              <div className="space-y-4">
                <div className="p-4 bg-amber-50 rounded-lg border border-amber-100 mb-2">
                  <div className="flex gap-2">
                    <Shield size={16} className="text-amber-600 mt-1 shrink-0" />
                    <div className="text-xs text-amber-700">
                      <b>Idempotent Merge:</b> This process will add missing records from the backup. Existing records with the same IDs will <b>not</b> be overwritten. This is safe to run multiple times.
                    </div>
                  </div>
                </div>
                <div className="flex flex-col gap-3">
                  <label className="flex flex-col items-center justify-center border-2 border-dashed border-slate-200 rounded-xl p-6 cursor-pointer hover:bg-slate-50 transition-colors text-center">
                    <div className="p-2 bg-slate-100 rounded-full text-slate-500 mb-2">
                      <Upload size={20} />
                    </div>
                    <span className="text-sm font-medium text-slate-700">Click to upload backup .db or .sqlite</span>
                    <span className="text-xs text-slate-400 mt-1">Maximum file size: 500MB</span>
                    <input
                      type="file"
                      accept=".db,.sqlite"
                      className="hidden"
                      onChange={(e) => {
                        const file = e.target.files?.[0];
                        if (file) handleRestoreDatabase(file);
                        e.target.value = ''; // Reset for next selection
                      }}
                    />
                  </label>
                </div>
              </div>
            </div>
          </div>

          <div className="bg-amber-50 border border-amber-200 rounded-xl p-4 flex gap-3">
            <Shield className="text-amber-600 mt-0.5" size={20} />
            <div>
              <h4 className="font-bold text-amber-800 text-sm">SuperAdmin Maintenance Notice</h4>
              <p className="text-amber-700 text-xs mt-1">
                Archival happens automatically based on per-vendor retention settings.
                Manual triggers are intended for immediate storage space recovery.
                Wiping data here deletes it permanently from the backup database.
              </p>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'fleet_map' && (
        <FleetMapTab userToken={user?.token} />
      )}

      {activeTab === 'app_updates' && (
        <div className="space-y-6">
          {/* Header & Overview */}
          <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 bg-white p-6 rounded-2xl border border-slate-200 shadow-sm">
            <div>
              <div className="flex items-center gap-3">
                <div className="p-2.5 bg-indigo-50 text-indigo-600 rounded-xl">
                  <UploadCloud size={24} />
                </div>
                <div>
                  <h2 className="text-xl font-bold text-slate-800">Over-The-Air (OTA) APK Releases</h2>
                  <p className="text-sm text-slate-500">
                    Remotely deploy and auto-update APK builds on all wall-mounted attendance kiosks and tablets in the background.
                  </p>
                </div>
              </div>
            </div>
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={() => { fetchApkReleases(); fetchApkDeviceStatuses(); }}
                disabled={isLoadingApkReleases}
                className="flex items-center gap-2 px-4 py-2 border border-slate-300 text-slate-700 rounded-xl hover:bg-slate-50 font-medium text-sm transition-all"
              >
                <RefreshCw size={16} className={isLoadingApkReleases ? "animate-spin" : ""} />
                Refresh
              </button>
              {latestApkRelease && (
                <button
                  type="button"
                  onClick={handleBroadcastUpdate}
                  disabled={isBroadcastingUpdate}
                  className="flex items-center gap-2 px-5 py-2 bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-700 hover:to-violet-700 text-white rounded-xl shadow-md font-semibold text-sm transition-all"
                >
                  <Send size={16} />
                  {isBroadcastingUpdate ? "Broadcasting..." : "Broadcast Update to Kiosks"}
                </button>
              )}
            </div>
          </div>

          {/* Broadcast Status Banner */}
          {broadcastStatus && (
            <div className={`p-4 rounded-xl border flex items-center gap-3 text-sm font-medium ${
              broadcastStatus.type === 'success'
                ? 'bg-emerald-50 border-emerald-200 text-emerald-800'
                : 'bg-rose-50 border-rose-200 text-rose-800'
            }`}>
              {broadcastStatus.type === 'success' ? <Check size={18} /> : <AlertCircle size={18} />}
              <span>{broadcastStatus.message}</span>
            </div>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {/* Live Active Release Card */}
            <div className="lg:col-span-1 bg-gradient-to-br from-slate-900 to-indigo-950 text-white p-6 rounded-2xl shadow-md border border-slate-800 flex flex-col justify-between">
              <div>
                <div className="flex items-center justify-between mb-4">
                  <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">
                    <span className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
                    Live Production Release
                  </span>
                  <Box size={20} className="text-indigo-300" />
                </div>

                {latestApkRelease ? (
                  <div className="space-y-4">
                    <div>
                      <div className="text-3xl font-extrabold tracking-tight text-white">
                        v{latestApkRelease.version_name}
                      </div>
                      <div className="text-xs text-indigo-200 mt-1">
                        Build Code: <span className="font-mono font-semibold text-white">{latestApkRelease.version_code}</span>
                      </div>
                    </div>

                    <div className="space-y-2 py-3 border-y border-slate-800 text-xs text-slate-300">
                      <div className="flex justify-between">
                        <span className="text-slate-400">File Name:</span>
                        <span className="font-mono text-slate-200 truncate max-w-[180px]">{latestApkRelease.file_name}</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-400">File Size:</span>
                        <span className="font-semibold text-slate-200">{(latestApkRelease.file_size / (1024 * 1024)).toFixed(2)} MB</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-400">Published:</span>
                        <span>{latestApkRelease.created_at ? new Date(latestApkRelease.created_at).toLocaleString() : 'N/A'}</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-slate-400">Force Update:</span>
                        <span className={latestApkRelease.force_update ? "text-amber-400 font-semibold" : "text-slate-400"}>
                          {latestApkRelease.force_update ? "Yes (Mandatory)" : "No (Normal)"}
                        </span>
                      </div>
                    </div>

                    {latestApkRelease.release_notes && (
                      <div>
                        <span className="text-xs font-semibold text-indigo-300 uppercase tracking-wider block mb-1">Release Notes:</span>
                        <p className="text-xs text-slate-300 bg-slate-900/60 p-3 rounded-lg border border-slate-800/80 max-h-24 overflow-y-auto whitespace-pre-wrap">
                          {latestApkRelease.release_notes}
                        </p>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="text-center py-12">
                    <AlertCircle size={36} className="mx-auto text-slate-500 mb-2" />
                    <p className="text-slate-400 text-sm">No APK releases published yet.</p>
                    <p className="text-xs text-slate-500 mt-1">Upload your first APK to start OTA auto-updates.</p>
                  </div>
                )}
              </div>

              {latestApkRelease && (
                <div className="mt-6 pt-4 border-t border-slate-800/80">
                  <a
                    href={`${API_URL}/public/app/download/latest`}
                    target="_blank"
                    rel="noreferrer"
                    className="w-full flex items-center justify-center gap-2 py-2.5 bg-white/10 hover:bg-white/20 text-white rounded-xl text-xs font-semibold transition-all border border-white/10"
                  >
                    <Download size={14} />
                    Direct Download Latest APK
                  </a>
                </div>
              )}
            </div>

            {/* Upload New APK Release Form */}
            <div className="lg:col-span-2 bg-white p-6 rounded-2xl border border-slate-200 shadow-sm">
              <h3 className="text-lg font-bold text-slate-800 mb-1 flex items-center gap-2">
                <Upload size={18} className="text-indigo-600" />
                Upload New APK Release
              </h3>
              <p className="text-xs text-slate-500 mb-5">
                Upload your compiled <code className="bg-slate-100 px-1 py-0.5 rounded text-indigo-600">.apk</code> file.
                Once uploaded, connected kiosks will download it in the background and auto-apply when idle.
              </p>

              <form onSubmit={handleUploadApk} className="space-y-4">
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div>
                    <label className="block text-xs font-semibold text-slate-700 mb-1">
                      Version Code (Integer) <span className="text-slate-400 font-normal">(Optional — Auto-detected)</span>
                    </label>
                    <input
                      type="number"
                      min="1"
                      placeholder="Auto-detected from APK"
                      value={apkFormData.version_code}
                      onChange={(e) => setApkFormData({ ...apkFormData, version_code: e.target.value })}
                      className="w-full px-3 py-2 border border-slate-300 rounded-xl text-sm focus:ring-2 focus:ring-indigo-500 focus:outline-none placeholder:text-slate-400"
                    />
                    <span className="text-[10px] text-slate-400 mt-0.5 block">
                      Leave blank to auto-read the exact version code inside the APK binary.
                    </span>
                  </div>

                  <div>
                    <label className="block text-xs font-semibold text-slate-700 mb-1">
                      Version Name (Semantic) <span className="text-slate-400 font-normal">(Optional — Auto-detected)</span>
                    </label>
                    <input
                      type="text"
                      placeholder="Auto-detected from APK"
                      value={apkFormData.version_name}
                      onChange={(e) => setApkFormData({ ...apkFormData, version_name: e.target.value })}
                      className="w-full px-3 py-2 border border-slate-300 rounded-xl text-sm focus:ring-2 focus:ring-indigo-500 focus:outline-none placeholder:text-slate-400"
                    />
                    <span className="text-[10px] text-slate-400 mt-0.5 block">
                      Leave blank to auto-read the exact version name inside the APK binary.
                    </span>
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    Select APK File (.apk) *
                  </label>
                  <div className="flex items-center justify-center w-full">
                    <label className="flex flex-col items-center justify-center w-full h-28 border-2 border-slate-300 border-dashed rounded-2xl cursor-pointer bg-slate-50 hover:bg-slate-100 transition-colors">
                      <div className="flex flex-col items-center justify-center pt-5 pb-6">
                        <UploadCloud className="w-8 h-8 mb-2 text-indigo-500" />
                        <p className="text-xs text-slate-600">
                          <span className="font-semibold text-indigo-600">Click to browse</span> or drag and drop
                        </p>
                        <p className="text-[11px] text-slate-400 mt-0.5">
                          {apkFormData.file ? (
                            <span className="font-semibold text-emerald-600">{apkFormData.file.name} ({(apkFormData.file.size / (1024 * 1024)).toFixed(2)} MB)</span>
                          ) : (
                            "Android Package (.apk) up to 150 MB"
                          )}
                        </p>
                      </div>
                      <input
                        type="file"
                        accept=".apk"
                        required
                        className="hidden"
                        onChange={(e) => {
                          if (e.target.files?.[0]) {
                            setApkFormData({ ...apkFormData, file: e.target.files[0] });
                          }
                        }}
                      />
                    </label>
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">
                    Release Notes / Changelog
                  </label>
                  <textarea
                    rows={2}
                    placeholder="Describe bug fixes, performance improvements, or new features in this release..."
                    value={apkFormData.release_notes}
                    onChange={(e) => setApkFormData({ ...apkFormData, release_notes: e.target.value })}
                    className="w-full px-3 py-2 border border-slate-300 rounded-xl text-sm focus:ring-2 focus:ring-indigo-500 focus:outline-none resize-none"
                  />
                </div>

                <div className="flex items-center justify-between pt-2">
                  <label className="flex items-center gap-2 cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={apkFormData.force_update}
                      onChange={(e) => setApkFormData({ ...apkFormData, force_update: e.target.checked })}
                      className="w-4 h-4 rounded text-indigo-600 focus:ring-indigo-500 border-slate-300"
                    />
                    <span className="text-xs text-slate-700 font-medium">
                      Force Update immediately (Prompts right away instead of waiting for idle)
                    </span>
                  </label>

                  <button
                    type="submit"
                    disabled={isUploadingApk}
                    className="px-6 py-2.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl shadow font-semibold text-sm transition-all disabled:opacity-50"
                  >
                    {isUploadingApk ? `Uploading (${apkUploadProgress}%)...` : "Publish & Activate Release"}
                  </button>
                </div>

                {isUploadingApk && (
                  <div className="w-full bg-slate-200 rounded-full h-2 mt-2 overflow-hidden">
                    <div
                      className="bg-indigo-600 h-2 rounded-full transition-all duration-300"
                      style={{ width: `${apkUploadProgress}%` }}
                    ></div>
                  </div>
                )}
              </form>
            </div>
          </div>

          {/* Device rollout telemetry */}
          <div className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
            <div className="p-5 border-b border-slate-100 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div>
                <h3 className="text-base font-bold text-slate-800 flex items-center gap-2">
                  <Activity size={18} className="text-indigo-600" /> Device Rollout Status
                </h3>
                <p className="text-xs text-slate-500 mt-1">Authenticated progress reported by each kiosk for the selected production release.</p>
              </div>
              <div className="flex flex-wrap gap-2">
                {Object.entries(apkDeviceSummary).map(([status, count]) => (
                  <span key={status} className="px-2.5 py-1 rounded-full bg-slate-100 text-slate-700 text-xs font-semibold">
                    {status.replaceAll('_', ' ')}: {count}
                  </span>
                ))}
              </div>
            </div>
            {apkDeviceStatuses.length === 0 ? (
              <div className="p-6 text-center text-sm text-slate-400">No kiosk has reported an update state yet.</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-50 text-slate-500 text-xs">
                    <tr>
                      <th className="py-3 px-4">Vendor</th><th className="py-3 px-4">Device</th>
                      <th className="py-3 px-4">Installed</th><th className="py-3 px-4">Target</th>
                      <th className="py-3 px-4">State</th><th className="py-3 px-4">Progress</th>
                      <th className="py-3 px-4">Last report</th><th className="py-3 px-4">Error</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {apkDeviceStatuses.map((item) => (
                      <tr key={`${item.vendor_id}-${item.device_id}-${item.target_version_code}`}>
                        <td className="py-3 px-4">{item.company_name || item.vendor_id}</td>
                        <td className="py-3 px-4">{item.device_name || item.device_id}</td>
                        <td className="py-3 px-4 font-mono text-xs">{item.installed_version_name || '—'} ({item.installed_version_code ?? '—'})</td>
                        <td className="py-3 px-4 font-mono text-xs">{item.target_version_code}</td>
                        <td className="py-3 px-4 font-semibold">{item.status}</td>
                        <td className="py-3 px-4">{item.progress == null ? '—' : `${item.progress}%`}</td>
                        <td className="py-3 px-4 text-xs text-slate-500">{item.updated_at ? new Date(item.updated_at).toLocaleString() : '—'}</td>
                        <td className="py-3 px-4 text-xs text-rose-600 max-w-64 truncate" title={item.error_message || ''}>{item.error_message || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Releases History Table */}
          <div className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
            <div className="p-5 border-b border-slate-100 flex items-center justify-between">
              <h3 className="text-base font-bold text-slate-800 flex items-center gap-2">
                <Clock size={18} className="text-indigo-600" />
                Release History ({apkReleases.length})
              </h3>
            </div>

            {apkReleases.length === 0 ? (
              <div className="p-8 text-center text-slate-400 text-sm">
                No past releases found.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-50 text-slate-500 font-semibold border-b border-slate-100 text-xs">
                    <tr>
                      <th className="py-3 px-4">Version</th>
                      <th className="py-3 px-4">Build Code</th>
                      <th className="py-3 px-4">File Name</th>
                      <th className="py-3 px-4">Size</th>
                      <th className="py-3 px-4">Published At</th>
                      <th className="py-3 px-4">Status</th>
                      <th className="py-3 px-4 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {apkReleases.map((rel) => (
                      <tr key={rel.id} className="hover:bg-slate-50/80 transition-colors">
                        <td className="py-3 px-4 font-bold text-slate-800">
                          v{rel.version_name}
                        </td>
                        <td className="py-3 px-4 font-mono text-xs text-slate-600">
                          {rel.version_code}
                        </td>
                        <td className="py-3 px-4 text-xs font-mono text-slate-500">
                          {rel.file_name}
                        </td>
                        <td className="py-3 px-4 text-xs text-slate-600">
                          {(rel.file_size / (1024 * 1024)).toFixed(2)} MB
                        </td>
                        <td className="py-3 px-4 text-xs text-slate-500">
                          {rel.created_at ? new Date(rel.created_at).toLocaleString() : '—'}
                        </td>
                        <td className="py-3 px-4">
                          {rel.is_active ? (
                            <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-100 text-emerald-800">
                              <Check size={12} /> Active
                            </span>
                          ) : (
                            <span className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-500">
                              Inactive
                            </span>
                          )}
                        </td>
                        <td className="py-3 px-4 text-right">
                          <div className="flex items-center justify-end gap-2">
                            <a
                              href={`${API_URL}/public/app/download/${rel.id}`}
                              target="_blank"
                              rel="noreferrer"
                              className="p-1.5 text-slate-600 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg transition-all"
                              title="Download APK"
                            >
                              <Download size={16} />
                            </a>
                            {!rel.is_active && (
                              <button
                                type="button"
                                onClick={() => handleActivateRelease(rel.id)}
                                className="px-2.5 py-1 text-xs border border-indigo-200 text-indigo-600 hover:bg-indigo-50 rounded-lg font-medium transition-all"
                                title="Make this the active production release"
                              >
                                Activate
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => handleDeleteRelease(rel.id, rel.version_name)}
                              className="p-1.5 text-slate-400 hover:text-red-600 hover:bg-red-50 rounded-lg transition-all"
                              title={`Delete release v${rel.version_name} from server`}
                            >
                              <Trash2 size={16} />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}


      {/* Password Reset Modal */}
      {passwordModal.show && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center p-4 z-50">
          <div className="bg-white rounded-lg p-6 w-full max-w-sm">
            <h2 className="text-xl font-bold mb-4">Reset Password</h2>
            <p className="text-sm text-slate-500 mb-4">
              Enter new password for <b>{passwordModal.username}</b>
            </p>
            <form onSubmit={handlePasswordReset}>
              <div className="mb-4">
                <input
                  type="password"
                  required
                  placeholder="New Password"
                  className="w-full p-2 border rounded"
                  value={newPassword}
                  onChange={e => setNewPassword(e.target.value)}
                />
              </div>
              <div className="flex justify-end gap-3">
                <button
                  type="button"
                  onClick={() => setPasswordModal({ show: false, username: '' })}
                  className="px-4 py-2 text-slate-600 hover:bg-slate-100 rounded"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="px-4 py-2 bg-indigo-600 text-white rounded hover:bg-indigo-700"
                >
                  Update Password
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Delete Vendor Confirmation Modal */}
      {deleteModal.show && (
        <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center p-4 z-50">
          <div className="bg-white rounded-lg p-6 w-full max-w-sm">
            <h2 className="text-xl font-bold mb-2 text-red-600">Delete Vendor</h2>
            <p className="text-sm text-slate-600 mb-4">
              Delete vendor <b>"{deleteModal.vendor?.company_name}"</b> and all related data? This cannot be undone.
            </p>
            <div className="flex justify-end gap-3">
              <button
                type="button"
                onClick={() => setDeleteModal({ show: false, vendor: null })}
                className="px-4 py-2 text-slate-600 hover:bg-slate-100 rounded"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={confirmDeleteVendor}
                className="px-4 py-2 bg-red-600 text-white rounded hover:bg-red-700"
              >
                Delete
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Invoice Modal */}
      {invoiceModal.show && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-sm">
          <div className="flex max-h-[94vh] w-full max-w-7xl flex-col overflow-hidden rounded-2xl bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-200 px-6 py-4">
              <div><h2 className="text-xl font-bold text-slate-900">TapInX invoices · {invoiceModal.vendor?.company_name}</h2><p className="text-xs text-slate-500">Saved defaults prefill each invoice; every field remains editable before generation.</p></div>
              <button type="button" onClick={() => setInvoiceModal({ show: false, vendor: null, invoices: [] })} className="rounded-full p-2 text-slate-500 hover:bg-slate-100"><X size={20} /></button>
            </div>

            <div className="flex-1 overflow-y-auto bg-slate-50 p-6">
              {invoiceEditor.loading || !invoiceEditor.draft || !invoiceEditor.template ? <PageLoader /> : (
                <div className="space-y-6">
                  <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
                    <div className="mb-4 flex flex-wrap items-center justify-between gap-3"><div><h3 className="font-bold text-slate-900">Named billing periods</h3><p className="text-xs text-slate-500">Create any labels you need—Monthly, Quarterly, Annual, or a custom project phase.</p></div></div>
                    <div className="grid gap-3 md:grid-cols-4">
                      <label className="text-xs font-semibold text-slate-600">Period name<input value={newInvoicePeriod.name} onChange={e => setNewInvoicePeriod(prev => ({ ...prev, name: e.target.value }))} placeholder="Monthly - Oct 2026" className={invoiceInputClass} /></label>
                      <label className="text-xs font-semibold text-slate-600">Start date<input type="date" value={newInvoicePeriod.start_date} onChange={e => setNewInvoicePeriod(prev => ({ ...prev, start_date: e.target.value }))} className={invoiceInputClass} /></label>
                      <label className="text-xs font-semibold text-slate-600">End date<input type="date" value={newInvoicePeriod.end_date} onChange={e => setNewInvoicePeriod(prev => ({ ...prev, end_date: e.target.value }))} className={invoiceInputClass} /></label>
                      <div className="mt-5 flex gap-2"><button type="button" onClick={handleCreateInvoicePeriod} className="flex-1 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white hover:bg-indigo-700">{editingInvoicePeriodId ? 'Update period' : 'Save period'}</button>{editingInvoicePeriodId && <button type="button" onClick={handleCancelInvoicePeriodEdit} className="rounded-lg border border-slate-200 px-3 py-2 text-sm">Cancel</button>}</div>
                    </div>
                    <div className="mt-4 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                      {invoiceEditor.periods.map(period => <div key={period.id} className={`flex items-center justify-between rounded-xl border p-3 ${String(invoiceEditor.selectedPeriodId) === String(period.id) ? 'border-indigo-500 bg-indigo-50' : 'border-slate-200'}`}><button type="button" className="flex-1 text-left" onClick={() => handleSelectInvoicePeriod(String(period.id))}><div className="text-sm font-semibold text-slate-800">{period.name}</div><div className="text-xs text-slate-500">{period.start_date} → {period.end_date}</div></button><button type="button" onClick={() => handleEditInvoicePeriod(period)} className="p-2 text-indigo-500 hover:bg-indigo-50" aria-label={`Edit ${period.name}`}><Pencil size={15} /></button><button type="button" onClick={() => handleDeleteInvoicePeriod(period.id)} className="p-2 text-red-500 hover:bg-red-50"><Trash2 size={15} /></button></div>)}
                      {invoiceEditor.periods.length === 0 && <p className="text-sm text-slate-400">No periods configured yet.</p>}
                    </div>
                  </section>

                  <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
                    <div className="mb-4 flex flex-wrap items-center justify-between gap-3"><div><h3 className="font-bold text-slate-900">Invoice defaults</h3><p className="text-xs text-slate-500">These values are remembered for this vendor.</p></div><button type="button" onClick={handleSaveInvoiceTemplate} disabled={invoiceEditor.saving} className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">{invoiceEditor.saving ? 'Saving…' : 'Save defaults'}</button></div>
                    <div className="grid gap-3 md:grid-cols-3">
                      <label className="text-xs font-semibold text-slate-600">Invoice recipient email<input type="email" value={invoiceEditor.template.recipient_email || ''} onChange={e => updateInvoiceTemplate('recipient_email', e.target.value)} placeholder={invoiceModal.vendor?.email || 'billing@example.com'} className={invoiceInputClass} /></label>
                      {[['brand_name', 'Brand name'], ['brand_tagline', 'Brand tagline'], ['product_of', 'Product line'], ['invoice_title', 'Document title'], ['invoice_badge', 'Badge'], ['number_prefix', 'Invoice number prefix'], ['currency', 'Currency'], ['signatory_label', 'Signatory label'], ['signatory_name', 'Signatory name'], ['footer_thanks', 'Footer message'], ['footer_product', 'Footer product']].map(([key, label]) => <label key={key} className="text-xs font-semibold text-slate-600">{label}<input value={invoiceEditor.template[key] || ''} onChange={e => updateInvoiceTemplate(key, e.target.value)} className={invoiceInputClass} /></label>)}
                    </div>
                    <div className="mt-4 grid gap-4 lg:grid-cols-2">
                      <InvoiceKeyValueEditor title="Billed by" value={invoiceEditor.template.bill_from || []} onChange={value => updateInvoiceTemplate('bill_from', value)} />
                      <InvoiceKeyValueEditor title="Billed to" value={invoiceEditor.template.bill_to || []} onChange={value => updateInvoiceTemplate('bill_to', value)} />
                      <InvoiceKeyValueEditor title="Payment details" value={invoiceEditor.template.payment_details || []} onChange={value => updateInvoiceTemplate('payment_details', value)} />
                      <div className="rounded-xl border border-slate-200 p-4"><div className="mb-3 flex items-center justify-between"><h4 className="text-sm font-semibold text-slate-800">Notes & terms</h4><button type="button" onClick={() => updateInvoiceTemplate('notes', [...(invoiceEditor.template.notes || []), ''])} className="text-xs font-semibold text-indigo-600">+ Add note</button></div><div className="space-y-2">{(invoiceEditor.template.notes || []).map((note, index) => <div key={`note-${index}`} className="flex gap-2"><textarea value={note} onChange={e => updateInvoiceTemplate('notes', invoiceEditor.template.notes.map((item, i) => i === index ? e.target.value : item))} rows="2" className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-sm" /><button type="button" onClick={() => updateInvoiceTemplate('notes', invoiceEditor.template.notes.filter((_, i) => i !== index))} className="p-2 text-red-500"><Trash2 size={16} /></button></div>)}</div></div>
                    </div>
                  </section>

                  <section className="rounded-2xl border border-indigo-200 bg-white p-5 shadow-sm">
                    <div className="mb-4"><h3 className="font-bold text-slate-900">Generate invoice</h3><p className="text-xs text-slate-500">Review and edit this snapshot. Saving defaults above is optional.</p></div>
                    <div className="grid gap-3 md:grid-cols-3 xl:grid-cols-6">
                      <label className="text-xs font-semibold text-slate-600">Invoice recipient email<input type="email" value={invoiceEditor.draft.recipient_email || ''} onChange={e => updateInvoiceDraft('recipient_email', e.target.value)} placeholder={invoiceModal.vendor?.email || 'billing@example.com'} className={invoiceInputClass} /></label>
                      <label className="text-xs font-semibold text-slate-600">Invoice number (automatic)<input value={invoiceEditor.draft.invoice_number || ''} readOnly title="The final globally unique number is assigned when the invoice is generated." className={`${invoiceInputClass} cursor-not-allowed bg-slate-100 text-slate-600`} /></label>
                      <label className="text-xs font-semibold text-slate-600">Invoice date<input type="date" value={invoiceEditor.draft.invoice_date || ''} onChange={e => updateInvoiceDraft('invoice_date', e.target.value)} className={invoiceInputClass} /></label>
                      <label className="text-xs font-semibold text-slate-600">Due date<input type="date" value={invoiceEditor.draft.due_date || ''} onChange={e => updateInvoiceDraft('due_date', e.target.value)} className={invoiceInputClass} /></label>
                      <label className="text-xs font-semibold text-slate-600">Due-date display<input value={invoiceEditor.draft.due_date_label || ''} onChange={e => updateInvoiceDraft('due_date_label', e.target.value)} placeholder="On receipt" className={invoiceInputClass} /></label>
                      <label className="text-xs font-semibold text-slate-600">GST display<input value={invoiceEditor.draft.gst_label || ''} onChange={e => updateInvoiceDraft('gst_label', e.target.value)} className={invoiceInputClass} /></label>
                    </div>
                    <label className="mt-3 block text-xs font-semibold text-slate-600">Reference<input value={invoiceEditor.draft.reference || ''} onChange={e => updateInvoiceDraft('reference', e.target.value)} className={invoiceInputClass} /></label>

                    <div className="mt-5 overflow-x-auto rounded-xl border border-slate-200">
                      <table className="min-w-[900px] w-full text-left text-sm"><thead className="bg-slate-900 text-white"><tr><th className="p-3">Description</th><th className="p-3">Details</th><th className="p-3">SAC</th><th className="p-3">Qty</th><th className="p-3">Unit price</th><th className="p-3">Amount</th><th className="p-3"></th></tr></thead><tbody>{invoiceEditor.draft.line_items.map((item, index) => { const update = (key, value) => updateInvoiceDraft('line_items', invoiceEditor.draft.line_items.map((row, i) => i === index ? { ...row, [key]: value } : row)); return <tr key={`line-${index}`} className="border-t border-slate-100 align-top"><td className="p-2"><input value={item.description || ''} onChange={e => update('description', e.target.value)} className="w-full rounded border border-slate-200 px-2 py-1.5" /></td><td className="p-2"><textarea value={item.details || ''} onChange={e => update('details', e.target.value)} rows="2" className="w-full rounded border border-slate-200 px-2 py-1.5" /></td><td className="p-2"><input value={item.sac || ''} onChange={e => update('sac', e.target.value)} className="w-24 rounded border border-slate-200 px-2 py-1.5" /></td><td className="p-2"><input type="number" min="0.001" step="0.001" value={item.qty} onChange={e => update('qty', e.target.value)} className="w-20 rounded border border-slate-200 px-2 py-1.5" /></td><td className="p-2"><input type="number" min="0" step="0.01" value={item.unit_price} onChange={e => update('unit_price', e.target.value)} className="w-28 rounded border border-slate-200 px-2 py-1.5" /></td><td className="p-3 font-semibold">₹{(Number(item.qty || 0) * Number(item.unit_price || 0)).toFixed(2)}</td><td className="p-2"><button type="button" onClick={() => updateInvoiceDraft('line_items', invoiceEditor.draft.line_items.filter((_, i) => i !== index))} className="p-2 text-red-500"><Trash2 size={16} /></button></td></tr>; })}</tbody></table>
                    </div>
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-3"><button type="button" onClick={() => updateInvoiceDraft('line_items', [...invoiceEditor.draft.line_items, { description: '', details: '', sac: '998314', qty: 1, unit_price: 0, source: 'custom' }])} className="rounded-lg border border-indigo-200 px-3 py-2 text-sm font-semibold text-indigo-700">+ Add line item</button><div className="text-lg font-bold text-slate-900">Subtotal: ₹{invoiceSubtotal(invoiceEditor.draft).toFixed(2)}</div></div>

                    <div className="mt-5 rounded-xl border border-slate-200 p-4"><div className="mb-3 flex items-center justify-between"><div><h4 className="text-sm font-semibold">Tax slabs</h4><p className="text-xs text-slate-500">Configure CGST, SGST, or another tax. Percentage and amount remain editable.</p></div><button type="button" disabled={(invoiceEditor.draft.tax_lines || []).length >= 3} onClick={() => updateInvoiceDraft('tax_lines', [...(invoiceEditor.draft.tax_lines || []), { label: 'Tax', rate: 0, amount: 0 }])} className="text-xs font-semibold text-indigo-600 disabled:cursor-not-allowed disabled:opacity-40">+ Add tax</button></div><div className="space-y-2">{(invoiceEditor.draft.tax_lines || []).map((tax, index) => { const updateTax = (key, value) => updateInvoiceDraft('tax_lines', invoiceEditor.draft.tax_lines.map((row, i) => i === index ? { ...row, [key]: value } : row)); const updateRate = value => updateInvoiceDraft('tax_lines', invoiceEditor.draft.tax_lines.map((row, i) => i === index ? { ...row, rate: value, amount: (invoiceSubtotal(invoiceEditor.draft) * Number(value || 0) / 100).toFixed(2) } : row)); return <div key={`tax-${index}`} className="grid gap-2 md:grid-cols-[1fr_150px_180px_auto]"><label className="text-xs font-semibold text-slate-600">Tax label<input value={tax.label || ''} onChange={e => updateTax('label', e.target.value)} placeholder="CGST" className={invoiceInputClass} /></label><label className="text-xs font-semibold text-slate-600">Percentage (%)<input type="number" min="0" max="100" step="0.001" value={tax.rate} onChange={e => updateRate(e.target.value)} className={invoiceInputClass} /></label><label className="text-xs font-semibold text-slate-600">Tax amount (₹)<input type="number" min="0" step="0.01" value={tax.amount} onChange={e => updateTax('amount', e.target.value)} className={invoiceInputClass} /></label><button type="button" onClick={() => updateInvoiceDraft('tax_lines', invoiceEditor.draft.tax_lines.filter((_, i) => i !== index))} className="mt-5 p-2 text-red-500" aria-label={`Remove ${tax.label || 'tax'}`}><Trash2 size={16} /></button></div>; })}</div><div className="mt-4 flex flex-wrap justify-end gap-6 border-t border-slate-100 pt-3 text-sm"><span>Tax total: <strong>₹{invoiceTaxTotal(invoiceEditor.draft).toFixed(2)}</strong></span><span className="text-base">Grand total: <strong>₹{(invoiceSubtotal(invoiceEditor.draft) + invoiceTaxTotal(invoiceEditor.draft)).toFixed(2)}</strong></span></div></div>

                    <div className="mt-5 rounded-xl border border-slate-200 p-4"><div className="mb-3 flex items-center justify-between"><h4 className="text-sm font-semibold">Payment schedule</h4><button type="button" onClick={() => updateInvoiceDraft('payment_schedule', [...(invoiceEditor.draft.payment_schedule || []), { label: '', note: '', amount: 0 }])} className="text-xs font-semibold text-indigo-600">+ Add stage</button></div><div className="space-y-2">{(invoiceEditor.draft.payment_schedule || []).map((stage, index) => { const update = (key, value) => updateInvoiceDraft('payment_schedule', invoiceEditor.draft.payment_schedule.map((row, i) => i === index ? { ...row, [key]: value } : row)); return <div key={`stage-${index}`} className="grid gap-2 md:grid-cols-[1fr_1.4fr_140px_auto]"><input value={stage.label || ''} onChange={e => update('label', e.target.value)} placeholder="50% advance" className="rounded-lg border border-slate-200 px-3 py-2 text-sm" /><input value={stage.note || ''} onChange={e => update('note', e.target.value)} placeholder="This invoice" className="rounded-lg border border-slate-200 px-3 py-2 text-sm" /><input type="number" min="0" step="0.01" value={stage.amount} onChange={e => update('amount', e.target.value)} className="rounded-lg border border-slate-200 px-3 py-2 text-sm" /><button type="button" onClick={() => updateInvoiceDraft('payment_schedule', invoiceEditor.draft.payment_schedule.filter((_, i) => i !== index))} className="p-2 text-red-500"><Trash2 size={16} /></button></div>; })}</div></div>

                    <div className="mt-5 flex justify-end"><button type="button" onClick={handleGenerateInvoice} disabled={invoiceEditor.generating || invoiceEditor.draft.line_items.length === 0} className="flex items-center gap-2 rounded-xl bg-green-600 px-5 py-3 font-semibold text-white shadow-sm hover:bg-green-700 disabled:opacity-50"><Plus size={17} />{invoiceEditor.generating ? 'Generating & emailing…' : 'Generate, email & store invoice'}</button></div>
                  </section>

                  <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm"><h3 className="mb-4 font-bold text-slate-900">Generated invoices</h3><div className="overflow-x-auto"><table className="w-full min-w-[820px] text-left text-sm"><thead className="bg-slate-50"><tr><th className="p-3">Invoice</th><th className="p-3">Period</th><th className="p-3">Date</th><th className="p-3">Amount</th><th className="p-3">Status</th><th className="p-3">Email</th><th className="p-3">Actions</th></tr></thead><tbody>{invoiceModal.invoices.length === 0 ? <tr><td colSpan="7" className="p-6 text-center text-slate-400">No invoices generated yet.</td></tr> : invoiceModal.invoices.map(inv => <tr key={inv.id} className="border-t border-slate-100"><td className="p-3 font-semibold">{inv.invoice_number || `Legacy #${inv.id}`}</td><td className="p-3 text-slate-600">{inv.period?.name || '—'}</td><td className="p-3">{inv.invoice_date}</td><td className="p-3 font-semibold">₹{Number(inv.amount || 0).toFixed(2)}</td><td className="p-3"><span className={`rounded-full px-2 py-1 text-xs font-bold ${inv.status === 'paid' ? 'bg-green-100 text-green-700' : inv.status === 'overdue' ? 'bg-red-100 text-red-700' : 'bg-yellow-100 text-yellow-700'}`}>{String(inv.status || 'generated').toUpperCase()}</span></td><td className="p-3"><span className={`rounded-full px-2 py-1 text-xs font-bold ${inv.email_delivery?.status === 'sent' ? 'bg-green-100 text-green-700' : inv.email_delivery?.status === 'failed' ? 'bg-red-100 text-red-700' : 'bg-blue-50 text-blue-700'}`}>{String(inv.email_delivery?.status || 'not sent').replaceAll('_', ' ').toUpperCase()}</span></td><td className="p-3"><div className="flex gap-2">{inv.invoice_number && <button type="button" onClick={() => handleDownloadInvoice(inv)} className="flex items-center gap-1 rounded bg-slate-100 px-2 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-200"><Download size={13} /> PDF</button>}{inv.status !== 'paid' && <button type="button" onClick={() => handleMarkPaid(inv.id)} className="rounded bg-blue-50 px-2 py-1 text-xs font-semibold text-blue-600 hover:bg-blue-100">Mark paid</button>}</div></td></tr>)}</tbody></table></div></section>
                </div>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Create Modal */}
      {showModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-sm">
          <div className="max-h-[92vh] w-full max-w-5xl overflow-y-auto rounded-2xl bg-white p-6 shadow-2xl">
            <div className="mb-6 flex items-center justify-between border-b border-slate-100 pb-4">
              <div><h2 className="text-xl font-bold text-slate-900">{editingVendor ? 'Edit vendor' : 'Onboard new vendor'}</h2><p className="mt-1 text-sm text-slate-500">Configure company access, product features, and automated operations in one place.</p></div>
              <button type="button" onClick={() => { setShowModal(false); setEditingVendor(null); }} className="rounded-full p-2 text-slate-400 transition hover:bg-slate-100 hover:text-slate-700"><X size={20} /></button>
            </div>
            <form onSubmit={handleCreateVendor}>

              {/* Section 1: Company Details */}
              <div className="mb-6">
                <h3 className="text-sm uppercase tracking-wide text-slate-500 font-bold mb-3 flex items-center gap-2">
                  <Shield size={16} /> Company Details
                </h3>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Company Name *</label>
                    <input
                      type="text"
                      required
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none"
                      value={newVendor.company_name}
                      onChange={e => setNewVendor({ ...newVendor, company_name: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Contact Person</label>
                    <input
                      type="text"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none"
                      value={newVendor.contact_person}
                      onChange={e => setNewVendor({ ...newVendor, contact_person: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Phone</label>
                    <input
                      type="text"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none"
                      value={newVendor.phone}
                      onChange={e => setNewVendor({ ...newVendor, phone: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Email</label>
                    <input
                      type="email"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none"
                      value={newVendor.email}
                      onChange={e => setNewVendor({ ...newVendor, email: e.target.value })}
                    />
                  </div>
                </div>
                <div className="mt-4">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Business Vertical *</label>
                  <SearchableSelect
                    className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none bg-white"
                    value={newVendor.vertical}
                    onChange={e => {
                      const v = e.target.value;
                      const bt = businessTypes.find(x => x.value === v);
                      let bundleId = bt?.default_frontend_bundle_id || newVendor.frontend_bundle_id || 'default_attendance';
                      const presetFeatures = Array.isArray(bt?.default_features)
                        ? bt.default_features
                        : (bundleConfig[bundleId] || []);
                      const templateKey = bt?.registration_template
                        || (registrationTemplates[v] ? v : '');

                      // Auto-populate registration fields if available for this vertical
                      const presetReg = Array.isArray(bt?.default_registration_config)
                        ? [...bt.default_registration_config]
                        : [];

                      setRegistrationConfig(presetReg);
                      setNewVendor({
                        ...newVendor,
                        vertical: v,
                        frontend_bundle_id: bundleId,
                        registration_template: templateKey,
                        features: presetFeatures
                      });
                    }}
                  >
                    <option value="">Select Business</option>
                    {businessTypes.map(bt => (
                      <option key={bt.value} value={bt.value}>{bt.label}</option>
                    ))}
                  </SearchableSelect>
                </div>
                <div className="mt-4">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Attendance Calculation Method</label>
                  <SearchableSelect
                    className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none bg-white"
                    value={newVendor.attendance_type}
                    onChange={e => setNewVendor({ ...newVendor, attendance_type: e.target.value })}
                  >
                    <option value="total_time">Total Time (Sum of all Check-ins/Check-outs)</option>
                    <option value="first_last">First Check-in & Last Check-out (Full day span)</option>
                  </SearchableSelect>
                  <p className="text-xs text-slate-500 mt-1 italic">
                    * Total Time: Sums duration of valid sessions. First-Last: Calculates span from earliest check-in to latest check-out.
                  </p>
                </div>
              </div>

              {/* Section 2: Plan Configuration */}
              <div className="mb-6 bg-blue-50 p-4 rounded-lg border border-blue-100">
                <h3 className="text-sm uppercase tracking-wide text-blue-700 font-bold mb-3 flex items-center gap-2">
                  <Calendar size={16} /> Subscription Plan
                </h3>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Start Date</label>
                    <input
                      type="date"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.start_date}
                      onChange={e => setNewVendor({ ...newVendor, start_date: e.target.value })}
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">End Date</label>
                    <input
                      type="date"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.end_date}
                      onChange={e => setNewVendor({ ...newVendor, end_date: e.target.value })}
                    />
                  </div>
                  <div className="grid grid-cols-2 gap-4">
                    <div>
                      <label className="block text-sm font-medium text-slate-700 mb-1">Cost Per Device (₹)</label>
                      <input
                        name="cost_per_user"
                        value={newVendor.cost_per_user}
                        onChange={e => setNewVendor({ ...newVendor, cost_per_user: e.target.value })}
                        placeholder="e.g. 200"
                        className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                        type="number"
                      />
                    </div>
                    <div>
                      <label className="block text-sm font-medium text-slate-700 mb-1">Cost Per Employee (₹)</label>
                      <input
                        name="cost_per_employee"
                        value={newVendor.cost_per_employee}
                        onChange={e => setNewVendor({ ...newVendor, cost_per_employee: e.target.value })}
                        placeholder="e.g. 120"
                        className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                        type="number"
                      />
                    </div>
                  </div>
                  <div className="text-xs text-slate-500 mt-1 mb-2 italic">
                    * Recommended Pricing: ₹120/Employee, ₹200/Device
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">
                      Max Phones (Devices)
                      {serverSubEcho && (
                        <span className="ml-2 text-xs text-slate-500">(Saved: {serverSubEcho.max_mobile_devices ?? serverSubEcho.max_users})</span>
                      )}
                    </label>
                    <input
                      type="number"
                      step="1"
                      min="0"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.max_users}
                      ref={maxUsersRef}
                      onChange={e => setNewVendor({ ...newVendor, max_users: e.target.value })}
                      placeholder="Default: 5"
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">
                      Max Workforce Employees
                      {serverSubEcho && (
                        <span className="ml-2 text-xs text-slate-500">(Saved: {serverSubEcho.max_employees})</span>
                      )}
                    </label>
                    <input
                      type="number"
                      step="1"
                      min="0"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.max_employees}
                      ref={maxEmployeesRef}
                      onChange={e => setNewVendor({ ...newVendor, max_employees: e.target.value })}
                      placeholder="Default: 50"
                    />
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">
                      Max Admin Web Sessions
                      {serverSubEcho && (
                        <span className="ml-2 text-xs text-slate-500">(Saved: {serverSubEcho.max_web_sessions})</span>
                      )}
                    </label>
                    <input
                      type="number"
                      step="1"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.max_web_sessions}
                      ref={maxWebSessionsRef}
                      onChange={e => setNewVendor({ ...newVendor, max_web_sessions: e.target.value })}
                      min="1"
                      placeholder="Default: 1"
                    />
                  </div>
                  <div className="md:col-span-2 rounded-xl border border-indigo-200 bg-indigo-50/50 p-4">
                    <div className="mb-3">
                      <p className="text-sm font-bold text-slate-800">Academic capacity</p>
                      <p className="mt-1 text-xs text-slate-500">These limits are independent. Leave a field blank for unlimited capacity. Bulk imports have no per-file row limit.</p>
                    </div>
                    <div className="grid gap-3 md:grid-cols-3">
                      {[
                        ['max_staff_users', 'Staff login accounts', serverSubEcho?.capacity?.staff_users?.used ?? editingVendor?.staff_user_count ?? 0],
                        ['max_active_students', 'Active students', serverSubEcho?.capacity?.active_students?.used ?? editingVendor?.active_student_count ?? 0],
                        ['max_face_profiles', 'Face profiles', serverSubEcho?.capacity?.face_profiles?.used ?? editingVendor?.face_profile_count ?? 0],
                      ].map(([field, label, used]) => <label key={field} className="text-xs font-medium text-slate-600">
                        <span className="flex items-center justify-between gap-2"><span>{label}</span><span className="font-normal text-slate-500">Used: {used}</span></span>
                        <input
                          type="number"
                          min="1"
                          step="1"
                          value={newVendor[field] ?? ''}
                          onChange={event => setNewVendor(current => ({ ...current, [field]: event.target.value }))}
                          className="mt-1 w-full rounded-lg border border-slate-200 bg-white p-2 text-sm outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100"
                          placeholder="Unlimited"
                        />
                      </label>)}
                    </div>
                  </div>
                  {(newVendor.features || []).includes('xchat_ai') && (
                    <div className="md:col-span-2 rounded-xl border border-violet-200 bg-white p-4">
                      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <p className="text-sm font-bold text-violet-800">XChat Token Credits</p>
                          <p className="text-xs text-slate-500">Usage is metered from the service response, vendor-wise.</p>
                        </div>
                        <div className="text-right text-xs text-slate-600">
                          <span className="font-semibold">Used: {Number(newVendor.xchat_tokens_used || 0).toLocaleString()} tokens</span>
                          {newVendor.xchat_billing_mode === 'fixed' && (
                            <span className="ml-3 font-semibold text-violet-700">
                              Remaining: {Math.max(0, Number(newVendor.xchat_token_limit || 0) - Number(newVendor.xchat_tokens_used || 0)).toLocaleString()}
                            </span>
                          )}
                        </div>
                      </div>
                      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                        <div>
                          <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">Billing Mode</label>
                          <SearchableSelect
                            value={newVendor.xchat_billing_mode || 'payg'}
                            onChange={e => setNewVendor({ ...newVendor, xchat_billing_mode: e.target.value })}
                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-sm focus:border-violet-500 focus:ring-2 focus:ring-violet-200"
                          >
                            <option value="payg">Pay as you go</option>
                            <option value="fixed">Fixed token credits</option>
                          </SearchableSelect>
                        </div>
                        <div>
                          <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">Token Limit</label>
                          <input
                            type="number"
                            min="0"
                            step="1000"
                            disabled={newVendor.xchat_billing_mode !== 'fixed'}
                            value={newVendor.xchat_token_limit ?? ''}
                            onChange={e => setNewVendor({ ...newVendor, xchat_token_limit: e.target.value })}
                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-sm disabled:bg-slate-100 disabled:text-slate-400 focus:border-violet-500 focus:ring-2 focus:ring-violet-200"
                            placeholder="e.g. 1000000"
                          />
                        </div>
                        <div>
                          <label className="mb-1 block text-xs font-semibold uppercase tracking-wide text-slate-500">Price per 1,000 Tokens (₹)</label>
                          <input
                            type="number"
                            min="0"
                            step="0.01"
                            value={newVendor.xchat_price_per_1k_tokens ?? ''}
                            onChange={e => setNewVendor({ ...newVendor, xchat_price_per_1k_tokens: e.target.value })}
                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-sm focus:border-violet-500 focus:ring-2 focus:ring-violet-200"
                            placeholder="e.g. 2.50"
                          />
                        </div>
                      </div>
                      <div className="mt-3 grid grid-cols-1 gap-2 rounded-lg bg-violet-50 p-3 text-xs sm:grid-cols-3">
                        <div>
                          <span className="block text-slate-500">Total consumption value</span>
                          <strong className="text-violet-800">
                            ₹{((Number(newVendor.xchat_tokens_used || 0) / 1000) * Number(newVendor.xchat_price_per_1k_tokens || 0)).toFixed(2)}
                          </strong>
                          <span className="mt-0.5 block text-[10px] text-slate-500">
                            Input {Number(newVendor.xchat_input_tokens || 0).toLocaleString()} · Output {Number(newVendor.xchat_output_tokens || 0).toLocaleString()}
                          </span>
                        </div>
                        <div>
                          <span className="block text-slate-500">Already invoiced</span>
                          <strong className="text-violet-800">{Number(newVendor.xchat_tokens_billed || 0).toLocaleString()} tokens</strong>
                        </div>
                        <div>
                          <span className="block text-slate-500">Next invoice XChat charge</span>
                          <strong className="text-violet-800">
                            ₹{((Math.max(0, Number(newVendor.xchat_tokens_used || 0) - Number(newVendor.xchat_tokens_billed || 0)) / 1000) * Number(newVendor.xchat_price_per_1k_tokens || 0)).toFixed(2)}
                          </strong>
                        </div>
                      </div>
                      <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                        <p className="text-xs text-slate-500">
                          {newVendor.xchat_billing_mode === 'fixed'
                            ? 'New chatbot requests stop when the used total reaches this limit.'
                            : 'All tokens are tracked for billing, with no automatic cutoff.'}
                        </p>
                        {editingVendor && (
                          <button
                            type="button"
                            disabled={!Number(newVendor.xchat_tokens_used || 0)}
                            onClick={async () => {
                              if (await confirmDialog(
                                'The displayed XChat token usage will be reset to zero when you save this vendor.',
                                { title: 'Reset token usage?', confirmLabel: 'Reset usage', tone: 'danger' },
                              )) {
                                setNewVendor({ ...newVendor, xchat_tokens_used: 0, xchat_reset_usage: true });
                              }
                            }}
                            className="rounded-lg border border-violet-200 px-3 py-1.5 text-xs font-semibold text-violet-700 hover:bg-violet-50 disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            Reset Usage
                          </button>
                        )}
                      </div>
                    </div>
                  )}
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Registration Template</label>
                    <SearchableSelect
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.registration_template || ''}
                      disabled={!selectedBusiness || businessTemplateKeys.length <= 1}
                      onChange={e => {
                        const key = e.target.value;
                        setNewVendor({ ...newVendor, registration_template: key });
                        if (key && registrationTemplates && registrationTemplates[key]) {
                          setRegistrationConfig(registrationTemplates[key]);
                        } else if (!key) {
                          setRegistrationConfig([]);
                        }
                      }}
                    >
                      {businessTemplateKeys.length === 0 && <option value="">No registration template</option>}
                      {businessTemplateKeys.map(key => (
                        <option key={key} value={key}>{key.replace(/_/g, ' ')}</option>
                      ))}
                    </SearchableSelect>
                    <p className="text-[10px] text-slate-500 mt-1">
                      {selectedBusiness
                        ? 'Selected automatically from the business type.'
                        : 'Select a business type first.'}
                    </p>
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Data Retention (Days)</label>
                    <input
                      type="number"
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-blue-500 outline-none bg-white"
                      value={newVendor.retention_days}
                      onChange={e => setNewVendor({ ...newVendor, retention_days: e.target.value })}
                      placeholder="e.g. 90"
                    />
                    <p className="text-[10px] text-slate-400 mt-1 italic">
                      * Data older than this will be moved to backup DB & deleted from primary.
                    </p>
                  </div>
                </div>
              </div>

              {/* Section: Architecture Config */}
              <div className="mb-6">
                <h3 className="text-sm uppercase tracking-wide text-slate-500 font-bold mb-3 flex items-center gap-2">
                  <Settings size={16} /> Architecture Config
                </h3>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Frontend Bundle</label>
                    <SearchableSelect
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none bg-white"
                      value={newVendor.frontend_bundle_id}
                      disabled={businessBundleIds.length <= 1}
                      onChange={e => {
                        const bundleId = e.target.value;
                        setNewVendor({
                          ...newVendor,
                          frontend_bundle_id: bundleId,
                          features: bundleConfig[bundleId] || []
                        });
                      }}
                    >
                      {businessBundleIds.map(bundleId => (
                        <option key={bundleId} value={bundleId}>
                          {bundleId.split('_').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ')}
                        </option>
                      ))}
                    </SearchableSelect>
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-slate-700 mb-1">Backend Service</label>
                    <SearchableSelect
                      className="w-full p-2 border rounded focus:ring-2 focus:ring-indigo-500 outline-none bg-white"
                      value={newVendor.backend_service_id}
                      onChange={e => setNewVendor({ ...newVendor, backend_service_id: e.target.value })}
                    >
                      <option value="default_api">Default API Service</option>
                      <option value="high_performance_api">High Performance API</option>
                      <option value="dedicated_db_api">Dedicated DB API</option>
                    </SearchableSelect>
                  </div>
                </div>

                {/* Features Selection */}
                <div className="mt-4 border-t pt-4">
                  <label className="block text-sm font-medium text-slate-700 mb-1">Business Features</label>
                  <p className="text-xs text-slate-500 mb-2">
                    {selectedBusiness
                      ? `Only modules compatible with ${selectedBusiness.label} are shown. Core defaults are selected automatically.`
                      : 'Select a business type to load its compatible modules.'}
                  </p>
                  <div className="grid grid-cols-2 gap-2">
                    {visibleBusinessFeatures.map(feature => (
                      <label key={feature} className="flex items-center gap-2 p-2 border rounded cursor-pointer hover:bg-slate-50 transition-all">
                        <input
                          type="checkbox"
                          checked={newVendor.features?.includes(feature)}
                          onChange={e => {
                            const checked = e.target.checked;
                            setNewVendor(prev => {
                              let newFeatures = checked
                                ? [...(prev.features || []), feature]
                                : (prev.features || []).filter(f => f !== feature);

                              // Apply the dependency graph returned by the backend.
                              if (checked) {
                                const pending = [feature];
                                while (pending.length) {
                                  const current = pending.pop();
                                  (featureDependencies[current] || []).forEach(dependency => {
                                    if (!newFeatures.includes(dependency)) {
                                      newFeatures.push(dependency);
                                      pending.push(dependency);
                                    }
                                  });
                                }
                              } else {
                                const removed = new Set([feature]);
                                let changed = true;
                                while (changed) {
                                  changed = false;
                                  Object.entries(featureDependencies).forEach(([candidate, dependencies]) => {
                                    if (!removed.has(candidate) && dependencies.some(dependency => removed.has(dependency))) {
                                      removed.add(candidate);
                                      changed = true;
                                    }
                                  });
                                }
                                newFeatures = newFeatures.filter(item => !removed.has(item));
                              }
                              if (!checked && feature === 'automated_email_reports') {
                                setReportSchedule(current => ({ ...current, enabled: false }));
                              }
                              return { ...prev, features: newFeatures };
                            });
                          }}
                          className="rounded text-indigo-600 focus:ring-indigo-500"
                        />
                        <span className="text-sm capitalize flex-1">
                          {feature === 'hostel_evening_attendance'
                            ? 'Evening Hostel Attendance'
                            : feature === 'employee_reports'
                            ? 'Report to Each Employee'
                            : feature === 'academic_management'
                              ? 'Academic Structure & Administration'
                              : feature === 'email_notifications'
                                ? 'Automated Email Notifications (SES)'
                                : feature.replace(/_/g, ' ')}
                        </span>
                        {feature === 'employee_reports' && (
                          <span className="text-[10px] uppercase font-bold bg-violet-100 text-violet-700 px-1.5 py-0.5 rounded ml-auto">Add-on</span>
                        )}
                        {businessDefaultFeatures.includes(feature) && (
                          <span className="text-[9px] uppercase font-bold bg-blue-50 text-blue-700 px-1.5 py-0.5 rounded ml-auto">Default</span>
                        )}
                        {(feature === 'bulk_image_attendance' || feature.includes('bulk_image')) && newVendor.features?.includes('bulk_image_attendance') && (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              if (editingVendor) {
                                handleOpenBulkAttendanceConfig(editingVendor);
                              } else {
                                alert("Please save the vendor first before configuring bulk attendance.");
                              }
                            }}
                            className={`ml-auto text-[10px] px-2 py-1 rounded transition-colors flex items-center gap-1.5 shadow-sm ${
                              editingVendor
                                ? "bg-emerald-600 text-white hover:bg-emerald-700"
                                : "bg-slate-200 text-slate-500 cursor-not-allowed"
                            }`}
                            title={editingVendor ? "Configure Bulk Attendance Fields" : "Save vendor first to configure"}
                          >
                            <Settings size={12} />
                            <span className="font-bold">CONFIG</span>
                          </button>
                        )}
                        {feature === 'leave_management' && newVendor.features?.includes('leave_management') && (
                          <button
                            type="button"
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              if (editingVendor) {
                                handleOpenLeaveConfig(editingVendor);
                              } else {
                                alert("Please save the vendor first before configuring leave management.");
                              }
                            }}
                            className={`ml-auto text-[10px] px-2 py-1 rounded transition-colors flex items-center gap-1.5 shadow-sm ${
                              editingVendor
                                ? "bg-indigo-600 text-white hover:bg-indigo-700"
                                : "bg-slate-200 text-slate-500 cursor-not-allowed"
                            }`}
                            title={editingVendor ? "Configure Leave Management" : "Save vendor first to configure"}
                          >
                            <Settings size={12} />
                            <span className="font-bold">CONFIG</span>
                          </button>
                        )}
                      </label>
                    ))}
                  </div>
                </div>

                {(newVendor.features || []).includes('automated_email_reports') && (
                  <ReportScheduleEditor
                    schedule={reportSchedule}
                    setSchedule={setReportSchedule}
                    vendorEmail={newVendor.email}
                    smtpConfigured={smtpConfigured}
                    canTest={!!editingVendor}
                    testing={testingReportEmail}
                    onTest={handleTestReportEmail}
                    onRefresh={() => fetchReportDeliveries(editingVendor?.id)}
                    nightShiftEnabled={(newVendor.features || []).includes('night_shift_logic')}
                    deliveries={reportDeliveries}
                  />
                )}
              </div>

              {/* Registration Configuration */}
              <RegistrationConfigEditor
                config={registrationConfig}
                onChange={setRegistrationConfig}
              />

              <div className="h-6"></div>

              {/* Section 3: Login Credentials */}
              <div className="mb-6">
                <h3 className="text-sm uppercase tracking-wide text-slate-500 font-bold mb-3 flex items-center gap-2">
                  <Lock size={16} /> Login Credentials
                </h3>

                <fieldset className="mb-5 rounded-xl border border-slate-200 bg-white p-4">
                  <legend className="px-1 text-sm font-semibold text-slate-800">Administrator web sign-in methods</legend>
                  <p className="mb-3 text-xs leading-5 text-slate-500">
                    Choose how Vendor Admin, Admin and Owner accounts sign in on the web. Faculty, students, Year Admins and Branch Admins always retain Google sign-in and the one-time email-code fallback. Parent, mobile and attendance-kiosk authentication are not affected.
                  </p>
                  <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
                    {[
                      {
                        value: 'sso_only',
                        title: 'Google SSO only',
                        description: 'Administrators must sign in with their registered Google account.',
                      },
                      {
                        value: 'password_only',
                        title: 'Email and password only',
                        description: 'Google is disabled for administrators; registered email credentials are used.',
                      },
                      {
                        value: 'both',
                        title: 'Google SSO and password',
                        description: 'Administrators may use Google SSO or registered email credentials.',
                      },
                    ].map((option) => {
                      const selected = (newVendor.web_auth_mode || 'both') === option.value;
                      return (
                        <label
                          key={option.value}
                          className={`cursor-pointer rounded-xl border p-3 transition ${selected
                            ? 'border-indigo-500 bg-indigo-50 ring-2 ring-indigo-100'
                            : 'border-slate-200 bg-slate-50 hover:border-indigo-300'
                          }`}
                        >
                          <span className="flex items-start gap-3">
                            <input
                              type="radio"
                              name="web-auth-mode"
                              value={option.value}
                              checked={selected}
                              onChange={() => setNewVendor({ ...newVendor, web_auth_mode: option.value })}
                              className="mt-0.5 h-4 w-4 accent-indigo-600"
                            />
                            <span>
                              <span className="block text-sm font-semibold text-slate-800">{option.title}</span>
                              <span className="mt-1 block text-xs leading-5 text-slate-500">{option.description}</span>
                            </span>
                          </span>
                        </label>
                      );
                    })}
                  </div>
                  {editingVendor && (
                    <p className="mt-3 text-[11px] font-medium text-amber-700">
                      Changing this policy signs out active administrator web sessions only. Academic users remain signed in.
                    </p>
                  )}
                </fieldset>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                  <div className="border p-3 rounded-lg bg-slate-50">
                    <div className="text-xs font-bold text-slate-500 mb-2 uppercase">Admin Login</div>
                    <div className="space-y-2">
                      <input
                        type="email"
                        placeholder="Admin Email"
                        className="w-full p-2 border rounded text-sm"
                        value={newVendor.admin_username}
                        onChange={e => setNewVendor({ ...newVendor, admin_username: e.target.value })}
                      />
                      {(newVendor.web_auth_mode || 'both') !== 'sso_only' ? (
                        <input
                          type="password"
                          placeholder={editingVendor ? "New Password (Optional)" : "Admin Password"}
                          className="w-full p-2 border rounded text-sm"
                          value={newVendor.admin_password}
                          onChange={e => setNewVendor({ ...newVendor, admin_password: e.target.value })}
                        />
                      ) : (
                        <p className="rounded-lg border border-indigo-100 bg-white p-2 text-[11px] leading-5 text-slate-500">
                          No web password will be created. The administrator’s Google email must match this registered email.
                        </p>
                      )}
                    </div>
                  </div>
                  {needsKioskLogin && <div className="border p-3 rounded-lg bg-slate-50">
                    <div className="text-xs font-bold text-slate-500 mb-2 uppercase">Attendance Kiosk App Login</div>
                    <div className="space-y-2">
                      <input
                        type="email"
                        placeholder="User/Kiosk Email"
                        className="w-full p-2 border rounded text-sm"
                        value={newVendor.user_username}
                        onChange={e => setNewVendor({ ...newVendor, user_username: e.target.value })}
                      />
                      <input
                        type="password"
                        placeholder={editingVendor ? "New Password (Optional)" : "Kiosk Password"}
                        className="w-full p-2 border rounded text-sm"
                        value={newVendor.user_password}
                        onChange={e => setNewVendor({ ...newVendor, user_password: e.target.value })}
                      />
                      <div className="pt-1">
                        <label className="block text-[11px] font-semibold text-slate-600 mb-1">
                          Kiosk Exit PIN (4-8 digits)
                        </label>
                        <input
                          type="text"
                          placeholder="Default: 8888"
                          maxLength={8}
                          className="w-full p-2 border rounded text-sm bg-white font-mono tracking-widest text-indigo-700 font-bold"
                          value={newVendor.kiosk_pin || ''}
                          onChange={e => setNewVendor({ ...newVendor, kiosk_pin: e.target.value })}
                        />
                        <p className="text-[10px] text-slate-400 mt-0.5 italic">PIN required on tablet to exit Kiosk Lockdown Mode.</p>
                      </div>
                      <p className="text-[10px] text-slate-500 leading-relaxed">
                        These credentials work only in the TapInX attendance kiosk app. Use Admin Login for the web dashboard.
                      </p>
                    </div>
                  </div>}
                </div>
              </div>

              {/* Section: Face Recognition Engine */}
              <div className="mb-6 bg-slate-50 p-4 rounded-xl border border-slate-200">
                <h3 className="text-sm uppercase tracking-wide text-slate-700 font-bold mb-1 flex items-center gap-2">
                  <Camera size={16} className="text-indigo-600" /> Face Recognition Engine
                </h3>
                <p className="text-xs text-slate-500 mb-4">
                  SuperAdmin-managed biometric threshold, duplicate cooldown, and simultaneous face processing for mobile kiosks and the attendance engine.
                </p>
                <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-5">
                  <div className="bg-white p-3.5 rounded-lg border border-slate-200 shadow-sm">
                    <div className="flex justify-between items-center mb-2">
                      <label className="text-xs font-bold text-slate-700">
                        Confidence Threshold
                      </label>
                      <span className="text-xs font-mono text-indigo-600 font-bold bg-indigo-50 px-2 py-0.5 rounded border border-indigo-100">
                        {((newVendor.threshold != null ? parseFloat(newVendor.threshold) : 0.60) * 100).toFixed(0)}%
                      </span>
                    </div>
                    <input
                      type="range"
                      min="0.4"
                      max="0.95"
                      step="0.05"
                      value={newVendor.threshold != null ? newVendor.threshold : 0.60}
                      onChange={(e) => setNewVendor({ ...newVendor, threshold: parseFloat(e.target.value) })}
                      className="w-full h-2 bg-slate-200 rounded-lg appearance-none cursor-pointer accent-indigo-600"
                    />
                    <p className="text-[11px] text-slate-500 mt-2 leading-relaxed">
                      Minimum facial match score required to recognize an individual. Higher values reduce false matches. (Default: 60%)
                    </p>
                  </div>

                  <div className="bg-white p-3.5 rounded-lg border border-slate-200 shadow-sm">
                    <div className="flex justify-between items-center mb-2">
                      <label className="text-xs font-bold text-slate-700">
                        Duplicate Cooldown
                      </label>
                      <span className="text-xs font-mono text-indigo-600 font-bold bg-indigo-50 px-2 py-0.5 rounded border border-indigo-100">
                        {newVendor.cooldown != null ? newVendor.cooldown : 30}s
                      </span>
                    </div>
                    <input
                      type="range"
                      min="5"
                      max="300"
                      step="5"
                      value={newVendor.cooldown != null ? newVendor.cooldown : 30}
                      onChange={(e) => setNewVendor({ ...newVendor, cooldown: parseInt(e.target.value, 10) })}
                      className="w-full h-2 bg-slate-200 rounded-lg appearance-none cursor-pointer accent-indigo-600"
                    />
                    <p className="text-[11px] text-slate-500 mt-2 leading-relaxed">
                      Cooldown interval to prevent duplicate punch records for the same person in short succession. (Default: 30s)
                    </p>
                  </div>

                  <div className="bg-white p-3.5 rounded-lg border border-slate-200 shadow-sm">
                    <div className="flex justify-between items-center mb-2">
                      <label className="text-xs font-bold text-slate-700">
                        Faces Processed Per Frame
                      </label>
                      <span className="text-xs font-mono text-indigo-600 font-bold bg-indigo-50 px-2 py-0.5 rounded border border-indigo-100">
                        {newVendor.max_faces_per_frame != null ? newVendor.max_faces_per_frame : 5}
                      </span>
                    </div>
                    <input
                      type="range"
                      min="1"
                      max="10"
                      step="1"
                      value={newVendor.max_faces_per_frame != null ? newVendor.max_faces_per_frame : 5}
                      onChange={(e) => setNewVendor({ ...newVendor, max_faces_per_frame: parseInt(e.target.value, 10) })}
                      className="w-full h-2 bg-slate-200 rounded-lg appearance-none cursor-pointer accent-indigo-600"
                    />
                    <p className="text-[11px] text-slate-500 mt-2 leading-relaxed">
                      Maximum number of employees recognized in the same camera frame. Increase this for wider queue views. (Default: 5)
                    </p>
                  </div>

                  <div className="bg-white p-3.5 rounded-lg border border-slate-200 shadow-sm">
                    <label className="text-xs font-bold text-slate-700 block mb-2">
                      Attendance Action Mode
                    </label>
                    <div className="grid grid-cols-2 gap-2">
                      {[
                        ['automatic', 'Automatic'],
                        ['manual', 'Manual Buttons']
                      ].map(([value, label]) => (
                        <button
                          key={value}
                          type="button"
                          onClick={() => setNewVendor({ ...newVendor, attendance_action_mode: value })}
                          className={`rounded-lg border px-2 py-2 text-xs font-semibold transition ${
                            (newVendor.attendance_action_mode || 'automatic') === value
                              ? 'border-indigo-600 bg-indigo-600 text-white shadow-sm'
                              : 'border-slate-200 bg-white text-slate-600 hover:border-indigo-300'
                          }`}
                        >
                          {label}
                        </button>
                      ))}
                    </div>
                    <p className="text-[11px] text-slate-500 mt-2 leading-relaxed">
                      Manual mode shows Check In and Check Out controls on the kiosk. The selected action is enforced online and during offline sync.
                    </p>
                  </div>

                  {['tuition_bulk_attendance', 'tuition'].includes(newVendor.vertical) && (
                    <div className="bg-white p-3.5 rounded-lg border border-indigo-200 shadow-sm sm:col-span-2">
                      <label className="text-xs font-bold text-slate-700 block mb-2">
                        Tuition Attendance Mode
                      </label>
                      <div className="grid grid-cols-2 gap-2">
                        {[
                          ['daily', 'Daily (1 Attendance / Day)', 'Once marked present today, re-scanning skips the student (never re-marked present or absent).'],
                          ['lecture_wise', 'Lecture-wise (Per Subject)', 'Each lecture marks students present or absent independently.'],
                        ].map(([value, label]) => (
                          <button
                            key={value}
                            type="button"
                            onClick={() => setNewVendor({ ...newVendor, tuition_attendance_mode: value })}
                            className={`rounded-lg border px-2.5 py-2 text-xs font-semibold transition ${
                              (newVendor.tuition_attendance_mode || 'lecture_wise') === value
                                ? 'border-emerald-600 bg-emerald-600 text-white shadow-sm'
                                : 'border-slate-200 bg-white text-slate-600 hover:border-emerald-300'
                            }`}
                          >
                            {label}
                          </button>
                        ))}
                      </div>
                      <p className="text-[11px] text-slate-500 mt-2 leading-relaxed">
                        <strong>Daily mode:</strong> Once a student is marked present on a given date, encountering them again that day leaves them Present and only marks newly recognized students. <strong>Lecture-wise mode:</strong> Marks present/absent separately for every lecture.
                      </p>
                    </div>
                  )}
                </div>
              </div>

              {/* Section 4: Owner Access — shown for every payroll feature alias */}
              {(newVendor.features || []).some((feature) => ['wages', 'payroll', 'report_payroll'].includes(feature)) && <div className="mb-6">
                <h3 className="text-sm uppercase tracking-wide text-slate-500 font-bold mb-3 flex items-center gap-2">
                  <Shield size={16} /> Owner Approval Access (Web &amp; Mobile)
                </h3>
                <div className="space-y-3">
                  {(newVendor.owners || []).map((owner, idx) => (
                    <div key={idx} className="flex flex-col md:flex-row gap-2 items-start md:items-center bg-indigo-50 p-3 rounded-lg border border-indigo-100">
                      <div className="flex-1 w-full">
                        <input
                          type="text"
                          placeholder="Owner Username (Email)"
                          className="w-full p-2 border rounded text-sm bg-white"
                          value={owner.username}
                          onChange={e => {
                            const updated = [...newVendor.owners];
                            updated[idx] = { ...updated[idx], username: e.target.value };
                            setNewVendor({ ...newVendor, owners: updated });
                          }}
                        />
                      </div>
                      {(newVendor.web_auth_mode || 'both') !== 'sso_only' && <div className="flex-1 w-full">
                        <input
                          type="password"
                          placeholder={editingVendor ? "Update Password (Optional)" : "Password"}
                          className="w-full p-2 border rounded text-sm bg-white"
                          value={owner.password || ''}
                          onChange={e => {
                            const updated = [...newVendor.owners];
                            updated[idx] = { ...updated[idx], password: e.target.value };
                            setNewVendor({ ...newVendor, owners: updated });
                          }}
                        />
                      </div>}
                      <button
                        type="button"
                        onClick={() => {
                          const updated = [...newVendor.owners];
                          updated.splice(idx, 1);
                          setNewVendor({ ...newVendor, owners: updated });
                        }}
                        className="p-2 text-red-500 hover:bg-red-50 rounded"
                        title="Remove Owner"
                      >
                        <Trash2 size={18} />
                      </button>
                    </div>
                  ))}
                  <button
                    type="button"
                    onClick={() => {
                      setNewVendor({
                        ...newVendor,
                        owners: [...(newVendor.owners || []), { username: '', password: '' }]
                      });
                    }}
                    className="flex items-center gap-2 text-sm text-indigo-600 font-medium hover:text-indigo-800 transition-colors p-2"
                  >
                    <Plus size={16} /> Add Owner Account
                  </button>
                </div>
              </div>}

              <div className="flex justify-end gap-3 pt-4 border-t">
                <button
                  type="button"
                  onClick={() => {
                    setShowModal(false);
                    setEditingVendor(null);
                    setNewVendor({
                      company_name: '', contact_person: '', phone: '', email: '',
                      start_date: '', end_date: '', cost: '', max_users: '', max_employees: '',
                      max_staff_users: '', max_active_students: '', max_face_profiles: '',
                      max_web_sessions: '',
                      admin_username: '', admin_password: '',
                      user_username: '', user_password: '',
                      vertical: '',
                      frontend_bundle_id: 'default_attendance',
                      backend_service_id: 'default_api',
                      features: [],
                      attendance_type: 'total_time',
                      retention_days: '90',
                      threshold: 0.60,
                      cooldown: 30,
                      max_faces_per_frame: 5,
                      attendance_action_mode: 'automatic',
                      web_auth_mode: 'both',
                      kiosk_pin: '8888',
                      owners: []
                    });
                  }}
                  className="px-4 py-2 text-slate-600 hover:bg-slate-100 rounded"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  className="px-6 py-2 bg-indigo-600 text-white rounded hover:bg-indigo-700 font-medium"
                >
                  {editingVendor ? 'Update Vendor' : 'Create Vendor'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Leave Management Configuration Modal */}
      {/* ── Bulk Attendance Config Modal ── */}
      {showBulkAttendanceConfigModal && editingVendor && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 z-[60]">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl max-h-[90vh] overflow-hidden flex flex-col border border-slate-200 animate-in fade-in zoom-in duration-200">
            <div className="p-6 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
              <div>
                <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
                  <Settings size={20} className="text-emerald-600" />
                  Bulk Attendance Fields
                </h2>
                <p className="text-sm text-slate-500 mt-0.5">Custom registration fields for {editingVendor.company_name}</p>
              </div>
              <div className="flex items-center gap-4">
                {bulkConfigStatus.message && (
                  <div className={`text-sm px-3 py-1 rounded-full animate-in fade-in slide-in-from-right-4 duration-300 ${
                    bulkConfigStatus.type === 'success' ? 'bg-emerald-100 text-emerald-700' : 'bg-red-100 text-red-700'
                  }`}>
                    {bulkConfigStatus.message}
                  </div>
                )}
                <button onClick={() => setShowBulkAttendanceConfigModal(false)} className="p-2 hover:bg-slate-200 rounded-full text-slate-400 hover:text-slate-600 transition-colors">
                  <X size={20} />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto p-6 space-y-6">
              {/* Configured fields */}
              <div>
                <h3 className="text-sm font-bold text-slate-500 uppercase tracking-wide mb-3">Configured Fields</h3>
                {loadingBulkConfig ? (
                  <div className="text-center py-8 text-slate-400">Loading…</div>
                ) : bulkAttendanceCustomFields.length === 0 ? (
                  <div className="text-center py-8 border-2 border-dashed border-slate-100 rounded-2xl text-slate-400 text-sm">
                    No fields configured yet. Add one below or upload an Excel file for this business.
                  </div>
                ) : (
                  <div className="space-y-2">
                    {bulkAttendanceCustomFields.map(f => (
                      <div key={f.name} className="flex items-center justify-between p-3 bg-white border border-slate-200 rounded-xl group hover:shadow-sm transition-shadow">
                        <div>
                          <span className="font-medium text-slate-700">{f.label}</span>
                          <span className="ml-2 text-xs text-slate-400 font-mono">{f.name}</span>
                          <span className="ml-2 text-xs bg-blue-50 text-blue-600 px-1.5 py-0.5 rounded font-medium">{f.type}</span>
                          {f.required && <span className="ml-1 text-xs bg-orange-50 text-orange-600 px-1.5 py-0.5 rounded font-medium">required</span>}
                          {f.type === 'select' && Array.isArray(f.options) && f.options.length > 0 && (
                            <span className="ml-2 text-xs text-slate-500">({f.options.join(', ')})</span>
                          )}
                        </div>
                        <div className="flex items-center gap-1">
                          <button onClick={() => handleEditBulkField(f)} className="p-1.5 text-slate-400 hover:text-blue-500 hover:bg-blue-50 rounded-md transition-all" title="Edit field">
                            <Pencil size={14} />
                          </button>
                          <button onClick={() => handleRemoveBulkField(f.name)} className="p-1.5 text-slate-400 hover:text-red-500 hover:bg-red-50 rounded-md transition-all" title="Delete field">
                            <Trash2 size={14} />
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Add new field */}
              <div className="bg-slate-50 border border-slate-200 rounded-xl p-4 space-y-3">
                <div className="flex justify-between items-center">
                  <h3 className="text-sm font-bold text-slate-600">{isEditingBulkField ? 'Edit Field' : 'Add Field'}</h3>
                  {isEditingBulkField && (
                    <button onClick={handleCancelEdit} className="text-xs text-blue-600 hover:underline">Cancel Edit</button>
                  )}
                </div>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="text-xs text-slate-500 mb-1 block">Field Name (key)</label>
                    <input
                      type="text"
                      placeholder="e.g. year_of_education"
                      value={newBulkField.name}
                      onChange={e => setNewBulkField(p => ({ ...p, name: e.target.value }))}
                      disabled={isEditingBulkField}
                      className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-slate-500 mb-1 block">Display Label</label>
                    <input
                      type="text"
                      placeholder="e.g. Year of Education"
                      value={newBulkField.label}
                      onChange={e => setNewBulkField(p => ({ ...p, label: e.target.value }))}
                      className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm focus:ring-2 focus:ring-emerald-500 outline-none"
                    />
                  </div>
                  <div>
                    <label className="text-xs text-slate-500 mb-1 block">Type</label>
                    <SearchableSelect
                      value={newBulkField.type}
                      onChange={e => setNewBulkField(p => ({ ...p, type: e.target.value }))}
                      className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm focus:ring-2 focus:ring-emerald-500 outline-none bg-white"
                    >
                      <option value="text">Text</option>
                      <option value="number">Number</option>
                      <option value="date">Date</option>
                      <option value="select">Select (dropdown)</option>
                    </SearchableSelect>
                  </div>
                  {newBulkField.type === 'select' && (
                    <div className="col-span-2">
                      <label className="text-xs text-slate-500 mb-1 block">Field Options (comma separated)</label>
                      <input
                        type="text"
                        placeholder="e.g. CS, IT, ENTC"
                        value={newBulkField.options}
                        onChange={e => setNewBulkField(p => ({ ...p, options: e.target.value }))}
                        className="w-full border border-slate-200 rounded-lg px-3 py-2 text-sm focus:ring-2 focus:ring-emerald-500 outline-none"
                      />
                    </div>
                  )}
                  <div className="flex items-end">
                    <label className="flex items-center gap-2 text-sm text-slate-600 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={newBulkField.required}
                        onChange={e => setNewBulkField(p => ({ ...p, required: e.target.checked }))}
                        className="rounded text-emerald-600"
                      />
                      Required field
                    </label>
                  </div>
                </div>
                <button
                  onClick={handleAddBulkField}
                  disabled={!newBulkField.name.trim()}
                  className="w-full bg-emerald-600 text-white py-2 rounded-lg text-sm font-bold hover:bg-emerald-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                >
                  {isEditingBulkField ? 'Update Field' : '+ Add Field'}
                </button>
              </div>
            </div>

            <div className="p-4 border-t border-slate-100 flex justify-end gap-3 bg-slate-50/50">
              <button onClick={() => setShowBulkAttendanceConfigModal(false)} className="px-4 py-2 text-slate-600 hover:bg-slate-200 rounded-lg text-sm font-medium transition-colors">
                Cancel
              </button>
              <button
                onClick={() => handleSaveBulkAttendanceConfig(editingVendor.id)}
                disabled={savingBulkConfig}
                className={`px-6 py-2 bg-emerald-600 text-white rounded-lg text-sm font-bold hover:bg-emerald-700 transition-colors shadow-sm flex items-center gap-2 ${savingBulkConfig ? 'opacity-50 cursor-not-allowed' : ''}`}
              >
                {savingBulkConfig ? (
                  <>
                    <RefreshCw size={14} className="animate-spin" />
                    Saving...
                  </>
                ) : (
                  'Save Configuration'
                )}
              </button>
            </div>
          </div>
        </div>
      )}

      {showLeaveConfigModal && editingVendor && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 z-[60]">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-4xl max-h-[90vh] overflow-hidden flex flex-col border border-slate-200 animate-in fade-in zoom-in duration-200">
            {/* Modal Header */}
            <div className="p-6 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
              <div>
                <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
                  <Shield size={20} className="text-blue-600" />
                  Leave Management Configuration
                </h2>
                <p className="text-sm text-slate-500 mt-0.5">Setup departments and assigning staff for {editingVendor.company_name}</p>
              </div>
              <button
                onClick={() => {
                  setShowLeaveConfigModal(false);
                  setNewStaff({ name: '', role: 'rector', pin: '', department: '' });
                  setNewDept('');
                }}
                className="p-2 hover:bg-slate-200 rounded-full text-slate-400 hover:text-slate-600 transition-colors"
              >
                <X size={20} />
              </button>
            </div>

            {/* Modal Content */}
            <div className="flex-1 overflow-y-auto p-8 grid grid-cols-1 lg:grid-cols-2 gap-8 bg-white">
              <section className="lg:col-span-2 space-y-4 rounded-2xl border border-blue-100 bg-blue-50/30 p-5">
                <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
                  <div>
                    <h3 className="text-lg font-bold text-slate-800 flex items-center gap-2"><Settings size={18} className="text-blue-600" /> Approval Hierarchy</h3>
                    <p className="text-xs text-slate-500 mt-1">Rename and reorder stages. The hierarchy is snapshotted when a student submits a request.</p>
                  </div>
                  <button
                    onClick={() => setLeaveWorkflow(prev => ({
                      ...(prev || { name: 'Leave Approval' }),
                      stages: [...(prev?.stages || []), { display_name: 'New Approver', actor_type: 'staff', role_key: `approver_${(prev?.stages?.length || 0) + 1}`, department_scoped: false, auth_method: 'staff_pin' }]
                    }))}
                    className="px-3 py-2 bg-white border border-blue-200 text-blue-700 rounded-lg text-sm font-bold hover:bg-blue-50"
                  >+ Add Stage</button>
                </div>
                <input
                  value={leaveWorkflow?.name || ''}
                  onChange={e => setLeaveWorkflow(prev => ({ ...(prev || { stages: [] }), name: e.target.value }))}
                  placeholder="Workflow name"
                  className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm outline-none focus:ring-2 focus:ring-blue-200"
                />
                <div className="space-y-2">
                  {(leaveWorkflow?.stages || []).map((stage, index) => (
                    <div key={`${stage.stage_key || 'stage'}-${index}`} className="grid grid-cols-1 md:grid-cols-[auto_1fr_150px_1fr_auto] gap-2 items-center rounded-xl border border-slate-200 bg-white p-3">
                      <span className="w-8 h-8 rounded-full bg-blue-600 text-white flex items-center justify-center text-sm font-bold">{index + 1}</span>
                      <input value={stage.display_name || ''} onChange={e => setLeaveWorkflow(prev => ({ ...prev, stages: prev.stages.map((s, i) => i === index ? { ...s, display_name: e.target.value } : s) }))} className="rounded-lg border border-slate-200 px-2 py-2 text-sm" />
                      <SearchableSelect value={stage.actor_type || 'staff'} onChange={e => setLeaveWorkflow(prev => ({ ...prev, stages: prev.stages.map((s, i) => i !== index ? s : e.target.value === 'parent' ? { ...s, actor_type: 'parent', role_key: 'parent', auth_method: 'face', department_scoped: false } : { ...s, actor_type: 'staff', role_key: s.role_key === 'parent' ? `approver_${index + 1}` : s.role_key, auth_method: 'staff_pin' }) }))} className="rounded-lg border border-slate-200 px-2 py-2 text-sm bg-white">
                        <option value="staff">Staff</option><option value="parent">Parent</option>
                      </SearchableSelect>
                      <div className="flex items-center gap-2">
                        <input disabled={stage.actor_type === 'parent'} value={stage.role_key || ''} onChange={e => setLeaveWorkflow(prev => ({ ...prev, stages: prev.stages.map((s, i) => i === index ? { ...s, role_key: e.target.value.toLowerCase().replace(/[^a-z0-9]+/g, '_') } : s) }))} placeholder="Role key" className="min-w-0 flex-1 rounded-lg border border-slate-200 px-2 py-2 text-sm disabled:bg-slate-100" />
                        <label className="text-[10px] text-slate-500 flex items-center gap-1"><input type="checkbox" disabled={stage.actor_type === 'parent'} checked={!!stage.department_scoped} onChange={e => setLeaveWorkflow(prev => ({ ...prev, stages: prev.stages.map((s, i) => i === index ? { ...s, department_scoped: e.target.checked } : s) }))} /> Dept</label>
                      </div>
                      <div className="flex">
                        <button disabled={index === 0} onClick={() => setLeaveWorkflow(prev => { const stages = [...prev.stages]; [stages[index - 1], stages[index]] = [stages[index], stages[index - 1]]; return { ...prev, stages }; })} className="p-1.5 disabled:opacity-25" title="Move up"><ArrowLeft size={15} /></button>
                        <button disabled={index === leaveWorkflow.stages.length - 1} onClick={() => setLeaveWorkflow(prev => { const stages = [...prev.stages]; [stages[index + 1], stages[index]] = [stages[index], stages[index + 1]]; return { ...prev, stages }; })} className="p-1.5 disabled:opacity-25" title="Move down"><ArrowRight size={15} /></button>
                        <button onClick={() => setLeaveWorkflow(prev => ({ ...prev, stages: prev.stages.filter((_, i) => i !== index) }))} className="p-1.5 text-red-500" title="Remove"><Trash2 size={15} /></button>
                      </div>
                    </div>
                  ))}
                </div>
                <div className="flex items-center justify-between">
                  <p className="text-xs text-slate-500">Parent stages always use face authentication. Existing requests are never rerouted.</p>
                  <button onClick={() => saveLeaveWorkflow(editingVendor.id)} disabled={savingLeaveWorkflow || !leaveWorkflow?.stages?.length} className="px-4 py-2 bg-blue-600 text-white rounded-lg text-sm font-bold disabled:opacity-50">{savingLeaveWorkflow ? 'Saving...' : 'Save Hierarchy'}</button>
                </div>
              </section>
              {/* Left Column: Departments */}
              <div className="space-y-6">
                <div className="flex items-center justify-between">
                  <h3 className="text-lg font-bold text-slate-800 flex items-center gap-2">
                    <Layers size={18} className="text-indigo-600" />
                    Department Registry
                  </h3>
                  <span className="text-xs bg-indigo-50 text-indigo-700 px-2 py-1 rounded-full font-bold">
                    {leaveDepts.length} Departments
                  </span>
                </div>

                <div className="flex gap-2 p-1 bg-slate-50 rounded-xl border border-slate-100 shadow-sm focus-within:ring-2 focus-within:ring-indigo-500/20 transition-all">
                  <input
                    type="text"
                    placeholder="Class name (e.g. 10th A, CSE 1)"
                    className="flex-1 bg-transparent border-none focus:ring-0 text-sm px-3 outline-none"
                    value={newDept}
                    onChange={(e) => setNewDept(e.target.value)}
                  />
                  <button
                    onClick={() => handleAddDept(editingVendor.id)}
                    className="bg-indigo-600 text-white px-4 py-2 rounded-lg text-sm font-bold hover:bg-indigo-700 transition-colors shadow-sm"
                  >
                    Add
                  </button>
                </div>

                <div className="grid grid-cols-1 gap-2">
                  {leaveDepts.length === 0 ? (
                    <div className="text-center py-12 border-2 border-dashed border-slate-100 rounded-2xl text-slate-400">
                      <p className="text-sm">No departments registered yet.</p>
                    </div>
                  ) : (
                    leaveDepts.map((dept, idx) => (
                      <div key={idx} className="flex items-center justify-between p-3 bg-white border border-slate-100 rounded-xl hover:shadow-md transition-shadow group">
                        <span className="font-medium text-slate-700">{dept}</span>
                        <button
                          onClick={() => handleDeleteDept(editingVendor.id, dept)}
                          className="p-1.5 text-slate-300 hover:text-red-500 hover:bg-red-50 rounded-md transition-all opacity-0 group-hover:opacity-100"
                        >
                          <Trash2 size={14} />
                        </button>
                      </div>
                    ))
                  )}
                </div>
              </div>

              {/* Right Column: Staff Members */}
              <div className="space-y-6">
                <div className="flex items-center justify-between">
                  <h3 className="text-lg font-bold text-slate-800 flex items-center gap-2">
                    <Users size={18} className="text-emerald-600" />
                    Leave Approvers
                  </h3>
                  <span className="text-xs bg-emerald-50 text-emerald-700 px-2 py-1 rounded-full font-bold">
                    {leaveStaff.length} Members
                  </span>
                </div>

                <div className="bg-slate-50 p-6 rounded-2xl border border-slate-100 space-y-4 shadow-inner">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                      <label className="block text-[10px] uppercase font-bold text-slate-400 mb-1 ml-1">Staff Name</label>
                      <input
                        type="text"
                        placeholder="Full Name"
                        className="w-full p-2.5 bg-white border border-slate-200 rounded-xl text-sm focus:ring-2 focus:ring-emerald-500/20 outline-none transition-all shadow-sm"
                        value={newStaff.name}
                        onChange={e => setNewStaff({ ...newStaff, name: e.target.value })}
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] uppercase font-bold text-slate-400 mb-1 ml-1">Email (For Automated Leave Alerts)</label>
                      <input
                        type="email"
                        placeholder="e.g. staff@institution.edu"
                        className="w-full p-2.5 bg-white border border-slate-200 rounded-xl text-sm focus:ring-2 focus:ring-emerald-500/20 outline-none transition-all shadow-sm"
                        value={newStaff.email || ''}
                        onChange={e => setNewStaff({ ...newStaff, email: e.target.value })}
                      />
                    </div>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <div>
                      <label className="block text-[10px] uppercase font-bold text-slate-400 mb-1 ml-1">Role</label>
                      <SearchableSelect
                        className="w-full p-2.5 bg-white border border-slate-200 rounded-xl text-sm focus:ring-2 focus:ring-emerald-500/20 outline-none transition-all shadow-sm"
                        value={newStaff.role}
                        onChange={e => setNewStaff({ ...newStaff, role: e.target.value })}
                      >
                        {(leaveWorkflow?.stages || [])
                          .filter((stage, index, stages) => stage.actor_type === 'staff' && stages.findIndex(item => item.actor_type === 'staff' && item.role_key === stage.role_key) === index)
                          .map(stage => <option key={stage.role_key} value={stage.role_key}>{stage.display_name}</option>)}
                      </SearchableSelect>
                    </div>
                    <div>
                      <label className="block text-[10px] uppercase font-bold text-slate-400 mb-1 ml-1">PIN Code (4 digits)</label>
                      <input
                        type="text"
                        maxLength={4}
                        placeholder="e.g. 1234"
                        className="w-full p-2.5 bg-white border border-slate-200 rounded-xl text-sm font-mono tracking-widest focus:ring-2 focus:ring-emerald-500/20 outline-none transition-all shadow-sm"
                        value={newStaff.pin}
                        onChange={e => setNewStaff({ ...newStaff, pin: e.target.value.replace(/\D/g, '') })}
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] uppercase font-bold text-slate-400 mb-1 ml-1">Department (when scoped)</label>
                      <SearchableSelect
                        className="w-full p-2.5 bg-white border border-slate-200 rounded-xl text-sm focus:ring-2 focus:ring-emerald-500/20 outline-none transition-all shadow-sm disabled:opacity-50"
                        value={newStaff.department}
                        disabled={!leaveWorkflow?.stages?.some(stage => stage.actor_type === 'staff' && stage.role_key === newStaff.role && stage.department_scoped)}
                        onChange={e => setNewStaff({ ...newStaff, department: e.target.value })}
                      >
                        <option value="">Select Department</option>
                        {leaveDepts.map((d, i) => (
                          <option key={i} value={d}>{d}</option>
                        ))}
                      </SearchableSelect>
                    </div>
                  </div>
                  <div className="rounded-xl border border-slate-200 bg-white p-4">
                    <div className="mb-3">
                      <p className="text-xs font-bold uppercase tracking-wide text-slate-600">Staff navbar</p>
                      <p className="mt-1 text-xs text-slate-500">Choose the pages this staff member can see after PIN verification. Tenant features still apply.</p>
                    </div>
                    <StaffNavigationPicker
                      value={newStaff.navbar_items}
                      onChange={items => setNewStaff({ ...newStaff, navbar_items: items })}
                      features={effectiveFeatures}
                    />
                  </div>
                  <button
                    type="button"
                    onClick={() => handleCreateStaff(editingVendor.id)}
                    className="w-full bg-emerald-600 text-white py-3 rounded-xl text-sm font-bold hover:bg-emerald-700 transition-all shadow-md shadow-emerald-600/20 flex items-center justify-center gap-2"
                  >
                    <Plus size={18} />
                    Register Staff Member
                  </button>
                </div>

                <div className="grid grid-cols-1 gap-3 overflow-y-auto max-h-[300px] pr-2">
                  {leaveStaff.length === 0 ? (
                    <div className="text-center py-12 border-2 border-dashed border-slate-100 rounded-2xl text-slate-400">
                      <p className="text-sm">No leave approvers registered yet.</p>
                    </div>
                  ) : (
                    leaveStaff.map(staff => {
                      const editingStaff = staffEditor.staffId === staff.id;
                      return (
                        <div key={staff.id} className="rounded-2xl border border-slate-100 bg-white p-4 shadow-sm transition-all hover:shadow-md">
                          <div className="flex items-center justify-between gap-3">
                            <div className="flex min-w-0 items-center gap-3">
                              <div className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full font-bold ${staff.role === 'rector' ? 'bg-blue-100 text-blue-600' : 'bg-purple-100 text-purple-600'}`}>
                                {staff.name.charAt(0).toUpperCase()}
                              </div>
                              <div className="min-w-0">
                                <p className="truncate text-sm font-bold text-slate-800">{staff.name}</p>
                                <p className="text-[10px] font-medium uppercase text-slate-500">
                                  {staff.role} {staff.department ? `• ${staff.department}` : ''}
                                </p>
                                {staff.email && (
                                  <p className="text-[11px] text-slate-500 flex items-center gap-1 mt-0.5 truncate">
                                    <Mail size={11} className="text-slate-400 shrink-0" />
                                    <span className="truncate">{staff.email}</span>
                                  </p>
                                )}
                              </div>
                            </div>
                            <div className="flex items-center gap-2">
                              <div className="mr-2 text-right">
                                <p className="text-[10px] font-bold uppercase text-slate-400">PIN Code</p>
                                <p className="font-mono font-bold tracking-widest text-slate-800">{staff.pin}</p>
                              </div>
                              <button
                                type="button"
                                onClick={() => setStaffEditor(editingStaff
                                  ? { staffId: null, name: '', email: '', role: '', pin: '', department: '', items: [], saving: false }
                                  : {
                                      staffId: staff.id,
                                      name: staff.name || '',
                                      email: staff.email || '',
                                      role: staff.role || '',
                                      pin: staff.pin || '',
                                      department: staff.department || '',
                                      items: staff.navbar_items || DEFAULT_STAFF_NAV_KEYS,
                                      saving: false,
                                    })}
                                className="rounded-lg border border-indigo-200 px-3 py-2 text-xs font-bold text-indigo-700 transition hover:bg-indigo-50"
                              >
                                {editingStaff ? 'Close editor' : 'Edit staff'}
                              </button>
                              <button
                                type="button"
                                onClick={() => handleDeleteStaff(editingVendor.id, staff.id)}
                                className="rounded-lg p-2 text-slate-300 transition-all hover:bg-red-50 hover:text-red-500"
                                aria-label={`Delete ${staff.name}`}
                              >
                                <Trash2 size={16} />
                              </button>
                            </div>
                          </div>
                          {editingStaff && (
                            <div className="mt-4 border-t border-slate-100 pt-4">
                              <div className="mb-4 grid grid-cols-1 gap-3 md:grid-cols-2">
                                <div>
                                  <label className="mb-1 block text-[10px] font-bold uppercase text-slate-400">Staff Name</label>
                                  <input
                                    type="text"
                                    value={staffEditor.name}
                                    onChange={e => setStaffEditor(prev => ({ ...prev, name: e.target.value }))}
                                    className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500/20"
                                  />
                                </div>
                                <div>
                                  <label className="mb-1 block text-[10px] font-bold uppercase text-slate-400">Email (For Automated Leave Alerts)</label>
                                  <input
                                    type="email"
                                    placeholder="e.g. staff@institution.edu"
                                    value={staffEditor.email || ''}
                                    onChange={e => setStaffEditor(prev => ({ ...prev, email: e.target.value }))}
                                    className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500/20"
                                  />
                                </div>
                                <div>
                                  <label className="mb-1 block text-[10px] font-bold uppercase text-slate-400">Role</label>
                                  <SearchableSelect
                                    value={staffEditor.role}
                                    onChange={e => {
                                      const role = e.target.value;
                                      const departmentScoped = leaveWorkflow?.stages?.some(stage => stage.actor_type === 'staff' && stage.role_key === role && stage.department_scoped);
                                      setStaffEditor(prev => ({ ...prev, role, department: departmentScoped ? prev.department : '' }));
                                    }}
                                    className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500/20"
                                  >
                                    {(leaveWorkflow?.stages || [])
                                      .filter((stage, index, stages) => stage.actor_type === 'staff' && stages.findIndex(item => item.actor_type === 'staff' && item.role_key === stage.role_key) === index)
                                      .map(stage => <option key={stage.role_key} value={stage.role_key}>{stage.display_name}</option>)}
                                  </SearchableSelect>
                                </div>
                                <div>
                                  <label className="mb-1 block text-[10px] font-bold uppercase text-slate-400">PIN Code</label>
                                  <input
                                    type="text"
                                    inputMode="numeric"
                                    maxLength={4}
                                    value={staffEditor.pin}
                                    onChange={e => setStaffEditor(prev => ({ ...prev, pin: e.target.value.replace(/\D/g, '') }))}
                                    className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-sm tracking-widest outline-none focus:ring-2 focus:ring-indigo-500/20"
                                  />
                                </div>
                                <div className="md:col-span-2">
                                  <label className="mb-1 block text-[10px] font-bold uppercase text-slate-400">Department (when scoped)</label>
                                  <SearchableSelect
                                    value={staffEditor.department}
                                    disabled={!leaveWorkflow?.stages?.some(stage => stage.actor_type === 'staff' && stage.role_key === staffEditor.role && stage.department_scoped)}
                                    onChange={e => setStaffEditor(prev => ({ ...prev, department: e.target.value }))}
                                    className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-indigo-500/20 disabled:bg-slate-100 disabled:text-slate-400"
                                  >
                                    <option value="">Select Department</option>
                                    {leaveDepts.map(dept => <option key={dept} value={dept}>{dept}</option>)}
                                  </SearchableSelect>
                                </div>
                              </div>
                              <p className="mb-3 text-xs text-slate-500">Only selected pages will appear for this PIN-based staff session.</p>
                              <StaffNavigationPicker
                                value={staffEditor.items}
                                onChange={items => setStaffEditor(prev => ({ ...prev, items }))}
                                features={effectiveFeatures}
                              />
                              <div className="mt-3 flex justify-end">
                                <button
                                  type="button"
                                  disabled={staffEditor.saving}
                                  onClick={() => saveStaffMember(editingVendor.id)}
                                  className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-bold text-white shadow-sm disabled:opacity-50"
                                >
                                  {staffEditor.saving ? 'Saving…' : 'Save staff changes'}
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })
                  )}
                </div>
              </div>
            </div>

            {/* Bottom Section: Student Web Logins */}
            <div className="p-8 border-t border-slate-100 bg-slate-50/10">
              <div className="flex items-center justify-between mb-6">
                <div>
                  <h3 className="text-lg font-bold text-slate-800 flex items-center gap-2">
                    <User className="text-blue-600" size={18} />
                    Student Web Logins
                  </h3>
                  <p className="text-xs text-slate-500 mt-1">Review student account credentials and password status</p>
                </div>
                <button
                  onClick={() => fetchLeaveStudents(editingVendor.id)}
                  className="p-2 bg-white border border-slate-200 rounded-lg text-slate-600 hover:bg-slate-50 transition-all shadow-sm"
                  title="Refresh List"
                >
                  <RefreshCw size={16} />
                </button>
              </div>

              {leaveStudents.length === 0 ? (
                <div className="bg-white p-12 text-center rounded-3xl border-2 border-dashed border-slate-200 text-slate-400">
                  <User size={48} className="mx-auto mb-3 opacity-20" />
                  <p className="font-medium">No student logins found for this vendor.</p>
                  <p className="text-xs mt-1">Students are added automatically on login.</p>
                </div>
              ) : (
                <div className="overflow-hidden bg-white rounded-2xl border border-slate-200 shadow-sm">
                  <div className="overflow-x-auto max-h-[300px]">
                    <table className="w-full text-left border-collapse sticky-header">
                      <thead className="sticky top-0 bg-slate-50 text-slate-500 z-10">
                        <tr className="border-b border-slate-100">
                          <th className="p-4 text-[10px] font-bold uppercase">Student Name</th>
                          <th className="p-4 text-[10px] font-bold uppercase">Username (ID)</th>
                          <th className="p-4 text-[10px] font-bold uppercase">Phone (Initial Pass)</th>
                          <th className="p-4 text-[10px] font-bold uppercase">Status</th>
                          <th className="p-4 text-[10px] font-bold uppercase">Current Pass (Plain)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-50">
                        {leaveStudents.map((stu, i) => (
                          <tr key={i} className="hover:bg-slate-50/50 transition-colors">
                            <td className="p-4">
                              <p className="text-sm font-bold text-slate-800">{stu.name}</p>
                            </td>
                            <td className="p-4">
                              <span className="text-xs font-mono bg-slate-100 text-slate-700 px-2 py-1 rounded">
                                {stu.student_id}
                              </span>
                            </td>
                            <td className="p-4 text-sm text-slate-600">{stu.phone || 'N/A'}</td>
                            <td className="p-4">
                              <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${
                                stu.status === 'Changed' ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'
                              }`}>
                                {stu.status.toUpperCase()}
                              </span>
                            </td>
                            <td className="p-4 text-sm font-mono text-slate-500">{stu.password_plain}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>

            {/* Modal Footer */}
            <div className="p-6 border-t border-slate-100 bg-slate-50/50 flex justify-end">
              <button
                onClick={async () => {
                  setShowLeaveConfigModal(false);
                  setNewStaff({ name: '', role: 'rector', pin: '', department: '' });
                  setNewDept('');
                  if (editingVendor) {
                    await refreshRegistrationConfig(editingVendor.id);
                  }
                }}
                className="bg-slate-900 text-white px-8 py-3 rounded-xl font-bold hover:bg-black transition-all shadow-lg shadow-slate-200"
              >
                Close & Save
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Geofence Configuration Modal ── */}
      {geofenceModal.show && geofenceModal.device && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 z-[70]">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-md overflow-hidden border border-slate-200 animate-in fade-in zoom-in duration-200">
            <div className="p-5 border-b border-slate-100 flex justify-between items-center bg-slate-50/50">
              <div className="flex items-center gap-3">
                <div className="p-2 bg-blue-50 text-blue-600 rounded-xl border border-blue-100">
                  <MapPin size={20} />
                </div>
                <div>
                  <h3 className="font-bold text-slate-800 text-lg">Geofence Settings</h3>
                  <p className="text-xs text-slate-500 font-mono">
                    {geofenceModal.device.device_name || 'Device'} • {geofenceModal.device.device_id}
                  </p>
                </div>
              </div>
              <button
                onClick={() => setGeofenceModal(prev => ({ ...prev, show: false }))}
                className="p-1.5 text-slate-400 hover:text-slate-600 hover:bg-slate-100 rounded-lg transition-colors"
              >
                <X size={20} />
              </button>
            </div>

            <div className="p-6 space-y-4">
              {/* Radius Input */}
              <div>
                <label className="block text-xs font-semibold text-slate-700 mb-1">
                  Allowed Boundary Radius (meters)
                </label>
                <input
                  type="number"
                  placeholder="e.g. 100 (leave blank to disable)"
                  value={geofenceModal.radius}
                  onChange={e => setGeofenceModal(prev => ({ ...prev, radius: e.target.value }))}
                  className="w-full text-sm px-3.5 py-2.5 border border-slate-300 rounded-xl focus:ring-2 focus:ring-blue-500 focus:border-blue-500 outline-none"
                />
                <p className="text-[11px] text-slate-500 mt-1">
                  Mobile app will log out if moved further than this distance from the anchor point.
                </p>
              </div>

              {/* Coordinates Inputs */}
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">Anchor Latitude</label>
                  <input
                    type="text"
                    placeholder="e.g. 18.5204"
                    value={geofenceModal.lat}
                    onChange={e => setGeofenceModal(prev => ({ ...prev, lat: e.target.value, resetAnchor: false }))}
                    className="w-full text-sm px-3.5 py-2.5 border border-slate-300 rounded-xl focus:ring-2 focus:ring-blue-500 focus:border-blue-500 outline-none font-mono"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700 mb-1">Anchor Longitude</label>
                  <input
                    type="text"
                    placeholder="e.g. 73.8567"
                    value={geofenceModal.lng}
                    onChange={e => setGeofenceModal(prev => ({ ...prev, lng: e.target.value, resetAnchor: false }))}
                    className="w-full text-sm px-3.5 py-2.5 border border-slate-300 rounded-xl focus:ring-2 focus:ring-blue-500 focus:border-blue-500 outline-none font-mono"
                  />
                </div>
              </div>

              {/* Quick Calibration Buttons */}
              <div className="flex flex-col gap-2 pt-1">
                {geofenceModal.device.last_lat != null && geofenceModal.device.last_lng != null && (
                  <button
                    type="button"
                    onClick={() => {
                      setGeofenceModal(prev => ({
                        ...prev,
                        lat: String(geofenceModal.device.last_lat),
                        lng: String(geofenceModal.device.last_lng),
                        resetAnchor: false
                      }));
                    }}
                    className="text-xs px-3 py-2 rounded-xl border border-indigo-200 bg-indigo-50/70 text-indigo-700 hover:bg-indigo-100 flex items-center justify-center gap-1.5 font-medium transition-colors"
                  >
                    <MapPin size={14} />
                    Set Anchor to Device's Last Location ({Number(geofenceModal.device.last_lat).toFixed(4)}, {Number(geofenceModal.device.last_lng).toFixed(4)})
                  </button>
                )}

                <button
                  type="button"
                  onClick={() => {
                    setGeofenceModal(prev => ({
                      ...prev,
                      lat: '',
                      lng: '',
                      resetAnchor: true
                    }));
                  }}
                  className="text-xs px-3 py-2 rounded-xl border border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100 flex items-center justify-center gap-1.5 font-medium transition-colors"
                >
                  <RefreshCw size={13} />
                  Auto-Capture Anchor on Next Mobile Heartbeat
                </button>
              </div>

              {/* Location Status Card */}
              <div className="bg-slate-50 p-3.5 rounded-xl border border-slate-200 text-xs text-slate-600 space-y-1.5">
                <div className="flex justify-between">
                  <span className="font-medium text-slate-700">Saved Anchor:</span>
                  <span className="font-mono text-slate-600">
                    {geofenceModal.device.geofence_lat != null
                      ? `${Number(geofenceModal.device.geofence_lat).toFixed(5)}, ${Number(geofenceModal.device.geofence_lng).toFixed(5)}`
                      : 'Not set (will auto-capture)'}
                  </span>
                </div>
                <div className="flex justify-between">
                  <span className="font-medium text-slate-700">Last Reported GPS:</span>
                  <span className="font-mono text-slate-600">
                    {geofenceModal.device.last_lat != null
                      ? `${Number(geofenceModal.device.last_lat).toFixed(5)}, ${Number(geofenceModal.device.last_lng).toFixed(5)}`
                      : 'None received yet'}
                  </span>
                </div>
              </div>
            </div>

            {/* Modal Actions */}
            <div className="p-4 border-t border-slate-100 bg-slate-50/50 flex justify-between items-center">
              <button
                type="button"
                onClick={async () => {
                  if (await confirmDialog(
                    'This device will no longer be restricted to its configured location.',
                    { title: 'Disable geofencing?', confirmLabel: 'Disable', tone: 'danger' },
                  )) {
                    updateDeviceGeofence(geofenceModal.vendorId, geofenceModal.device.device_id, { radius_meters: null });
                  }
                }}
                className="text-xs text-red-600 hover:text-red-700 font-medium px-2 py-1.5"
              >
                Disable Geofence
              </button>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setGeofenceModal(prev => ({ ...prev, show: false }))}
                  className="px-4 py-2 rounded-xl border border-slate-200 text-slate-600 hover:bg-slate-100 text-xs font-semibold"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  onClick={() => {
                    updateDeviceGeofence(geofenceModal.vendorId, geofenceModal.device.device_id, {
                      radius_meters: geofenceModal.radius,
                      latitude: geofenceModal.lat || null,
                      longitude: geofenceModal.lng || null,
                      reset_anchor: geofenceModal.resetAnchor
                    });
                  }}
                  className="px-5 py-2 rounded-xl bg-blue-600 hover:bg-blue-700 text-white text-xs font-semibold shadow-md shadow-blue-200"
                >
                  Save Geofence
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Vendor Email Logs Modal */}
      {selectedVendorEmailLogs && (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 z-[70]">
          <div className="bg-white rounded-2xl max-w-2xl w-full p-6 shadow-2xl border border-slate-100 flex flex-col max-h-[85vh]">
            <div className="flex items-center justify-between pb-4 border-b border-slate-100">
              <div className="flex items-center gap-3">
                <div className="p-2.5 bg-indigo-50 text-indigo-600 rounded-xl">
                  <Mail size={20} />
                </div>
                <div>
                  <h3 className="text-lg font-bold text-slate-800">Email Delivery Logs</h3>
                  <p className="text-xs text-slate-500">Vendor: {selectedVendorEmailLogs.vendor?.name} (ID: {selectedVendorEmailLogs.vendor?.id})</p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSelectedVendorEmailLogs(null)}
                className="p-2 text-slate-400 hover:text-slate-600 rounded-xl hover:bg-slate-100 transition-colors"
              >
                <X size={18} />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto py-4 space-y-3">
              {selectedVendorEmailLogs.loading ? (
                <div className="text-center py-12 text-slate-400 text-sm">Loading delivery logs...</div>
              ) : selectedVendorEmailLogs.logs.length === 0 ? (
                <div className="text-center py-12 text-slate-400 text-sm border-2 border-dashed border-slate-100 rounded-xl">
                  No email dispatch records found for this vendor yet.
                </div>
              ) : (
                selectedVendorEmailLogs.logs.map(log => (
                  <div key={log.id} className="p-3.5 rounded-xl border border-slate-100 bg-slate-50/50 flex flex-col gap-1.5">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-bold text-slate-800 truncate">{log.subject}</span>
                      <span className={`text-[10px] font-bold px-2 py-0.5 rounded-full uppercase ${
                        log.status === 'sent' ? 'bg-emerald-100 text-emerald-700' : 'bg-red-100 text-red-700'
                      }`}>
                        {log.status}
                      </span>
                    </div>
                    <div className="flex items-center justify-between text-xs text-slate-500">
                      <span>To: <strong className="text-slate-700">{log.recipient}</strong></span>
                      <span className="text-[11px] text-slate-400">{log.created_at ? new Date(log.created_at).toLocaleString() : ''}</span>
                    </div>
                    {log.error && (
                      <p className="text-[11px] text-red-600 bg-red-50 p-2 rounded-lg font-mono">{log.error}</p>
                    )}
                  </div>
                ))
              )}
            </div>

            <div className="pt-4 border-t border-slate-100 flex items-center justify-between">
              <span className="text-xs text-slate-500 font-medium">
                Total Delivered: <strong className="text-emerald-600 font-bold">{selectedVendorEmailLogs.total_sent || 0}</strong>
              </span>
              <button
                type="button"
                onClick={() => setSelectedVendorEmailLogs(null)}
                className="px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-xl text-xs font-bold transition-all"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

const StatCard = ({ label, value, prefix = '', suffix = '', icon, color }) => (
  <div className="bg-white p-4 rounded-xl border border-slate-200 shadow-sm flex items-center gap-4">
    <div className="p-3 bg-slate-50 rounded-lg">{icon}</div>
    <div>
      <div className="text-slate-500 text-sm font-medium">{label}</div>
      <div className={`text-2xl font-bold ${color || 'text-slate-800'}`}><CountUpNumber value={value} prefix={prefix} suffix={suffix} /></div>
    </div>
  </div>
);

const StatusBadge = ({ status }) => {
  const styles = {
    active: 'bg-green-100 text-green-700 border-green-200',
    suspended: 'bg-red-100 text-red-700 border-red-200',
    expired: 'bg-orange-100 text-orange-700 border-orange-200'
  };

  return (
    <span className={`px-2 py-1 rounded-full text-xs font-semibold border capitalize ${styles[status] || styles.active}`}>
      {status}
    </span>
  );
};

export default SuperAdminDashboard;
