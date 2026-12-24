import { useState, useEffect, useRef } from 'react';
import { useNavigate, Link, useSearchParams } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';
import axios from 'axios';
import { Lock, User, Eye, EyeOff, Zap, Mail } from 'lucide-react';
import { motion, AnimatePresence } from 'framer-motion';
import { API_URL } from '../config';
import BrandLogo from '../components/BrandLogo';
import { roleHomePath } from '../lib/roleNavigation';

const cardVariants = {
  hidden:  { opacity: 0, y: 28, scale: 0.96 },
  visible: { opacity: 1, y: 0,  scale: 1,
    transition: { duration: 0.52, ease: [0.22, 1, 0.36, 1] } },
};

const itemVariants = {
  hidden:  { opacity: 0, y: 12 },
  visible: (i) => ({
    opacity: 1, y: 0,
    transition: { delay: 0.18 + i * 0.08, duration: 0.4, ease: [0.22, 1, 0.36, 1] },
  }),
};

const errorVariants = {
  hidden:  { opacity: 0, y: -8, scale: 0.97 },
  visible: { opacity: 1, y: 0,  scale: 1 },
  exit:    { opacity: 0, scale: 0.97 },
};

const internalRedirect = (value) => {
  const target = String(value || '').trim();
  return target.startsWith('/') && !target.startsWith('//') ? target : null;
};

const GoogleMark = () => (
  <svg aria-hidden="true" viewBox="0 0 18 18" className="w-[18px] h-[18px] flex-shrink-0">
    <path fill="#4285F4" d="M17.64 9.205c0-.638-.057-1.252-.164-1.841H9v3.482h4.844a4.14 4.14 0 0 1-1.797 2.715v2.259h2.909c1.702-1.567 2.684-3.875 2.684-6.615Z" />
    <path fill="#34A853" d="M9 18c2.43 0 4.468-.806 5.956-2.18l-2.909-2.259c-.806.54-1.835.859-3.047.859-2.344 0-4.328-1.585-5.037-3.714H.956v2.333A9 9 0 0 0 9 18Z" />
    <path fill="#FBBC05" d="M3.963 10.706A5.41 5.41 0 0 1 3.682 9c0-.592.102-1.168.281-1.706V4.961H.956A9 9 0 0 0 0 9c0 1.45.347 2.823.956 4.039l3.007-2.333Z" />
    <path fill="#EA4335" d="M9 3.58c1.321 0 2.507.454 3.441 1.346l2.581-2.581C13.464.892 11.426 0 9 0A9 9 0 0 0 .956 4.961l3.007 2.333C4.672 5.165 6.656 3.58 9 3.58Z" />
  </svg>
);

/* ── Field ── */
const Field = ({ label, icon: Icon, type, value, onChange, placeholder, extra, custom }) => {
  const [focused, setFocused] = useState(false);
  return (
    <motion.div custom={custom} variants={itemVariants} initial={false} animate="visible" className="space-y-1.5">
      <label className="block text-[11px] font-semibold uppercase tracking-[0.12em]" style={{ color: '#9B9EA3' }}>
        {label}
      </label>
      <div className="relative">
        <Icon
          size={16}
          className="absolute left-3.5 top-1/2 -translate-y-1/2 transition-colors duration-200"
          style={{ color: focused ? '#B69AFF' : '#73777D' }}
        />
        <input
          type={type}
          value={value}
          onChange={onChange}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          placeholder={placeholder}
          required
          className="w-full pl-10 pr-10 py-3 rounded-xl text-sm font-medium transition-all duration-200"
          style={{
            background: '#16181B',
            border: `1px solid ${focused ? 'rgba(182,154,255,0.72)' : 'rgba(255,255,255,0.11)'}`,
            boxShadow: focused ? '0 0 0 3px rgba(124,58,255,0.2)' : 'none',
            color: '#fff',
            outline: 'none',
          }}
        />
        {extra}
      </div>
    </motion.div>
  );
};

const Login = () => {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [pin, setPin] = useState('');
  const [pinFocused, setPinFocused] = useState(false);
  const [step, setStep] = useState(0);
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);
  const [accountChoices, setAccountChoices] = useState([]);
  const [accountChoiceMode, setAccountChoiceMode] = useState('google');
  const [pinLoading, setPinLoading] = useState(false);
  const [showPasswordChange, setShowPasswordChange] = useState(false);
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [changing, setChanging] = useState(false);
  const [showForgotPassword, setShowForgotPassword] = useState(false);
  const [resetEmail, setResetEmail] = useState('');
  const [resetStatus, setResetStatus] = useState({ type: '', message: '' });
  const [resetting, setResetting] = useState(false);
  const [showEmailVerification, setShowEmailVerification] = useState(false);
  const [emailChallengeId, setEmailChallengeId] = useState('');
  const [emailCode, setEmailCode] = useState('');
  const [maskedEmail, setMaskedEmail] = useState('');
  const [emailCodeError, setEmailCodeError] = useState('');
  const [verifyingEmailCode, setVerifyingEmailCode] = useState(false);
  const [resendAvailableIn, setResendAvailableIn] = useState(0);
  const authActionInFlightRef = useRef(false);
  const {
    user, staffSession, login, googleLogin, logout, loginAsStaff,
    entryTransitionPending, isAuthTransitioning, completeLoginTransition,
  } = useAuth();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const redirectTarget = internalRedirect(searchParams.get('redirect'));

  // If already logged in, manage staff PIN verification or auto-forward
  useEffect(() => {
    if (!user) return;
    if (entryTransitionPending || isAuthTransitioning) return;

    const isManagerRole = ['vendor_admin', 'admin', 'owner'].includes(user?.role);
    const hasLeaveManagement = Array.isArray(user?.features) && user.features.includes('leave_management');

    // When the organization has leave management, always require the 4-digit PIN
    // if no staff session is currently active so each staff member can verify their identity!
    if (isManagerRole && hasLeaveManagement && !staffSession) {
      setStep(1);
      return;
    }

    // While awaiting 4-digit PIN input on Step 1, do not auto-redirect away
    if (step === 1) return;

    if (redirectTarget) {
      navigate(redirectTarget, { replace: true });
    } else {
      navigate(roleHomePath(user, { staffSession }), { replace: true });
    }
  }, [user, staffSession, redirectTarget, navigate, step, entryTransitionPending, isAuthTransitioning]);

  useEffect(() => {
    if (!showEmailVerification || resendAvailableIn <= 0) return undefined;
    const timer = window.setTimeout(() => {
      setResendAvailableIn((seconds) => Math.max(0, seconds - 1));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [showEmailVerification, resendAvailableIn]);

  const openAuthenticatedView = async (target) => {
    await completeLoginTransition(() => navigate(target, { replace: true }));
  };

  const completePasswordLogin = async (result) => {
    if (result.role === 'super_admin') {
      await logout();
      setError('This account uses a separate sign-in portal.');
      return;
    }
    if (result.force_password_change) {
      setShowPasswordChange(true);
      return;
    }
    let storedUser = {};
    try { storedUser = JSON.parse(localStorage.getItem('user') || '{}'); } catch { storedUser = {}; }
    const isManagerRole = ['vendor_admin', 'admin', 'owner'].includes(storedUser?.role);
    const hasLeaveManagement = Array.isArray(storedUser?.features) && storedUser.features.includes('leave_management');
    if (isManagerRole && hasLeaveManagement) {
      setStep(1);
      return;
    }
    let target = redirectTarget || roleHomePath({
      ...storedUser,
      role: result.role,
      vertical: storedUser?.vertical || result.vertical,
    });
    if (!target && result.redirect_url) target = internalRedirect(result.redirect_url);
    await openAuthenticatedView(target || '/dashboard');
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (authActionInFlightRef.current) return;
    authActionInFlightRef.current = true;
    setError('');
    setLoading(true);
    try {
      const result = await login(username, password);
      if (result.requiresAccountSelection) {
        setAccountChoiceMode('password');
        setAccountChoices(result.accounts || []);
        return;
      }
      if (result.requiresEmailOtp) {
        setEmailChallengeId(result.challengeId || '');
        setMaskedEmail(result.maskedEmail || username);
        setEmailCode('');
        setEmailCodeError('');
        setResendAvailableIn(result.resendIn || 60);
        setShowEmailVerification(true);
        return;
      }
      if (result.success) {
        await completePasswordLogin(result);
      } else {
        setError(result.error);
      }
    } finally {
      authActionInFlightRef.current = false;
      setLoading(false);
    }
  };

  const handlePasswordOrganization = async (vendorId) => {
    if (authActionInFlightRef.current) return;
    authActionInFlightRef.current = true;
    setLoading(true);
    setError('');
    try {
      const result = await login(username, password, null, vendorId);
      if (!result.success) {
        setError(result.error || 'Unable to sign in');
        return;
      }
      setAccountChoices([]);
      await completePasswordLogin(result);
    } finally {
      authActionInFlightRef.current = false;
      setLoading(false);
    }
  };

  const handleEmailCodeSubmit = async (event) => {
    event.preventDefault();
    if (verifyingEmailCode || emailCode.length !== 6) return;
    setVerifyingEmailCode(true);
    setEmailCodeError('');
    try {
      const result = await login(username, password, {
        challengeId: emailChallengeId,
        code: emailCode,
      });
      if (!result.success) {
        setEmailCodeError(result.error || 'Unable to verify this code');
        return;
      }
      setShowEmailVerification(false);
      setEmailCode('');
      await completePasswordLogin(result);
    } finally {
      setVerifyingEmailCode(false);
    }
  };

  const sendNewEmailCode = async () => {
    if (verifyingEmailCode || resendAvailableIn > 0) return;
    setVerifyingEmailCode(true);
    setEmailCodeError('');
    try {
      let deviceId = localStorage.getItem('web_device_id');
      if (!deviceId) {
        deviceId = `web-${crypto.randomUUID()}`;
        localStorage.setItem('web_device_id', deviceId);
      }
      const { data } = await axios.post(`${API_URL}/auth/forgot-password`, {
        email: username,
        device_id: deviceId,
        platform: 'web',
      });
      if (data.requires_email_otp) {
        setEmailChallengeId(data.challenge_id || '');
        setMaskedEmail(data.masked_email || username);
        setEmailCode('');
        setResendAvailableIn(data.resend_in || 60);
        return;
      }
      setEmailCodeError('This account uses the administrator password reset flow.');
    } catch (err) {
      setEmailCodeError(err.response?.data?.error || 'Unable to send a new verification code');
    } finally {
      setVerifyingEmailCode(false);
    }
  };

  const handleGoogleLogin = async (vendorId = null) => {
    if (authActionInFlightRef.current) return;
    authActionInFlightRef.current = true;
    setError('');
    setGoogleLoading(true);
    try {
      const selectedVendorId = (
        typeof vendorId === 'number' || typeof vendorId === 'string'
      ) ? vendorId : null;
      const result = await googleLogin(selectedVendorId);
      if (result.requiresAccountSelection) {
        setAccountChoiceMode('google');
        setAccountChoices(result.accounts || []);
        return;
      }
      if (!result.success) {
        setError(result.error);
        return;
      }
      setAccountChoices([]);
      let storedUser = {};
      try { storedUser = JSON.parse(localStorage.getItem('user') || '{}'); } catch { storedUser = {}; }
      const target = redirectTarget || internalRedirect(result.redirect_url) || roleHomePath({
        ...storedUser,
        role: result.role,
        vertical: result.vertical || storedUser?.vertical,
      }, { staffSession: result.staff });
      await openAuthenticatedView(target);
    } finally {
      authActionInFlightRef.current = false;
      setGoogleLoading(false);
    }
  };

  const handlePinSubmit = async (e) => {
    e.preventDefault();
    if (authActionInFlightRef.current) return;
    authActionInFlightRef.current = true;
    setError('');
    setPinLoading(true);
    try {
      const res = await loginAsStaff(pin);
      if (res.success) {
        await openAuthenticatedView(redirectTarget || '/leave-management');
      } else {
        setError(res.error || 'Invalid PIN');
      }
    } finally {
      authActionInFlightRef.current = false;
      setPinLoading(false);
    }
  };

  const handlePasswordChange = async (e) => {
    e.preventDefault();
    if (newPassword !== confirmPassword) { setError('Passwords do not match'); return; }
    if (newPassword.length < 8) { setError('Password must be at least 8 characters'); return; }
    setChanging(true);
    try {
      const res = await axios.post(`${API_URL}/auth/change-password`, { password: newPassword });
      if (res.data.status === 'success') {
        setShowPasswordChange(false);
        alert('Password changed! Please login with your new password.');
        await logout(); setUsername(''); setPassword(''); setStep(0);
      }
    } catch (err) {
      setError(err.response?.data?.error || 'Failed to change password');
    } finally {
      setChanging(false);
    }
  };

  const handleForgotPassword = async (e) => {
    e.preventDefault();
    setResetting(true);
    setResetStatus({ type: '', message: '' });
    try {
      let deviceId = localStorage.getItem('web_device_id');
      if (!deviceId) {
        deviceId = `web-${crypto.randomUUID()}`;
        localStorage.setItem('web_device_id', deviceId);
      }
      const normalizedEmail = resetEmail.trim().toLowerCase();
      const { data } = await axios.post(`${API_URL}/auth/forgot-password`, {
        email: normalizedEmail,
        device_id: deviceId,
        platform: 'web',
      });
      if (data.requires_email_otp) {
        setUsername(normalizedEmail);
        setPassword('');
        setEmailChallengeId(data.challenge_id || '');
        setMaskedEmail(data.masked_email || normalizedEmail);
        setEmailCode('');
        setEmailCodeError('');
        setResendAvailableIn(data.resend_in || 60);
        setShowForgotPassword(false);
        setShowEmailVerification(true);
        return;
      }
      setResetStatus({ type: 'success', message: data.message || 'Password reset instructions sent.' });
    } catch (err) {
      setResetStatus({
        type: 'error',
        message: err.response?.data?.error || 'Unable to reset password. Please try again.',
      });
    } finally {
      setResetting(false);
    }
  };

  return (
    <div
      className="min-h-screen flex items-center justify-center p-4 relative overflow-hidden"
      style={{ background: '#08090A' }}
    >
      {/* Quiet atmospheric depth; the form remains the visual focus. */}
      <div
        className="absolute pointer-events-none rounded-full"
        style={{
          width: 560, height: 560,
          background: 'radial-gradient(circle, rgba(124,58,255,0.16) 0%, transparent 70%)',
          top: '-16%', left: '-12%',
          animation: 'floatOrb 14s ease-in-out infinite',
          filter: 'blur(12px)',
        }}
      />
      <div
        className="absolute pointer-events-none rounded-full"
        style={{
          width: 420, height: 420,
          background: 'radial-gradient(circle, rgba(255,255,255,0.055) 0%, transparent 70%)',
          bottom: '-12%', right: '-8%',
          animation: 'floatOrb 10s ease-in-out infinite 3s',
          filter: 'blur(16px)',
        }}
      />
      <div
        className="absolute pointer-events-none rounded-full"
        style={{
          width: 280, height: 280,
          background: 'radial-gradient(circle, rgba(124,58,255,0.07) 0%, transparent 70%)',
          top: '45%', right: '18%',
          animation: 'floatOrbSlow 16s ease-in-out infinite 6s',
          filter: 'blur(20px)',
        }}
      />

      {/* Grid pattern */}
      <div
        className="absolute inset-0 pointer-events-none"
        style={{
          backgroundImage: `linear-gradient(rgba(255,255,255,0.022) 1px, transparent 1px),
                            linear-gradient(90deg, rgba(255,255,255,0.022) 1px, transparent 1px)`,
          backgroundSize: '48px 48px',
        }}
      />

      {/* ── Login Card ── */}
      <motion.div
        variants={cardVariants} initial={false} animate="visible"
        className="relative w-full max-w-[410px] rounded-[22px] overflow-hidden"
        style={{
          background: 'rgba(17, 19, 21, 0.94)',
          backdropFilter: 'blur(28px)',
          WebkitBackdropFilter: 'blur(28px)',
          border: '1px solid rgba(255,255,255,0.11)',
          boxShadow: '0 32px 90px rgba(0,0,0,0.58), inset 0 1px 0 rgba(255,255,255,0.04)',
        }}
      >
        {/* Header */}
        <div
          className="relative px-8 pt-8 pb-7 text-center overflow-hidden"
          style={{
            background: 'linear-gradient(180deg, rgba(255,255,255,0.035) 0%, rgba(255,255,255,0.008) 100%)',
          }}
        >
          {/* Shimmer line */}
          <div
            className="absolute top-0 left-0 right-0 h-px"
            style={{ background: 'linear-gradient(90deg, transparent, rgba(182,154,255,0.75), transparent)' }}
          />

          {/* Brand mark */}
          <div className="relative w-[72px] h-[72px] mx-auto mb-4">
            <div
              className="absolute inset-[-10px] rounded-full"
              style={{ border: '1px solid rgba(182,154,255,0.18)' }}
            />
            <div
              className="w-full h-full rounded-2xl flex items-center justify-center"
              style={{
                background: '#0C0D0F',
                border: '1px solid rgba(255,255,255,0.12)',
                boxShadow: '0 14px 34px rgba(0,0,0,0.34)',
              }}
            >
              <BrandLogo className="h-[58px] w-[58px]" />
            </div>
          </div>

          <h1 className="text-[22px] font-bold text-white tracking-[-0.035em]">TapInX Sign In</h1>
          <p className="text-xs mt-1.5 flex items-center justify-center gap-1.5" style={{ color: '#888C92' }}>
            <Zap size={11} style={{ color: '#B69AFF' }} />
            Powered by OpenVisionX
          </p>
        </div>

        {/* Body */}
        <div className="px-8 py-7">
          <AnimatePresence mode="wait">
            {step === 0 ? (
              <motion.form
                key="login"
                initial={{ opacity: 0, x: -16 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: 16 }}
                transition={{ duration: 0.3, ease: [0.22, 1, 0.36, 1] }}
                onSubmit={handleSubmit}
                className="space-y-4"
              >
                <AnimatePresence>
                  {error && (
                    <motion.div
                      variants={errorVariants} initial="hidden" animate="visible" exit="exit"
                      className="flex items-center gap-2.5 p-3 rounded-xl text-sm animate-error-shake"
                      style={{ background: 'rgba(255,59,59,0.1)', border: '1px solid rgba(255,59,59,0.22)', color: '#FF7070' }}
                    >
                      <span className="flex-shrink-0">⚠</span>
                      <span>{error}</span>
                    </motion.div>
                  )}
                </AnimatePresence>

                {accountChoices.length > 0 && (
                  <div className="space-y-2 rounded-xl p-3" style={{ background: 'rgba(124,58,255,0.1)', border: '1px solid rgba(182,154,255,0.28)' }}>
                    <p className="text-sm font-semibold text-white">Choose an organization</p>
                    <p className="text-xs" style={{ color: '#A7ABB2' }}>This Google account belongs to more than one organization.</p>
                    {accountChoices.map((account) => (
                      <button
                        key={`${account.vendor_id}-${account.role}`}
                        type="button"
                        disabled={googleLoading}
                        onClick={() => (
                          accountChoiceMode === 'password'
                            ? handlePasswordOrganization(account.vendor_id)
                            : handleGoogleLogin(account.vendor_id)
                        )}
                        className="w-full rounded-lg px-3 py-2 text-left transition-colors"
                        style={{ background: 'rgba(255,255,255,0.06)', border: '1px solid rgba(255,255,255,0.1)' }}
                      >
                        <span className="block text-sm font-medium text-white">{account.organization}</span>
                        <span className="block text-xs capitalize" style={{ color: '#A7ABB2' }}>{String(account.role || '').replaceAll('_', ' ')}</span>
                      </button>
                    ))}
                  </div>
                )}

                <Field label="Email" icon={User} type="text"
                  value={username} onChange={e => setUsername(e.target.value)}
                  placeholder="Enter your registered email" custom={0} />

                <Field label="Password" icon={Lock}
                  type={showPassword ? 'text' : 'password'}
                  value={password} onChange={e => setPassword(e.target.value)}
                  placeholder="Enter password" custom={1}
                  extra={
                    <button
                      type="button"
                      onClick={() => setShowPassword(p => !p)}
                      className="absolute right-3.5 top-1/2 -translate-y-1/2 transition-colors duration-200"
                      style={{ color: '#73777D' }}
                      onMouseEnter={e => e.currentTarget.style.color = '#B69AFF'}
                      onMouseLeave={e => e.currentTarget.style.color = '#73777D'}
                    >
                      {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                    </button>
                  }
                />

                <div className="flex justify-end -mt-1">
                  <button
                    type="button"
                    onClick={() => {
                      setResetEmail(username.includes('@') ? username : '');
                      setResetStatus({ type: '', message: '' });
                      setShowForgotPassword(true);
                    }}
                    className="text-xs font-semibold transition-colors"
                    style={{ color: '#B69AFF' }}
                  >
                    Forgot password or use email code?
                  </button>
                </div>

                <motion.button
                  custom={2} variants={itemVariants} initial={false} animate="visible"
                  type="submit"
                  disabled={loading || googleLoading || isAuthTransitioning}
                  aria-busy={loading}
                  data-auth-state={loading ? 'authenticating' : 'idle'}
                  className="auth-login-trigger premium-signin-button mt-1"
                >
                  <strong className="premium-signin-button__label">
                    {loading ? 'SIGNING IN…' : 'SIGN IN'}
                  </strong>
                  <span className="premium-signin-button__stars-container" aria-hidden="true">
                    <span className="premium-signin-button__stars" />
                  </span>
                  <span className="premium-signin-button__glow" aria-hidden="true">
                    <span className="premium-signin-button__glow-circle" />
                    <span className="premium-signin-button__glow-circle" />
                  </span>
                </motion.button>

                <motion.div
                  custom={3} variants={itemVariants} initial={false} animate="visible"
                  className="flex items-center gap-3 py-0.5"
                >
                  <span className="h-px flex-1" style={{ background: 'rgba(255,255,255,0.09)' }} />
                  <span className="text-[10px] uppercase tracking-[0.18em] font-semibold" style={{ color: '#73777D' }}>or</span>
                  <span className="h-px flex-1" style={{ background: 'rgba(255,255,255,0.09)' }} />
                </motion.div>

                <motion.button
                  custom={4} variants={itemVariants} initial={false} animate="visible"
                  type="button"
                  onClick={() => handleGoogleLogin()}
                  disabled={loading || googleLoading || isAuthTransitioning}
                  data-auth-state={googleLoading ? 'authenticating' : 'idle'}
                  className="auth-login-trigger w-full py-3 rounded-xl text-sm font-semibold flex items-center justify-center gap-3 transition-all duration-200 disabled:opacity-60 disabled:cursor-not-allowed"
                  style={{
                    background: '#fff',
                    color: '#1F1F1F',
                    border: '1px solid rgba(255,255,255,0.85)',
                    boxShadow: '0 8px 22px rgba(0,0,0,0.2)',
                  }}
                >
                  {googleLoading ? (
                    <span
                      className="w-[18px] h-[18px] border-2 border-slate-300 border-t-blue-500 rounded-full"
                      style={{ animation: 'spin360 0.7s linear infinite' }}
                    />
                  ) : <GoogleMark />}
                  {googleLoading ? 'Connecting to Google…' : 'Continue with Google'}
                </motion.button>

                <motion.div custom={5} variants={itemVariants} initial={false} animate="visible" className="pt-1 text-center">
                  <Link to="/parent-login" className="text-xs font-semibold transition-colors" style={{ color: '#B69AFF' }}>
                    Parent? Sign in with student email and parent mobile number
                  </Link>
                </motion.div>
              </motion.form>
            ) : (
              <motion.form
                key="pin"
                initial={{ opacity: 0, x: 16 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: -16 }}
                transition={{ duration: 0.3, ease: [0.22, 1, 0.36, 1] }}
                onSubmit={handlePinSubmit}
                className="space-y-5"
              >
                <div className="text-center">
                  <p className="text-base font-bold text-white">Staff Verification</p>
                  <p className="text-xs mt-1" style={{ color: '#888C92' }}>Enter your 4-digit PIN (Rector/HOD)</p>
                </div>

                <AnimatePresence>
                  {error && (
                    <motion.div
                      variants={errorVariants} initial="hidden" animate="visible" exit="exit"
                      className="flex items-center gap-2.5 p-3 rounded-xl text-sm"
                      style={{ background: 'rgba(255,59,59,0.1)', border: '1px solid rgba(255,59,59,0.22)', color: '#FF7070' }}
                    >
                      <span>⚠</span><span>{error}</span>
                    </motion.div>
                  )}
                </AnimatePresence>

                <div className="flex justify-center">
                  <input
                    type="text" maxLength={4} value={pin}
                    onChange={e => setPin(e.target.value.replace(/\D/g, ''))}
                    onFocus={() => setPinFocused(true)}
                    onBlur={() => setPinFocused(false)}
                    autoFocus
                    className="w-36 text-center text-3xl font-bold py-4 rounded-2xl transition-all duration-200"
                    style={{
                      background: '#16181B',
                      border: `2px solid ${pinFocused ? 'rgba(182,154,255,0.72)' : 'rgba(255,255,255,0.11)'}`,
                      boxShadow: pinFocused ? '0 0 0 4px rgba(124,58,255,0.18)' : 'none',
                      color: '#fff',
                      letterSpacing: '0.8em',
                      outline: 'none',
                    }}
                    placeholder="••••"
                  />
                </div>

                <div className="space-y-2">
                  <button
                    type="submit"
                    disabled={pin.length < 4 || pinLoading || isAuthTransitioning}
                    data-auth-state={pinLoading ? 'authenticating' : 'idle'}
                    className="auth-login-trigger btn-primary w-full py-3.5 rounded-xl text-sm font-semibold"
                  >
                    {pinLoading ? 'Verifying…' : 'Verify PIN'}
                  </button>
                  <button
                    type="button"
                    disabled={pinLoading || isAuthTransitioning}
                    onClick={async () => {
                      const result = await logout();
                      if (result.success) { setStep(0); setPin(''); }
                    }}
                    className="w-full py-1.5 text-xs font-medium transition-colors"
                    style={{ color: '#888C92' }}
                    onMouseEnter={e => e.currentTarget.style.color = '#FF7070'}
                    onMouseLeave={e => e.currentTarget.style.color = '#888C92'}
                  >
                    Sign in with a different account
                  </button>
                </div>
              </motion.form>
            )}
          </AnimatePresence>
        </div>

      </motion.div>

      {/* ── Public Footer Links ── */}
      <div className="absolute bottom-4 left-0 right-0 text-center text-xs z-10" style={{ color: '#73777D' }}>
        <Link to="/privacy-policy" className="hover:text-purple-300 transition underline underline-offset-4 mr-3">
          Privacy Policy
        </Link>
        <span>•</span>
        <span className="ml-3">TapInX © {new Date().getFullYear()}</span>
      </div>

      {/* ── Passwordless Email Sign-in ── */}
      <AnimatePresence>
        {showEmailVerification && (
          <motion.div
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 flex items-center justify-center p-4"
            style={{ background: 'rgba(5,6,7,0.88)', backdropFilter: 'blur(8px)' }}
          >
            <motion.div
              initial={{ scale: 0.93, y: 16 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.93, y: 16 }}
              transition={{ type: 'spring', stiffness: 280, damping: 28 }}
              className="w-full max-w-sm overflow-hidden rounded-2xl"
              style={{
                background: 'rgba(17,19,21,0.98)',
                border: '1px solid rgba(255,255,255,0.11)',
                boxShadow: '0 24px 80px rgba(0,0,0,0.7)',
              }}
            >
              <div className="px-7 pb-5 pt-7" style={{ background: 'rgba(255,255,255,0.025)', borderBottom: '1px solid rgba(255,255,255,0.08)' }}>
                <h2 className="flex items-center gap-2 text-lg font-bold text-white">
                  <Mail size={18} style={{ color: '#9B6AFF' }} /> Verify your sign-in
                </h2>
                <p className="mt-1.5 text-xs leading-5" style={{ color: '#9B9EA3' }}>
                  Enter the six-digit code sent to <span className="font-semibold text-white">{maskedEmail}</span>.
                  The code expires in 5 minutes.
                </p>
              </div>
              <form onSubmit={handleEmailCodeSubmit} className="space-y-4 px-7 py-6">
                {emailCodeError && (
                  <div className="rounded-xl p-3 text-xs" role="alert" style={{ background: 'rgba(255,59,59,0.1)', border: '1px solid rgba(255,59,59,0.22)', color: '#FF7070' }}>
                    {emailCodeError}
                  </div>
                )}
                <label className="block space-y-2">
                  <span className="text-[11px] font-semibold uppercase tracking-[0.12em]" style={{ color: '#9B9EA3' }}>
                    Verification code
                  </span>
                  <input
                    type="text"
                    inputMode="numeric"
                    autoComplete="one-time-code"
                    autoFocus
                    maxLength={6}
                    value={emailCode}
                    onChange={(event) => setEmailCode(event.target.value.replace(/\D/g, '').slice(0, 6))}
                    placeholder="000000"
                    className="w-full rounded-xl px-4 py-3 text-center text-2xl font-semibold tracking-[0.4em] text-white outline-none"
                    style={{ background: '#16181B', border: '1px solid rgba(255,255,255,0.14)' }}
                    required
                  />
                </label>
                <button
                  type="submit"
                  disabled={verifyingEmailCode || emailCode.length !== 6 || isAuthTransitioning}
                  className="btn-primary w-full rounded-xl px-4 py-3 text-sm font-semibold disabled:opacity-60"
                >
                  {verifyingEmailCode ? 'Verifying…' : 'Verify and sign in'}
                </button>
                <div className="flex items-center justify-between gap-4 text-xs">
                  <button
                    type="button"
                    disabled={verifyingEmailCode || resendAvailableIn > 0}
                    onClick={sendNewEmailCode}
                    className="font-semibold disabled:opacity-50"
                    style={{ color: '#B69AFF' }}
                  >
                    {resendAvailableIn > 0
                      ? `Resend code in ${resendAvailableIn}s`
                      : 'Resend code'}
                  </button>
                  <button
                    type="button"
                    disabled={verifyingEmailCode}
                    onClick={() => {
                      setShowEmailVerification(false);
                      setEmailCode('');
                      setEmailCodeError('');
                      setEmailChallengeId('');
                      setResendAvailableIn(0);
                    }}
                    className="font-medium disabled:opacity-50"
                    style={{ color: '#9B9EA3' }}
                  >
                    Cancel
                  </button>
                </div>
              </form>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* ── Forgot Password Modal ── */}
      <AnimatePresence>
        {showForgotPassword && (
          <motion.div
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 flex items-center justify-center p-4"
            style={{ background: 'rgba(5,6,7,0.88)', backdropFilter: 'blur(8px)' }}
          >
            <motion.div
              initial={{ scale: 0.93, y: 16 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.93, y: 16 }}
              transition={{ type: 'spring', stiffness: 280, damping: 28 }}
              className="w-full max-w-sm rounded-2xl overflow-hidden"
              style={{
                background: 'rgba(17,19,21,0.98)',
                border: '1px solid rgba(255,255,255,0.11)',
                boxShadow: '0 24px 80px rgba(0,0,0,0.7)',
              }}
            >
              <div className="px-7 pt-7 pb-5" style={{ background: 'rgba(255,255,255,0.025)', borderBottom: '1px solid rgba(255,255,255,0.08)' }}>
                <h2 className="text-lg font-bold text-white flex items-center gap-2">
                  <Mail size={18} style={{ color: '#9B6AFF' }} /> Sign-in help
                </h2>
                <p className="text-xs mt-1.5" style={{ color: '#888C92' }}>
                  Academic accounts receive a single-use code valid for five minutes. Legacy administrator accounts receive their existing reset instructions.
                </p>
              </div>
              <form onSubmit={handleForgotPassword} className="px-7 py-6 space-y-4">
                {resetStatus.message && (
                  <div
                    className="text-xs p-3 rounded-xl"
                    style={resetStatus.type === 'success'
                      ? { background: 'rgba(34,197,94,0.1)', border: '1px solid rgba(34,197,94,0.25)', color: '#86EFAC' }
                      : { background: 'rgba(255,59,59,0.1)', border: '1px solid rgba(255,59,59,0.22)', color: '#FF7070' }}
                  >
                    {resetStatus.message}
                  </div>
                )}
                <div className="space-y-1.5">
                  <label className="text-[11px] font-semibold uppercase tracking-[0.12em]" style={{ color: '#9B9EA3' }}>
                    Registered Email
                  </label>
                  <div className="relative">
                    <Mail size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2" style={{ color: '#73777D' }} />
                    <input
                      type="email"
                      required
                      autoFocus
                      value={resetEmail}
                      onChange={e => setResetEmail(e.target.value)}
                      placeholder="name@example.com"
                      className="w-full pl-10 pr-4 py-3 rounded-xl text-sm font-medium input-glow"
                      style={{ background: '#16181B', border: '1px solid rgba(255,255,255,0.11)', color: '#fff', outline: 'none' }}
                    />
                  </div>
                </div>
                <button
                  type="submit"
                  disabled={resetting || !resetEmail.trim()}
                  className="btn-primary w-full py-3.5 rounded-xl text-sm font-semibold"
                >
                  {resetting ? 'Sending…' : 'Send Sign-in Code'}
                </button>
                <button
                  type="button"
                  onClick={() => setShowForgotPassword(false)}
                  className="w-full py-2.5 text-sm font-medium rounded-xl"
                  style={{ color: '#888C92' }}
                >
                  Back to Sign In
                </button>
              </form>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* ── Change Password Modal ── */}
      <AnimatePresence>
        {showPasswordChange && (
          <motion.div
            initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
            className="fixed inset-0 z-50 flex items-center justify-center p-4"
            style={{ background: 'rgba(5,6,7,0.88)', backdropFilter: 'blur(8px)' }}
          >
            <motion.div
              initial={{ scale: 0.93, y: 16 }} animate={{ scale: 1, y: 0 }} exit={{ scale: 0.93, y: 16 }}
              transition={{ type: 'spring', stiffness: 280, damping: 28 }}
              className="w-full max-w-sm rounded-2xl overflow-hidden"
              style={{
                background: 'rgba(17,19,21,0.98)',
                border: '1px solid rgba(255,255,255,0.11)',
                boxShadow: '0 24px 80px rgba(0,0,0,0.7)',
              }}
            >
              <div className="px-7 pt-7 pb-5" style={{ background: 'rgba(255,255,255,0.025)', borderBottom: '1px solid rgba(255,255,255,0.08)' }}>
                <h2 className="text-lg font-bold text-white flex items-center gap-2">
                  <Lock size={18} style={{ color: '#9B6AFF' }} /> Change Password
                </h2>
                <p className="text-xs mt-1.5" style={{ color: '#888C92' }}>
                  You must change your password on first login.
                </p>
              </div>
              <form onSubmit={handlePasswordChange} className="px-7 py-6 space-y-4">
                {error && (
                  <div className="text-xs p-3 rounded-xl" style={{ background: 'rgba(255,59,59,0.1)', border: '1px solid rgba(255,59,59,0.22)', color: '#FF7070' }}>
                    {error}
                  </div>
                )}
                {[
                  { label: 'New Password', value: newPassword, onChange: e => setNewPassword(e.target.value) },
                  { label: 'Confirm Password', value: confirmPassword, onChange: e => setConfirmPassword(e.target.value) },
                ].map(({ label, value, onChange }) => (
                  <div key={label} className="space-y-1.5">
                    <label className="text-[11px] font-semibold uppercase tracking-[0.12em]" style={{ color: '#9B9EA3' }}>{label}</label>
                    <input
                      type="password" required value={value} onChange={onChange}
                      className="w-full px-4 py-3 rounded-xl text-sm font-medium transition-all duration-200 input-glow"
                      style={{ background: '#16181B', border: '1px solid rgba(255,255,255,0.11)', color: '#fff', outline: 'none' }}
                      placeholder="At least 8 characters"
                    />
                  </div>
                ))}
                <button
                  type="submit"
                  disabled={changing || !newPassword || newPassword !== confirmPassword}
                  className="btn-primary w-full py-3.5 rounded-xl text-sm font-semibold mt-1"
                >
                  {changing ? 'Updating…' : 'Update Password & Login'}
                </button>
              </form>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>

    </div>
  );
};

export default Login;
