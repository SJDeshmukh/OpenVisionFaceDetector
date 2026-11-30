import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { Loader2, Mail, Phone, ShieldCheck } from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import BrandLogo from '../components/BrandLogo';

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

  useEffect(() => {
    if (user?.role === 'parent') navigate('/parent', { replace: true });
  }, [user, navigate]);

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
    if (!studentEmail.trim() || studentEmail.trim().length > 255 || digits.length < 7 || digits.length > 15) {
      setError('Enter the student email address and registered parent mobile number.');
      return;
    }
    submitted.current = true;
    setLoading(true);
    setError('');
    try {
      const result = await parentLogin(studentEmail, mobileNumber, vendorId);
      if (!result.success) {
        if (result.retryAfter > 0) {
          setError('');
          setRetryAfter(result.retryAfter);
        } else {
          setError(result.error);
        }
        return;
      }
      await completeLoginTransition(() => navigate('/parent', { replace: true }));
    } finally {
      submitted.current = false;
      setLoading(false);
    }
  };

  return (
    <main className="min-h-screen bg-[#07090b] px-4 py-10 text-white">
      <div className="mx-auto flex min-h-[calc(100vh-5rem)] max-w-md items-center">
        <section className="w-full rounded-3xl border border-white/10 bg-[#111418] p-6 shadow-2xl shadow-violet-950/20 sm:p-8">
          <div className="mb-8 flex items-center gap-3">
            <div className="rounded-xl border border-white/10 bg-black/30 p-1.5"><BrandLogo className="h-9 w-9" /></div>
            <div>
              <p className="text-lg font-bold">TapInX Parent Portal</p>
              <p className="text-xs text-white/50">Secure hostel leave approvals</p>
            </div>
          </div>

          <div className="mb-7 rounded-2xl border border-violet-400/15 bg-violet-400/5 p-4">
            <div className="flex items-start gap-3">
              <ShieldCheck className="mt-0.5 shrink-0 text-violet-300" size={20} />
              <p className="text-sm leading-6 text-white/65">
                Sign in using the student email address and the parent mobile number registered with the institution.
              </p>
            </div>
          </div>

          <form onSubmit={submit} className="space-y-5">
            <label className="block">
              <span className="mb-2 block text-xs font-semibold uppercase tracking-wider text-white/45">Student email address</span>
              <span className="relative block">
                <Mail className="absolute left-4 top-1/2 -translate-y-1/2 text-white/35" size={18} />
                <input
                  type="email"
                  inputMode="email"
                  autoComplete="email"
                  autoFocus
                  value={studentEmail}
                  onChange={(event) => setStudentEmail(event.target.value)}
                  placeholder="student@example.com"
                  className="w-full rounded-xl border border-white/10 bg-black/25 py-3.5 pl-11 pr-4 text-sm outline-none transition focus:border-violet-400/70 focus:ring-4 focus:ring-violet-500/10"
                  required
                />
              </span>
            </label>

            <label className="block">
              <span className="mb-2 block text-xs font-semibold uppercase tracking-wider text-white/45">Parent's registered mobile number</span>
              <span className="relative block">
                <Phone className="absolute left-4 top-1/2 -translate-y-1/2 text-white/35" size={18} />
                <input
                  type="tel"
                  inputMode="tel"
                  autoComplete="tel"
                  value={mobileNumber}
                  onChange={(event) => setMobileNumber(event.target.value)}
                  placeholder="Enter mobile number"
                  className="w-full rounded-xl border border-white/10 bg-black/25 py-3.5 pl-11 pr-4 text-sm outline-none transition focus:border-violet-400/70 focus:ring-4 focus:ring-violet-500/10"
                  required
                />
              </span>
            </label>

            {retryAfter > 0 && (
              <p role="alert" className="rounded-xl border border-amber-400/20 bg-amber-400/10 px-4 py-3 text-sm text-amber-100">
                Too many attempts. You can try again in {retryAfter} second{retryAfter === 1 ? '' : 's'}.
              </p>
            )}
            {error && <p role="alert" className="rounded-xl border border-red-400/20 bg-red-400/10 px-4 py-3 text-sm text-red-200">{error}</p>}

            <button
              type="submit"
              disabled={loading || retryAfter > 0}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-violet-600 px-4 py-3.5 text-sm font-semibold transition hover:bg-violet-500 disabled:cursor-wait disabled:opacity-60"
            >
              {loading && <Loader2 className="animate-spin" size={17} />}
              {loading
                ? 'Verifying details…'
                : retryAfter > 0
                  ? `Try again in ${retryAfter}s`
                  : 'Open Parent Portal'}
            </button>
          </form>

          <p className="mt-7 text-center text-xs text-white/40">
            Staff member? <Link to="/login" className="font-semibold text-violet-300 hover:text-violet-200">Use staff sign in</Link>
          </p>
        </section>
      </div>
    </main>
  );
};

export default ParentLogin;
