#!/usr/bin/env python3
"""
VoiceBM Global Publisher — the system-wide control layer.

This used to be a 2000-line near-copy of voicebm_stt_service.py. The two files
had drifted by only ~350 diff lines, but BOTH units were enabled and BOTH
subscribed to the same command topics, so one "Enroll" press in Home Assistant
ran the enrollment path twice, concurrently, against the same pending.json and
metadata.json — with no locking anywhere. Threshold and gallery-max writes
raced the same way.

There is now one implementation with two roles. This entrypoint selects the
PUBLISHER role, which owns:
  - the ID Injection and Transcript Preferred switches
  - their discovery and retained state

The ANALYZER role (voicebm_stt_service.py) owns embedding, the gallery, and
every command that mutates enrollment. Nothing is handled by both.

Do not add logic here. Change the shared module and gate it on the role.
"""

import os
import sys

os.environ.setdefault("VOICEBM_ROLE", "publisher")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from voicebm_stt_service import main

if __name__ == "__main__":
    main()
