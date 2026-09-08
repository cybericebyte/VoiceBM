#!/usr/bin/env python3
"""
VoiceBM passive node agent — RTSP -> VAD -> embedding, in one resident process.

Usage: node_agent.py <node_id>

Replaces the old three-stage pipeline:

    rec_node.sh    ffmpeg, fixed 6-second segments to disk
    vad_filter.py  poll dirs every 2s, torch.hub Silero, delete non-speech
    embed_node.sh  poll dirs every 2s, spawn a fresh Python + ONNX session per file

That design had three problems this one fixes:

1. Fixed 6s segmentation cut utterances at arbitrary points. Half the passive
   embeddings were partial words with truncated context, which is exactly the
   input a speaker embedder is worst at. Segments here are bounded by actual
   speech: VAD decides where they start and end.

2. It wrote every 6 seconds of silence to disk, then read it back, then deleted
   it. An empty room produced 600 files an hour, all discarded. Audio here is
   only written once VAD says it contains speech.

3. It paid a full process + ONNX session build (~1s) per embedding, and it
   pulled ~2GB of torch in to run a 2MB VAD graph. Both models are resident and
   both are ONNX.

ffmpeg still does the RTSP work — it is the right tool for that — but it now
streams raw PCM to stdout instead of writing segment files.
"""

import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, os.environ.get("VOICEBM_BASE", "/home/user/voicebm"))
from voicebm_config import BASE_DIR, get_models_config, resolve_path, _read_config
import voicebm_models

SAMPLE_RATE = 16000
BYTES_PER_SAMPLE = 2
READ_CHUNK = 4096  # samples per ffmpeg read

# A speech segment shorter than this carries too little signal to embed well;
# longer than this is almost always two people or a TV, and gets cut anyway.
MIN_SEGMENT_S = 1.0
MAX_SEGMENT_S = 20.0


def log(msg):
    print(f"[node_agent] {msg}", flush=True)


def node_source(node_id):
    """Resolve a node's audio source from config.json.

    Accepts, in priority order:

      source: "tcp-listen://0.0.0.0:10400"
          Bind a port and accept raw PCM pushed by something else. This is the
          route for a microphone on a machine the container cannot reach —
          notably a Windows host, where Docker Desktop runs containers in a
          WSL2 VM with no WASAPI or ALSA passthrough, so ffmpeg has to run
          host-side and push the audio in.

      source: "<any ffmpeg input>"
          e.g. "-f alsa -i plughw:1" for a USB mic on a Linux host, or an HTTP
          stream. Passed to ffmpeg verbatim.

      rtsp_url: "rtsp://..."
          The original 2.0 form. Still honoured.
    """
    cfg = _read_config()
    node = (cfg.get("nodes", {}).get(node_id)
            or cfg.get("rooms", {}).get(node_id)
            or {})

    source = (node.get("source") or "").strip()
    if source:
        return source
    rtsp = (node.get("rtsp_url") or "").strip()
    if rtsp:
        return f"-rtsp_transport tcp -i {rtsp}"
    return ""


def start_ffmpeg(source):
    """Any ffmpeg input -> raw s16le mono 16k on stdout.

    -nostdin so it never competes for the terminal; stderr to DEVNULL because
    ffmpeg narrates every reconnect at high volume.
    """
    import shlex
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    cmd += shlex.split(source)
    cmd += ["-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def pcm_from_ffmpeg(source):
    """Yield raw PCM blocks from an ffmpeg source, reconnecting as needed."""
    backoff = 1
    while True:
        proc = start_ffmpeg(source)
        log(f"ffmpeg started: {source}")
        produced = False
        try:
            while True:
                raw = proc.stdout.read(READ_CHUNK * BYTES_PER_SAMPLE)
                if not raw:
                    break
                produced = True
                yield raw
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

        # A source that produced audio before dropping is a transient blip;
        # reconnect fast. One that never produced any is probably a bad URL or
        # an offline device, so back off instead of hammering it.
        backoff = 1 if produced else min(backoff * 2, 60)
        log(f"source ended — retrying in {backoff}s")
        yield None            # tell the consumer to reset VAD state
        time.sleep(backoff)


def pcm_from_tcp(host, port):
    """Yield raw PCM blocks pushed by a remote sender over TCP.

    One connection at a time. When the sender disconnects the VAD is reset and
    we go back to accepting, so restarting the pusher never requires restarting
    this service.
    """
    import socket

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(1)
    log(f"listening for PCM on tcp://{host}:{port} "
        f"(expects {SAMPLE_RATE}Hz mono s16le)")

    while True:
        conn, addr = srv.accept()
        log(f"sender connected from {addr[0]}:{addr[1]}")
        conn.settimeout(30)
        try:
            while True:
                raw = conn.recv(READ_CHUNK * BYTES_PER_SAMPLE)
                if not raw:
                    break
                yield raw
        except OSError as e:
            log(f"sender error: {e}")
        finally:
            try:
                conn.close()
            except OSError:
                pass
        log("sender disconnected — waiting for reconnect")
        yield None            # a new connection is a new audio timeline


def open_source(source):
    """Generator of raw PCM blocks. A `None` block means 'reset VAD state'."""
    if source.startswith("tcp-listen://"):
        rest = source[len("tcp-listen://"):]
        host, _, port = rest.partition(":")
        return pcm_from_tcp(host or "0.0.0.0", int(port or 10400))
    return pcm_from_ffmpeg(source)


def write_wav(path, samples):
    """Write float32 [-1,1] samples as 16-bit mono PCM."""
    pcm = np.clip(samples, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())


def run_node(node_id):
    source = node_source(node_id)
    if not source:
        log(f"ERROR: node '{node_id}' has no source or rtsp_url in config.json")
        return 1

    rec_dir = BASE_DIR / "recordings" / node_id
    emb_dir = BASE_DIR / "embeddings" / node_id
    log_path = BASE_DIR / "meta" / "logs.jsonl"
    for d in (rec_dir, emb_dir, log_path.parent):
        d.mkdir(parents=True, exist_ok=True)

    # Fail fast and loudly if the models aren't there, rather than discovering
    # it on the first person who speaks.
    voicebm_models.get_extractor()
    vad = voicebm_models.new_vad(SAMPLE_RATE, MAX_SEGMENT_S)
    model_name = os.path.basename(resolve_path(get_models_config()["speaker_model"]))

    log(f"node={node_id} source={source.split('@')[-1]}")

    for raw in open_source(source):
        if raw is None:
            # Source dropped and is being re-established. Discard partial
            # speech rather than splicing across the gap — the far side of a
            # reconnect is a different moment in time, and gluing them makes a
            # segment that never happened.
            vad.reset()
            continue

        samples = (np.frombuffer(raw, dtype=np.int16)
                   .astype(np.float32) / 32768.0)
        vad.accept_waveform(np.ascontiguousarray(samples))

        while not vad.empty():
            seg = np.asarray(vad.front.samples, dtype=np.float32)
            vad.pop()

            duration = len(seg) / float(SAMPLE_RATE)
            if duration < MIN_SEGMENT_S:
                continue

            embedding = voicebm_models.embed_samples(seg, SAMPLE_RATE)
            if embedding is None:
                continue

            stamp = time.strftime("%Y%m%d_%H%M%S")
            base = f"{node_id}_{stamp}_{int(time.time() * 1000) % 1000:03d}"

            # Audio is only persisted for speech we actually embedded, so
            # recordings/ and embeddings/ stay in lockstep and the retention
            # job has far less to clean up.
            wav_path = rec_dir / f"{base}.wav"
            emb_path = emb_dir / f"{base}.txt"
            write_wav(wav_path, seg)
            np.savetxt(emb_path, embedding)
            # Record how this embedding was prepared, so a later preprocessing
            # change is caught on gallery load instead of silently degrading
            # matching (see voicebm_models.check_embedding_recipe).
            voicebm_models.stamp_embedding_recipe(emb_dir)

            with open(log_path, "a") as f:
                f.write(json.dumps({
                    "ts_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "node_id": node_id,
                    "wav": str(wav_path),
                    "emb": str(emb_path),
                    "duration_s": round(duration, 2),
                    "model": model_name,
                    "device": get_models_config().get("speaker_provider", "cpu"),
                }) + "\n")

            log(f"speech {duration:.1f}s -> {base}")

    return 0


def main():
    if len(sys.argv) < 2:
        print("Usage: node_agent.py <node_id>", file=sys.stderr)
        return 2
    return run_node(sys.argv[1])


if __name__ == "__main__":
    sys.exit(main())
