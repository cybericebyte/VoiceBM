"""Constants for the VoiceBM Home Assistant integration."""

DOMAIN = "voicebm"

# The sensor VoiceBM publishes over MQTT discovery. Its attributes carry
# person_id, display_name and confidence for the most recent utterance.
CONF_SESSION_ENTITY = "session_entity"
DEFAULT_SESSION_ENTITY = "sensor.voice_biometrics_speaker_session"

# Which conversation agent this entity wraps.
CONF_CONVERSATION_ENTITY = "conversation_entity"

# person_id -> Home Assistant user id. Without an entry for someone, their
# utterances are passed through untouched: a Home Assistant user id cannot be
# invented, and guessing one would hand out somebody else's permissions.
CONF_USER_MAP = "user_map"

# Identity confidence required before the utterance is attributed to that user.
#
# Deliberately higher than the matching threshold. Matching answers "who does
# this sound most like"; this decides whose PERMISSIONS the request runs with.
# A wrong answer here is not a cosmetic error -- it is one person being able to
# act as another by voice.
CONF_MIN_CONFIDENCE = "min_confidence"
DEFAULT_MIN_CONFIDENCE = 0.80

# How recently VoiceBM must have identified someone for the result to count.
# Guards against attributing a request to whoever happened to speak last.
CONF_MAX_AGE = "max_age_seconds"
DEFAULT_MAX_AGE = 15.0

# Also pass the speaker's name to the wrapped agent as extra system prompt, so
# an LLM knows who it is talking to without any template configuration.
CONF_INJECT_PROMPT = "inject_prompt"
DEFAULT_INJECT_PROMPT = True

ATTR_PERSON_ID = "person_id"
ATTR_DISPLAY_NAME = "display_name"
ATTR_CONFIDENCE = "confidence"
