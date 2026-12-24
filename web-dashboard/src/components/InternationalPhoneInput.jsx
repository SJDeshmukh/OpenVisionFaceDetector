import SearchableSelect from './SearchableSelect';

const COUNTRIES = [
  { code: 'IN', name: 'India', dial: '91' },
  { code: 'US', name: 'United States', dial: '1' },
  { code: 'CA', name: 'Canada', dial: '1' },
  { code: 'GB', name: 'United Kingdom', dial: '44' },
  { code: 'AE', name: 'United Arab Emirates', dial: '971' },
  { code: 'SA', name: 'Saudi Arabia', dial: '966' },
  { code: 'QA', name: 'Qatar', dial: '974' },
  { code: 'KW', name: 'Kuwait', dial: '965' },
  { code: 'OM', name: 'Oman', dial: '968' },
  { code: 'BH', name: 'Bahrain', dial: '973' },
  { code: 'SG', name: 'Singapore', dial: '65' },
  { code: 'MY', name: 'Malaysia', dial: '60' },
  { code: 'AU', name: 'Australia', dial: '61' },
  { code: 'NZ', name: 'New Zealand', dial: '64' },
  { code: 'DE', name: 'Germany', dial: '49' },
  { code: 'FR', name: 'France', dial: '33' },
  { code: 'IT', name: 'Italy', dial: '39' },
  { code: 'ES', name: 'Spain', dial: '34' },
  { code: 'NL', name: 'Netherlands', dial: '31' },
  { code: 'IE', name: 'Ireland', dial: '353' },
  { code: 'CH', name: 'Switzerland', dial: '41' },
  { code: 'JP', name: 'Japan', dial: '81' },
  { code: 'KR', name: 'South Korea', dial: '82' },
  { code: 'CN', name: 'China', dial: '86' },
  { code: 'BD', name: 'Bangladesh', dial: '880' },
  { code: 'NP', name: 'Nepal', dial: '977' },
  { code: 'LK', name: 'Sri Lanka', dial: '94' },
  { code: 'PK', name: 'Pakistan', dial: '92' },
  { code: 'ZA', name: 'South Africa', dial: '27' },
  { code: 'KE', name: 'Kenya', dial: '254' },
  { code: 'NG', name: 'Nigeria', dial: '234' },
  { code: 'BR', name: 'Brazil', dial: '55' },
  { code: 'MX', name: 'Mexico', dial: '52' },
];

const digitsOnly = value => String(value || '').replace(/\D/g, '');

const partsForValue = value => {
  const raw = String(value || '').trim();
  const digits = digitsOnly(raw);
  if (!raw.startsWith('+')) return { country: COUNTRIES[0], national: digits };
  const country = [...COUNTRIES]
    .sort((left, right) => right.dial.length - left.dial.length)
    .find(item => digits.startsWith(item.dial)) || COUNTRIES[0];
  return { country, national: digits.slice(country.dial.length) };
};

export const toInternationalPhone = value => {
  if (!value) return '';
  const raw = String(value).trim();
  const digits = digitsOnly(raw);
  if (!digits) return '';
  if (raw.startsWith('+')) return `+${digits}`;
  return digits.length === 10 ? `+91${digits}` : `+${digits}`;
};

export const isValidInternationalPhone = value => {
  if (!value) return true;
  const normalized = toInternationalPhone(value);
  const digits = digitsOnly(normalized);
  return normalized.startsWith('+') && digits.length >= 7 && digits.length <= 15;
};

const InternationalPhoneInput = ({ value, onChange, required = false, disabled = false, className = '' }) => {
  const { country, national } = partsForValue(value);
  const updateValue = (nextCountry, nextNational) => {
    const cleanNational = digitsOnly(nextNational).replace(/^0+/, '');
    onChange(cleanNational ? `+${nextCountry.dial}${cleanNational}` : '');
  };

  return (
    <div className={`flex min-w-0 overflow-hidden rounded-lg border border-slate-300 bg-white focus-within:border-violet-500 focus-within:ring-2 focus-within:ring-violet-500/15 ${className}`}>
      <SearchableSelect
        aria-label="Country calling code"
        value={country.code}
        disabled={disabled}
        onChange={event => {
          const nextCountry = COUNTRIES.find(item => item.code === event.target.value) || COUNTRIES[0];
          updateValue(nextCountry, national);
        }}
        className="max-w-[9rem] shrink-0 border-0 border-r border-slate-200 bg-slate-50 px-2 py-2.5 text-sm outline-none disabled:opacity-60"
      >
        {COUNTRIES.map(item => <option key={item.code} value={item.code}>{item.name} (+{item.dial})</option>)}
      </SearchableSelect>
      <input
        type="tel"
        inputMode="numeric"
        autoComplete="tel-national"
        value={national}
        required={required}
        disabled={disabled}
        minLength={6}
        maxLength={14}
        pattern="[0-9]{6,14}"
        placeholder="Mobile number"
        onChange={event => updateValue(country, event.target.value)}
        className="min-w-0 flex-1 border-0 bg-white px-3 py-2.5 text-sm outline-none disabled:opacity-60"
      />
    </div>
  );
};

export default InternationalPhoneInput;
