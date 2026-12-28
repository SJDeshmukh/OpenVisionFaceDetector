import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Box, Loader2, RefreshCw, X } from 'lucide-react';
import { API_URL } from '../config';

const authConfig = (token, responseType) => ({
  headers: { Authorization: `Bearer ${token}` },
  ...(responseType ? { responseType } : {}),
});

function ObjectPreview({ source }) {
  const canvasRef = useRef(null);
  const pointsRef = useRef([]);
  const rotationRef = useRef({ x: -0.12, y: 0 });
  const dragRef = useRef(null);

  useEffect(() => {
    const vertices = [];
    for (const line of String(source || '').split('\n')) {
      if (!line.startsWith('v ')) continue;
      const values = line.trim().split(/\s+/).slice(1, 4).map(Number);
      if (values.length === 3 && values.every(Number.isFinite)) vertices.push(values);
    }
    const stride = Math.max(1, Math.ceil(vertices.length / 6000));
    pointsRef.current = vertices.filter((_, index) => index % stride === 0);
  }, [source]);

  useEffect(() => {
    let frame;
    const draw = () => {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const rect = canvas.getBoundingClientRect();
      const ratio = Math.min(window.devicePixelRatio || 1, 2);
      const width = Math.max(280, Math.floor(rect.width * ratio));
      const height = Math.max(280, Math.floor(rect.height * ratio));
      if (canvas.width !== width || canvas.height !== height) {
        canvas.width = width;
        canvas.height = height;
      }
      const ctx = canvas.getContext('2d');
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = '#0f172a';
      ctx.fillRect(0, 0, width, height);
      const points = pointsRef.current;
      if (points.length) {
        const xs = points.map((p) => p[0]);
        const ys = points.map((p) => p[1]);
        const zs = points.map((p) => p[2]);
        const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
        const cy = (Math.min(...ys) + Math.max(...ys)) / 2;
        const cz = (Math.min(...zs) + Math.max(...zs)) / 2;
        const span = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...ys) - Math.min(...ys), 1);
        const scale = Math.min(width, height) * 0.72 / span;
        const { x: rx, y: ry } = rotationRef.current;
        const cosX = Math.cos(rx); const sinX = Math.sin(rx);
        const cosY = Math.cos(ry); const sinY = Math.sin(ry);
        ctx.fillStyle = '#a78bfa';
        for (const point of points) {
          const px = point[0] - cx; const py = point[1] - cy; const pz = point[2] - cz;
          const x1 = px * cosY + pz * sinY;
          const z1 = -px * sinY + pz * cosY;
          const y1 = py * cosX - z1 * sinX;
          const depth = z1 * cosX + py * sinX;
          const perspective = 1 + depth / (span * 4);
          ctx.fillRect(width / 2 + x1 * scale * perspective, height / 2 - y1 * scale * perspective, ratio, ratio);
        }
      }
      frame = requestAnimationFrame(draw);
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [source]);

  const point = (event) => {
    const touch = event.touches?.[0];
    return { x: touch?.clientX ?? event.clientX, y: touch?.clientY ?? event.clientY };
  };
  const start = (event) => { dragRef.current = point(event); };
  const move = (event) => {
    if (!dragRef.current) return;
    event.preventDefault();
    const next = point(event);
    rotationRef.current.y += (next.x - dragRef.current.x) * 0.01;
    rotationRef.current.x += (next.y - dragRef.current.y) * 0.01;
    dragRef.current = next;
  };

  return <canvas ref={canvasRef} className="h-[min(58vh,520px)] w-full touch-none rounded-xl"
    onMouseDown={start} onMouseMove={move} onMouseUp={() => { dragRef.current = null; }} onMouseLeave={() => { dragRef.current = null; }}
    onTouchStart={start} onTouchMove={move} onTouchEnd={() => { dragRef.current = null; }} />;
}

export default function FaceVisualizationsModal({ person, token, onClose }) {
  const [state, setState] = useState({ status: 'loading', artifacts: [] });
  const [selected, setSelected] = useState(null);
  const [content, setContent] = useState(null);
  const [error, setError] = useState('');
  const [queuing, setQueuing] = useState(false);

  const loadStatus = useCallback(async () => {
    try {
      const response = await axios.get(`${API_URL}/face-visualizations/${person.id}`, authConfig(token));
      setState(response.data);
      setError('');
      if (!selected && response.data?.artifacts?.length) {
        setSelected(response.data.artifacts.find((item) => item.key === 'three_d') || response.data.artifacts[0]);
      }
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not load face visuals.');
    }
  }, [person.id, selected, token]);

  useEffect(() => { loadStatus(); }, [loadStatus]);
  useEffect(() => {
    if (!['queued', 'processing'].includes(state.status)) return undefined;
    const timer = setInterval(loadStatus, 2500);
    return () => clearInterval(timer);
  }, [loadStatus, state.status]);

  useEffect(() => {
    let objectUrl;
    let cancelled = false;
    const load = async () => {
      if (!selected) return;
      setContent(null);
      try {
        if (selected.kind === 'image') {
          const response = await axios.get(`${API_URL}${selected.url}`, authConfig(token, 'blob'));
          objectUrl = URL.createObjectURL(response.data);
          if (!cancelled) setContent({ type: 'image', value: objectUrl });
        } else if (selected.key === 'object') {
          const response = await axios.get(`${API_URL}${selected.url}`, authConfig(token, 'text'));
          if (!cancelled) setContent({ type: 'object', value: response.data });
        } else {
          setContent({ type: 'download', value: `${API_URL}${selected.url}` });
        }
      } catch (_) {
        if (!cancelled) setError('This visual could not be loaded.');
      }
    };
    load();
    return () => { cancelled = true; if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [selected, token]);

  const generate = async () => {
    setQueuing(true); setError('');
    try {
      const response = await axios.post(`${API_URL}/face-visualizations/${person.id}/generate`, {}, authConfig(token));
      setState((previous) => ({ ...previous, status: response.data.status, artifacts: [] }));
      setSelected(null);
    } catch (requestError) {
      setError(requestError.response?.data?.error || 'Could not start visual generation.');
    } finally { setQueuing(false); }
  };

  return <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/65 p-3 sm:p-6" role="dialog" aria-modal="true">
    <div className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl bg-white shadow-2xl">
      <div className="flex items-center justify-between border-b px-4 py-3 sm:px-6">
        <div><h2 className="font-bold text-slate-900">Face visuals · {person.name}</h2><p className="text-xs text-slate-500">Private profile views generated in the background.</p></div>
        <button type="button" onClick={onClose} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100" aria-label="Close"><X size={20} /></button>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-auto p-4 sm:p-6">
        {error && <div className="rounded-xl bg-rose-50 p-3 text-sm text-rose-700">{error}</div>}
        {['loading', 'queued', 'processing'].includes(state.status) ? <div className="flex min-h-72 flex-col items-center justify-center gap-3 text-slate-500"><Loader2 className="animate-spin text-violet-600" size={30} /><div className="font-semibold">{state.status === 'loading' ? 'Loading visuals…' : 'Generating face visuals in the background…'}</div><p className="text-center text-xs">You can close this panel. Attendance processing continues independently.</p></div> : null}
        {['not_generated', 'failed'].includes(state.status) && <div className="flex min-h-72 flex-col items-center justify-center gap-4 text-center"><Box size={40} className="text-violet-500" /><div><h3 className="font-bold text-slate-800">{state.status === 'failed' ? 'Visuals need to be regenerated' : 'No face visuals generated yet'}</h3><p className="mt-1 text-sm text-slate-500">Creates dense, depth, pose, texture and movable 3D views.</p></div><button type="button" disabled={queuing} onClick={generate} className="inline-flex items-center gap-2 rounded-xl bg-violet-600 px-4 py-2 font-semibold text-white disabled:opacity-50">{queuing ? <Loader2 className="animate-spin" size={17} /> : <RefreshCw size={17} />}{state.status === 'failed' ? 'Retry generation' : 'Generate visuals'}</button></div>}
        {state.status === 'completed' && <><div className="flex gap-2 overflow-x-auto pb-1">{state.artifacts.map((item) => <button key={item.key} type="button" onClick={() => setSelected(item)} className={`whitespace-nowrap rounded-lg px-3 py-2 text-sm font-semibold ${selected?.key === item.key ? 'bg-violet-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'}`}>{item.label}</button>)}</div><div className="min-h-72 rounded-2xl border border-slate-200 bg-slate-50 p-2">{!content ? <div className="flex h-72 items-center justify-center"><Loader2 className="animate-spin text-violet-600" /></div> : content.type === 'image' ? <img src={content.value} alt={selected?.label || 'Face visual'} className="mx-auto max-h-[58vh] w-full rounded-xl object-contain" /> : content.type === 'object' ? <><ObjectPreview source={content.value} /><p className="pt-2 text-center text-xs text-slate-500">Drag to rotate the 3D points.</p></> : <div className="flex h-72 items-center justify-center text-sm text-slate-500">This 3D data file is available through the secured profile API.</div>}</div><div className="flex justify-end"><button type="button" disabled={queuing} onClick={generate} className="inline-flex items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-sm font-semibold text-slate-600 hover:bg-slate-50"><RefreshCw size={15} />Regenerate</button></div></>}
      </div>
    </div>
  </div>;
}
