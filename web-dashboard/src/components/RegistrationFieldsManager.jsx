import { useEffect, useState } from 'react';
import axios from 'axios';
import { Loader2, Type, X } from 'lucide-react';
import { API_URL } from '../config';

const editableTypes = [
  { value: 'text', label: 'Text' },
  { value: 'number', label: 'Numerical' },
  { value: 'select', label: 'Dropdown' },
];

const normalizedKey = field => String(field?.field || field?.key || field?.name || '').trim();
const normalizedIdentity = field => normalizedKey(field)
  .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
  .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
  .toLowerCase()
  .replace(/[^a-z0-9]+/g, '_')
  .replace(/^_+|_+$/g, '');
const isNameField = field => field?.is_name || ['name', 'full_name', 'student_name', 'employee_name'].includes(normalizedIdentity(field));
const isPhoneField = field => field?.is_phone || ['phone', 'mobile', 'mobile_number', 'phone_number', 'contact_number'].includes(normalizedIdentity(field));
const isClassField = field => ['class', 'class_id', 'class_section'].includes(normalizedIdentity(field));
const normalizedType = value => {
  const type = String(value || 'text').trim().toLowerCase();
  return type === 'dropdown' ? 'select' : type;
};
const typeLabel = value => {
  const type = normalizedType(value);
  if (type === 'number') return 'Numerical';
  if (type === 'select') return 'Dropdown';
  if (type === 'class_select') return 'Class selector';
  if (type === 'multiselect') return 'Multi-select';
  return type.charAt(0).toUpperCase() + type.slice(1);
};
const editableField = field => ({
  ...field,
  field: normalizedKey(field),
  label: String(field?.label || normalizedKey(field)).trim(),
  type: normalizedType(field?.type),
  required: Boolean(field?.required),
  enabled: field?.enabled !== false,
  options: Array.isArray(field?.options)
    ? Array.from(new Set(field.options.map(option => String(option).trim()).filter(Boolean)))
    : [],
  optionDraft: '',
});

const RegistrationFieldsManager = ({ open, vendorId, onClose, onSaved }) => {
  const [fields, setFields] = useState([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return undefined;
    let active = true;
    setLoading(true);
    setError('');
    if (!vendorId) {
      setFields([]);
      setError('The institution could not be identified. Sign in again and retry.');
      setLoading(false);
      return undefined;
    }
    axios.get(`${API_URL}/admin/vendors/${vendorId}/registration-config`)
      .then(response => {
        if (!active) return;
        setFields((response.data?.config || []).map(editableField).filter(field => field.field));
      })
      .catch(requestError => {
        if (!active) return;
        setFields([]);
        setError(requestError.response?.data?.error || 'Unable to load student import fields.');
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [open, vendorId]);

  if (!open) return null;

  const updateField = (index, patch) => {
    setFields(current => current.map((field, fieldIndex) => (
      fieldIndex === index ? { ...field, ...patch } : field
    )));
  };
  const addOption = index => {
    setFields(current => current.map((field, fieldIndex) => {
      if (fieldIndex !== index) return field;
      const option = String(field.optionDraft || '').trim();
      if (!option || field.options.some(existing => existing.toLowerCase() === option.toLowerCase())) {
        return { ...field, optionDraft: '' };
      }
      return { ...field, options: [...field.options, option], optionDraft: '' };
    }));
  };
  const removeOption = (fieldIndex, optionIndex) => {
    setFields(current => current.map((field, index) => (
      index === fieldIndex
        ? { ...field, options: field.options.filter((_, currentIndex) => currentIndex !== optionIndex) }
        : field
    )));
  };
  const save = async () => {
    const emptyDropdown = fields.find(field => (
      field.enabled
      && field.type === 'select'
      && field.options.length === 0
      && !field.options_source
      && !isNameField(field)
      && !isPhoneField(field)
      && !field.is_id
    ));
    if (emptyDropdown) {
      setError(`Add at least one dropdown option for ${emptyDropdown.label}.`);
      return;
    }
    const config = fields.map(field => {
      const coreTextField = isNameField(field) || isPhoneField(field) || field.is_id;
      const item = {
        field: field.field,
        name: field.field,
        label: field.label || field.field,
        type: coreTextField ? 'text' : field.type,
        required: isNameField(field) || isClassField(field) ? true : Boolean(field.required),
        enabled: field.enabled !== false,
        options: !coreTextField && ['select', 'multiselect'].includes(field.type) ? field.options : [],
        is_name: Boolean(field.is_name),
        is_phone: Boolean(field.is_phone),
        is_id: Boolean(field.is_id),
      };
      if (field.options_source) item.options_source = field.options_source;
      if (field.default !== undefined) item.default = Boolean(field.default);
      return item;
    });
    setSaving(true);
    setError('');
    try {
      await axios.put(`${API_URL}/admin/vendors/${vendorId}/registration-config`, { config });
      onSaved?.();
      onClose();
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Unable to update student import fields.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-900/60 p-3 backdrop-blur-sm sm:p-4">
      <div className="flex max-h-[calc(100dvh-1.5rem)] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xl sm:max-h-[calc(100dvh-2rem)]">
        <div className="flex shrink-0 items-start justify-between gap-3 border-b border-slate-100 bg-slate-50/70 px-4 py-4 sm:px-6">
          <div>
            <div className="flex items-center gap-2"><Type size={20} className="text-violet-600" /><h2 className="text-xl font-bold text-slate-800">Student Import Fields</h2></div>
            <p className="mt-1 text-xs text-slate-500">Configure labels and data types used when student spreadsheet columns are imported.</p>
          </div>
          <button type="button" onClick={onClose} disabled={saving} className="rounded-lg p-2 text-slate-400 hover:bg-slate-200 hover:text-slate-600 disabled:opacity-50" aria-label="Close student import fields"><X size={20} /></button>
        </div>

        <div className="flex-1 space-y-3 overflow-y-auto p-4 sm:p-6">
          {loading ? (
            <div className="flex items-center justify-center py-12 text-sm text-slate-500"><Loader2 size={18} className="mr-2 animate-spin" />Loading import fields…</div>
          ) : fields.length === 0 ? (
            <div className="rounded-xl border border-dashed border-slate-300 bg-slate-50 px-6 py-10 text-center"><Type size={30} className="mx-auto mb-3 text-slate-300" /><p className="font-semibold text-slate-700">No imported fields are configured yet.</p><p className="mt-1 text-xs text-slate-500">Import a student spreadsheet first; its columns will then appear here.</p></div>
          ) : fields.map((field, fieldIndex) => {
            const typeIsEditable = editableTypes.some(type => type.value === field.type)
              && !isNameField(field) && !isPhoneField(field) && !field.is_id
              && !isClassField(field) && !field.options_source;
            const requiredIsLocked = isNameField(field) || isClassField(field);
            return (
              <div key={`${field.field}-${fieldIndex}`} className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
                <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                  <div className="min-w-0 flex-1">
                    <label className="mb-1 block text-[11px] font-bold uppercase tracking-wider text-slate-500">Display label</label>
                    <input type="text" value={field.label} maxLength={160} onChange={event => updateField(fieldIndex, { label: event.target.value })} className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-semibold text-slate-800 outline-none focus:border-violet-500 focus:ring-2 focus:ring-violet-500/15" />
                    <div className="mt-1 flex items-center gap-2 text-[11px] text-slate-400"><span>Spreadsheet/system key:</span><code className="rounded bg-slate-200/70 px-1.5 py-0.5 text-slate-600">{field.field}</code></div>
                  </div>
                  <div className="shrink-0">
                    <div className="mb-1 flex items-center justify-between gap-3"><span className="text-[11px] font-bold uppercase tracking-wider text-slate-500">Data type</span><span className="rounded-full bg-violet-50 px-2 py-0.5 text-[10px] font-bold text-violet-700">{typeLabel(field.type)}</span></div>
                    {typeIsEditable ? <div className="grid grid-cols-3 gap-1 rounded-lg bg-slate-200/80 p-1">{editableTypes.map(type => <button key={type.value} type="button" onClick={() => updateField(fieldIndex, { type: type.value })} className={`rounded-md px-2 py-1.5 text-xs font-semibold ${field.type === type.value ? 'bg-white text-violet-600 shadow-sm' : 'text-slate-600 hover:text-slate-900'}`}>{type.label}</button>)}</div> : <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs text-slate-500">Managed by the system configuration</div>}
                  </div>
                </div>
                <div className="mt-3 border-t border-slate-200/80 pt-3"><label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-700"><input type="checkbox" checked={requiredIsLocked || field.required} disabled={requiredIsLocked} onChange={event => updateField(fieldIndex, { required: event.target.checked })} className="h-4 w-4 rounded border-slate-300 text-violet-600 focus:ring-violet-500 disabled:opacity-60" />Required during import{requiredIsLocked ? ' (system)' : ''}</label></div>
                {field.type === 'select' && !field.options_source && <div className="mt-3 border-t border-slate-200/80 pt-3"><div className="mb-2 text-[11px] font-bold uppercase tracking-wider text-slate-500">Dropdown options ({field.options.length})</div><div className="mb-2 flex max-h-24 flex-wrap gap-1.5 overflow-y-auto">{field.options.map((option, optionIndex) => <span key={`${option}-${optionIndex}`} className="inline-flex items-center gap-1 rounded-full border border-violet-200 bg-violet-50 px-2 py-1 text-xs font-medium text-violet-700">{option}<button type="button" onClick={() => removeOption(fieldIndex, optionIndex)} className="text-violet-400 hover:text-violet-800" aria-label={`Remove ${option}`}><X size={12} /></button></span>)}</div><div className="flex gap-2"><input type="text" value={field.optionDraft} maxLength={160} placeholder="Add a dropdown option" onChange={event => updateField(fieldIndex, { optionDraft: event.target.value })} onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); addOption(fieldIndex); } }} className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs outline-none focus:border-violet-500" /><button type="button" onClick={() => addOption(fieldIndex)} className="rounded-lg bg-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-300">Add option</button></div></div>}
              </div>
            );
          })}
          {error && <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm font-medium text-rose-700">{error}</div>}
        </div>

        <div className="grid shrink-0 grid-cols-1 gap-2 border-t border-slate-100 bg-slate-50/80 px-4 py-3 sm:flex sm:justify-end sm:gap-3 sm:px-6 sm:py-4"><button type="button" onClick={onClose} disabled={saving} className="order-2 w-full rounded-xl border border-slate-200 bg-white px-5 py-2.5 text-sm font-semibold text-slate-600 disabled:opacity-50 sm:order-1 sm:w-auto">Cancel</button><button type="button" onClick={save} disabled={loading || saving || fields.length === 0} className="order-1 inline-flex w-full items-center justify-center rounded-xl bg-violet-600 px-5 py-2.5 text-sm font-semibold text-white disabled:opacity-50 sm:order-2 sm:w-auto">{saving && <Loader2 size={15} className="mr-2 animate-spin" />}{saving ? 'Saving…' : 'Save Import Fields'}</button></div>
      </div>
    </div>
  );
};

export default RegistrationFieldsManager;
