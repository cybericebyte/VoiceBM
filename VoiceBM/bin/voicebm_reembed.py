#!/usr/bin/env python3
"""
Regenerate every gallery embedding from its stored recording.

Needed whenever the way audio is turned into an embedding changes -- a
different speaker model, or a change to preprocessing such as level
normalization. The gallery and the live probe MUST be prepared identically;
if they are not, matching degrades silently rather than failing loudly.

This is only possible because enrollment keeps the source WAV alongside every
embedding. Samples with no recording are left untouched and reported, so a
partial gallery is never silently half-converted.

    voicebm_reembed.py            report what would change, touch nothing
    voicebm_reembed.py --apply    rewrite the embeddings
    voicebm_reembed.py --apply --person michael

The analyzer reloads the gallery on its next enrollment event; restart it to
pick the changes up immediately.
"""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, os.environ.get("VOICEBM_BASE", "/home/user/voicebm"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from voicebm_config import BASE_DIR, get_models_config
import voicebm_models


def reembed_person(person_dir, apply=False):
    """Returns (updated, skipped, drift) for one person."""
    emb_dir = person_dir / "embeddings"
    rec_dir = person_dir / "recordings"
    if not emb_dir.is_dir():
        return 0, 0, []

    updated = skipped = 0
    drift = []

    for emb_path in sorted(emb_dir.glob("*.txt")):
        wav_path = rec_dir / f"{emb_path.stem}.wav"
        if not wav_path.exists():
            # No source audio: the old embedding is all there is. Leaving it is
            # the lesser evil, but it will be inconsistent with the rest.
            skipped += 1
            continue

        try:
            rate, pcm = voicebm_models.load_wav_f32(wav_path)
            fresh = voicebm_models.embed_samples(pcm, rate)
            if fresh is None:
                skipped += 1
                continue

            try:
                old = np.loadtxt(emb_path).astype(np.float32).ravel()
                n = float(np.linalg.norm(old))
                if n > 0 and old.shape == fresh.shape:
                    drift.append(float(old / n @ fresh))
            except Exception:
                pass

            if apply:
                np.savetxt(emb_path, fresh)
            updated += 1

        except Exception as e:
            print(f"    ! {emb_path.name}: {e}")
            skipped += 1

    return updated, skipped, drift


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true",
                    help="actually rewrite embeddings (default: dry run)")
    ap.add_argument("--person", help="limit to one person_id")
    ap.add_argument("--enroll-dir", default=str(BASE_DIR / "enroll"))
    args = ap.parse_args()

    cfg = get_models_config()
    print(f"model      : {cfg['speaker_model']}")
    print(f"normalize  : {cfg.get('normalize_audio', True)} "
          f"(target {cfg.get('target_dbfs', -30.0)} dBFS)")
    print(f"mode       : {'APPLY' if args.apply else 'dry run'}\n")

    enroll = Path(args.enroll_dir)
    if not enroll.is_dir():
        print(f"no enroll directory at {enroll}")
        return 1

    people = sorted(d for d in enroll.iterdir() if d.is_dir())
    if args.person:
        people = [d for d in people if d.name == args.person]
        if not people:
            print(f"no such person: {args.person}")
            return 1

    total_u = total_s = 0
    all_drift = []

    for person_dir in people:
        # Guard against a half-finished run leaving a mixed gallery.
        #
        # Only for directories that actually have embeddings: enroll/ picks up
        # recordings-only and stray directories, and copying a path that is not
        # there would abort the run partway, leaving exactly the half-converted
        # gallery this backup exists to make recoverable.
        emb_dir = person_dir / "embeddings"
        if args.apply and emb_dir.is_dir():
            backup = person_dir / "embeddings.pre-reembed"
            if not backup.exists():
                shutil.copytree(emb_dir, backup)

        u, s, drift = reembed_person(person_dir, apply=args.apply)
        total_u += u
        total_s += s
        all_drift += drift

        name = person_dir.name
        if drift:
            print(f"  {name:<20} {u:>3} re-embedded, {s} skipped   "
                  f"similarity to old: mean={np.mean(drift):.4f} "
                  f"min={np.min(drift):.4f}")
        else:
            print(f"  {name:<20} {u:>3} re-embedded, {s} skipped")

    if args.apply and total_u:
        # Stamp the recipe these embeddings were just built with, so the
        # analyzer can tell on load whether the gallery still matches how it
        # prepares live audio.
        voicebm_models.stamp_embedding_recipe(enroll)

    print(f"\n  total: {total_u} re-embedded, {total_s} skipped")
    if all_drift:
        print(f"  old-vs-new similarity: mean={np.mean(all_drift):.4f}, "
              f"min={np.min(all_drift):.4f}")
        print("  (well below 1.0 means preprocessing genuinely changed the "
              "embedding -- which is the point)")
    if total_s:
        print(f"\n  {total_s} sample(s) had no recording and were left as-is. "
              f"They are now inconsistent with the rest;\n  consider deleting "
              f"them so they stop dragging the centroid.")
    if not args.apply:
        print("\n  Dry run. Re-run with --apply to write, then restart the analyzer.")
    else:
        print("\n  Done. Old embeddings kept in each person's "
              "embeddings.pre-reembed/ directory.")
        print("  Restart the analyzer so it reloads the gallery.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
