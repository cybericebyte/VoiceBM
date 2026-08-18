#!/usr/bin/env python3
"""
VoiceBM Wyoming proxy — identity resolution in front of any Wyoming ASR.

    Home Assistant  ──Wyoming──>  THIS (:10300)  ──Wyoming──>  ASR (:10301)

Home Assistant points at this instead of the ASR. Per utterance it:

  1. buffers audio as it streams in
  2. at BIOPSY_SECONDS, fires an early identity request over MQTT — while the
     user is still speaking, so the verdict is usually waiting by the time they
     stop
  3. on AudioStop, forwards the complete audio to the upstream ASR unchanged
  4. applies the gate: blocklist, ID injection, transcript-preferred
  5. publishes voicebm/transcript/{debug,preferred}, active speaker, and the
     per-person voice sensor
  6. returns the gated transcript to Home Assistant

WHY A PROXY RATHER THAN A PATCHED ASR CONTAINER
-----------------------------------------------
VoiceBM used to inject templates/active/handler.py into the ASR container with
`docker cp`. That coupled it to one specific ASR project's internals — the
module path, the handler class name, and its constructor signature. It does not
survive meeting a different ASR server: lmoe/wyoming-onnx-stt, for instance,
exposes wyoming_onnx_stt.OnnxEventHandler(wyoming_info, default_language, model,
model_lock, reader, writer), which shares no shape with the handler VoiceBM
shipped. Dropping the old handler in crashes it on startup.

Speaking Wyoming on both sides removes the coupling: the ASR container runs
completely stock and can be swapped, upgraded, or replaced with any other
Wyoming ASR without touching VoiceBM.

The gate semantics are carried over from handler.py.template unchanged, so the
MQTT contract Home Assistant automations depend on is identical.
"""

import argparse
import asyncio
import json
import logging
import os
import sys
import threading
import time
import uuid
import wave
from pathlib import Path

import paho.mqtt.client as mqtt
from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioChunkConverter, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.event import Event
from wyoming.info import AsrModel, AsrProgram, Attribution, Describe, Info
from wyoming.server import AsyncEventHandler, AsyncServer

sys.path.insert(0, os.environ.get("VOICEBM_BASE", "/home/user/voicebm"))
from voicebm_config import (BASE_DIR, get_mqtt_config, attach_availability,
                            publish_online, get_unknown_speaker_policy)

_LOGGER = logging.getLogger("voicebm_proxy")

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2
CHANNELS = 1

VB_REQUEST_TOPIC = "voicebm/stt/analyze_request"
VB_RESPONSE_TOPIC = "voicebm/stt/analyze_response"
INJECT_STATE_TOPIC = "voicebm/inject_identity"
TRANSCRIPT_PREFERRED_TOPIC = "voicebm/transcript_preferred"

# The analyzer reads audio from this directory. Proxy and analyzer share the
# same volume at the same mount point (both run from the VoiceBM image), so
# unlike the old ASR-container handler there is no host/container path to
# translate between.
SHARED_AUDIO_DIR = Path(os.environ.get("VB_SHARED_AUDIO_DIR", str(BASE_DIR / "stt_requests")))

ANALYSIS_TIMEOUT = float(os.environ.get("VB_ANALYSIS_TIMEOUT", "20"))
BIOPSY_LEAD_SKIP_MS = int(os.environ.get("VB_BIOPSY_LEAD_SKIP_MS", "500"))
BIOPSY_SECONDS = float(os.environ.get("VB_BIOPSY_SECONDS", "2.0"))

# ── MQTT: one client for the process ────────────────────────────────────────
_MQTT_LOCK = threading.Lock()
_MQTT_TX = None
_INJECT_STATE = {"enabled": True}
_PREFERRED_STATE = {"enabled": True}

# request_id -> verdict. Filled by the MQTT thread while the user is still
# speaking; read by the gate at AudioStop. KEEP-FIRST: the biopsy verdict IS the
# active speaker, and the later full-audio response must not overwrite it.
_VERDICTS = {}
_VERDICTS_LOCK = threading.Lock()
_VERDICT_TTL = 60


def _cache_verdict(request_id, payload):
    now = time.time()
    with _VERDICTS_LOCK:
        for rid in [r for r, v in _VERDICTS.items() if now - v.get("_ts", 0) > _VERDICT_TTL]:
            _VERDICTS.pop(rid, None)
        if request_id not in _VERDICTS:
            payload["_ts"] = now
            _VERDICTS[request_id] = payload


def _get_verdict(request_id):
    with _VERDICTS_LOCK:
        return _VERDICTS.get(request_id)


def get_mqtt():
    global _MQTT_TX
    with _MQTT_LOCK:
        if _MQTT_TX is not None:
            return _MQTT_TX

        mc = get_mqtt_config()

        def on_connect(client, userdata, flags, reason_code, properties):
            if reason_code != 0:
                _LOGGER.warning("MQTT connect failed: %s", reason_code)
                return
            _LOGGER.info("MQTT connected to %s:%s", mc["broker"], mc["port"])
            publish_online(client, "proxy")
            client.subscribe(INJECT_STATE_TOPIC, qos=1)
            client.subscribe(TRANSCRIPT_PREFERRED_TOPIC, qos=1)
            client.subscribe(f"{VB_RESPONSE_TOPIC}/#", qos=1)

        def on_message(client, userdata, msg):
            try:
                if msg.topic.startswith(VB_RESPONSE_TOPIC + "/"):
                    rid = msg.topic.rsplit("/", 1)[1]
                    _cache_verdict(rid, json.loads(msg.payload.decode()))
                    return
                enabled = msg.payload.decode().strip().upper() == "ON"
                if msg.topic == INJECT_STATE_TOPIC:
                    _INJECT_STATE["enabled"] = enabled
                elif msg.topic == TRANSCRIPT_PREFERRED_TOPIC:
                    _PREFERRED_STATE["enabled"] = enabled
            except Exception as e:
                _LOGGER.error("MQTT message on %s failed: %s", msg.topic, e)

        client = mqtt.Client(
            client_id="voicebm_proxy",
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        )
        client.username_pw_set(mc["user"], mc["password"])
        client.on_connect = on_connect
        client.on_message = on_message
        client.reconnect_delay_set(min_delay=1, max_delay=60)
        attach_availability(client, "proxy")
        try:
            client.connect(mc["broker"], int(mc["port"]), keepalive=60)
        except Exception as e:
            _LOGGER.error("MQTT connect failed: %s — retrying in background", e)
        client.loop_start()

        _MQTT_TX = client
        return _MQTT_TX


class VoiceBMProxyHandler(AsyncEventHandler):
    """One instance per Home Assistant connection."""

    def __init__(self, wyoming_info, cli_args, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.wyoming_info_event = wyoming_info.event()
        self.args = cli_args
        self._converter = AudioChunkConverter(
            rate=SAMPLE_RATE, width=SAMPLE_WIDTH, channels=CHANNELS
        )
        self._reset()
        get_mqtt()

    def _reset(self):
        self._audio = bytearray()
        self._language = None
        self._request_id = None
        self._biopsy_sent = False
        self._biopsy_skipped = 0
        self._is_bridge = False

    # ── protocol ────────────────────────────────────────────────────────────

    async def handle_event(self, event: Event) -> bool:
        if AudioChunk.is_type(event.type):
            chunk = AudioChunk.from_event(event)
            if (chunk.rate != SAMPLE_RATE or chunk.width != SAMPLE_WIDTH
                    or chunk.channels != CHANNELS):
                chunk = self._converter.convert(chunk)

            if self._request_id is None:
                self._request_id = str(uuid.uuid4())
                _LOGGER.info("utterance %s", self._request_id)

            self._audio += chunk.audio
            self._maybe_send_biopsy()
            return True

        if AudioStop.is_type(event.type):
            await self._finish()
            return False

        if AudioStart.is_type(event.type):
            return True

        if Transcribe.is_type(event.type):
            t = Transcribe.from_event(event)
            self._language = t.language or self._language
            # The STT bridge marks its own traffic here so the preferred gate
            # can tell it apart from a native satellite. Arrives before audio.
            if getattr(t, "name", None) and "bridge" in str(t.name).lower():
                self._is_bridge = True
                _LOGGER.info("utterance marked bridge-origin")
            return True

        if Describe.is_type(event.type):
            await self.write_event(self.wyoming_info_event)
            return True

        return True

    # ── biopsy ──────────────────────────────────────────────────────────────

    def _maybe_send_biopsy(self):
        """Fire an early identity request once BIOPSY_SECONDS of speech exist.

        This is the whole point of the streaming design: identity is resolved
        while the user is still talking, so by AudioStop the verdict is already
        cached and the gate adds no latency.
        """
        if self._biopsy_sent:
            return

        bytes_per_s = SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS
        skip_bytes = int((BIOPSY_LEAD_SKIP_MS / 1000.0) * bytes_per_s)
        need = skip_bytes + int(BIOPSY_SECONDS * bytes_per_s)
        if len(self._audio) < need:
            return

        # Skip the lead-in (wake-word chime) so it never contaminates the match.
        biopsy = bytes(self._audio[skip_bytes:need])
        path = SHARED_AUDIO_DIR / f"stt_{int(time.time() * 1000)}_biopsy.wav"
        try:
            self._write_wav(path, biopsy)
            get_mqtt().publish(VB_REQUEST_TOPIC, json.dumps({
                "request_id": self._request_id,
                "audio_path": str(path),
                "timestamp": time.time(),
            }), qos=1)
            self._biopsy_sent = True
            _LOGGER.info("biopsy sent at %.1fs (user still speaking)", BIOPSY_SECONDS)
        except Exception as e:
            _LOGGER.error("biopsy failed: %s", e)
            self._biopsy_sent = True  # do not retry every chunk

    @staticmethod
    def _write_wav(path, pcm):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(CHANNELS)
            w.setsampwidth(SAMPLE_WIDTH)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(pcm)

    # ── identity ────────────────────────────────────────────────────────────

    async def _resolve_identity(self, audio_path):
        """Publish the full-utterance request and return the gate verdict.

        The full request always goes out — that is the CURRENT-speaker feed the
        analyzer uses for the pending buffer, emote, and voicebm/current_speaker.
        We only *wait* when no biopsy ran (a short utterance).
        """
        get_mqtt().publish(VB_REQUEST_TOPIC, json.dumps({
            "request_id": self._request_id,
            "audio_path": str(audio_path),
            "timestamp": time.time(),
        }), qos=1)

        verdict = _get_verdict(self._request_id)
        if verdict is not None:
            _LOGGER.info("verdict already waiting (parallel preprocessing)")
        else:
            deadline = time.time() + ANALYSIS_TIMEOUT
            while verdict is None and time.time() < deadline:
                await asyncio.sleep(0.02)
                verdict = _get_verdict(self._request_id)

        if verdict is None:
            _LOGGER.warning("identity timeout after %.0fs", ANALYSIS_TIMEOUT)
            return None, None, 0.0, _INJECT_STATE["enabled"], False

        return (
            verdict.get("speaker_id"),
            verdict.get("display_name"),
            verdict.get("confidence", 0.0),
            verdict.get("inject_enabled", _INJECT_STATE["enabled"]),
            verdict.get("is_blocked", False),
        )

    # ── upstream ASR ────────────────────────────────────────────────────────

    async def _transcribe_upstream(self, pcm, language):
        """Send the audio to the unmodified Wyoming ASR and read the transcript.

        `language` is passed in rather than read off self: _finish() clears
        per-utterance state before it gets here, and reading self._language
        afterwards silently sent language=None upstream — which drops Home
        Assistant's language selection on a multilingual model.
        """
        async with AsyncTcpClient(self.args.asr_host, self.args.asr_port) as client:
            await client.write_event(Transcribe(language=language).event())
            await client.write_event(
                AudioStart(rate=SAMPLE_RATE, width=SAMPLE_WIDTH, channels=CHANNELS).event()
            )
            step = 4096
            for i in range(0, len(pcm), step):
                await client.write_event(AudioChunk(
                    rate=SAMPLE_RATE, width=SAMPLE_WIDTH, channels=CHANNELS,
                    audio=pcm[i:i + step],
                ).event())
            await client.write_event(AudioStop().event())

            while True:
                event = await asyncio.wait_for(
                    client.read_event(), timeout=self.args.asr_timeout
                )
                if event is None:
                    return ""
                if Transcript.is_type(event.type):
                    return Transcript.from_event(event).text or ""

    # ── the gate ────────────────────────────────────────────────────────────

    async def _finish(self):
        pcm = bytes(self._audio)
        request_id = self._request_id
        is_bridge = self._is_bridge
        language = self._language
        self._reset()

        if not pcm:
            # Stream opened and closed without a chunk (false wake, instant VAD
            # cancel). Complete the protocol rather than leaving HA hanging.
            _LOGGER.warning("AudioStop with no audio — empty transcript")
            await self.write_event(Transcript(text="").event())
            return

        tx = get_mqtt()
        t0 = time.time()

        speaker_id = display_name = None
        confidence, inject_enabled, is_blocked = 0.0, _INJECT_STATE["enabled"], False
        audio_path = SHARED_AUDIO_DIR / f"stt_{int(time.time() * 1000)}.wav"

        try:
            self._write_wav(audio_path, pcm)
            self._request_id = request_id  # _resolve_identity reads it
            (speaker_id, display_name, confidence,
             inject_enabled, is_blocked) = await self._resolve_identity(audio_path)
        except Exception as e:
            _LOGGER.error("identity failed: %s — continuing as 'user'", e, exc_info=True)

        final_id = speaker_id or "user"
        final_name = display_name or "user"
        _LOGGER.info("identified %s (%s) conf=%.4f blocked=%s in %.0fms",
                     final_name, final_id, confidence, is_blocked,
                     (time.time() - t0) * 1000)

        # Identity primitives. The voice sensor carries off_delay in its
        # discovery config, so HA clears it — the proxy only ever asserts ON.
        tx.publish(f"{final_id}/voice", "ON", qos=1, retain=False)
        tx.publish("voicebm/active_speaker", final_name, qos=1, retain=True)
        tx.publish("voicebm/active_speaker_id", final_id, qos=1, retain=True)

        try:
            text = await self._transcribe_upstream(pcm, language)
        except asyncio.TimeoutError:
            _LOGGER.error("upstream ASR timed out")
            await self.write_event(Transcript(text="").event())
            return
        except Exception as e:
            _LOGGER.error("upstream ASR failed: %s", e, exc_info=True)
            await self.write_event(Transcript(text="").event())
            return

        _LOGGER.info("transcript: %r", text)

        # debug feed is never gated and always carries the identity tag
        debug_text = f"{final_name}: {text}"
        tx.publish("voicebm/transcript/debug", json.dumps({
            "state": "user_transcript_ready",
            "full": debug_text.strip(),
            "timestamp": __import__("datetime").datetime.now().isoformat(),
        }), qos=1, retain=True)

        modified = debug_text if inject_enabled else text
        for_request_line = "" if is_blocked else modified

        # Unknown-speaker policy. Wyoming can only hand Home Assistant a
        # transcript — there is no "refuse this" in the protocol — so a refusal
        # has to be expressed AS a transcript. Substituting a phrase no human
        # would say lets an unconditional sentence-triggered automation catch it
        # before the conversation agent is ever invoked.
        declined = False
        if not is_blocked and not speaker_id:
            policy, sentinel = get_unknown_speaker_policy()
            if policy == "decline":
                for_request_line = sentinel
                declined = True
                _LOGGER.info("[GATE] speaker not identified (conf=%.3f) — "
                             "declining, sending sentinel instead of transcript",
                             confidence)

        tx.publish("voicebm/unknown_declined", "ON" if declined else "OFF",
                   qos=1, retain=True)

        # Bridge suppression, per utterance: with the switch OFF, bridge traffic
        # is kept out of the preferred topic. Native speech never sets the flag.
        if is_bridge and not _PREFERRED_STATE["enabled"]:
            preferred = ""
            _LOGGER.info("bridge + preferred OFF — holding preferred for this utterance")
        elif declined:
            # The sentinel is a control signal, not something anyone said.
            # Publishing it here would make every automation reading the
            # preferred transcript see a phrase that was never spoken.
            preferred = ""
        else:
            preferred = for_request_line.strip()

        # "..." is the established null state; automations match '' and '...'.
        # No timestamp, so identical republishes are byte-identical no-ops.
        tx.publish("voicebm/transcript/preferred", json.dumps(
            {"state": "user_transcript_ready", "full": preferred} if preferred
            else {"state": "...", "full": ""}
        ), qos=1, retain=True)

        try:
            audio_path.unlink()
        except OSError:
            pass

        _LOGGER.info("end-to-end %.0fms", (time.time() - t0) * 1000)
        await self.write_event(Transcript(text=for_request_line).event())


async def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--uri", default=os.environ.get("VB_PROXY_URI", "tcp://0.0.0.0:10300"),
                   help="where Home Assistant connects")
    p.add_argument("--asr-host", default=os.environ.get("VB_ASR_HOST", "asr"))
    p.add_argument("--asr-port", type=int, default=int(os.environ.get("VB_ASR_PORT", "10300")))
    p.add_argument("--asr-timeout", type=float,
                   default=float(os.environ.get("VB_ASR_TIMEOUT", "60")))
    p.add_argument("--log-level", default=os.environ.get("VB_LOG_LEVEL", "INFO"))
    args = p.parse_args()

    logging.basicConfig(level=getattr(logging, args.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    SHARED_AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    # Advertised to Home Assistant as a normal ASR service — HA has no idea an
    # identity stage sits in the path.
    wyoming_info = Info(asr=[AsrProgram(
        name="voicebm",
        description="VoiceBM — speaker identity + speech to text",
        attribution=Attribution(name="VoiceBM",
                                url="https://github.com/cybericebyte/VoiceBM"),
        installed=True,
        version="2.1",
        models=[AsrModel(
            name="voicebm",
            description="identity-gated transcription",
            attribution=Attribution(name="VoiceBM",
                                    url="https://github.com/cybericebyte/VoiceBM"),
            installed=True,
            version="2.1",
            languages=os.environ.get("VB_LANGUAGES", "en").split(","),
        )],
    )])

    get_mqtt()

    _LOGGER.info("VoiceBM Wyoming proxy on %s -> ASR at %s:%s",
                 args.uri, args.asr_host, args.asr_port)

    server = AsyncServer.from_uri(args.uri)
    from functools import partial
    await server.run(partial(VoiceBMProxyHandler, wyoming_info, args))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
