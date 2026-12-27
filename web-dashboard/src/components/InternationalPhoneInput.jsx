export const COUNTRIES = [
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

const SORTED_COUNTRIES = [...COUNTRIES].sort((left, right) => right.dial.length - left.dial.length);

const partsForValue = value => {
  const raw = String(value || '').trim();
  const hasIntlPrefix = raw.startsWith('+') || raw.startsWith('00');
  const digits = hasIntlPrefix && raw.startsWith('00') ? digitsOnly(raw).slice(2) : digitsOnly(raw);
  if (!hasIntlPrefix) return { country: COUNTRIES[0], national: digits };
  const country = SORTED_COUNTRIES
    .find(item => digits.startsWith(item.dial)) || COUNTRIES[0];
  return { country, national: digits.slice(country.dial.length) };
};

export const extractPhoneDialCode = value => {
  const { country } = partsForValue(value);
  return country?.dial ? `+${country.dial}` : '+91';
};

export const toInternationalPhone = (value, defaultDial = '91') => {
  if (!value) return '';
  const raw = String(value).trim();
  const digits = digitsOnly(raw);
  if (!digits) return '';
  if (raw.startsWith('+')) return `+${digits}`;
  if (raw.startsWith('00')) return `+${digits.slice(2)}`;
  const cleanDial = digitsOnly(defaultDial) || '91';
  if (digits.length > 10 && digits.startsWith(cleanDial) && digits.length - cleanDial.length <= 10) {
    return `+${digits}`;
  }
  const national = digits.replace(/^0+/, '');
  return national ? `+${cleanDial}${national}` : '';
};

export const isValidInternationalPhone = value => {
  if (!value) return true;
  const normalized = toInternationalPhone(value);
  const digits = digitsOnly(normalized);
  return normalized.startsWith('+') && digits.length >= 7 && digits.length <= 15;
};

const InternationalPhoneInput = ({ value, onChange, required = false, disabled = false, className = '', placeholder = 'Mobile number' }) => {
  const { country, national } = partsForValue(value);
  const updateValue = (nextCountry, nextInput) => {
    const raw = String(nextInput || '').trim();
    const hasIntlPrefix = raw.startsWith('+') || raw.startsWith('00');
    const rawDigits = hasIntlPrefix && raw.startsWith('00') ? digitsOnly(raw).slice(2) : digitsOnly(raw);
    if (!rawDigits) {
      onChange('');
      return;
    }
    if (hasIntlPrefix) {
      const matched = SORTED_COUNTRIES.find(item => rawDigits.startsWith(item.dial) && rawDigits.length - item.dial.length >= 6);
      if (matched) {
        const cleanNational = rawDigits.slice(matched.dial.length).replace(/^0+/, '');
        onChange(cleanNational ? `+${matched.dial}${cleanNational}` : '');
        return;
      }
      onChange(`+${rawDigits}`);
      return;
    }
    let cleanNational = rawDigits.replace(/^0+/, '');
    if (cleanNational.length > 10 && cleanNational.startsWith(nextCountry.dial) && cleanNational.length - nextCountry.dial.length <= 10) {
      cleanNational = cleanNational.slice(nextCountry.dial.length).replace(/^0+/, '');
    }
    onChange(cleanNational ? `+${nextCountry.dial}${cleanNational}` : '');
  };

  return (
    <div className={`flex w-full min-w-0 items-stretch overflow-hidden rounded-lg border border-slate-300 bg-white focus-within:border-violet-500 focus-within:ring-2 focus-within:ring-violet-500/15 ${className}`}>
      <div className="relative flex w-[88px] shrink-0 items-center justify-center border-r border-slate-200 bg-slate-50 px-2 text-sm font-semibold text-slate-700">
        <span className="pointer-events-none truncate">
          {country.code} +{country.dial}
        </span>
        <svg
          aria-hidden="true"
          viewBox="0 0 20 20"
          fill="currentColor"
          className="pointer-events-none ml-0.5 h-4 w-4 shrink-0 text-slate-400"
        >
          <path
            fillRule="evenodd"
            d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z"
            clipRule="evenodd"
          />
        </svg>
        <select
          aria-label="Country calling code"
          value={country.code}
          disabled={disabled}
          onChange={event => {
            const nextCountry = COUNTRIES.find(item => item.code === event.target.value) || COUNTRIES[0];
            updateValue(nextCountry, national);
          }}
          className="absolute inset-0 h-full w-full cursor-pointer opacity-0 disabled:cursor-not-allowed"
        >
          {COUNTRIES.map(item => (
            <option key={item.code} value={item.code}>
              {item.name} (+{item.dial})
            </option>
          ))}
        </select>
      </div>
      <input
        type="tel"
        inputMode="tel"
        autoComplete="tel-national"
        value={national}
        required={required}
        disabled={disabled}
        minLength={6}
        maxLength={18}
        pattern="[0-9]{6,14}"
        placeholder={placeholder}
        onChange={event => updateValue(country, event.target.value)}
        className="w-full min-w-0 flex-1 border-0 bg-white px-3 py-2.5 text-sm text-slate-900 outline-none disabled:opacity-60"
      />
    </div>
  );
};

export default InternationalPhoneInput;
