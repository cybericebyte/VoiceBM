# VoiceBM Home Assistant integration

Makes Home Assistant **act on** who is speaking, rather than merely knowing it.

VoiceBM already publishes the speaker over MQTT, which gives you sensors. This
goes further: it wraps a conversation agent and rewrites each turn's `Context`
so the request runs **as that Home Assistant user**.

That difference matters:

| | MQTT sensors alone | With this integration |
|---|---|---|
| `context.user_id` on the turn | no | **yes** |
| Per-user permission policies apply | no | **yes** |
| Logbook attributes the action to a person | no | **yes** |
| Agent told who is speaking | prompt template | **yes**, automatically |

Telling an LLM the name in its system prompt only informs the model. Only a
populated `Context` makes Home Assistant itself enforce anything.

**A note on `{{ user_name }}`:** Home Assistant has no such template variable.
Templates get `context.user_id` -- a UUID -- and there is no built-in lookup
from that to a name. If you want the NAME in a template, read
`sensor.voice_biometrics_speaker_session`'s `display_name` attribute; if you
want it in an LLM's prompt, leave "Also tell the agent who it is speaking with"
enabled and this integration supplies it. What `context.user_id` is genuinely
for is permissions and attribution, which Home Assistant enforces itself.

## Install

Copy `voicebm/` into your Home Assistant `custom_components/` directory and
restart:

```
config/custom_components/voicebm/
```

Then **Settings → Devices & Services → Add Integration → VoiceBM**.

Prerequisites: the MQTT integration configured against the same broker as
VoiceBM, so `sensor.voice_biometrics_speaker_session` exists.

## Setup

**Step 1** — pick the conversation agent to wrap, and the thresholds.

**Step 2** — map each enrolled person to a Home Assistant user.

Step 2 is the part that cannot be guessed. VoiceBM knows `michael`; Home
Assistant knows a user with a UUID. Only you can say those are the same person.

**Anyone left unmapped is still recognised, but never attributed.** That is the
safe default — if you are unsure, leave it blank.

## Then point your pipeline at it

Settings → Voice assistants → your pipeline → **Conversation agent:
`VoiceBM`**. It delegates to whichever agent you wrapped, so behaviour is
unchanged apart from the attribution.

Local intents still work exactly as before; they simply now run as the person
who spoke.

## Security

Setting `user_id` means the request runs with that user's permissions. A wrong
identification is not cosmetic — it is one household member able to act as
another by voice. Hence:

- **Confidence floor (default 0.80)** — deliberately above your matching
  threshold. Matching asks "who does this sound most like"; this decides whose
  permissions apply.
- **Freshness window (default 15s)** — so a request is never attributed to
  whoever happened to speak last.
- **Explicit mapping, no fallback** — an unmapped or unconvincing speaker is
  passed through unattributed rather than guessed at.

If you gate anything genuinely sensitive on identity, raise the confidence
floor and test it with the other people in your house.

## Why it does no recognition of its own

VoiceBM's Wyoming proxy identifies the speaker *during* speech-to-text, before
the transcript reaches Home Assistant, and publishes the result. Recognising
again here would cost time and could disagree with the answer already
published. This integration only reads.

## Relationship to the prompt template

`docs/ha-conversation-prompt.jinja` did this the hard way, by reading the
sensor in the LLM's system prompt. With this integration installed, enable
"Also tell the agent who it is speaking with" instead and drop the identity
lines from your prompt — keep only the greeting logic, which still needs
`should_greet` from the session sensor.
