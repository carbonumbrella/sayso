# Telegram TinyASR (INT4 Zipformer, EN/RU/UK + tinylid auto language ID) ctypes wrapper for SaySo.
# Zero external dependencies beyond tinyasr.dll, NumPy, and silero_vad.onnx.
# Model files in model_dir:
#   en-ru-uk.tzf   INT4 quantized TinyASR model (~35 MB)
#   tinylid.bin    4-bit Whisper-tiny spoken language detector (~4 MB, optional for auto language mode)
import ctypes
import json
import os
import re
import numpy as np

TINYASR_FILES = ["en-ru-uk.tzf", "tinylid.bin"]
SAMPLE_RATE = 16000
TAIL_PAD_SAMPLES = int(0.4 * SAMPLE_RATE)  # flush internal VAD / end-of-turn


def _format_context(raw_text):
    """Split comma/newline-separated terms and join with ' | ' so TinyASR doesn't form bogus cross-term bigrams."""
    if not raw_text:
        return ""
    parts = [p.strip() for p in re.split(r"[,;\r\n]+", str(raw_text)) if p.strip()]
    return " | ".join(parts)


class TinyASRResult:
    """Matches the .texts attribute of openvino_genai.WhisperPipeline.generate()."""
    __slots__ = ("texts",)

    def __init__(self, text):
        self.texts = [text]


class TinyASRPipeline:
    """Drop-in replacement for ov_genai.WhisperPipeline in dictate.py (runs on CPU via tinyasr.dll)."""

    def __init__(self, model_dir, device="CPU", cache_dir=None, beam=4, context_score=1.5):
        self.model_dir = model_dir
        self.device = "CPU"
        self._beam = int(beam)
        self._context_score = float(context_score)
        self._models = None
        self._lid = None

        here = os.path.dirname(os.path.abspath(__file__))
        parent = os.path.dirname(os.path.abspath(model_dir))

        dll_path = None
        for cand in (os.path.join(here, "tinyasr.dll"), os.path.join(model_dir, "tinyasr.dll")):
            if os.path.isfile(cand):
                dll_path = cand
                break
        if dll_path is None:
            raise FileNotFoundError("tinyasr.dll not found")

        lib = ctypes.CDLL(dll_path)
        self._lib = lib

        c_void_p = ctypes.c_void_p
        c_char_p = ctypes.c_char_p
        c_size_t = ctypes.c_size_t
        c_uint32 = ctypes.c_uint32
        c_int32 = ctypes.c_int32
        c_float_p = ctypes.POINTER(ctypes.c_float)
        c_uint8_p = ctypes.c_void_p

        lib.tinyasr_version.argtypes = []
        lib.tinyasr_version.restype = c_uint32

        lib.tinyasr_load_file.argtypes = [c_char_p, c_char_p, c_char_p, c_size_t]
        lib.tinyasr_load_file.restype = c_void_p

        lib.tinyasr_free.argtypes = [c_void_p]
        lib.tinyasr_free.restype = None

        lib.tinyasr_set_threads.argtypes = [c_void_p, c_uint32]
        lib.tinyasr_set_threads.restype = None

        lib.tinyasr_file_new.argtypes = [c_void_p, c_char_p, c_uint32, c_char_p, c_size_t]
        lib.tinyasr_file_new.restype = c_void_p

        lib.tinyasr_file_set_context.argtypes = [c_void_p, c_char_p, c_char_p, c_char_p, ctypes.c_float]
        lib.tinyasr_file_set_context.restype = None

        lib.tinyasr_file_push.argtypes = [c_void_p, c_float_p, c_size_t]
        lib.tinyasr_file_push.restype = None

        lib.tinyasr_file_finish.argtypes = [c_void_p]
        lib.tinyasr_file_finish.restype = None

        lib.tinyasr_file_next.argtypes = [c_void_p]
        lib.tinyasr_file_next.restype = c_char_p

        lib.tinyasr_file_free.argtypes = [c_void_p]
        lib.tinyasr_file_free.restype = None

        lib.tinylid_load.argtypes = [c_uint8_p, c_size_t]
        lib.tinylid_load.restype = c_void_p

        lib.tinylid_free.argtypes = [c_void_p]
        lib.tinylid_free.restype = None

        lib.tinylid_set_vad.argtypes = [c_void_p, c_uint8_p, c_size_t]
        lib.tinylid_set_vad.restype = c_int32

        lib.tinylid_set_threads.argtypes = [c_void_p, c_uint32]
        lib.tinylid_set_threads.restype = None

        lib.tinylid_detect.argtypes = [c_void_p, c_float_p, c_size_t, c_char_p, c_char_p, c_size_t, c_float_p]
        lib.tinylid_detect.restype = c_int32

        asr_path = os.path.join(model_dir, "en-ru-uk.tzf")
        if not os.path.isfile(asr_path):
            raise FileNotFoundError(f"TinyASR model file not found: {asr_path}")

        vad_path = None
        for cand in (os.path.join(here, "silero_vad.onnx"), os.path.join(parent, "silero_vad.onnx")):
            if os.path.isfile(cand):
                vad_path = cand
                break
        if vad_path is None:
            raise FileNotFoundError("silero_vad.onnx not found")

        err = ctypes.create_string_buffer(512)
        self._models = lib.tinyasr_load_file(
            asr_path.encode("utf-8"),
            vad_path.encode("utf-8"),
            err,
            len(err),
        )
        if not self._models:
            msg = err.value.decode("utf-8", "replace") or "tinyasr_load_file failed"
            raise RuntimeError(msg)

        threads = min(4, max(2, (os.cpu_count() or 4) // 2))
        lib.tinyasr_set_threads(self._models, threads)

        self._vad_path = vad_path
        self._lid_path = os.path.join(model_dir, "tinylid.bin")
        self._lid_checked = False

    def _ensure_lid(self):
        """Lazy-load tinylid.bin only when language='auto' is actually requested (~10 MB RAM saved on fixed language)."""
        if self._lid_checked:
            return self._lid
        self._lid_checked = True
        if os.path.isfile(self._lid_path):
            with open(self._lid_path, "rb") as f:
                lid_bytes = f.read()
            lid = self._lib.tinylid_load(lid_bytes, len(lid_bytes))
            if lid:
                try:
                    with open(self._vad_path, "rb") as f:
                        vad_bytes = f.read()
                    self._lib.tinylid_set_vad(lid, vad_bytes, len(vad_bytes))
                except OSError:
                    pass
                self._lib.tinylid_set_threads(lid, 2)
                self._lid = lid
        return self._lid

    def _resolve_lang(self, arr, language):
        raw = (language or "").strip()
        if raw.startswith("<|") and raw.endswith("|>"):
            raw = raw[2:-2].strip()
        low = raw.lower()
        if low in ("ru", "en", "uk"):
            return low
        lid = self._ensure_lid()
        if lid and arr.size > 0:
            lang_buf = ctypes.create_string_buffer(32)
            prob = ctypes.c_float(0.0)
            rc = self._lib.tinylid_detect(
                lid,
                arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
                arr.size,
                b"ru,en",
                lang_buf,
                len(lang_buf),
                ctypes.byref(prob),
            )
            if rc == 1:
                detected = lang_buf.value.decode("utf-8", "replace").strip().lower()
                if detected in ("ru", "en", "uk"):
                    return detected
        return "ru"

    def generate(self, audio, language=None, task=None, return_timestamps=False, context=None):
        """WhisperPipeline-compatible API: accepts 1D float32 array or Python list at 16 kHz."""
        arr = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return TinyASRResult("")
        arr = np.pad(arr, (0, TAIL_PAD_SAMPLES), mode="constant")
        lang = self._resolve_lang(arr, language)

        if context is None:
            try:
                import voice_settings
                raw_ctx = voice_settings.get("stt_context") or ""
            except Exception:
                raw_ctx = ""
        else:
            raw_ctx = context
        ctx = _format_context(raw_ctx)

        err = ctypes.create_string_buffer(512)
        f = self._lib.tinyasr_file_new(
            self._models,
            lang.encode("utf-8"),
            self._beam,
            err,
            len(err),
        )
        if not f:
            msg = err.value.decode("utf-8", "replace") or "tinyasr_file_new failed"
            raise RuntimeError(msg)

        out = []
        try:
            if ctx:
                self._lib.tinyasr_file_set_context(f, ctx.encode("utf-8"), None, None, ctypes.c_float(self._context_score))
            self._lib.tinyasr_file_push(f, arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), arr.size)
            self._lib.tinyasr_file_finish(f)
            while True:
                ptr = self._lib.tinyasr_file_next(f)
                if not ptr:
                    break
                items = json.loads(ptr.decode("utf-8", "replace"))
                for w in items:
                    text = w.get("text", "")
                    if not text:
                        continue
                    if out and not w.get("join"):
                        out.append(" ")
                    out.append(text)
        finally:
            self._lib.tinyasr_file_free(f)

        return TinyASRResult("".join(out).strip())

    def __del__(self):
        lib = getattr(self, "_lib", None)
        if lib is None:
            return
        lid = getattr(self, "_lid", None)
        if lid:
            try:
                lib.tinylid_free(lid)
            except Exception:
                pass
            self._lid = None
        models = getattr(self, "_models", None)
        if models:
            try:
                lib.tinyasr_free(models)
            except Exception:
                pass
            self._models = None
