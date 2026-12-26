import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Loader2, Mail, ShieldCheck, Zap } from 'lucide-react';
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
  const [studentEmail, setStudentEmail] = useState('');
  const [mobileNumber, setMobileNumber] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [retryAfter, setRetryAfter] = useState(0);
  const submitted = useRef(false);
  const { user, parentLogin, completeLoginTransition } = useAuth();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const vendorId = searchParams.get('vendor') || searchParams.get('vendor_id') || configuredVendor || null;
  const requestedRedirect = searchParams.get('redirect');
  const parentDestination = ['/parent', '/parent/leaves', '/parent/attendance'].includes(requestedRedirect)
    ? requestedRedirect
    : '/parent';

  useEffect(() => {
    if (user?.role === 'parent') navigate(parentDestination, { replace: true });
  }, [user, navigate, parentDestination]);

  useEffect(() => {
    if (retryAfter <= 0) return undefined;
    const timer = window.setTimeout(() => {
      setRetryAfter((seconds) => Math.max(0, seconds - 1));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [retryAfter]);

  const submit = async (event) => {
    event.preventDefault();
    if (submitted.current || retryAfter > 0) return;
    const digits = mobileNumber.replace(/\D/g, '');
    if (!studentEmail.trim() || studentEmail.trim().length > 255 || !mobileNumber.trim() || !isValidInternationalPhone(mobileNumber) || digits.length < 7 || digits.length > 15) {
      setError('Enter the student email address and registered parent mobile number.');
      return;
    }
    submitted.current = true;
    setLoading(true);
    setError('');
    try {
      const normalizedMobile = toInternationalPhone(mobileNumber);
      const countryCode = extractPhoneDialCode(normalizedMobile);
      const result = await parentLogin(studentEmail, normalizedMobile, vendorId, countryCode);
      if (!result.success) {
        if (result.retryAfter > 0) {
          setError('');
          setRetryAfter(result.retryAfter);
        } else {
          setError(result.error);
        }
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
              <Zap size={12} className="text-violet-500" /> Powered by OpenVisionX
            </p>
          </header>

          <div className="p-6 sm:p-8">
            <div className="mb-7 rounded-2xl border border-violet-200 bg-violet-50 p-4">
              <div className="flex items-start gap-3">
                <ShieldCheck className="mt-0.5 shrink-0 text-violet-600" size={20} />
                <div>
                  <p className="text-sm font-semibold text-slate-900">Attendance &amp; Leave Portal</p>
                  <p className="mt-1 text-sm leading-6 text-slate-600">
                    Sign in with the student email address and the parent mobile number registered with the institution.
                  </p>
                </div>
              </div>
            </div>

            <form onSubmit={submit} className="space-y-5">
              <label className="block">
                <span className="mb-2 block text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-tertiary)]">Student email address</span>
                <span className="relative block">
                  <Mail className="absolute left-4 top-1/2 -translate-y-1/2 text-[var(--text-tertiary)]" size={18} />
                  <input
                    type="email"
                    inputMode="email"
                    autoComplete="email"
                    autoFocus
                    value={studentEmail}
                    onChange={(event) => setStudentEmail(event.target.value)}
                    placeholder="student@example.com"
                    className="w-full rounded-xl border border-[var(--border-card)] bg-[var(--bg-input)] py-3.5 pl-11 pr-4 text-sm text-[var(--text-primary)] outline-none transition focus:border-violet-500 focus:ring-4 focus:ring-violet-500/10"
                    required
                  />
                </span>
              </label>

              <div className="block">
                <span className="mb-2 block text-[11px] font-semibold uppercase tracking-[0.12em] text-[var(--text-tertiary)]">Parent's registered mobile number</span>
                <InternationalPhoneInput
                  value={mobileNumber}
                  onChange={setMobileNumber}
                  required
                  placeholder="Enter mobile number"
                  className="rounded-xl border-[var(--border-card)] bg-[var(--bg-input)] text-[var(--text-primary)]"
                />
                <p className="mt-1.5 text-[11px] text-[var(--text-tertiary)]">
                  Country code is attached automatically. Both local and +country-code records are matched.
                </p>
              </div>

              {retryAfter > 0 && (
                <p role="alert" className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-700">
                  Too many attempts. You can try again in {retryAfter} second{retryAfter === 1 ? '' : 's'}.
                </p>
              )}
              {error && <p role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</p>}

              <button
                type="submit"
                disabled={loading || retryAfter > 0}
                className="flex w-full items-center justify-center gap-2 rounded-xl bg-violet-600 px-4 py-3.5 text-sm font-bold text-white shadow-lg shadow-violet-600/20 transition hover:bg-violet-500 disabled:cursor-wait disabled:opacity-60"
              >
                {loading && <Loader2 className="animate-spin" size={17} />}
                {loading
                  ? 'Verifying details…'
                  : retryAfter > 0
                    ? `Try again in ${retryAfter}s`
                    : 'Open Parent Portal'}
              </button>
            </form>

            <p className="mt-7 text-center text-xs text-[var(--text-tertiary)]">
              Staff member? <Link to="/login" className="font-semibold text-violet-600 hover:text-violet-500">Use staff sign in</Link>
            </p>
          </div>
        </section>
      </div>

      <footer className="relative z-10 mt-5 text-center text-xs text-[var(--text-tertiary)]">
        <Link to="/privacy-policy" className="mr-3 underline decoration-violet-400/50 underline-offset-4 hover:text-violet-500">Privacy Policy</Link>
        <span aria-hidden="true">•</span>
        <span className="ml-3">TapInX © {new Date().getFullYear()}</span>
      </footer>
    </main>
  );
};

export default ParentLogin;
