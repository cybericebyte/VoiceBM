#!/usr/bin/env python3
"""
Standalone embedding CLI — debugging aid only.

Usage: sherpa_embed.py --model <onnx> --wav <in.wav> --out <out.txt>

NOTE: nothing in the VoiceBM service path calls this any more. It used to be
invoked as a subprocess for every utterance, which paid Python startup plus a
full ONNX session build (~1s) to do ~10ms of inference. Services now embed
in-process via voicebm_models.

Kept because "embed this one file and show me the vector" is a genuinely useful
thing to be able to do when a match looks wrong. The output is L2-normalized,
matching what the services store.
"""

import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.environ.get("VOICEBM_BASE", "/home/user/voicebm"))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", help="override models.speaker_model for this run")
    ap.add_argument("--wav", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--trim-lead-ms", type=int, default=0)
    args = ap.parse_args()

    # Set before importing voicebm_models so the singleton builds with it.
    if args.model:
        os.environ["VOICEBM_SPEAKER_MODEL"] = args.model

    import voicebm_models

    emb = voicebm_models.embed_wav(args.wav, trim_lead_ms=args.trim_lead_ms)
    if emb is None:
        print(f"error: could not embed {args.wav}", file=sys.stderr)
        return 1

    np.savetxt(args.out, emb)
    print(f"{args.wav} -> {args.out}  dim={len(emb)} norm={np.linalg.norm(emb):.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
