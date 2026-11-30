import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import {
  CalendarDays, Camera, Check, Clock3, Loader2, LogOut, RefreshCw,
  ShieldCheck, UserRoundCheck, X, XCircle,
} from 'lucide-react';
import { API_URL } from '../config';
import { useAuth } from '../context/AuthContext';
import BrandLogo from '../components/BrandLogo';

const wait = (duration) => new Promise(resolve => window.setTimeout(resolve, duration));
const WEB_CAPTURE_FRAME_COUNT = 7;
const MAX_FRAME_ATTEMPTS = 14;

const FaceCapture = ({ purpose, requestId, studentNumber, onComplete, onCancel }) => {
  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const [status, setStatus] = useState('Opening camera…');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [capturedFrames, setCapturedFrames] = useState([]);
  const [verificationState, setVerificationState] = useState('idle');
  const [cameraPrompt, setCameraPrompt] = useState('Center your face inside the oval');

  useEffect(() => {
    let cancelled = false;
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
    }).catch(() => setError('Camera access is required. Allow camera permission and try again.'));
    return () => {
      cancelled = true;
      streamRef.current?.getTracks().forEach(track => track.stop());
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
    setBusy(true);
    setError('');
    setCapturedFrames([]);
    setVerificationState('capturing');
    try {
      const { data: challenge } = await axios.post(`${API_URL}/leave/parent/face-challenge`, {
        purpose,
        request_id: requestId || undefined,
      });
      const frames = [];
      setCameraPrompt('Look straight and keep your whole face inside the oval');
      setStatus(`Waiting for valid frame · 0/${WEB_CAPTURE_FRAME_COUNT}`);
      await wait(700);

      let attempts = 0;
      while (frames.length < WEB_CAPTURE_FRAME_COUNT && attempts < MAX_FRAME_ATTEMPTS) {
        attempts += 1;
        const candidate = frame();
        setStatus(`Checking liveness for frame ${frames.length + 1}/${WEB_CAPTURE_FRAME_COUNT}…`);
        try {
          await axios.post(`${API_URL}/leave/parent/face-frame-check`, {
            purpose,
            request_id: requestId || undefined,
            challenge_id: challenge.challenge_id,
            frame: candidate,
          });
        } catch (frameError) {
          if (frameError.response?.data?.code !== 'INVALID_FRAME') throw frameError;
          const frameMessage = frameError.response?.data?.error || 'Keep your face inside the oval';
          setError(frameMessage);
          setCameraPrompt(frameMessage);
          setStatus(`Frame not counted · ${frames.length}/${WEB_CAPTURE_FRAME_COUNT} valid`);
          await wait(900);
          continue;
        }
        frames.push(candidate);
        setCapturedFrames([...frames]);
        setError('');
        setCameraPrompt('Good — keep looking straight inside the oval');
        setStatus(`Valid frame ${frames.length}/${WEB_CAPTURE_FRAME_COUNT}`);
        if (frames.length < WEB_CAPTURE_FRAME_COUNT) await wait(400);
      }
      if (frames.length !== WEB_CAPTURE_FRAME_COUNT) {
        throw new Error('Could not collect seven valid frames. Keep your face inside the oval and try again.');
      }
      setVerificationState('verifying');
      setCameraPrompt('Verifying your live capture…');
      setStatus('Finalizing liveness and anti-spoofing verification…');

      if (purpose === 'enrollment') {
        await axios.post(`${API_URL}/leave/parent/register-face`, {
          student_number: studentNumber,
          challenge_id: challenge.challenge_id,
          captured_frames: frames,
          face_image: frames[0],
        });
      } else {
        await onComplete({ challengeId: challenge.challenge_id, frames });
      }
      setVerificationState('verified');
      setCameraPrompt('Verified securely');
      setStatus('All frames verified securely');
      if (purpose === 'enrollment') await onComplete();
      await wait(1500);
      onCancel();
    } catch (captureError) {
      setVerificationState('rejected');
      setCameraPrompt('Center your face inside the oval and try again');
      setError(captureError.response?.data?.error || captureError.message || 'Face verification failed');
      setStatus('Capture was not accepted. Follow the oval guide and try again.');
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
          <div className="relative aspect-[4/3] overflow-hidden rounded-2xl bg-black">
            <video ref={videoRef} autoPlay playsInline muted className="h-full w-full object-cover [transform:scaleX(-1)]" />
            <div className="pointer-events-none absolute inset-[12%_22%] rounded-[45%] border-2 border-violet-300/80 shadow-[0_0_0_999px_rgba(0,0,0,0.28)]" />
            <div className="pointer-events-none absolute inset-x-4 bottom-4 flex items-center justify-center gap-3 rounded-2xl border border-white/15 bg-black/75 px-4 py-3 text-center shadow-xl backdrop-blur-md">
              <p className="text-sm font-bold leading-5 text-white">{cameraPrompt}</p>
            </div>
          </div>
          <p className="mt-4 min-h-6 text-center text-sm font-medium text-white/75">{status}</p>
          {capturedFrames.length > 0 && (
            <div className="mt-4">
              <div className="mb-2 flex items-center justify-between text-[11px] font-medium uppercase tracking-wider text-white/40">
                <span>Server-validated frames</span>
                <span>{capturedFrames.length}/{WEB_CAPTURE_FRAME_COUNT}</span>
              </div>
              <div className="grid grid-cols-7 gap-1.5">
                {Array.from({ length: WEB_CAPTURE_FRAME_COUNT }, (_, index) => {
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
            </div>
          )}
          {error && <p role="alert" className="mt-3 rounded-xl border border-red-400/20 bg-red-400/10 px-4 py-3 text-sm text-red-200">{error}</p>}
          <button onClick={capture} disabled={busy || Boolean(error && !streamRef.current)} className="mt-4 flex w-full items-center justify-center gap-2 rounded-xl bg-violet-600 px-4 py-3.5 text-sm font-semibold hover:bg-violet-500 disabled:opacity-60">
            {busy ? <Loader2 className="animate-spin" size={18} /> : <Camera size={18} />}
            {busy ? 'Capturing securely…' : error ? 'Try Again' : 'Start Live Capture'}
          </button>
        </div>
      </section>
    </div>
  );
};

const ParentPortal = () => {
  const { user, logoutWithTransition } = useAuth();
  const [pending, setPending] = useState([]);
  const [history, setHistory] = useState([]);
  const [faceRegistered, setFaceRegistered] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [capture, setCapture] = useState(null);
  const [decision, setDecision] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [face, pendingResponse, historyResponse] = await Promise.all([
        axios.get(`${API_URL}/leave/parent/face-status`),
        axios.get(`${API_URL}/leave/parent/pending`),
        axios.get(`${API_URL}/leave/parent/history`),
      ]);
      setFaceRegistered(Boolean(face.data?.face_registered));
      setPending(pendingResponse.data?.requests || []);
      setHistory(historyResponse.data?.history || historyResponse.data?.requests || []);
    } catch (loadError) {
      setError(loadError.response?.data?.error || 'Unable to load the parent portal');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const beginDecision = (request, action) => {
    setDecision({ request, action });
    setCapture({ purpose: 'approval', requestId: request.id });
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
    });
    await load();
  };

  const logout = () => logoutWithTransition(() => window.location.assign('/parent-login'));
  const formatStatus = value => String(value || 'pending').replaceAll('_', ' ');

  return (
    <main className="min-h-screen bg-[#080a0d] text-white">
      <header className="border-b border-white/10 bg-[#0d1014]/95 px-4 py-4 backdrop-blur sm:px-8">
        <div className="mx-auto flex max-w-6xl items-center justify-between">
          <div className="flex items-center gap-3"><BrandLogo className="h-9 w-9" /><div><p className="font-bold">Parent Portal</p><p className="text-xs text-white/45">Student {user?.student_number || ''}</p></div></div>
          <button onClick={logout} className="flex items-center gap-2 rounded-xl border border-white/10 px-3 py-2 text-sm text-white/60 hover:bg-white/5 hover:text-white"><LogOut size={16} /> Sign out</button>
        </div>
      </header>

      <div className="mx-auto max-w-6xl space-y-7 px-4 py-8 sm:px-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div><h1 className="text-2xl font-bold">Leave approvals</h1><p className="mt-1 text-sm text-white/45">Review and securely approve hostel leave requests.</p></div>
          <button onClick={load} disabled={loading} className="flex items-center gap-2 rounded-xl border border-white/10 px-3 py-2 text-sm text-white/60 hover:bg-white/5"><RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh</button>
        </div>

        {error && <p role="alert" className="rounded-2xl border border-red-400/20 bg-red-400/10 px-5 py-4 text-sm text-red-200">{error}</p>}

        {!faceRegistered && !loading && (
          <section className="rounded-3xl border border-amber-300/20 bg-amber-300/5 p-6 sm:flex sm:items-center sm:justify-between sm:gap-6">
            <div className="flex items-start gap-4"><UserRoundCheck className="mt-1 shrink-0 text-amber-200" /><div><h2 className="font-semibold">Register the parent face</h2><p className="mt-1 max-w-xl text-sm leading-6 text-white/50">Complete one server-verified live capture before approving leave requests. A face reset requires institution approval.</p></div></div>
            <button onClick={() => setCapture({ purpose: 'enrollment' })} className="mt-5 flex shrink-0 items-center gap-2 rounded-xl bg-amber-300 px-4 py-3 text-sm font-semibold text-black hover:bg-amber-200 sm:mt-0"><Camera size={17} /> Register face</button>
          </section>
        )}

        <section>
          <div className="mb-3 flex items-center gap-2"><ShieldCheck className="text-violet-300" size={19} /><h2 className="font-semibold">Waiting for you</h2><span className="rounded-full bg-violet-400/10 px-2 py-0.5 text-xs text-violet-200">{pending.length}</span></div>
          {loading ? (
            <div className="flex h-40 items-center justify-center rounded-2xl border border-white/10 bg-white/[0.025]"><Loader2 className="animate-spin text-violet-300" /></div>
          ) : pending.length === 0 ? (
            <div className="rounded-2xl border border-white/10 bg-white/[0.025] p-8 text-center text-sm text-white/40">No leave requests are waiting for parent approval.</div>
          ) : (
            <div className="grid gap-4 lg:grid-cols-2">
              {pending.map(request => (
                <article key={request.id} className="rounded-2xl border border-white/10 bg-[#111418] p-5">
                  <div className="flex items-start justify-between gap-3"><div><p className="text-lg font-semibold capitalize">{formatStatus(request.leave_type)}</p><p className="mt-1 text-sm text-white/45">Request #{request.id}</p></div><span className="rounded-full bg-amber-300/10 px-2.5 py-1 text-xs font-medium text-amber-200">Awaiting parent</span></div>
                  <p className="mt-4 text-sm leading-6 text-white/65">{request.reason || 'No reason provided'}</p>
                  <div className="mt-4 grid grid-cols-2 gap-3 text-xs text-white/50"><p className="flex items-center gap-2"><CalendarDays size={14} />{request.start_date} – {request.end_date}</p><p className="flex items-center gap-2"><Clock3 size={14} />{request.start_time} – {request.end_time}</p></div>
                  <div className="mt-5 grid grid-cols-2 gap-3">
                    <button disabled={!faceRegistered} onClick={() => beginDecision(request, 'rejected')} className="flex items-center justify-center gap-2 rounded-xl border border-red-400/25 px-4 py-3 text-sm font-semibold text-red-200 hover:bg-red-400/10 disabled:cursor-not-allowed disabled:opacity-40"><XCircle size={17} /> Reject</button>
                    <button disabled={!faceRegistered} onClick={() => beginDecision(request, 'approved')} className="flex items-center justify-center gap-2 rounded-xl bg-emerald-500 px-4 py-3 text-sm font-semibold text-emerald-950 hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-40"><Check size={17} /> Approve</button>
                  </div>
                </article>
              ))}
            </div>
          )}
        </section>

        <section>
          <h2 className="mb-3 font-semibold">Recent requests</h2>
          <div className="overflow-hidden rounded-2xl border border-white/10 bg-[#111418]">
            {history.slice(0, 10).map((request, index) => <div key={request.id} className={`flex flex-wrap items-center justify-between gap-3 px-5 py-4 ${index ? 'border-t border-white/10' : ''}`}><div><p className="text-sm font-medium capitalize">{formatStatus(request.leave_type)}</p><p className="mt-1 text-xs text-white/40">{request.start_date} – {request.end_date}</p></div><span className="rounded-full bg-white/5 px-2.5 py-1 text-xs capitalize text-white/55">{formatStatus(request.final_status)}</span></div>)}
            {!history.length && !loading && <p className="p-7 text-center text-sm text-white/40">No leave history available.</p>}
          </div>
        </section>
      </div>

      {capture && <FaceCapture purpose={capture.purpose} requestId={capture.requestId} studentNumber={user?.student_number} onComplete={finishCapture} onCancel={() => { if (!decision) setCapture(null); else { setCapture(null); setDecision(null); } }} />}
    </main>
  );
};

export default ParentPortal;
