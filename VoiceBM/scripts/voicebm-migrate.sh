#!/usr/bin/env bash
# =============================================================================
# VoiceBM -- move an installation between machines.
#
#   ./voicebm-migrate.sh backup  [out.tar.gz]      export from this host
#   ./voicebm-migrate.sh restore <in.tar.gz>       import onto this host
#   ./voicebm-migrate.sh inspect <in.tar.gz>       show what an archive holds
#
# Everything runs through docker, so the same script works on Linux, macOS, and
# Windows under Git Bash -- no jq, no tar on the host, no Python.
#
# WHAT MOVES
#   enroll/          the gallery. THE irreplaceable part: voiceprints and the
#                    recordings they came from, accumulated over real use.
#   config.json      thresholds, auto-enroll settings, model selection
#   out/             thresholds.json (per-person overrides)
#   meta/            dashboard state, enrolled-device tracking
#
# WHAT DOES NOT
#   models/          ~26MB of ONNX, re-downloaded automatically on first start
#   stt_requests/    in-flight audio, seconds old
#   pending_active/  unreviewed clips, expire after an hour anyway
#   recordings/      passive node captures, not part of identity
#
# THE ONE THING THAT CAN GO WRONG
# Embeddings are meaningless outside the model that produced them. Restoring a
# gallery onto a host running a different speaker model gives you confident
# nonsense, not an error. The archive records which model was used and `restore`
# refuses to proceed on a mismatch unless you force it.
# =============================================================================
set -euo pipefail

DATA_VOLUME="${VOICEBM_DATA_VOLUME:-docker_voicebm-data}"
HELPER_IMAGE="alpine:3"

C_G=$'\033[0;32m'; C_Y=$'\033[1;33m'; C_R=$'\033[0;31m'; C_N=$'\033[0m'
ok()   { printf '  %bOK%b  %s\n' "$C_G" "$C_N" "$*"; }
warn() { printf '  %b!!%b  %s\n' "$C_Y" "$C_N" "$*"; }
die()  { printf '  %bXX%b  %s\n' "$C_R" "$C_N" "$*" >&2; exit 1; }
head() { printf '\n== %s ==\n' "$*"; }

command -v docker >/dev/null 2>&1 || die "docker not found on PATH"

volume_exists() { docker volume inspect "$1" >/dev/null 2>&1; }

# Docker needs a path the HOST understands. Under Git Bash a directory looks
# like /tmp/foo, which Docker Desktop resolves inside its own VM rather than on
# Windows -- the bind mount silently succeeds and the archive lands somewhere
# you cannot reach. cygpath -m converts to C:/Users/... which every platform's
# docker CLI accepts.
host_path() {
    if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi
}

# Run a command inside the data volume. MSYS_NO_PATHCONV stops Git Bash on
# Windows rewriting /data into a Windows path before docker ever sees it.
in_volume() {  # in_volume <extra-mount-or-empty> <sh -c script>
    MSYS_NO_PATHCONV=1 docker run --rm \
        -v "${DATA_VOLUME}:/data" \
        ${1:+-v "$1"} \
        "$HELPER_IMAGE" sh -c "$2"
}


cmd_backup() {
    local out="${1:-voicebm-backup-$(date +%Y%m%d-%H%M%S).tar.gz}"
    local outdir outfile
    outdir="$(cd "$(dirname "$out")" && pwd)"
    outfile="$(basename "$out")"

    volume_exists "$DATA_VOLUME" || die "volume '$DATA_VOLUME' not found (set VOICEBM_DATA_VOLUME)"

    head "VoiceBM backup"
    ok "volume : $DATA_VOLUME"
    ok "output : $outdir/$outfile"

    # Manifest and archive are built in ONE container: each `docker run` is a
    # fresh filesystem, so staging in one and tarring in another loses the
    # staged file. Piped in on stdin with a quoted heredoc so nothing here needs
    # shell escaping.
    MSYS_NO_PATHCONV=1 docker run --rm -i \
        -v "${DATA_VOLUME}:/data" -v "$(host_path "$outdir"):/backup" \
        -e "OUTFILE=$outfile" \
        "$HELPER_IMAGE" sh -s <<'SCRIPT'
set -e
cd /data

MODEL=$(sed -n 's/.*"speaker_model"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' config.json 2>/dev/null | head -1)
[ -n "$MODEL" ] || MODEL=wespeaker_en_voxceleb_resnet34_LM.onnx

# np.savetxt writes one component per LINE, so the dimension is the line count.
FIRST=$(find enroll -name '*.txt' 2>/dev/null | head -1)
DIM=0
[ -n "$FIRST" ] && DIM=$(wc -l < "$FIRST")

PEOPLE=$(find enroll -mindepth 1 -maxdepth 1 -type d 2>/dev/null | wc -l)
SAMPLES=$(find enroll -name '*.txt' 2>/dev/null | wc -l)

mkdir -p /tmp/stage
cat > /tmp/stage/VOICEBM_MANIFEST <<EOF
speaker_model=$MODEL
embedding_dim=$DIM
people=$PEOPLE
samples=$SAMPLES
created=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

echo "  manifest:"
sed 's/^/    /' /tmp/stage/VOICEBM_MANIFEST

# Stage everything into one directory and tar that. BusyBox tar does not honour
# interleaved -C the way GNU tar does, and the payload is a few megabytes, so
# copying is simpler than being clever about it.
FOUND=0
for p in enroll config.json out meta; do
    if [ -e "$p" ]; then
        cp -a "$p" /tmp/stage/
        FOUND=1
    fi
done
[ "$FOUND" = "1" ] || { echo "  nothing to back up"; exit 1; }

tar czf "/backup/$OUTFILE" -C /tmp/stage .
SCRIPT

    ok "written $(du -h "$outdir/$outfile" 2>/dev/null | cut -f1 || echo '?')"
    head "Next"
    echo "  Copy it to the target host, then there:"
    echo "    ./voicebm-migrate.sh restore $outfile"
}


cmd_inspect() {
    local archive="${1:?usage: inspect <archive.tar.gz>}"
    [ -f "$archive" ] || die "not found: $archive"
    local dir file
    dir="$(cd "$(dirname "$archive")" && pwd)"
    file="$(basename "$archive")"

    head "Archive contents"
    MSYS_NO_PATHCONV=1 docker run --rm -v "$(host_path "$dir"):/backup" "$HELPER_IMAGE" sh -c "
        tar xzf '/backup/${file}' -O ./VOICEBM_MANIFEST 2>/dev/null || tar xzf '/backup/${file}' -O VOICEBM_MANIFEST 2>/dev/null | sed 's/^/  /'
        echo '  --'
        echo \"  people: \$(tar tzf '/backup/${file}' | grep -c 'enroll/[^/]*/metadata.json' || true)\"
        echo \"  files : \$(tar tzf '/backup/${file}' | wc -l)\"
    "
}


cmd_restore() {
    local archive="${1:?usage: restore <archive.tar.gz> [--force]}"
    local force="${2:-}"
    [ -f "$archive" ] || die "not found: $archive"
    local dir file
    dir="$(cd "$(dirname "$archive")" && pwd)"
    file="$(basename "$archive")"

    head "VoiceBM restore"
    ok "archive : $dir/$file"
    ok "volume  : $DATA_VOLUME"

    volume_exists "$DATA_VOLUME" || { docker volume create "$DATA_VOLUME" >/dev/null; ok "created volume"; }

    # Refuse a gallery that will not mean anything here. Embeddings are only
    # comparable within the model that produced them; a mismatch does not error
    # at runtime, it silently misidentifies people.
    # Pull the whole manifest once, then parse it out here. Doing the sed inside
    # the container hit shell precedence: in `tarA || tarB | sed`, the sed binds
    # only to tarB, so a successful tarA put the ENTIRE manifest in the variable
    # and every comparison below silently failed.
    local archive_model target_model manifest
    manifest="$(MSYS_NO_PATHCONV=1 docker run --rm -v "$(host_path "$dir"):/backup" "$HELPER_IMAGE" \
        sh -c "tar xzf '/backup/${file}' -O ./VOICEBM_MANIFEST 2>/dev/null || tar xzf '/backup/${file}' -O VOICEBM_MANIFEST 2>/dev/null" || true)"
    # awk rather than `sed | head -1`: under `set -o pipefail`, head closing the
    # pipe early raises SIGPIPE (exit 141) in the upstream command, which `set -e`
    # then treats as a fatal error. The script died before it could report
    # anything -- and the non-zero exit looked exactly like the guard working.
    archive_model="$(printf '%s\n' "$manifest" |
        awk '/^speaker_model=/ { sub(/^speaker_model=/, ""); print; exit }')"
    target_model="${VOICEBM_SPEAKER_MODEL:-}"
    if [ -z "$target_model" ] && volume_exists "$DATA_VOLUME"; then
        target_model="$(in_volume "" "sed -n 's/.*\"speaker_model\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p' /data/config.json 2>/dev/null | head -1" || true)"
    fi

    if [ -n "$archive_model" ]; then
        ok "archive model : $archive_model"
        if [ -n "$target_model" ] && [ "$archive_model" != "$target_model" ]; then
            warn "target model  : $target_model"
            if [ "$force" != "--force" ]; then
                die "speaker model mismatch. The restored voiceprints were produced by a
      different model and will NOT mean anything here -- everyone would need
      re-enrolling, and until they did, identification would be confidently
      wrong rather than obviously broken.

      Either set VOICEBM_SPEAKER_MODEL=$archive_model on this host (recommended),
      or re-run with --force if you intend to re-enrol everyone from scratch."
            fi
            warn "--force given: proceeding despite the mismatch"
        fi
    else
        warn "archive has no manifest (made before this script?) -- cannot verify the model"
    fi

    # Back up whatever is already there. Restoring over a live gallery without a
    # way back is the kind of thing you only regret once.
    local stamp; stamp="$(date +%Y%m%d-%H%M%S)"
    if in_volume "" "[ -d /data/enroll ] && [ -n \"\$(ls -A /data/enroll 2>/dev/null)\" ]"; then
        warn "volume already has a gallery -- saving it to /data/.pre-restore-$stamp"
        in_volume "" "mkdir -p /data/.pre-restore-$stamp && cp -a /data/enroll /data/config.json /data/.pre-restore-$stamp/ 2>/dev/null || true"
    fi

    MSYS_NO_PATHCONV=1 docker run --rm \
        -v "${DATA_VOLUME}:/data" -v "$(host_path "$dir"):/backup" "$HELPER_IMAGE" sh -c "
        set -e
        tar xzf '/backup/${file}' -C /data --exclude=VOICEBM_MANIFEST --exclude=./VOICEBM_MANIFEST
        # The container runs as uid 10001; restored files must be readable by it.
        chown -R 10001:10001 /data
    "
    ok "restored"

    in_volume "" '
        echo "  gallery now:"
        for d in /data/enroll/*/; do
            [ -d "$d" ] || continue
            echo "    $(basename "$d"): $(ls "$d/embeddings" 2>/dev/null | wc -l) samples"
        done
    '

    head "Next"
    echo "  docker compose up -d"
    echo "  docker compose logs -f analyzer     # confirm the gallery loads"
}


case "${1:-}" in
    backup)  shift; cmd_backup "$@" ;;
    restore) shift; cmd_restore "$@" ;;
    inspect) shift; cmd_inspect "$@" ;;
    *)
        cat >&2 <<EOF
VoiceBM migration

  $0 backup  [out.tar.gz]     export this host's gallery and settings
  $0 restore <in.tar.gz>      import onto this host
  $0 inspect <in.tar.gz>      show what an archive contains

Environment:
  VOICEBM_DATA_VOLUME   docker volume name (default: docker_voicebm-data)
  VOICEBM_SPEAKER_MODEL expected model on restore, for the mismatch check
EOF
        exit 2
        ;;
esac
