import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, KeyRound, Loader2, MessageCircle, ShieldCheck, Zap } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import BrandLogo from '../components/BrandLogo';
import ThemeSwitch from '../components/ThemeSwitch';
import InternationalPhoneInput, {
  extractPhoneDialCode,
  isValidInternationalPhone,
  toInternationalPhone,
} from '../components/InternationalPhoneInput';

const configuredVendor = import.meta.env.VITE_PARENT_VENDOR_ID || '';

const ParentLogin = () => {
  const [mobileNumber, setMobileNumber] = useState('');
  const [otpCode, setOtpCode] = useState('');
  const [challengeId, setChallengeId] = useState('');
  const [maskedPhone, setMaskedPhone] = useState('');
  const [institutionName, setInstitutionName] = useState('');
  const [selectedVendorId, setSelectedVendorId] = useState(null);
  const [vendorChoices, setVendorChoices] = useState([]);
  const [step, setStep] = useState('phone'); // 'phone' | 'otp'
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [resendIn, setResendIn] = useState(0);
  const submitted = useRef(false);
  const { user, requestParentWhatsappOtp, verifyParentWhatsappOtp, completeLoginTransition } = useAuth();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const urlVendorId = searchParams.get('vendor') || searchParams.get('vendor_id') || configuredVendor || null;
  const activeVendorId = selectedVendorId || urlVendorId;
  const requestedRedirect = searchParams.get('redirect');
  const parentDestination = ['/parent', '/parent/leaves', '/parent/attendance'].includes(requestedRedirect)
    ? requestedRedirect
    : '/parent';

  useEffect(() => {
    if (user?.role === 'parent') navigate(parentDestination, { replace: true });
  }, [user, navigate, parentDestination]);

  useEffect(() => {
    if (resendIn <= 0) return undefined;
    const timer = window.setTimeout(() => {
      setResendIn((seconds) => Math.max(0, seconds - 1));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [resendIn]);

  const sendOtp = async (overrideVendorId = null) => {
    if (submitted.current) return;
    const digits = mobileNumber.replace(/\D/g, '');
    if (!mobileNumber.trim() || !isValidInternationalPhone(mobileNumber) || digits.length < 7 || digits.length > 15) {
      setError('Enter the registered parent mobile number.');
      return;
    }
    submitted.current = true;
    setLoading(true);
    setError('');
    try {
      const normalizedMobile = toInternationalPhone(mobileNumber);
      const countryCode = extractPhoneDialCode(normalizedMobile);
      const targetVendor = overrideVendorId || activeVendorId;
      const result = await requestParentWhatsappOtp(normalizedMobile, targetVendor, countryCode);
      if (!result.success) {
        if (result.vendors && result.vendors.length > 0) {
          setVendorChoices(result.vendors);
        }
        if (result.code === 'OTP_COOLDOWN' && result.challengeId) {
          setChallengeId(result.challengeId);
          setResendIn(result.resendIn || 60);
          setStep('otp');
        }
        setError(result.error);
        return;
      }
      setVendorChoices([]);
      setSelectedVendorId(result.vendorId || targetVendor || null);
      setChallengeId(result.challengeId);
      setMaskedPhone(result.maskedPhone || normalizedMobile);
      setInstitutionName(result.institutionName || '');
      setOtpCode('');
      setResendIn(result.resendIn || 60);
      setStep('otp');
    } finally {
      submitted.current = false;
      setLoading(false);
    }
  };

  const handlePhoneSubmit = async (event) => {
    event.preventDefault();
    await sendOtp();
  };

  const handleOtpSubmit = async (event) => {
    event.preventDefault();
    if (submitted.current) return;
    const cleanCode = otpCode.replace(/\D/g, '');
    if (cleanCode.length !== 6) {
      setError('Enter the 6-digit OTP received on WhatsApp.');
      return;
    }
    submitted.current = true;
    setLoading(true);
    setError('');
    try {
      const result = await verifyParentWhatsappOtp(challengeId, cleanCode);
      if (!result.success) {
        setError(result.error);
        return;
      }
      await completeLoginTransition(() => navigate(parentDestination, { replace: true }));
    } finally {
      submitted.current = false;
      setLoading(false);
    }
  };

  return (
    <main className="app-content relative flex min-h-screen flex-col overflow-hidden bg-[var(--bg-body)] px-4 py-6 text-[var(--text-main)] sm:py-10">
      <div className="pointer-events-none absolute -left-40 -top-48 h-[34rem] w-[34rem] rounded-full bg-violet-500/15 blur-3xl" />
      <div className="pointer-events-none absolute -bottom-48 -right-40 h-[30rem] w-[30rem] rounded-full bg-cyan-400/10 blur-3xl" />
      <div
        className="pointer-events-none absolute inset-0 opacity-30"
        style={{
          backgroundImage: 'linear-gradient(rgba(124,58,255,0.07) 1px, transparent 1px), linear-gradient(90deg, rgba(124,58,255,0.07) 1px, transparent 1px)',
          backgroundSize: '48px 48px',
        }}
      />

      <div className="absolute right-4 top-4 z-20 rounded-full border border-[var(--border-top)] bg-[var(--bg-topbar)] px-2 shadow-[var(--shadow-topbar)] backdrop-blur-xl sm:right-7 sm:top-6">
        <ThemeSwitch />
      </div>

      <div className="relative z-10 mx-auto flex w-full max-w-md flex-1 items-center pt-12 sm:pt-0">
        <section className="w-full overflow-hidden rounded-3xl border border-[var(--glass-border)] bg-[var(--glass-card-bg)] shadow-[var(--glass-shadow)] backdrop-blur-2xl">
          <header className="relative border-b border-[var(--border-card)] px-6 pb-7 pt-8 text-center sm:px-8">
            <div className="absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-violet-400 to-transparent" />
            <div className="relative mx-auto mb-4 h-[76px] w-[76px]">
              <div className="absolute -inset-2 rounded-full border border-violet-400/20" />
              <div className="flex h-full w-full items-center justify-center rounded-2xl border border-[var(--border-card)] bg-[var(--bg-card)] shadow-lg">
                <BrandLogo className="h-[62px] w-[62px]" />
              </div>
            </div>
            <p className="mb-1 text-[10px] font-bold uppercase tracking-[0.28em] text-violet-600">TapInX</p>
            <h1 className="text-2xl font-extrabold tracking-tight text-[var(--text-primary)]">Parent Portal</h1>
            <p className="mt-2 flex items-center justify-center gap-1.5 text-xs text-[var(--text-tertiary)]">
              <Zap size={12} className="text-violet-500" /> Powered by OpenVisionX<sup className="ml-0.5 text-[0.65em] font-semibold">™</sup>
            </p>
          </header>

          <div className="p-6 sm:p-8">
            <div className="mb-6 rounded-2xl border border-emerald-200 bg-emerald-50 p-4">
              <div className="flex items-start gap-3">
                {step === 'otp' ? (
                  <MessageCircle className="mt-0.5 shrink-0 text-emerald-600" size={20} />
                ) : (
                  <ShieldCheck className="mt-0.5 shrink-0 text-emerald-600" size={20} />
                )}
                <div>
                  <p className="text-sm font-semibold text-slate-900">
                    {step === 'otp' ? 'Check your WhatsApp' : 'WhatsApp OTP Login'}
                  </p>
                  <p className="mt-1 text-xs leading-5 text-slate-600">
                    {step === 'otp'
                      ? `We sent a 6-digit login code to ${maskedPhone}${institutionName ? ` from ${institutionName}` : ''}. It expires in 5 minutes.`
                      : 'Enter your registered mobile number. We will send a one-time OTP on WhatsApp from your institution’s connected number.'}
                  </p>
                </div>
              </div>
            </div>

            {step === 'phone' ? (
              <form onSubmit={handlePhoneSubmit} className="space-y-5">
                <div className="block">
                  <span className="mb-2 block text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-tertiary)]">
                    Parent&apos;s registered mobile number
                  </span>
                  <InternationalPhoneInput
                    value={mobileNumber}
                    onChange={(val) => {
                      setMobileNumber(val);
                      if (vendorChoices.length > 0) setVendorChoices([]);
                    }}
                    required
                    placeholder="Enter mobile number"
                    className="rounded-xl border-[var(--border-card)] bg-[var(--bg-input)] text-[var(--text-primary)]"
                  />
                  <p className="mt-1.5 text-[11px] text-[var(--text-tertiary)]">
                    Country code is attached automatically. Both local and +country-code records are matched.
                  </p>
                </div>

                {vendorChoices.length > 0 && (
                  <div className="space-y-2 rounded-2xl border border-violet-200 bg-violet-50 p-3.5">
                    <p className="text-xs font-semibold text-violet-900">Select your institution:</p>
                    <div className="space-y-1.5">
                      {vendorChoices.map((v) => (
                        <button
                          key={v.id}
                          type="button"
                          onClick={() => {
                            setSelectedVendorId(v.id);
                            sendOtp(v.id);
                          }}
                          className="w-full rounded-xl border border-violet-200 bg-white px-3.5 py-2.5 text-left text-sm font-semibold text-slate-800 transition hover:border-violet-500 hover:bg-violet-50"
                        >
                          {v.name}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {error && <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>}

                <button
                  type="submit"
                  disabled={loading}
                  className="flex w-full items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-3.5 text-sm font-bold text-white shadow-lg shadow-emerald-600/20 transition hover:bg-emerald-500 disabled:cursor-wait disabled:opacity-60"
                >
                  {loading ? <Loader2 className="animate-spin" size={17} /> : <MessageCircle size={17} />}
                  {loading ? 'Sending WhatsApp OTP…' : 'Send WhatsApp OTP'}
                </button>
              </form>
            ) : (
              <form onSubmit={handleOtpSubmit} className="space-y-5">
                <label className="block">
                  <span className="mb-2 block text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-tertiary)]">
                    6-Digit WhatsApp OTP
                  </span>
                  <span className="relative block">
                    <KeyRound className="absolute left-4 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)]" size={18} />
                    <input
                      type="text"
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      autoFocus
                      maxLength={6}
                      value={otpCode}
                      onChange={(event) => setOtpCode(event.target.value.replace(/\D/g, '').slice(0, 6))}
                      placeholder="••••••"
                      className="w-full rounded-xl border border-[var(--border-card)] bg-[var(--bg-input)] py-3.5 pl-11 pr-4 text-center font-mono text-xl font-bold tracking-[0.45em] text-[var(--text-primary)] outline-none transition focus:border-violet-500 focus:ring-4 focus:ring-violet-500/10"
                      required
                    />
                  </span>
                </label>

                {error && <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>}

                <button
                  type="submit"
                  disabled={loading || otpCode.length !== 6}
                  className="flex w-full items-center justify-center gap-2 rounded-xl bg-violet-600 px-4 py-3.5 text-sm font-bold text-white shadow-lg shadow-violet-600/20 transition hover:bg-violet-500 disabled:cursor-not-allowed disabled:opacity-60"
                >
                  {loading && <Loader2 className="animate-spin" size={17} />}
                  {loading ? 'Verifying OTP…' : 'Verify & Open Parent Portal'}
                </button>

                <div className="flex items-center justify-between text-xs">
                  <button
                    type="button"
                    onClick={() => {
                      setStep('phone');
                      setOtpCode('');
                      setError('');
                    }}
                    className="inline-flex items-center gap-1 font-semibold text-slate-600 hover:text-slate-900"
                  >
                    <ArrowLeft size={13} /> Change number
                  </button>
                  <button
                    type="button"
                    disabled={loading || resendIn > 0}
                    onClick={() => sendOtp()}
                    className="font-semibold text-emerald-700 hover:text-emerald-600 disabled:cursor-not-allowed disabled:text-slate-400"
                  >
                    {resendIn > 0 ? `Resend OTP in ${resendIn}s` : 'Resend WhatsApp OTP'}
                  </button>
                </div>
              </form>
            )}

            <p className="mt-7 text-center text-xs text-[var(--text-tertiary)]">
              Staff member? <Link to="/login" className="font-semibold text-violet-600 hover:text-violet-500">Use staff sign in</Link>
            </p>
          </div>
        </section>
      </div>
    </main>
  );
};

export default ParentLogin;
