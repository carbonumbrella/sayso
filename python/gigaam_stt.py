# GigaAM-v4 (e2e RNN-T, punctuation + capitalization, RU/EN) OpenVINO inference for SaySo.
# Pure OpenVINO + NumPy: zero torch, zero onnxruntime, zero sentencepiece dependencies.
# Model files in model_dir:
#   encoder_static.xml / .bin   OpenVINO IR of Zapformer encoder + e2e/raw joint.enc projections ([1, 64, 3000])
#   e2e_decoder.npz             e2e RNN-T prediction network (embed + 1-layer LSTM) + joint pred/out weights
#   frontend.npz                exact torchaudio HTK mel filterbank [161, 64] + Hann window [320]
#   e2e_vocab.json              SentencePiece pieces (1024 entries; blank_id = 1024)
import json
import os
import numpy as np
import openvino as ov

GIGAAM_FILES = [
    "encoder_static.xml",
    "encoder_static.bin",
    "e2e_decoder.npz",
    "frontend.npz",
    "e2e_vocab.json",
]

SAMPLE_RATE = 16000
N_FFT = 320
HOP_LENGTH = 160
N_MELS = 64
STATIC_FRAMES = 3000  # 30.0 seconds of audio at 100 mel frames/sec
CHUNK_SAMPLES = (STATIC_FRAMES - 1) * HOP_LENGTH + N_FFT  # exact samples that yield STATIC_FRAMES


def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -40.0, 40.0)))


class GigaAMResult:
    """Matches the .texts attribute of openvino_genai.WhisperPipeline.generate()."""
    __slots__ = ("texts",)

    def __init__(self, text):
        self.texts = [text]


class GigaAMPipeline:
    """Drop-in replacement for ov_genai.WhisperPipeline in dictate.py."""

    def __init__(self, model_dir, device="NPU", cache_dir=None, head_index=0):
        self.model_dir = model_dir
        self.device = device
        self.head_index = head_index  # 0 = e2e (punctuation & capitalization), 1 = raw

        fe = np.load(os.path.join(model_dir, "frontend.npz"))
        self._mel_fb = np.ascontiguousarray(fe["mel_fb"], dtype=np.float32)
        self._window = np.ascontiguousarray(fe["window"], dtype=np.float32)

        dw = np.load(os.path.join(model_dir, "e2e_decoder.npz"))
        self._embed = np.ascontiguousarray(dw["embed_weight"], dtype=np.float32)
        self._w_ih_t = np.ascontiguousarray(dw["lstm_weight_ih"].T, dtype=np.float32)
        self._w_hh_t = np.ascontiguousarray(dw["lstm_weight_hh"].T, dtype=np.float32)
        self._b_lstm = np.ascontiguousarray(dw["lstm_bias_ih"] + dw["lstm_bias_hh"], dtype=np.float32)
        self._w_pred_t = np.ascontiguousarray(dw["joint_pred_weight"].T, dtype=np.float32)
        self._b_pred = np.ascontiguousarray(dw["joint_pred_bias"], dtype=np.float32)
        self._w_out_t = np.ascontiguousarray(dw["joint_out_weight"].T, dtype=np.float32)
        self._b_out = np.ascontiguousarray(dw["joint_out_bias"], dtype=np.float32)
        self._hidden_size = self._b_lstm.shape[0] // 4

        with open(os.path.join(model_dir, "e2e_vocab.json"), encoding="utf-8") as f:
            self._vocab = json.load(f)
        self._blank_id = len(self._vocab)

        # Precompute initial blank LSTM state & joint pred (constant for every utterance)
        h0 = np.zeros(self._hidden_size, dtype=np.float32)
        c0 = np.zeros(self._hidden_size, dtype=np.float32)
        self._init_h, self._init_c = self._lstm_step(np.zeros(self._hidden_size, dtype=np.float32), h0, c0)
        self._init_pred = self._init_h @ self._w_pred_t + self._b_pred

        core = ov.Core()
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
            try:
                core.set_property({"CACHE_DIR": cache_dir})
            except Exception:
                pass
        if device.upper().startswith("NPU"):
            npu_props = {
                "PERFORMANCE_HINT": "LATENCY",
                "MODEL_PRIORITY": "HIGH",
                "NPU_TURBO": "YES",
                "NPU_QDQ_OPTIMIZATION_AGGRESSIVE": "YES",
                "COMPILATION_NUM_THREADS": 8,
            }
            if cache_dir:
                npu_props["CACHE_DIR"] = cache_dir
            for k, v in npu_props.items():
                try:
                    core.set_property("NPU", {k: v})
                except Exception:
                    pass

        enc_xml = os.path.join(model_dir, "encoder_static.xml")
        self._compiled = core.compile_model(enc_xml, device)
        self._req = self._compiled.create_infer_request()
        self._out_len = self._compiled.output(0)
        self._out_heads = self._compiled.output(1)
        self._inp_buf = np.zeros((1, N_MELS, STATIC_FRAMES), dtype=np.float32)

    def _mel_features(self, audio):
        if len(audio) < N_FFT:
            audio = np.pad(audio, (0, N_FFT - len(audio)))
        n_frames = (len(audio) - N_FFT) // HOP_LENGTH + 1
        strides = (audio.strides[0] * HOP_LENGTH, audio.strides[0])
        frames = np.lib.stride_tricks.as_strided(audio, shape=(n_frames, N_FFT), strides=strides)
        spec = np.fft.rfft(frames * self._window, n=N_FFT, axis=-1)
        power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
        mel = power @ self._mel_fb
        np.clip(mel, 1e-9, 1e9, out=mel)
        np.log(mel, out=mel)
        return mel.T  # [64, n_frames]

    def _lstm_step(self, x, h, c):
        gates = x @ self._w_ih_t + h @ self._w_hh_t + self._b_lstm
        H = self._hidden_size
        i = _sigmoid(gates[:H])
        f = _sigmoid(gates[H : 2 * H])
        g = np.tanh(gates[2 * H : 3 * H])
        o = _sigmoid(gates[3 * H :])
        c_new = f * c + i * g
        h_new = o * np.tanh(c_new)
        return h_new, c_new

    def _decode_chunk(self, enc_proj, enc_len, max_symbols=10, window=16):
        T = min(int(enc_len), enc_proj.shape[0])
        if T <= 0:
            return ""
        h = self._init_h
        c = self._init_c
        pred = self._init_pred
        tokens = []
        blank = self._blank_id
        w_out_t = self._w_out_t
        b_out = self._b_out
        t = 0
        emitted = 0

        while t < T:
            # Vectorized blank-skipping across up to `window` frames while `pred` is unchanged
            end = min(t + window, T)
            j = np.maximum(enc_proj[t:end] + pred, 0.0)
            logits = j @ w_out_t + b_out
            preds = np.argmax(logits, axis=-1)

            non_blank = np.flatnonzero(preds != blank)
            if non_blank.size == 0:
                t = end
                emitted = 0
                continue

            step = int(non_blank[0])
            if step > 0:
                t += step
                emitted = 0

            k = int(preds[step])
            tokens.append(k)
            h, c = self._lstm_step(self._embed[k], h, c)
            pred = h @ self._w_pred_t + self._b_pred
            emitted += 1
            if emitted >= max_symbols:
                t += 1
                emitted = 0

        return "".join(self._vocab[k] for k in tokens).replace("\u2581", " ").strip()

    def _transcribe_chunk(self, audio):
        mel = self._mel_features(audio)
        L = min(mel.shape[1], STATIC_FRAMES)
        self._inp_buf.fill(0.0)
        self._inp_buf[0, :, :L] = mel[:, :L]
        res = self._req.infer({"audio_signal": self._inp_buf, "length": np.array([L], dtype=np.int64)})
        enc_len = int(res[self._out_len][0])
        head_out = np.ascontiguousarray(res[self._out_heads][self.head_index, 0], dtype=np.float32)
        return self._decode_chunk(head_out, enc_len)

    def generate(self, audio, language=None, task=None, return_timestamps=False):
        """WhisperPipeline-compatible API: accepts 1D float32 array or Python list at 16 kHz."""
        arr = np.asarray(audio, dtype=np.float32)
        if arr.size == 0:
            return GigaAMResult("")
        if arr.size <= CHUNK_SAMPLES:
            return GigaAMResult(self._transcribe_chunk(arr))
        # Long audio (> 30 s): split into 30 s chunks
        parts = []
        for start in range(0, arr.size, CHUNK_SAMPLES):
            chunk = arr[start : start + CHUNK_SAMPLES]
            if chunk.size < SAMPLE_RATE // 10:  # skip tiny <0.1s tail
                break
            text = self._transcribe_chunk(chunk)
            if text:
                parts.append(text)
        return GigaAMResult(" ".join(parts))
