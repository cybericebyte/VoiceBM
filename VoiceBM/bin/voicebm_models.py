#!/usr/bin/env python3
"""
VoiceBM resident model layer.

ONE process-wide instance of every ONNX model, loaded lazily on first use and
never torn down. Import this and call embed_wav()/embed_samples(); do NOT shell
out to a worker script.

Why this module exists
----------------------
VoiceBM used to embed by spawning `embed_stt.sh` -> `sherpa_embed.py` for every
single utterance. That paid Python startup + `import sherpa_onnx` + ONNX session
construction (~0.8-1.5s) to do ~10ms of work, twice per utterance (biopsy and
full audio). Everything here is the same computation with the setup cost paid
once at import.

Thread safety
-------------
sherpa-onnx extractor/VAD objects are not safe to drive from several threads at
once, so each singleton carries its own lock. The locks are held only for the
inference call itself, which is short. Model *construction* is guarded by a
separate lock so two threads racing on first use build one model, not two.

Model selection
---------------
config.json -> models:
  speaker_model     path to the speaker embedding .onnx
  speaker_provider  "cpu" | "cuda"   (default cpu)
  speaker_threads   int              (default 4)
  vad_model         path to silero_vad.onnx
  vad_provider      "cpu" | "cuda"   (default cpu)

See MODEL_NOTES at the bottom for which speaker model to pick.
"""

import json
import os
import threading
import wave

import numpy as np

from voicebm_config import get_models_config, resolve_path

# ── module state ────────────────────────────────────────────────────────────
_BUILD_LOCK = threading.Lock()

_extractor = None
_extractor_lock = threading.Lock()
_extractor_dim = None

_vad = None
_vad_lock = threading.Lock()


class ModelUnavailable(RuntimeError):
    """Raised when a model file is missing or the ONNX session won't build."""


# ── speaker embedding ───────────────────────────────────────────────────────

def _build_extractor():
    """Construct the speaker embedding extractor. Caller holds _BUILD_LOCK."""
    import sherpa_onnx

    cfg = get_models_config()
    model = resolve_path(cfg.get("speaker_model"))
    provider = cfg.get("speaker_provider", "cpu")
    threads = int(cfg.get("speaker_threads", 4))

    if not model or not os.path.exists(model):
        raise ModelUnavailable(
            f"speaker model not found: {model!r} "
            f"(set models.speaker_model in config.json)"
        )

    ec = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=model,
        num_threads=threads,
        provider=provider,
        debug=False,
    )
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(ec)
    print(f"[models] speaker embedder ready: {os.path.basename(model)} "
          f"provider={provider} threads={threads} dim={extractor.dim}")
    return extractor


def get_extractor():
    """The process-wide speaker embedding extractor (built on first call)."""
    global _extractor, _extractor_dim
    if _extractor is None:
        with _BUILD_LOCK:
            if _extractor is None:
                _extractor = _build_extractor()
                _extractor_dim = _extractor.dim
    return _extractor


def embedding_dim():
    get_extractor()
    return _extractor_dim


def normalize_volume(samples, target_dbfs=-30.0):
    """Bring a waveform to a target RMS level before it is embedded.

    This matters far more than it looks. The speaker embedding is NOT amplitude
    invariant — the same voice recorded quietly lands somewhere else in the
    embedding space. Measured against a real 10-sample gallery, scoring
    held-out clips of the SAME speaker at reduced level:

        attenuation     as-is     normalized
          0 dB          0.834       0.869
        -12 dB          0.699       0.869
        -20 dB          0.519       0.869
        -30 dB          0.343       0.869

    Un-normalized, a speaker who moves further from the microphone or simply
    talks quietly slides below the matching threshold and is refused as a
    stranger. Normalized, level stops mattering at all.

    Applied to every embedding — enrollment and matching alike. Applying it to
    only one side would be worse than applying it to neither.
    """
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    if rms <= 1e-9 or not np.isfinite(rms):
        return samples
    gain = 10.0 ** ((target_dbfs - 20.0 * np.log10(rms)) / 20.0)
    # Clip rather than rescale on overshoot: a hot clip is already near full
    # scale, and pulling the whole waveform down to avoid a few samples
    # clipping would reintroduce the level dependence this exists to remove.
    return np.clip(samples * gain, -1.0, 1.0).astype(np.float32)


def embed_samples(samples, sample_rate=16000):
    """Embed a float32 mono waveform in [-1, 1]. Returns an L2-normalized
    float32 vector, or None if the clip is too short to embed.

    Normalization happens HERE so every consumer — gallery centroids, live
    matching, stored .txt files — is working in the same unit-norm space.
    Cosine similarity between two of these is just a dot product.
    """
    if samples is None or len(samples) < 400:  # <25ms @16k: nothing to embed
        return None

    samples = np.ascontiguousarray(samples, dtype=np.float32)

    cfg = get_models_config()
    if cfg.get("normalize_audio", True):
        samples = normalize_volume(samples, float(cfg.get("target_dbfs", -30.0)))

    extractor = get_extractor()
    with _extractor_lock:
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate, samples)
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        emb = extractor.compute(stream)

    vec = np.asarray(emb, dtype=np.float32)
    norm = float(np.linalg.norm(vec))
    if norm == 0.0 or not np.isfinite(norm):
        return None
    return vec / norm


# ── embedding recipe ────────────────────────────────────────────────────────
# A gallery embedding and a live probe MUST be produced the same way. The
# dimension check in the analyzer catches a change of speaker MODEL, because
# that changes the vector length -- but a change of PREPROCESSING (level
# normalization, its target level) keeps the dimensions identical and degrades
# matching silently, which is far harder to notice and diagnose.
#
# So the recipe that produced a gallery is written next to it, and the analyzer
# compares it against the live one on load. Cheap, and it turns a mystery
# ("recognition got worse after the upgrade") into a printed instruction.

RECIPE_FILE = ".embedding_recipe.json"


def embedding_recipe():
    """How embed_samples() is currently preparing audio."""
    cfg = get_models_config()
    return {
        "speaker_model": os.path.basename(str(cfg.get("speaker_model") or "")),
        "normalize_audio": bool(cfg.get("normalize_audio", True)),
        "target_dbfs": float(cfg.get("target_dbfs", -30.0)),
    }


def stamp_embedding_recipe(gallery_dir):
    """Record the current recipe alongside a gallery. Best effort.

    Called by everything that writes an embedding into the gallery. Failing to
    stamp must never fail an enrollment, so every error is swallowed -- an
    unstamped gallery is merely unverifiable, which is where every install
    predating this function starts anyway.
    """
    try:
        path = os.path.join(str(gallery_dir), RECIPE_FILE)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(embedding_recipe(), f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except Exception:
        pass


def check_embedding_recipe(gallery_dir):
    """(status, stored, current) for a gallery.

    status is "ok", "mismatch", or "unstamped" -- the last meaning the gallery
    was built before recipes were recorded, so nothing can be concluded either
    way.
    """
    current = embedding_recipe()
    try:
        with open(os.path.join(str(gallery_dir), RECIPE_FILE), "r") as f:
            stored = json.load(f)
    except Exception:
        return "unstamped", None, current
    if all(stored.get(k) == v for k, v in current.items()):
        return "ok", stored, current
    return "mismatch", stored, current


def load_wav_f32(path):
    """Read a WAV into (sample_rate, float32 mono samples in [-1, 1])."""
    with wave.open(str(path), "rb") as w:
        channels = w.getnchannels()
        rate = w.getframerate()
        width = w.getsampwidth()
        raw = w.readframes(w.getnframes())

    if width == 2:
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        pcm = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif width == 1:
        pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise RuntimeError(f"unsupported sample width: {width} bytes")

    if channels > 1:
        pcm = pcm.reshape(-1, channels).mean(axis=1)

    return rate, pcm


def embed_wav(path, trim_lead_ms=0):
    """Embed a WAV file. Returns an L2-normalized vector, or None.

    trim_lead_ms strips that many milliseconds off the FRONT of the audio
    before embedding (used to drop the wake-word chime on the active path).
    The file on disk is never modified — the trim is a slice in memory, which
    also replaces the old write-a-temp-WAV-then-embed-it dance.
    """
    rate, pcm = load_wav_f32(path)

    if trim_lead_ms > 0:
        skip = int(rate * (trim_lead_ms / 1000.0))
        if skip >= len(pcm):
            # Trimming would leave nothing. Better to embed the whole clip than
            # to embed silence.
            print(f"  [trim] {trim_lead_ms}ms >= clip length — not trimming")
        else:
            pcm = pcm[skip:]

    return embed_samples(pcm, rate)


# ── voice activity detection ────────────────────────────────────────────────

def _build_vad(sample_rate=16000, max_speech_duration=20.0):
    """Construct the sherpa-onnx Silero VAD. Caller holds _BUILD_LOCK.

    This replaces the old torch.hub Silero load, which dragged ~2GB of torch in
    purely to run a 2MB ONNX graph we already had an ONNX runtime for.
    """
    import sherpa_onnx

    cfg = get_models_config()
    model = resolve_path(cfg.get("vad_model"))
    provider = cfg.get("vad_provider", "cpu")

    if not model or not os.path.exists(model):
        raise ModelUnavailable(
            f"VAD model not found: {model!r} (set models.vad_model in config.json)"
        )

    vc = sherpa_onnx.VadModelConfig()
    vc.silero_vad.model = model
    vc.silero_vad.threshold = float(cfg.get("vad_threshold", 0.5))
    vc.silero_vad.min_silence_duration = float(cfg.get("vad_min_silence_s", 0.35))
    vc.silero_vad.min_speech_duration = float(cfg.get("vad_min_speech_s", 0.25))
    vc.silero_vad.max_speech_duration = float(max_speech_duration)
    vc.sample_rate = sample_rate
    vc.provider = provider
    vc.num_threads = 1

    vad = sherpa_onnx.VoiceActivityDetector(vc, buffer_size_in_seconds=60)
    print(f"[models] VAD ready: {os.path.basename(model)} provider={provider}")
    return vad


def get_vad():
    """Shared VAD for one-shot file checks. Stateful — hold _vad_lock and
    reset() around use. Streaming callers should build their own via
    new_vad() rather than share this one."""
    global _vad
    if _vad is None:
        with _BUILD_LOCK:
            if _vad is None:
                _vad = _build_vad()
    return _vad


def new_vad(sample_rate=16000, max_speech_duration=20.0):
    """A fresh, independent VAD instance for a streaming consumer."""
    with _BUILD_LOCK:
        return _build_vad(sample_rate, max_speech_duration)


_vad_threshold = None


def set_vad_threshold(threshold):
    """Retune the shared VAD's speech threshold at runtime.

    sherpa-onnx fixes the threshold at construction, so changing it means
    building a new detector. That is cheap (a ~2MB graph) and only happens when
    someone actually moves the Home Assistant slider — which is what keeps that
    slider live rather than requiring a service restart.
    """
    global _vad, _vad_threshold
    threshold = float(threshold)
    if _vad is not None and _vad_threshold == threshold:
        return
    with _BUILD_LOCK:
        if _vad is not None and _vad_threshold == threshold:
            return
        os.environ["VOICEBM_VAD_THRESHOLD_OVERRIDE"] = str(threshold)
        _vad = _build_vad_with_threshold(threshold)
        _vad_threshold = threshold


def _build_vad_with_threshold(threshold):
    import sherpa_onnx

    cfg = get_models_config()
    model = resolve_path(cfg.get("vad_model"))
    if not model or not os.path.exists(model):
        raise ModelUnavailable(f"VAD model not found: {model!r}")

    vc = sherpa_onnx.VadModelConfig()
    vc.silero_vad.model = model
    vc.silero_vad.threshold = threshold
    vc.silero_vad.min_silence_duration = float(cfg.get("vad_min_silence_s", 0.35))
    vc.silero_vad.min_speech_duration = float(cfg.get("vad_min_speech_s", 0.25))
    vc.silero_vad.max_speech_duration = 20.0
    vc.sample_rate = 16000
    vc.provider = cfg.get("vad_provider", "cpu")
    vc.num_threads = 1
    return sherpa_onnx.VoiceActivityDetector(vc, buffer_size_in_seconds=60)


def speech_stats(samples, sample_rate=16000):
    """Measure speech content of a clip.

    Returns (speech_seconds, total_seconds). Used by the passive filter to
    decide whether a recording is worth embedding.
    """
    total = len(samples) / float(sample_rate)
    if total <= 0:
        return 0.0, 0.0

    vad = get_vad()
    speech = 0.0
    with _vad_lock:
        vad.reset()
        vad.accept_waveform(np.ascontiguousarray(samples, dtype=np.float32))
        vad.flush()
        while not vad.empty():
            speech += len(vad.front.samples) / float(sample_rate)
            vad.pop()
    return speech, total


# ── model guidance ──────────────────────────────────────────────────────────

MODEL_NOTES = """
Speaker embedding models (sherpa-onnx zoo, all ONNX, all drop-in here):

  wespeaker_en_voxceleb_resnet293_LM.onnx   114MB  best English accuracy
  wespeaker_en_voxceleb_resnet221_LM.onnx    95MB
  wespeaker_en_voxceleb_resnet152_LM.onnx    79MB
  wespeaker_en_voxceleb_resnet34_LM.onnx     27MB  best accuracy/size tradeoff
  wespeaker_en_voxceleb_CAM++_LM.onnx        29MB
  3dspeaker_speech_eres2netv2_sv_zh-cn...    71MB  strongest for Mandarin
  nemo_en_titanet_small.onnx                 40MB  <- VoiceBM's old default

TitaNet-small is the weakest of these. On a Ryzen 5700 with the model resident,
resnet293_LM costs roughly 60-90ms per utterance and resnet34_LM roughly 15ms —
both are far below the ~1.5s the old subprocess-per-embed was spending, so the
accuracy upgrade is free in wall-clock terms. Default is resnet34_LM; switch to
resnet293_LM via models.speaker_model if you want maximum separation and can
spend the extra CPU (or set speaker_provider=cuda).

Download: https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models
"""

if __name__ == "__main__":
    import sys
    print(MODEL_NOTES)
    if len(sys.argv) > 1:
        import time
        v = embed_wav(sys.argv[1])
        t0 = time.time()
        for _ in range(10):
            v = embed_wav(sys.argv[1])
        print(f"dim={len(v)} norm={np.linalg.norm(v):.6f} "
              f"mean={((time.time() - t0) / 10) * 1000:.1f}ms/embed")
