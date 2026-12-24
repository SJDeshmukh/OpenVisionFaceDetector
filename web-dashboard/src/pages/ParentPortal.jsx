import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import {
  CalendarDays, Camera, Check, ChevronLeft, ChevronRight, ClipboardCheck, Clock3,
  Loader2, LogOut, RefreshCw, RotateCcw, ShieldCheck, UserRoundCheck, UsersRound, X, XCircle,
} from 'lucide-react';
import { useLocation, useNavigate } from 'react-router-dom';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import BrandLogo from '../components/BrandLogo';
import ThemeSwitch from '../components/ThemeSwitch';
import { confirmDialog, showAlert } from '../lib/dialogService';

const wait = (duration) => new Promise(resolve => window.setTimeout(resolve, duration));
const ENROLLMENT_CAPTURE_FRAME_COUNT = 7;
const DECISION_CAPTURE_FRAME_COUNT = 3;
const RETRYABLE_UPLOAD_STATUSES = new Set([408, 425, 429, 500, 502, 503, 504]);
const PROCESSING_STAGES = ['capturing', 'uploading', 'liveness', 'antispoof', 'registered'];
const QUALITY_LABELS = {
  lighting: 'Lighting', sharpness: 'Sharpness', face_size: 'Face size', pose: 'Pose',
};

const isRetryableUploadError = error => (
  !error?.response || RETRYABLE_UPLOAD_STATUSES.has(Number(error.response.status))
);

const FaceCapture = ({ purpose, requestId, studentNumber, onComplete, onCancel }) => {
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const [status, setStatus] = useState('Opening camera…');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [capturedFrames, setCapturedFrames] = useState([]);
  const [pendingUpload, setPendingUpload] = useState(null);
  const [verificationState, setVerificationState] = useState('idle');
  const [cameraPrompt, setCameraPrompt] = useState('Center your face inside the oval');
  const [processingStage, setProcessingStage] = useState('idle');
  const [uploadPercent, setUploadPercent] = useState(0);
  const [captureQuality, setCaptureQuality] = useState(null);
  const [connectionQuality, setConnectionQuality] = useState('Checking connection…');
  const defaultFrameCount = purpose === 'enrollment'
    ? ENROLLMENT_CAPTURE_FRAME_COUNT
    : DECISION_CAPTURE_FRAME_COUNT;
  const [requiredFrameCount, setRequiredFrameCount] = useState(defaultFrameCount);

  const enrollmentWasSaved = async () => {
    try {
      const response = await axios.get(`${API_URL}/leave/parent/face-status`);
      return Boolean(response.data?.face_registered);
    } catch {
      return false;
    }
  };

  const finishVerifiedCapture = async () => {
    setPendingUpload(null);
    setVerificationState('verified');
    setCameraPrompt('Verified securely');
    setStatus('All frames verified securely');
    setUploadPercent(100);
    setProcessingStage('registered');
    if (purpose === 'enrollment') await onComplete();
    await wait(1500);
    onCancel();
  };

  const trackUploadProgress = (event) => {
    const total = Number(event.total || 0);
    const loaded = Number(event.loaded || 0);
    const progress = total > 0 ? Math.round((loaded / total) * 100) : Math.round(Number(event.progress || 0) * 100);
    const bounded = Math.max(0, Math.min(progress || 0, 100));
    setUploadPercent(bounded);
    setProcessingStage(bounded >= 100 ? 'liveness' : 'uploading');
    setStatus(bounded >= 100 ? 'Upload complete · running server liveness checks…' : `Uploading verified frames · ${bounded}%`);
  };

  const mergeQuality = (current, next) => {
    if (!next || typeof next !== 'object') return current;
    if (!current) return next;
    const merged = {};
    Object.keys(QUALITY_LABELS).forEach(key => { merged[key] = Math.min(Number(current[key] || 0), Number(next[key] || 0)); });
    merged.overall = Math.min(Number(current.overall || 0), Number(next.overall || 0));
    merged.sufficient = Boolean(current.sufficient && next.sufficient);
    return merged;
  };

  const uploadEnrollment = async (upload, { automaticRetry = true } = {}) => {
    const attempts = automaticRetry ? 2 : 1;
    let lastError;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
      try {
        return await axios.post(`${API_URL}/leave/parent/register-face`, {
          student_number: studentNumber,
          challenge_id: upload.challengeId,
          registration_request_id: upload.registrationRequestId,
          captured_frames: upload.frames,
        }, {
          onUploadProgress: trackUploadProgress,
        });
      } catch (uploadError) {
        lastError = uploadError;
        if (attempt + 1 >= attempts || !isRetryableUploadError(uploadError)) throw uploadError;
        setCameraPrompt('Connection interrupted — retrying the saved frames');
        setStatus('Your seven verified frames are safe in this window. Retrying upload…');
        await wait(1200);
      }
    }
    throw lastError;
  };

  const keepUploadForRetry = (upload, uploadError) => {
    setPendingUpload(upload);
    setVerificationState('upload_pending');
    setCameraPrompt('Frames saved securely — retry the upload');
    setStatus(`Upload interrupted · ${upload.frames.length}/${upload.frames.length} verified frames are ready`);
    const serverMessage = uploadError?.response?.data?.error;
    setError(serverMessage || 'The connection was interrupted after capture. Your verified frames are still available—retry the upload without showing your face again.');
  };

  const retryPendingUpload = async () => {
    if (busy || !pendingUpload) return;
    setBusy(true);
    setError('');
    setVerificationState('verifying');
    setProcessingStage('uploading');
    setUploadPercent(0);
    setCameraPrompt('Uploading your saved verified frames…');
    setStatus('Retrying secure upload—no new capture is needed');
    try {
      if (pendingUpload.expiresAt && Date.parse(pendingUpload.expiresAt) <= Date.now()) {
        if (await enrollmentWasSaved()) {
          await finishVerifiedCapture();
          return;
        }
        setPendingUpload(null);
        setVerificationState('rejected');
        setCameraPrompt('Secure window expired — start a new capture');
        setError('The secure five-minute upload window expired. For your protection, please capture the seven frames again.');
        setStatus('Saved frames expired before upload completed');
        return;
      }

      const response = await uploadEnrollment(pendingUpload, { automaticRetry: false });
      setCaptureQuality(current => mergeQuality(current, response.data?.quality));
      setProcessingStage('antispoof');
      setCameraPrompt('Liveness passed · completing anti-spoofing checks…');
      await wait(300);
      await finishVerifiedCapture();
    } catch (uploadError) {
      if (await enrollmentWasSaved()) {
        await finishVerifiedCapture();
      } else if (isRetryableUploadError(uploadError)) {
        keepUploadForRetry(pendingUpload, uploadError);
      } else {
        setPendingUpload(null);
        setVerificationState('rejected');
        setCameraPrompt('Capture could not be accepted');
        setError(uploadError.response?.data?.error || uploadError.message || 'Face verification failed');
        setStatus('The saved capture cannot be reused. Please start a new capture.');
      }
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    if (!window.isSecureContext) {
      setError('Camera requires a secure connection (HTTPS). Please access this page over HTTPS.');
      return undefined;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      setError('This browser does not support secure camera capture.');
      return undefined;
    }
    navigator.mediaDevices.getUserMedia({
      video: { facingMode: 'user', width: { ideal: 640 }, height: { ideal: 480 } },
      audio: false,
    }).then(stream => {
      if (cancelled) {
        stream.getTracks().forEach(track => track.stop());
        return;
      }
      streamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        setStatus('Center your face inside the guide');
      }
    }).catch((err) => {
      if (err.name === 'NotAllowedError') {
        setError('Camera permission was denied. Please allow camera access in your browser settings and reload.');
      } else if (err.name === 'NotFoundError') {
        setError('No camera found on this device. Please connect a camera and try again.');
      } else if (err.name === 'NotReadableError' || err.name === 'AbortError') {
        setError('Camera is in use by another application. Close other apps using the camera and try again.');
      } else if (err.name === 'OverconstrainedError') {
        // Retry without facing mode constraint (some laptops reject 'user')
        navigator.mediaDevices.getUserMedia({ video: true, audio: false }).then(stream => {
          if (cancelled) { stream.getTracks().forEach(t => t.stop()); return; }
          streamRef.current = stream;
          if (videoRef.current) { videoRef.current.srcObject = stream; setStatus('Center your face inside the guide'); }
        }).catch(() => setError('Camera could not be started. Please check your camera and try again.'));
        return;
      } else {
        setError(`Camera error: ${err.message || 'Unknown error'}. Try using HTTPS or a different browser.`);
      }
    });
    return () => {
      cancelled = true;
      streamRef.current?.getTracks().forEach(track => track.stop());
    };
  }, []);

  useEffect(() => {
    const connection = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    const update = () => {
      if (!connection) {
        setConnectionQuality(navigator.onLine ? 'Online' : 'Offline');
        return;
      }
      const type = String(connection.effectiveType || 'online').toUpperCase();
      const speed = Number(connection.downlink);
      const latency = Number(connection.rtt);
      setConnectionQuality(`${type}${Number.isFinite(speed) ? ` · ${speed.toFixed(1)} Mbps` : ''}${Number.isFinite(latency) ? ` · ${latency} ms` : ''}`);
    };
    update();
    connection?.addEventListener?.('change', update);
    window.addEventListener('online', update);
    window.addEventListener('offline', update);
    return () => {
      connection?.removeEventListener?.('change', update);
      window.removeEventListener('online', update);
      window.removeEventListener('offline', update);
    };
  }, []);

  const frame = () => {
    const video = videoRef.current;
    if (!video || video.readyState < 2 || !video.videoWidth) throw new Error('Camera is not ready');
    // Crop the camera to the same 4:3 object-cover viewport shown behind the
    // oval. The server therefore validates the exact region the parent sees.
    const width = 640;
    const height = 480;
    const targetAspect = width / height;
    const sourceAspect = video.videoWidth / video.videoHeight;
    let sourceX = 0;
    let sourceY = 0;
    let sourceWidth = video.videoWidth;
    let sourceHeight = video.videoHeight;
    if (sourceAspect > targetAspect) {
      sourceWidth = video.videoHeight * targetAspect;
      sourceX = (video.videoWidth - sourceWidth) / 2;
    } else if (sourceAspect < targetAspect) {
      sourceHeight = video.videoWidth / targetAspect;
      sourceY = (video.videoHeight - sourceHeight) / 2;
    }
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext('2d', { alpha: false });
    // The preview is mirrored with CSS only. drawImage receives the canonical,
    // unmirrored camera pixels expected by the server and Android model contract.
    context.drawImage(
      video,
      sourceX, sourceY, sourceWidth, sourceHeight,
      0, 0, width, height,
    );
    return canvas.toDataURL('image/jpeg', 0.82);
  };

  const capture = async () => {
    if (busy) return;
    let completedEnrollment = null;
    setBusy(true);
    setError('');
    setPendingUpload(null);
    setCapturedFrames([]);
    setVerificationState('capturing');
    setProcessingStage('capturing');
    setUploadPercent(0);
    setCaptureQuality(null);
    try {
      const { data: challenge } = await axios.post(`${API_URL}/leave/parent/face-challenge`, {
        purpose,
        request_id: requestId || undefined,
      });
      const serverFrameCount = Number(challenge.required_frames);
      const frameCount = Number.isInteger(serverFrameCount) && serverFrameCount >= 3 && serverFrameCount <= 7
        ? serverFrameCount
        : defaultFrameCount;
      setRequiredFrameCount(frameCount);
      const frames = [];
      setCameraPrompt('Look straight and keep your whole face inside the oval');
      setStatus(`Waiting for valid frame · 0/${frameCount}`);
      await wait(700);

      let attempts = 0;
      while (frames.length < frameCount && attempts < frameCount * 2) {
        attempts += 1;
        const candidate = frame();
        setStatus(`Checking liveness for frame ${frames.length + 1}/${frameCount}…`);
        try {
          const frameResponse = await axios.post(`${API_URL}/leave/parent/face-frame-check`, {
            purpose,
            request_id: requestId || undefined,
            challenge_id: challenge.challenge_id,
            frame: candidate,
          });
          setCaptureQuality(current => current?.sufficient === false
            ? frameResponse.data?.quality
            : mergeQuality(current, frameResponse.data?.quality));
        } catch (frameError) {
          if (frameError.response?.data?.code !== 'INVALID_FRAME') throw frameError;
          setCaptureQuality(current => frameError.response?.data?.quality || current);
          const frameMessage = frameError.response?.data?.error || 'Keep your face inside the oval';
          setError(frameMessage);
          setCameraPrompt(frameMessage);
          setStatus(`Frame not counted · ${frames.length}/${frameCount} valid`);
          await wait(900);
          continue;
        }
        frames.push(candidate);
        setCapturedFrames([...frames]);
        setError('');
        setCameraPrompt('Good — keep looking straight inside the oval');
        setStatus(`Valid frame ${frames.length}/${frameCount}`);
        if (frames.length < frameCount) await wait(400);
      }
      if (frames.length !== frameCount) {
        throw new Error(`Could not collect ${frameCount} valid frames. Keep your face inside the oval and try again.`);
      }
      setVerificationState('verifying');
      setProcessingStage('uploading');
      setUploadPercent(0);
      setCameraPrompt('Uploading your verified capture…');
      setStatus('Preparing secure upload…');

      if (purpose === 'enrollment') {
        completedEnrollment = {
          challengeId: challenge.challenge_id,
          registrationRequestId: challenge.registration_request_id,
          expiresAt: challenge.expires_at,
          frames,
        };
        setPendingUpload(completedEnrollment);
        const response = await uploadEnrollment(completedEnrollment);
        setCaptureQuality(current => mergeQuality(current, response.data?.quality));
      } else {
        await onComplete({ challengeId: challenge.challenge_id, frames, onUploadProgress: trackUploadProgress });
      }
      setProcessingStage('antispoof');
      setCameraPrompt('Liveness passed · completing anti-spoofing checks…');
      setStatus('Live person confirmed. Final anti-spoofing check passed.');
      await wait(300);
      await finishVerifiedCapture();
    } catch (captureError) {
      if (completedEnrollment && await enrollmentWasSaved()) {
        await finishVerifiedCapture();
      } else if (completedEnrollment && isRetryableUploadError(captureError)) {
        keepUploadForRetry(completedEnrollment, captureError);
      } else {
        setPendingUpload(null);
        setVerificationState('rejected');
        setCameraPrompt('Center your face inside the oval and try again');
        setError(captureError.response?.data?.error || captureError.message || 'Face verification failed');
        setStatus('Capture was not accepted. Follow the oval guide and try again.');
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4 backdrop-blur-sm">
      <section className="max-h-[calc(100vh-2rem)] w-full max-w-lg overflow-y-auto rounded-3xl border border-white/10 bg-[#111418] text-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-white/10 px-5 py-4">
          <div><p className="font-semibold">Live face verification</p><p className="text-xs text-white/45">Images are formatted and verified on the server</p></div>
          <button onClick={onCancel} disabled={busy} className="rounded-lg p-2 text-white/50 hover:bg-white/10 hover:text-white"><X size={18} /></button>
        </div>
        <div className="p-5">
          <div className="mb-4 grid grid-cols-5 gap-1.5" aria-label="Face verification progress">
            {PROCESSING_STAGES.map((stage, index) => {
              const activeIndex = PROCESSING_STAGES.indexOf(processingStage);
              const complete = activeIndex > index || processingStage === 'registered';
              const active = stage === processingStage && processingStage !== 'registered';
              const label = stage === 'antispoof' ? 'Anti-spoofing' : stage === 'registered' ? (purpose === 'enrollment' ? 'Face registered' : 'Identity verified') : stage.charAt(0).toUpperCase() + stage.slice(1);
              return (
                <div key={stage} className="min-w-0 text-center">
                  <div className={`mx-auto flex h-6 w-6 items-center justify-center rounded-full border text-[10px] font-bold ${complete ? 'border-emerald-400 bg-emerald-400 text-emerald-950' : active ? 'border-violet-300 bg-violet-500 text-white' : 'border-white/15 bg-white/5 text-white/35'}`}>
                    {complete ? <Check size={13} strokeWidth={3} /> : index + 1}
                  </div>
                  <p className={`mt-1 text-[9px] leading-tight ${active || complete ? 'text-white/80' : 'text-white/30'}`}>{label}</p>
                </div>
              );
            })}
          </div>
          <div className="relative aspect-[4/3] overflow-hidden rounded-2xl bg-black">
            <video ref={videoRef} autoPlay playsInline muted className="h-full w-full object-cover [transform:scaleX(-1)]" />
            <div className="pointer-events-none absolute inset-[12%_22%] rounded-[45%] border-2 border-violet-300/80 shadow-[0_0_0_999px_rgba(0,0,0,0.28)]" />
            <div className="pointer-events-none absolute inset-x-4 bottom-4 flex items-center justify-center gap-3 rounded-2xl border border-white/15 bg-black/75 px-4 py-3 text-center shadow-xl backdrop-blur-md">
              <p className="text-sm font-bold leading-5 text-white">{cameraPrompt}</p>
            </div>
          </div>
          <p className="mt-4 min-h-6 text-center text-sm font-medium text-white/75">{status}</p>
          {(processingStage === 'uploading' || processingStage === 'liveness' || processingStage === 'antispoof') && (
            <div className="mt-3 rounded-xl border border-white/10 bg-white/5 p-3">
              <div className="flex items-center justify-between text-[11px] text-white/55"><span>Secure upload</span><span>{uploadPercent}%</span></div>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-white/10"><div className="h-full rounded-full bg-violet-400 transition-all duration-300" style={{ width: `${uploadPercent}%` }} /></div>
              <p className="mt-2 text-[10px] text-white/40">Connection: {connectionQuality}</p>
            </div>
          )}
          {capturedFrames.length > 0 && (
            <div className="mt-4">
              <div className="mb-2 flex items-center justify-between text-[11px] font-medium uppercase tracking-wider text-white/40">
                <span>Server-validated frames</span>
                <span>{capturedFrames.length}/{requiredFrameCount}</span>
              </div>
              <div className={`grid gap-1.5 ${requiredFrameCount === 3 ? 'grid-cols-3' : 'grid-cols-7'}`}>
                {Array.from({ length: requiredFrameCount }, (_, index) => {
                  const image = capturedFrames[index];
                  const verified = Boolean(image) && verificationState !== 'rejected';
                  const rejected = verificationState === 'rejected';
                  return (
                    <div
                      key={index}
                      className={`relative aspect-[4/3] overflow-hidden rounded-lg border bg-black/35 ${
                        verified ? 'border-emerald-400/70' : rejected ? 'border-red-400/60' : image ? 'border-violet-300/50' : 'border-white/10'
                      }`}
                    >
                      {image ? (
                        <img src={image} alt={`Captured frame ${index + 1}`} className="h-full w-full object-cover [transform:scaleX(-1)]" />
                      ) : (
                        <span className="flex h-full items-center justify-center text-xs text-white/25">{index + 1}</span>
                      )}
                      {image && (
                        <span className={`absolute bottom-1 right-1 flex h-5 w-5 items-center justify-center rounded-full ${
                          verified ? 'bg-emerald-400 text-emerald-950' : rejected ? 'bg-red-400 text-red-950' : 'bg-black/65 text-white/70'
                        }`}>
                          {verified ? <Check size={13} strokeWidth={3} /> : rejected ? <X size={12} strokeWidth={3} /> : index + 1}
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
              {verificationState === 'verified' && (
                <p className="mt-3 flex items-center justify-center gap-2 text-xs font-semibold text-emerald-300">
                  <ShieldCheck size={15} /> Liveness and anti-spoofing verified
                </p>
              )}
              {verificationState === 'upload_pending' && (
                <p className="mt-3 flex items-center justify-center gap-2 text-center text-xs font-semibold text-amber-300">
                  <RefreshCw size={15} /> Frames are kept only in this window until the secure upload completes
                </p>
              )}
              {captureQuality && (
                <div className="mt-3 rounded-xl border border-white/10 bg-white/5 p-3">
                  <div className="flex items-center justify-between">
                    <p className="text-[11px] font-semibold uppercase tracking-wider text-white/45">Registration quality</p>
                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-bold ${captureQuality.sufficient ? 'bg-emerald-400/15 text-emerald-300' : 'bg-amber-400/15 text-amber-200'}`}>{captureQuality.sufficient ? 'Sufficient' : 'Needs improvement'}</span>
                  </div>
                  <div className="mt-2 grid grid-cols-2 gap-2">
                    {Object.entries(QUALITY_LABELS).map(([key, label]) => {
                      const score = Math.round(Number(captureQuality[key] || 0) * 100);
                      return <div key={key} className="rounded-lg bg-black/20 px-2.5 py-2"><div className="flex justify-between text-[10px]"><span className="text-white/55">{label}</span><span className={score >= 50 ? 'text-emerald-300' : 'text-amber-200'}>{score}%</span></div><div className="mt-1 h-1 overflow-hidden rounded-full bg-white/10"><div className={score >= 50 ? 'h-full bg-emerald-400' : 'h-full bg-amber-400'} style={{ width: `${score}%` }} /></div></div>;
                    })}
                  </div>
                </div>
              )}
            </div>
          )}
          {error && <p role="alert" className="mt-3 rounded-xl border border-red-400/20 bg-red-400/10 px-4 py-3 text-sm text-red-200">{error}</p>}
          <button onClick={pendingUpload ? retryPendingUpload : capture} disabled={busy || Boolean(error && !streamRef.current && !pendingUpload)} className="mt-4 flex w-full items-center justify-center gap-2 rounded-xl bg-violet-600 px-4 py-3.5 text-sm font-semibold hover:bg-violet-500 disabled:opacity-60">
            {busy ? <Loader2 className="animate-spin" size={18} /> : pendingUpload ? <RefreshCw size={18} /> : <Camera size={18} />}
            {busy ? (pendingUpload ? 'Uploading saved frames…' : 'Capturing securely…') : pendingUpload ? 'Retry Secure Upload' : error ? 'Try Again' : 'Start Live Capture'}
          </button>
        </div>
      </section>
    </div>
  );
};

const inputDate = (value = new Date()) => {
  const year = value.getFullYear();
  const month = String(value.getMonth() + 1).padStart(2, '0');
  const day = String(value.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
};

const formatStatus = value => String(value || 'pending').replaceAll('_', ' ');

const statusTone = (status) => {
  if (status === 'approved') return 'border-emerald-200 bg-emerald-50 text-emerald-700';
  if (status === 'rejected') return 'border-red-200 bg-red-50 text-red-700';
  if (status === 'skipped') return 'border-slate-200 bg-slate-50 text-slate-500';
  return 'border-amber-200 bg-amber-50 text-amber-700';
};

const ParentDecisionFeedback = ({ feedback }) => {
  if (!feedback) return null;
  const approved = feedback.action === 'approved';
  const cancellation = feedback.isCancellation;
  const title = cancellation
    ? (approved ? 'Cancellation approved' : 'Cancellation rejected')
    : (approved ? 'Leave approved' : 'Leave rejected');
  const message = cancellation
    ? (approved
      ? 'The cancellation is confirmed. The student can submit a new request for these dates.'
      : 'The original leave remains active and its approval history has been updated.')
    : (approved
      ? 'Your approval was recorded securely. The request status and approval hierarchy are now updated.'
      : 'Your rejection was recorded securely. The student can now see the updated status.');

  return (
    <div className="parent-decision-overlay" role="status" aria-live="assertive" aria-atomic="true">
      <section className="parent-decision-feedback" data-decision={feedback.action}>
        <div className="parent-decision-burst" aria-hidden="true">
          {Array.from({ length: 8 }, (_, index) => <span key={index} />)}
          <div className="parent-decision-icon">
            {approved ? <Check size={55} strokeWidth={2.8} /> : <X size={50} strokeWidth={2.8} />}
          </div>
        </div>
        <p className="parent-decision-kicker">Decision completed</p>
        <h2>{title}</h2>
        <p>{message}</p>
        <div className="parent-decision-secure">
          <ShieldCheck size={15} /> Face verified · Decision saved
        </div>
      </section>
    </div>
  );
};

const ApprovalHierarchy = ({ request }) => {
  const stages = [...(request.approval_steps || [])]
    .sort((first, second) => Number(first.sequence) - Number(second.sequence));
  if (!stages.length) return null;
  return (
    <div className="mt-5 border-t border-[var(--border-card)] pt-4">
      <p className="mb-3 text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--text-tertiary)]">Approval hierarchy</p>
      <div className="grid gap-2 sm:grid-cols-3">
        {stages.map((stage, index) => {
          const status = String(stage.status || 'pending').toLowerCase();
          const current = request.current_stage?.id === stage.id;
          return (
            <div key={stage.id || `${stage.stage_key}-${index}`} className={`rounded-xl border px-3 py-3 ${statusTone(status)}`}>
              <div className="flex items-center gap-2">
                <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-current/30 text-[10px] font-bold">
                  {status === 'approved' ? <Check size={12} strokeWidth={3} /> : status === 'rejected' ? <X size={11} strokeWidth={3} /> : index + 1}
                </span>
                <p className="truncate text-xs font-semibold">{stage.display_name || stage.stage_key}</p>
              </div>
              <p className="mt-2 text-[10px] capitalize opacity-70">{current && status === 'pending' ? 'Current stage' : formatStatus(status)}</p>
            </div>
          );
        })}
      </div>
    </div>
  );
};

const ParentPortal = () => {
  const { user, logoutWithTransition } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const activeSection = location.pathname.endsWith('/leaves') ? 'leaves' : 'attendance';
  const hasLeaveManagement = Boolean(user?.features?.includes('leave_management'));
  const [pending, setPending] = useState([]);
  const [history, setHistory] = useState([]);
  const [faceRegistered, setFaceRegistered] = useState(false);
  const [faceStatusLoaded, setFaceStatusLoaded] = useState(false);
  const [faceResetRequest, setFaceResetRequest] = useState(null);
  const [resetSubmitting, setResetSubmitting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [capture, setCapture] = useState(null);
  const [decision, setDecision] = useState(null);
  const [decisionFeedback, setDecisionFeedback] = useState(null);
  const [attendanceDate, setAttendanceDate] = useState(() => inputDate());
  const [attendanceData, setAttendanceData] = useState(null);
  const [attendanceLoading, setAttendanceLoading] = useState(false);
  const [attendanceError, setAttendanceError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setFaceStatusLoaded(false);
    setError('');
    try {
      const [faceResult, pendingResult, historyResult] = await Promise.allSettled([
        axios.get(`${API_URL}/leave/parent/face-status`),
        axios.get(`${API_URL}/leave/parent/pending`),
        axios.get(`${API_URL}/leave/parent/history`),
      ]);

      const failures = [];
      if (faceResult.status === 'fulfilled') {
        setFaceRegistered(Boolean(faceResult.value.data?.face_registered));
        setFaceResetRequest(faceResult.value.data?.face_reset_request || null);
        setFaceStatusLoaded(true);
      } else {
        failures.push(faceResult.reason?.response?.data?.error || 'Unable to confirm the registered parent face');
      }

      if (pendingResult.status === 'fulfilled') {
        setPending(pendingResult.value.data?.requests || []);
      } else {
        failures.push(pendingResult.reason?.response?.data?.error || 'Unable to load pending leave requests');
      }

      if (historyResult.status === 'fulfilled') {
        setHistory(historyResult.value.data?.history || historyResult.value.data?.requests || []);
      } else {
        failures.push(historyResult.reason?.response?.data?.error || 'Unable to load leave history');
      }

      if (failures.length) setError(failures.join('. '));
    } catch (loadError) {
      setError(loadError.response?.data?.error || 'Unable to load the parent portal');
    } finally {
      setLoading(false);
    }
  }, []);

  const loadAttendance = useCallback(async (dateValue) => {
    setAttendanceLoading(true);
    setAttendanceError('');
    try {
      const response = await axios.get(`${API_URL}/leave/parent/attendance`, {
        params: { date: dateValue },
      });
      setAttendanceData(response.data);
    } catch (loadError) {
      setAttendanceError(loadError.response?.data?.error || 'Unable to load student attendance');
      setAttendanceData(null);
    } finally {
      setAttendanceLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeSection === 'leaves' && !hasLeaveManagement) {
      navigate('/parent/attendance', { replace: true });
      return;
    }
    if (activeSection === 'leaves') load();
  }, [activeSection, hasLeaveManagement, load, navigate]);
  useEffect(() => {
    if (activeSection === 'attendance') loadAttendance(attendanceDate);
  }, [activeSection, attendanceDate, loadAttendance]);

  const beginDecision = (request, action) => {
    setDecision({ request, action });
    setCapture({ purpose: 'approval', requestId: request.id });
  };

  const requestFaceReset = async () => {
    if (resetSubmitting || faceResetRequest?.status === 'pending') return;
    const confirmed = await confirmDialog(
      'Your current face will stay active until the rector approves this request. After approval, you must complete a new live face registration before approving or rejecting leave requests.',
      {
        title: 'Request a parent face reset?',
        confirmLabel: 'Send request',
        tone: 'info',
      },
    );
    if (!confirmed) return;

    setResetSubmitting(true);
    try {
      const response = await axios.post(`${API_URL}/parents/face-reset-request`, {
        reason: 'Parent requested a replacement face from the TapInX Parent Portal',
      });
      setFaceResetRequest({ id: response.data?.request_id, status: 'pending' });
      await showAlert(
        response.data?.message || 'Request sent to the rector. Your current face remains active until approval.',
        { title: 'Request sent', tone: 'success' },
      );
    } catch (resetError) {
      const responseData = resetError.response?.data;
      if (resetError.response?.status === 409 && responseData?.status === 'pending') {
        setFaceResetRequest({ id: responseData.request_id, status: 'pending' });
      }
      await showAlert(
        responseData?.message || responseData?.error || 'Unable to send the face reset request. Please try again.',
        { title: responseData?.status === 'pending' ? 'Already submitted' : 'Request not sent', tone: responseData?.status === 'pending' ? 'info' : 'error' },
      );
    } finally {
      setResetSubmitting(false);
    }
  };

  const finishCapture = async (result) => {
    if (capture?.purpose === 'enrollment') {
      await load();
      return;
    }
    if (!decision || !result) return;
    await axios.post(`${API_URL}/leave/parent/approve`, {
      request_id: decision.request.id,
      student_number: user?.student_number,
      action: decision.action,
      challenge_id: result.challengeId,
      captured_frames: result.frames,
      captured_face: result.frames[0],
    }, {
      onUploadProgress: result.onUploadProgress,
    });
    setDecisionFeedback({
      action: decision.action,
      requestId: decision.request.id,
      isCancellation: Number(decision.request.is_cancellation || 0) === 1,
    });
    await load();
  };

  const logout = () => logoutWithTransition(() => window.location.assign('/parent-login'));
  const changeAttendanceDate = (offset) => {
    const selected = new Date(`${attendanceDate}T12:00:00`);
    selected.setDate(selected.getDate() + offset);
    setAttendanceDate(inputDate(selected));
  };
  const navItems = [
    { key: 'attendance', label: 'Attendance', icon: UsersRound, path: '/parent/attendance' },
    ...(hasLeaveManagement
      ? [{ key: 'leaves', label: 'Leave approvals', icon: ClipboardCheck, path: '/parent/leaves' }]
      : []),
  ];
  const refresh = activeSection === 'attendance' ? () => loadAttendance(attendanceDate) : load;
  const refreshing = activeSection === 'attendance' ? attendanceLoading : loading;
  const attendance = attendanceData?.attendance || [];
  const student = attendanceData?.student;
  const summary = attendanceData?.summary || {};

  const leaveCard = (request, canDecide = false) => (
    <article key={request.id} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
      <div className="flex items-start justify-between gap-3">
        <div><p className="text-lg font-semibold capitalize text-slate-900">{formatStatus(request.leave_type)}</p><p className="mt-1 text-sm text-slate-500">Request #{request.id}</p></div>
        <span className={`rounded-full border px-2.5 py-1 text-xs font-medium capitalize ${statusTone(canDecide ? 'pending' : String(request.final_status || 'pending').toLowerCase())}`}>
          {canDecide ? 'Awaiting parent' : formatStatus(request.final_status)}
        </span>
      </div>
      <p className="mt-4 text-sm leading-6 text-slate-600">{request.reason || 'No reason provided'}</p>
      <div className="mt-4 grid gap-3 text-xs text-slate-500 sm:grid-cols-2">
        <p className="flex items-center gap-2"><CalendarDays size={14} />{request.start_date} – {request.end_date}</p>
        <p className="flex items-center gap-2"><Clock3 size={14} />{request.start_time} – {request.end_time}</p>
      </div>
      <ApprovalHierarchy request={request} />
      {canDecide && (
        <div className="mt-5 grid grid-cols-2 gap-3">
          <button disabled={!faceStatusLoaded || !faceRegistered} onClick={() => beginDecision(request, 'rejected')} className="flex items-center justify-center gap-2 rounded-xl border border-red-200 px-4 py-3 text-sm font-semibold text-red-700 hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-40"><XCircle size={17} /> Reject</button>
          <button disabled={!faceStatusLoaded || !faceRegistered} onClick={() => beginDecision(request, 'approved')} className="flex items-center justify-center gap-2 rounded-xl bg-emerald-600 px-4 py-3 text-sm font-semibold text-white hover:bg-emerald-500 disabled:cursor-not-allowed disabled:opacity-40"><Check size={17} /> Approve</button>
        </div>
      )}
    </article>
  );

  return (
    <main className="app-content min-h-screen bg-[var(--bg-body)] text-[var(--text-main)]">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 flex-col border-r border-[var(--border-sidebar)] bg-[var(--bg-sidebar)] shadow-[var(--shadow-sidebar)] backdrop-blur-xl md:flex">
        <div className="flex items-center gap-3 border-b border-[var(--border-sidebar)] px-5 py-5">
          <BrandLogo className="h-10 w-10" />
          <div><p className="font-bold text-[var(--text-primary)]">Parent Portal</p><p className="text-xs text-[var(--text-tertiary)]">Student {user?.student_number || ''}</p></div>
        </div>
        <nav className="flex-1 space-y-2 p-4">
          {navItems.map(item => {
            const Icon = item.icon;
            const active = item.key === activeSection;
            return <button key={item.key} onClick={() => navigate(item.path)} className={`flex w-full items-center gap-3 rounded-xl px-4 py-3 text-left text-sm font-medium transition ${active ? 'bg-violet-100 text-violet-700' : 'text-slate-500 hover:bg-slate-100 hover:text-slate-900'}`}><Icon size={18} />{item.label}</button>;
          })}
        </nav>
        <div className="border-t border-[var(--border-sidebar)] p-4"><button onClick={logout} className="flex w-full items-center gap-3 rounded-xl px-4 py-3 text-sm text-slate-500 hover:bg-slate-100 hover:text-slate-900"><LogOut size={17} /> Sign out</button></div>
      </aside>

      <div className="min-h-screen md:pl-64">
        <header className="sticky top-0 z-20 border-b border-[var(--border-top)] bg-[var(--bg-topbar)] px-4 py-4 shadow-[var(--shadow-topbar)] backdrop-blur-xl sm:px-8">
          <div className="mx-auto flex max-w-6xl items-center justify-between gap-4">
            <div><h1 className="text-xl font-bold text-[var(--text-primary)]">{activeSection === 'attendance' ? 'Student attendance' : 'Leave approvals'}</h1><p className="mt-0.5 text-xs text-[var(--text-tertiary)]">{activeSection === 'attendance' ? 'Shift-aware check-in and check-out history' : 'Review requests and follow every approval stage'}</p></div>
            <div className="flex items-center gap-2">
              <ThemeSwitch />
              <button onClick={refresh} disabled={refreshing} className="flex items-center gap-2 rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-600 hover:bg-slate-100"><RefreshCw size={16} className={refreshing ? 'animate-spin' : ''} /><span className="hidden sm:inline">Refresh</span></button>
              <button onClick={logout} className="rounded-xl border border-slate-200 p-2 text-slate-600 hover:bg-slate-100 md:hidden" aria-label="Sign out"><LogOut size={17} /></button>
            </div>
          </div>
          <nav className="mx-auto mt-4 grid max-w-6xl grid-cols-2 gap-2 md:hidden">
            {navItems.map(item => { const Icon = item.icon; const active = item.key === activeSection; return <button key={item.key} onClick={() => navigate(item.path)} className={`flex items-center justify-center gap-2 rounded-xl px-3 py-2.5 text-xs font-semibold ${active ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600'}`}><Icon size={15} />{item.label}</button>; })}
          </nav>
        </header>

        {activeSection === 'leaves' ? (
          <div className="mx-auto max-w-6xl space-y-7 px-4 py-8 sm:px-8">
            {error && <p role="alert" className="rounded-2xl border border-red-200 bg-red-50 px-5 py-4 text-sm text-red-700">{error}</p>}
            {faceStatusLoaded && !faceRegistered && !loading && (
              <section className="rounded-3xl border border-amber-200 bg-amber-50 p-6 sm:flex sm:items-center sm:justify-between sm:gap-6">
                <div className="flex items-start gap-4"><UserRoundCheck className="mt-1 shrink-0 text-amber-600" /><div><h2 className="font-semibold text-slate-900">{faceResetRequest?.status === 'approved' ? 'Register the replacement parent face' : 'Register the parent face'}</h2><p className="mt-1 max-w-xl text-sm leading-6 text-slate-600">{faceResetRequest?.status === 'approved' ? 'The rector approved your reset. Complete a new server-verified live capture before reviewing leave requests.' : 'Complete one server-verified live capture before approving or rejecting leave requests.'}</p></div></div>
                <button onClick={() => setCapture({ purpose: 'enrollment' })} className="mt-5 flex shrink-0 items-center gap-2 rounded-xl bg-amber-500 px-4 py-3 text-sm font-semibold text-white hover:bg-amber-400 sm:mt-0"><Camera size={17} /> Register face</button>
              </section>
            )}
            {faceStatusLoaded && faceRegistered && !loading && (
              <section className="rounded-2xl border border-[var(--border-card)] bg-[var(--bg-card)] p-5 shadow-[var(--shadow-card)] sm:flex sm:items-center sm:justify-between sm:gap-6">
                <div className="flex items-start gap-4">
                  <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-violet-500/10 text-violet-500"><ShieldCheck size={20} /></span>
                  <div>
                    <h2 className="font-semibold text-[var(--text-primary)]">Parent face security</h2>
                    <p className="mt-1 max-w-2xl text-sm leading-6 text-[var(--text-secondary)]">
                      {faceResetRequest?.status === 'pending'
                        ? 'Your replacement request is waiting for rector approval. The current face remains active until it is approved.'
                        : 'Your face is registered for secure leave decisions. Request a reset if another parent or guardian needs to register instead.'}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={requestFaceReset}
                  disabled={resetSubmitting || faceResetRequest?.status === 'pending'}
                  className="mt-5 flex shrink-0 items-center justify-center gap-2 rounded-xl border border-violet-500/30 px-4 py-3 text-sm font-semibold text-violet-500 transition hover:bg-violet-500/10 disabled:cursor-not-allowed disabled:opacity-60 sm:mt-0"
                >
                  {resetSubmitting ? <Loader2 className="animate-spin" size={17} /> : <RotateCcw size={17} />}
                  {faceResetRequest?.status === 'pending' ? 'Waiting for rector' : resetSubmitting ? 'Sending request…' : 'Request face reset'}
                </button>
              </section>
            )}
            <section>
              <div className="mb-3 flex items-center gap-2"><ShieldCheck className="text-violet-600" size={19} /><h2 className="font-semibold text-slate-900">Waiting for you</h2><span className="rounded-full bg-violet-100 px-2 py-0.5 text-xs text-violet-700">{pending.length}</span></div>
              {loading ? <div className="flex h-40 items-center justify-center rounded-2xl border border-slate-200 bg-white"><Loader2 className="animate-spin text-violet-600" /></div> : pending.length === 0 ? <div className="rounded-2xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">No leave requests are waiting for parent approval.</div> : <div className="grid gap-4 lg:grid-cols-2">{pending.map(request => leaveCard(request, true))}</div>}
            </section>
            <section>
              <h2 className="mb-3 font-semibold text-slate-900">Leave history and hierarchy</h2>
              {!history.length && !loading ? <div className="rounded-2xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">No leave history available.</div> : <div className="grid gap-4 lg:grid-cols-2">{history.slice(0, 10).map(request => leaveCard(request))}</div>}
            </section>
          </div>
        ) : (
          <div className="mx-auto max-w-6xl space-y-6 px-4 py-8 sm:px-8">
            <section className="flex flex-wrap items-end justify-between gap-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
              <div><label htmlFor="attendance-date" className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Attendance date</label><input id="attendance-date" type="date" max={inputDate()} value={attendanceDate} onChange={event => { if (event.target.value) setAttendanceDate(event.target.value); }} className="mt-2 block rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none focus:border-violet-500 focus:ring-4 focus:ring-violet-500/10" /></div>
              <div className="flex gap-2"><button onClick={() => changeAttendanceDate(-1)} className="rounded-xl border border-slate-200 p-2.5 text-slate-600 hover:bg-slate-100" aria-label="Previous date"><ChevronLeft size={18} /></button><button onClick={() => setAttendanceDate(inputDate())} className="rounded-xl border border-slate-200 px-4 py-2.5 text-sm text-slate-600 hover:bg-slate-100">Today</button><button disabled={attendanceDate >= inputDate()} onClick={() => changeAttendanceDate(1)} className="rounded-xl border border-slate-200 p-2.5 text-slate-600 hover:bg-slate-100 disabled:opacity-30" aria-label="Next date"><ChevronRight size={18} /></button></div>
            </section>
            {attendanceError && <p role="alert" className="rounded-2xl border border-red-200 bg-red-50 px-5 py-4 text-sm text-red-700">{attendanceError}</p>}
            {attendanceLoading ? <div className="flex h-48 items-center justify-center rounded-2xl border border-slate-200 bg-white"><Loader2 className="animate-spin text-violet-600" /></div> : attendanceData && (
              <>
                <section className="flex flex-wrap items-center justify-between gap-5 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm">
                  <div className="flex items-center gap-4">
                    {student?.face_image ? <img src={student.face_image} alt={student.name || 'Student'} className="h-16 w-16 rounded-2xl border border-slate-200 object-cover" /> : <div className="flex h-16 w-16 items-center justify-center rounded-2xl bg-violet-100 text-xl font-bold text-violet-700">{student?.name?.charAt(0) || 'S'}</div>}
                    <div><p className="text-lg font-semibold text-slate-900">{student?.name || 'Student'}</p><p className="mt-1 text-xs text-slate-500">{student?.display_id || student?.student_number}</p></div>
                  </div>
                  <div className="rounded-xl bg-slate-100 px-4 py-3 text-right"><p className="text-xs text-slate-500">{attendanceData.shift?.name || 'Shift'}</p><p className="mt-1 text-sm font-semibold text-slate-900">{attendanceData.shift?.start_time} – {attendanceData.shift?.end_time}{attendanceData.shift?.crosses_midnight ? ' · next day' : ''}</p></div>
                </section>
                <section className="grid gap-3 sm:grid-cols-3">
                  <div className="rounded-2xl border border-emerald-200 bg-emerald-50 p-4"><p className="text-xs text-emerald-700">First check-in</p><p className="mt-2 text-xl font-bold text-emerald-700">{summary.first_check_in || '—'}</p><p className="mt-1 text-xs text-slate-500">{summary.check_in_count || 0} check-in event(s)</p></div>
                  <div className="rounded-2xl border border-blue-200 bg-blue-50 p-4"><p className="text-xs text-blue-700">Last check-out</p><p className="mt-2 text-xl font-bold text-blue-700">{summary.last_check_out || '—'}</p><p className="mt-1 text-xs text-slate-500">{summary.check_out_count || 0} check-out event(s)</p></div>
                  <div className="rounded-2xl border border-slate-200 bg-white p-4"><p className="text-xs text-slate-500">Latest status</p><p className="mt-2 text-xl font-bold capitalize text-slate-900">{summary.current_status ? formatStatus(summary.current_status) : 'No activity'}</p><p className="mt-1 text-xs text-slate-500">For attendance day {attendanceData.date}</p></div>
                </section>
                <section>
                  <h2 className="mb-3 font-semibold text-slate-900">Check-in and check-out timeline</h2>
                  {!attendance.length ? <div className="rounded-2xl border border-slate-200 bg-white p-10 text-center text-sm text-slate-500">No attendance was recorded for this date.</div> : (
                    <div className="grid gap-4 lg:grid-cols-2">
                      {attendance.map(record => {
                        const checkedIn = record.status === 'CHECK_IN';
                        const image = record.captured_image || student?.face_image;
                        return <article key={record.id} className="flex gap-4 rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">{image ? <img src={image} alt={`${formatStatus(record.status)} capture`} className="h-24 w-24 shrink-0 rounded-xl border border-slate-200 object-cover" /> : <div className="flex h-24 w-24 shrink-0 items-center justify-center rounded-xl bg-slate-100 text-slate-400"><Camera size={22} /></div>}<div className="min-w-0 flex-1"><div className="flex flex-wrap items-center justify-between gap-2"><span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${checkedIn ? 'bg-emerald-50 text-emerald-700' : 'bg-blue-50 text-blue-700'}`}>{checkedIn ? 'Checked in' : record.status === 'CHECK_OUT' ? 'Checked out' : formatStatus(record.status)}</span><span className="text-sm font-semibold text-slate-900">{record.time}</span></div><p className="mt-3 text-xs text-slate-500">{record.activity || 'Hostel attendance'}</p><p className="mt-2 text-[11px] text-slate-400">{record.captured_image ? 'Attendance capture' : 'Registered student photo'}{record.device_id ? ` · Device ${record.device_id}` : ''}</p>{record.is_late && <p className="mt-2 text-xs font-medium text-amber-700">Marked late</p>}</div></article>;
                      })}
                    </div>
                  )}
                </section>
              </>
            )}
          </div>
        )}
      </div>
      <ParentDecisionFeedback feedback={decisionFeedback} />
      {capture && <FaceCapture purpose={capture.purpose} requestId={capture.requestId} studentNumber={user?.student_number} onComplete={finishCapture} onCancel={() => {
        setCapture(null);
        setDecision(null);
        setDecisionFeedback(null);
      }} />}
    </main>
  );
};

export default ParentPortal;
