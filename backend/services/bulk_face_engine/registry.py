"""Thread-safe in-memory ONNX model registry for SCRFD-34G and AdaFace IR101."""

import contextlib
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import onnxruntime as ort
from huggingface_hub import hf_hub_download

from .config import MODEL_CATALOG, WEIGHTS_DIR


class LoadedModel:
    def __init__(self, model_id: str, session: ort.InferenceSession, load_time_ms: float, path: Path):
        self.model_id = model_id
        self.session = session
        self.load_time_ms = load_time_ms
        self.path = path
        self.input_name = session.get_inputs()[0].name
        self.input_shape = session.get_inputs()[0].shape
        self.output_names = [o.name for o in session.get_outputs()]


class ModelRegistry:
    """Singleton-style registry keeping ONNXRuntime sessions loaded in memory."""

    def __init__(self) -> None:
        self._loaded: Dict[str, LoadedModel] = {}
        self._errors: Dict[str, str] = {}
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._active_inferences = 0

    def _weights_dir(self) -> Path:
        override = os.environ.get("BULK_FACE_WEIGHTS_DIR")
        return Path(override) if override else WEIGHTS_DIR

    def _resolve_weights_path(self, model_id: str, download: bool = True) -> Path:
        meta = MODEL_CATALOG[model_id]
        weights_dir = self._weights_dir()
        weights_dir.mkdir(parents=True, exist_ok=True)
        local_path = weights_dir / meta["filename"]
        if local_path.exists() and local_path.stat().st_size > 1024:
            return local_path

        hf_filename = meta.get("hf_filename")
        if hf_filename:
            cached_path = weights_dir / "_hf_cache" / hf_filename
            if cached_path.exists() and cached_path.stat().st_size > 1024:
                return cached_path

        hf_repo = meta.get("hf_repo")
        if download and hf_repo and hf_filename:
            downloaded = hf_hub_download(
                repo_id=hf_repo,
                filename=hf_filename,
                local_dir=str(weights_dir / "_hf_cache"),
            )
            return Path(downloaded)

        raise FileNotFoundError(
            f"Weights for '{model_id}' not found at {local_path}. "
            f"Please place '{meta['filename']}' in {weights_dir}."
        )

    def _session_options(self) -> ort.SessionOptions:
        opts = ort.SessionOptions()
        raw_threads = os.environ.get("ONNX_INTRA_OP_THREADS")
        try:
            if raw_threads is not None and str(raw_threads).strip() != "":
                threads = max(1, int(raw_threads))
            else:
                threads = min(4, max(1, int(os.cpu_count() or 1)))
            opts.intra_op_num_threads = threads
            opts.inter_op_num_threads = 1
        except (TypeError, ValueError):
            pass
        return opts

    def _chosen_providers(self) -> List[str]:
        force_cpu = os.environ.get("ONNX_FORCE_CPU", "0").strip().lower() in {"1", "true", "yes"}
        if force_cpu:
            return ["CPUExecutionProvider"]
        preferred = ["CUDAExecutionProvider", "DmlExecutionProvider", "CPUExecutionProvider"]
        available = ort.get_available_providers()
        return [p for p in preferred if p in available] or ["CPUExecutionProvider"]

    def load_model(self, model_id: str) -> Dict[str, Any]:
        if model_id not in MODEL_CATALOG:
            raise KeyError(f"Unknown model_id: {model_id}")

        with self._lock:
            if model_id in self._loaded:
                m = self._loaded[model_id]
                return {
                    "model_id": model_id,
                    "loaded": True,
                    "load_time_ms": round(m.load_time_ms, 2),
                    "path": str(m.path),
                }

            t0 = time.perf_counter()
            try:
                weights_path = self._resolve_weights_path(model_id, download=True)
                session = ort.InferenceSession(
                    str(weights_path),
                    sess_options=self._session_options(),
                    providers=self._chosen_providers(),
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self._loaded[model_id] = LoadedModel(model_id, session, elapsed_ms, weights_path)
                self._errors.pop(model_id, None)
                return {
                    "model_id": model_id,
                    "loaded": True,
                    "load_time_ms": round(elapsed_ms, 2),
                    "path": str(weights_path),
                }
            except Exception as exc:
                self._errors[model_id] = str(exc)
                raise

    def ensure_loaded(self, model_id: str) -> LoadedModel:
        with self._lock:
            loaded = self._loaded.get(model_id)
            if loaded is not None:
                return loaded
            self.load_model(model_id)
            loaded = self._loaded.get(model_id)
            if loaded is None:
                raise RuntimeError(f"Failed to load model '{model_id}'.")
            return loaded

    @contextlib.contextmanager
    def inference_session(self, model_id: str) -> Iterator[LoadedModel]:
        """Borrow a loaded model session while tracking active inference count.

        ``unload_model`` / ``unload_all`` wait briefly on this counter so background
        reconciliation cannot tear down sessions mid-``session.run``.
        """
        with self._cond:
            model = self.ensure_loaded(model_id)
            self._active_inferences += 1
        try:
            yield model
        finally:
            with self._cond:
                self._active_inferences = max(0, self._active_inferences - 1)
                if self._active_inferences == 0:
                    self._cond.notify_all()

    def _wait_for_idle_unlocked(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while self._active_inferences > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self._cond.wait(timeout=remaining)

    def unload_model(self, model_id: str) -> bool:
        with self._cond:
            self._wait_for_idle_unlocked()
            if model_id in self._loaded:
                del self._loaded[model_id]
                return True
            return False

    def unload_all(self) -> bool:
        with self._cond:
            self._wait_for_idle_unlocked()
            if not self._loaded:
                return False
            self._loaded.clear()
            return True

    def get(self, model_id: str) -> Optional[LoadedModel]:
        with self._lock:
            return self._loaded.get(model_id)

    def is_loaded(self, model_id: str) -> bool:
        with self._lock:
            return model_id in self._loaded

    def any_loaded(self) -> bool:
        with self._lock:
            return bool(self._loaded)

    def list_status(self) -> List[Dict[str, Any]]:
        with self._lock:
            result = []
            weights_dir = self._weights_dir()
            for model_id, meta in MODEL_CATALOG.items():
                loaded_obj = self._loaded.get(model_id)
                local_exists = (weights_dir / meta["filename"]).exists()
                hf_filename = meta.get("hf_filename")
                hf_cached = bool(hf_filename and (weights_dir / "_hf_cache" / hf_filename).exists())
                result.append(
                    {
                        **meta,
                        "loaded": loaded_obj is not None,
                        "load_time_ms": round(loaded_obj.load_time_ms, 2) if loaded_obj else None,
                        "weights_present_locally": local_exists or hf_cached,
                        "error": self._errors.get(model_id),
                    }
                )
            return result


registry = ModelRegistry()
