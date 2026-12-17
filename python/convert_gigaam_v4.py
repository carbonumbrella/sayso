"""Convert Sber ai-sage/GigaAM-v4 (rnnt, dual-head with e2e punctuation) to OpenVINO IR for Intel NPU/GPU/CPU.

Requires a conversion environment with:
  torch, torchaudio, transformers<5, onnx, onnxscript, hydra-core, omegaconf, sentencepiece, soundfile, openvino

Usage:
  python convert_gigaam_v4.py [--out <dir>] [--static-frames 3000] [--compile-npu]
"""
import argparse
import json
import os
import tempfile
import time

import numpy as np
import openvino as ov
import torch
from transformers import AutoModel


def main():
    ap = argparse.ArgumentParser(description="Convert ai-sage/GigaAM-v4 (rnnt) to SaySo OpenVINO IR")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "gigaam-v4-rnnt-ov"),
                    help="Output directory for OpenVINO IR + decoder weights + vocab")
    ap.add_argument("--static-frames", type=int, default=3000,
                    help="Fixed mel frames for NPU static shape (3000 = 30.0 s)")
    ap.add_argument("--compile-npu", action="store_true",
                    help="Pre-compile the exported model for Intel NPU into npu_cache")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

    print("1/4 Loading ai-sage/GigaAM-v4 (revision='rnnt') ...", flush=True)
    t0 = time.time()
    model = AutoModel.from_pretrained("ai-sage/GigaAM-v4", revision="rnnt", trust_remote_code=True).eval()
    print(f"    Loaded in {time.time() - t0:.1f}s", flush=True)

    print("2/4 Extracting e2e RNN-T decoder weights, mel filterbank, and vocab ...", flush=True)
    e2e = model.model.heads["e2e"]
    np.savez(
        os.path.join(args.out, "e2e_decoder.npz"),
        embed_weight=e2e.decoder.embed.weight.detach().cpu().numpy().astype(np.float32),
        lstm_weight_ih=e2e.decoder.lstm.weight_ih_l0.detach().cpu().numpy().astype(np.float32),
        lstm_weight_hh=e2e.decoder.lstm.weight_hh_l0.detach().cpu().numpy().astype(np.float32),
        lstm_bias_ih=e2e.decoder.lstm.bias_ih_l0.detach().cpu().numpy().astype(np.float32),
        lstm_bias_hh=e2e.decoder.lstm.bias_hh_l0.detach().cpu().numpy().astype(np.float32),
        joint_pred_weight=e2e.joint.pred.weight.detach().cpu().numpy().astype(np.float32),
        joint_pred_bias=e2e.joint.pred.bias.detach().cpu().numpy().astype(np.float32),
        joint_out_weight=e2e.joint.joint_net[1].weight.detach().cpu().numpy().astype(np.float32),
        joint_out_bias=e2e.joint.joint_net[1].bias.detach().cpu().numpy().astype(np.float32),
    )
    fe = model.model.preprocessor.featurizer[0]
    np.savez(
        os.path.join(args.out, "frontend.npz"),
        mel_fb=fe.mel_scale.fb.detach().cpu().numpy().astype(np.float32),
        window=fe.spectrogram.window.detach().cpu().numpy().astype(np.float32),
    )
    sp = model.model.decodings["e2e"].tokenizer.model
    vocab = [sp.id_to_piece(i) for i in range(sp.get_piece_size())]
    with open(os.path.join(args.out, "e2e_vocab.json"), "w", encoding="utf-8") as f:
        json.dump(vocab, f, ensure_ascii=False)

    print("3/4 Exporting encoder + joint.enc to ONNX -> OpenVINO FP16 IR ...", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        # Export only the DualASRExport encoder (avoids torch.jit.trace in _export_advance on PyTorch 2.16+)
        mod = sys.modules[model.__class__.__module__]
        dual_export = mod.DualASRExport(model.model).float().eval()
        example = model.model.encoder.input_example(batch_size=2, seqlen=96)
        mod.onnx_converter(
            "rnnt_encoder",
            dual_export,
            tmp,
            example,
            model.model.encoder.input_names(),
            dual_export.output_names,
            dual_export.dynamic_axes(),
            export_dtype=None,
        )
        onnx_path = os.path.join(tmp, "rnnt_encoder.onnx")
        del model, dual_export

        t0 = time.time()
        ov_model = ov.convert_model(
            onnx_path,
            input=[
                ("audio_signal", [1, 64, args.static_frames], ov.Type.f32),
                ("length", [1], ov.Type.i64),
            ],
        )
        enc_xml = os.path.join(args.out, "encoder_static.xml")
        ov.save_model(ov_model, enc_xml, compress_to_fp16=True)
        print(f"    Saved {enc_xml} in {time.time() - t0:.1f}s ({os.path.getsize(enc_xml.replace('.xml', '.bin'))/1e6:.1f} MB)", flush=True)

    if args.compile_npu:
        print("4/4 Pre-compiling for Intel NPU ...", flush=True)
        cache_dir = os.path.join(os.path.dirname(args.out), "npu_cache", os.path.basename(args.out))
        import gigaam_stt
        t0 = time.time()
        gigaam_stt.GigaAMPipeline(args.out, "NPU", cache_dir=cache_dir)
        print(f"    NPU compiled & cached in {time.time() - t0:.1f}s -> {cache_dir}", flush=True)
    else:
        print("4/4 Done! Copy the output folder next to dictate.py.", flush=True)


if __name__ == "__main__":
    import sys
    main()
