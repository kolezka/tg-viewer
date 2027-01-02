#!/usr/bin/env bash
# tg-backup.sh — Telegram macOS message DB & cache backup
# Usage: ./tg-backup.sh [destination_dir] [--batch] [--link-dest DIR] [--only-account=ID ...]
# Default destination: ./  (current directory)
#
# Copies the encrypted postbox databases (messages), cached files, and
# account metadata for all Telegram accounts found on this Mac by default.
# --only-account limits account directories only; shared files are still copied.

set -euo pipefail

# ── Colors ────────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'

log()    { echo -e "${CYAN}[INFO]${NC}  $*"; }
ok()     { echo -e "${GREEN}[OK]${NC}    $*"; }
warn()   { echo -e "${YELLOW}[WARN]${NC}  $*"; }
die()    { echo -e "${RED}[ERROR]${NC} $*" >&2; exit 1; }

# ── Config ────────────────────────────────────────────────────────────────────
# --link-dest takes the INNER snapshot dir of a prior backup (e.g.
# `tg_2026-05-25_23-23-06/tg_2026-05-25_23-23-06`). rsync will hardlink any
# file whose content+size+mtime matches the corresponding path under that root
# instead of copying it again — turns a 2.5 GB snapshot into delta-bytes.
BATCH_MODE=false
LINK_DEST_ROOT=""
ONLY_ACCOUNTS=()
_args=()
_skip_next=false
for i in "$@"; do
  if $_skip_next; then
    [[ "$i" != --only-account* ]] || die "Missing --link-dest path before --only-account"
    LINK_DEST_ROOT="$i"
    _skip_next=false
    continue
  fi
  case "$i" in
    --batch)       BATCH_MODE=true ;;
    --link-dest)   _skip_next=true ;;
    --link-dest=*) LINK_DEST_ROOT="${i#--link-dest=}" ;;
    --only-account=*)
      id="${i#--only-account=}"
      [[ -n "$id" && ${#id} -le 20 && "$id" != *[!0123456789]* ]] || die "--only-account requires 1 to 20 ASCII digits"
      for prior in ${ONLY_ACCOUNTS[@]+"${ONLY_ACCOUNTS[@]}"}; do
        [[ "$id" != "$prior" ]] || die "Duplicate --only-account ID"
      done
      ONLY_ACCOUNTS+=("$id")
      ;;
    --only-account*) die "Expected --only-account=ID" ;;
    *)             _args+=("$i") ;;
  esac
done
DEST="${_args[0]:-.}"
TIMESTAMP=$(date +"%Y-%m-%d_%H-%M-%S")
BACKUP_DIR="$DEST/tg_$TIMESTAMP"

# Helper: emit `--link-dest <absolute_path>` if a usable prior dir exists.
# Called per rsync invocation with the SAME relative subpath the current
# rsync is writing to, so the link-dest mirrors the destination layout.
_link_dest_args() {
  local sub="$1"  # e.g. "account-XXX/postbox/db/"
  [[ -n "$LINK_DEST_ROOT" && -d "$LINK_DEST_ROOT/$sub" ]] || return 0
  # rsync wants an absolute path here, otherwise it resolves relative to the
  # destination dir which makes the relative-path arithmetic fragile.
  local abs
  abs=$(cd "$LINK_DEST_ROOT/$sub" 2>/dev/null && pwd) || return 0
  printf -- "--link-dest=%s" "$abs"
}

# Use --progress only when interactive (not batch mode).
#
# --ignore-errors  : keep going past transient I/O errors (e.g. EINTR from
#                    Telegram actively writing files during the rsync).
# --exclude '*_partial.*'  : Telegram writes per-download metadata files
#                    (e.g. *.meta, *.partial) that mutate while the app is
#                    running and aren't useful to back up.
#
# IMPORTANT: do NOT exclude '*-wal' / '*-shm' / '*-journal'. Telegram's
# SQLCipher DB runs in WAL mode and keeps recent writes (new messages,
# secret-chat tombstones, media references) in the -wal file until a
# checkpoint merges them into the main DB. Skipping the WAL silently
# drops the last few minutes / megabytes of activity — exactly the
# rows we want when backing up immediately after a deletion.
RSYNC_OPTS=(
  -a
  --ignore-errors
  --exclude='*_partial.*'
)
if [[ "$BATCH_MODE" == false && "${TG_REDACT:-0}" != "1" ]]; then
  RSYNC_OPTS+=(--progress)
fi

# App Store version (sandboxed) — the one installed on this machine
TG_APPSTORE="$HOME/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram"

# Telegram stores data in different locations depending on source
TG_PATHS=(
  "$TG_APPSTORE"
  "$HOME/Library/Application Support/Telegram Desktop"
  "$HOME/Library/Application Support/Telegram"
)

# Redact tg_<timestamp> segments in paths when TG_REDACT=1
_redact_path() {
    if [[ "${TG_REDACT:-0}" == "1" ]]; then
        echo "<path>"
    else
        echo "$1"
    fi
}

# Mask a personal name when TG_REDACT=1 — keeps first letter of each
# space-separated word and replaces the rest with `*`. Mirrors
# redact.name() in redact.py so terminal output stays consistent.
_redact_name() {
    if [[ "${TG_REDACT:-0}" != "1" ]]; then
        echo "$1"
        return
    fi
    local raw="$1"
    local trimmed="${raw#"${raw%%[! ]*}"}"
    trimmed="${trimmed%"${trimmed##*[! ]}"}"
    if [[ -z "$trimmed" || "$trimmed" == "unknown" || "$trimmed" == "None" ]]; then
        echo "***"
        return
    fi
    local out="" word
    for word in $trimmed; do
        if (( ${#word} <= 1 )); then
            out+="* "
        else
            out+="${word:0:1}$(printf '*%.0s' $(seq 1 $((${#word} - 1)))) "
        fi
    done
    echo "${out% }"
}

# ── Sanity checks ─────────────────────────────────────────────────────────────
if pgrep -x "Telegram" > /dev/null 2>&1 && [[ "$BATCH_MODE" == false ]]; then
  warn "Telegram is currently running."
  warn "The postbox DB may be locked / mid-write."
  read -rp "  It's safer to quit Telegram first. Continue anyway? [y/N] " confirm
  [[ "$confirm" == "y" || "$confirm" == "Y" ]] || die "Aborted. Please quit Telegram and re-run."
fi

# ── Find source ───────────────────────────────────────────────────────────────
SOURCE=""
for path in "${TG_PATHS[@]}"; do
  if [[ -d "$path" ]]; then
    SOURCE="$path"
    break
  fi
done

if [[ -z "$SOURCE" ]]; then
  if [[ "${TG_REDACT:-0}" == "1" ]]; then
    die "No Telegram data directory found; checked paths withheld by --redact"
  else
    die "No Telegram data directory found. Paths checked:\n$(printf '  %s\n' "${TG_PATHS[@]}")"
  fi
fi

log "Found Telegram data at: $(_redact_path "$SOURCE")"

# ── Discover accounts ────────────────────────────────────────────────────────
# App Store layout: <SOURCE>/appstore/account-<id>/postbox/db/db_sqlite
APPSTORE_DIR="$SOURCE/appstore"
if [[ ! -d "$APPSTORE_DIR" ]]; then
  if [[ "${TG_REDACT:-0}" == "1" ]]; then
    die "Expected appstore directory not found; path withheld by --redact"
  else
    die "Expected appstore directory not found at: $APPSTORE_DIR"
  fi
fi

ACCOUNT_DIRS=()
REQUIRED_MEDIA=()
if [[ ${#ONLY_ACCOUNTS[@]} -gt 0 ]]; then
  # Validate the entire selection before creating a snapshot or copying shared files.
  for id in "${ONLY_ACCOUNTS[@]}"; do
    d="$APPSTORE_DIR/account-$id"
    for parent in "$d" "$d/postbox" "$d/postbox/db"; do
      [[ ! -L "$parent" && -d "$parent" ]] || die "Selected account or database directory is missing or linked"
    done
    db_path="$d/postbox/db/db_sqlite"
    [[ ! -L "$db_path" && -f "$db_path" ]] || die "Selected account requires a regular, non-linked db_sqlite file"
    ACCOUNT_DIRS+=("$d")
    # A cache may be absent, but one present at selection must be copied.
    if [[ -d "$d/postbox/media" ]]; then REQUIRED_MEDIA+=("$d"); fi
  done
else
  for d in "$APPSTORE_DIR"/account-*; do
    [[ -d "$d" ]] && ACCOUNT_DIRS+=("$d")
  done
fi

if [[ ${#ACCOUNT_DIRS[@]} -eq 0 ]]; then
  if [[ "${TG_REDACT:-0}" == "1" ]]; then
    die "No account directories found; path withheld by --redact"
  else
    die "No account directories found in $APPSTORE_DIR"
  fi
fi

# Read peerName from accounts-shared-data for nicer labels
# Store as simple list since we can't use associative arrays in sh
ACCOUNT_INFO=""
SHARED_DATA="$APPSTORE_DIR/accounts-shared-data"
if [[ -f "$SHARED_DATA" && ! -L "$SHARED_DATA" ]] && command -v python3 &>/dev/null; then
  ACCOUNT_INFO=$(python3 - "$SHARED_DATA" <<'PYEOF'
import json, sys
try:
    with open(sys.argv[1]) as f:
        data = json.load(f)
except (OSError, ValueError, RecursionError):
    print("Optional account labels are unreadable", file=sys.stderr)
    sys.exit(0)
accounts = data.get('accounts') if isinstance(data, dict) else None
if isinstance(accounts, list):
    for acc in accounts:
        if isinstance(acc, dict) and type(acc.get('id')) is int and isinstance(acc.get('peerName'), str):
            print(f"{acc['id'] % (2**64)}|{acc['peerName']}")
PYEOF
  )
fi

# Helper function to get account name
get_account_name() {
  local dir_id="$1"
  if [[ -n "$ACCOUNT_INFO" ]]; then
    echo "$ACCOUNT_INFO" | grep "^${dir_id}|" | cut -d'|' -f2 || echo "unknown"
  else
    echo "unknown"
  fi
}

log "Found ${#ACCOUNT_DIRS[@]} account(s):"
for d in "${ACCOUNT_DIRS[@]}"; do
  dir_name=$(basename "$d")
  dir_id="${dir_name#account-}"
  label=$(get_account_name "$dir_id")
  safe_label=$(_redact_name "$label")
  db_path="$d/postbox/db/db_sqlite"
  safe_name="$dir_name"
  [[ "${TG_REDACT:-0}" == "1" ]] && safe_name="account-***"
  if [[ -f "$db_path" ]]; then
    db_size=$(du -sh "$db_path" 2>/dev/null | cut -f1)
    log "  $safe_name ($safe_label) — postbox DB: $db_size"
  else
    log "  $safe_name ($safe_label) — no postbox DB found"
  fi
done
echo ""

# ── Create backup ─────────────────────────────────────────────────────────────
mkdir -p "$DEST"
mkdir "$BACKUP_DIR" || die "Snapshot directory already exists or cannot be created"

# 1. Copy accounts-shared-data (account metadata / mapping)
log "Copying account metadata..."
for f in "$APPSTORE_DIR"/{accounts-shared-data,.tempkeyEncrypted,.tempkeyEncrypted.v2}; do
  [[ -f "$f" ]] && cp -p "$f" "$BACKUP_DIR/"
done

# 2. Copy accounts-metadata directory (login tokens, guard DB)
if [[ -d "$APPSTORE_DIR/accounts-metadata" ]]; then
  log "Copying accounts-metadata..."
  mkdir -p "$BACKUP_DIR/accounts-metadata"
  ld_args=(); ld_path=$(_link_dest_args "accounts-metadata/")
  [[ -n "$ld_path" ]] && ld_args=("$ld_path")
  rc=0
  rsync "${RSYNC_OPTS[@]}" ${ld_args[@]+"${ld_args[@]}"} "$APPSTORE_DIR/accounts-metadata/" "$BACKUP_DIR/accounts-metadata/" || rc=$?
  if [[ ${rc:-0} -ne 0 && ${rc:-0} -ne 23 && ${rc:-0} -ne 24 ]]; then
    die "rsync failed with exit code ${rc:-0}"
  fi
fi

# 2b. Copy logs/ — Telegram's MTProto debug logs. Forensic gold: each
# Update.updateNewEncryptedMessage line records file_id + accessHash +
# size + dcId + keyFingerprint even for messages that were later
# deleted from t7. Without these we can't even prove a deleted secret
# message existed (the bytes themselves are truncated as "..." in the
# log, but the metadata is intact). Telegram rotates logs at ~1 MB,
# so they vanish quickly — back them up while you can.
if [[ -d "$APPSTORE_DIR/logs" ]]; then
  log "Copying Telegram MTProto logs..."
  mkdir -p "$BACKUP_DIR/logs"
  ld_args=(); ld_path=$(_link_dest_args "logs/")
  [[ -n "$ld_path" ]] && ld_args=("$ld_path")
  rc=0
  rsync "${RSYNC_OPTS[@]}" ${ld_args[@]+"${ld_args[@]}"} "$APPSTORE_DIR/logs/" "$BACKUP_DIR/logs/" || rc=$?
  if [[ ${rc:-0} -ne 0 && ${rc:-0} -ne 23 && ${rc:-0} -ne 24 ]]; then
    die "rsync failed with exit code ${rc:-0}"
  fi
  ok "  logs copied ($(du -sh "$BACKUP_DIR/logs" 2>/dev/null | cut -f1))"
fi

# 3. For each account: copy postbox DB (messages) + cached files
for d in "${ACCOUNT_DIRS[@]}"; do
  dir_name=$(basename "$d")
  dir_id="${dir_name#account-}"
  label=$(get_account_name "$dir_id")
  safe_label=$(_redact_name "$label")
  echo ""
  safe_name="$dir_name"
  [[ "${TG_REDACT:-0}" == "1" ]] && safe_name="account-***"
  log "━━━ Backing up $safe_name ($safe_label) ━━━"

  acct_backup="$BACKUP_DIR/$dir_name"
  mkdir -p "$acct_backup"

  # 3a. Postbox DB — the encrypted message database + WAL/SHM
  if [[ -d "$d/postbox/db" ]]; then
    log "  Copying postbox database (messages)..."
    mkdir -p "$acct_backup/postbox/db"
    ld_args=(); ld_path=$(_link_dest_args "$dir_name/postbox/db/")
    [[ -n "$ld_path" ]] && ld_args=("$ld_path")
    rc=0
    rsync "${RSYNC_OPTS[@]}" ${ld_args[@]+"${ld_args[@]}"} "$d/postbox/db/" "$acct_backup/postbox/db/" || rc=$?
    # Selected snapshots feed a live archive. A partial database transfer
    # (including its WAL) cannot replace it. Keep legacy best-effort backups.
    if [[ ${#ONLY_ACCOUNTS[@]} -gt 0 ]]; then
      [[ $rc -eq 0 ]] || die "Database transfer incomplete (rsync exit code $rc)"
      [[ -f "$acct_backup/postbox/db/db_sqlite" ]] || die "Database missing after copy"
    fi
    if [[ ${rc:-0} -ne 0 && ${rc:-0} -ne 23 && ${rc:-0} -ne 24 ]]; then
      die "  rsync failed with exit code ${rc:-0}"
    fi
    ok "  postbox DB copied ($(du -sh "$acct_backup/postbox/db" 2>/dev/null | cut -f1))"
  else
    [[ ${#ONLY_ACCOUNTS[@]} -eq 0 ]] || die "Selected database disappeared before copy"
    warn "  No postbox/db found — skipping"
  fi

  # 3b. Postbox media references
  if [[ -d "$d/postbox/media" ]]; then
    log "  Copying postbox media index..."
    mkdir -p "$acct_backup/postbox/media"
    ld_args=(); ld_path=$(_link_dest_args "$dir_name/postbox/media/")
    [[ -n "$ld_path" ]] && ld_args=("$ld_path")
    rc=0
    rsync "${RSYNC_OPTS[@]}" ${ld_args[@]+"${ld_args[@]}"} "$d/postbox/media/" "$acct_backup/postbox/media/" || rc=$?
    # Like the database, media feeds the live view only for selected backups.
    if [[ ${#ONLY_ACCOUNTS[@]} -gt 0 && $rc -ne 0 ]]; then
      die "Media transfer incomplete (rsync exit code $rc)"
    fi
    if [[ ${rc:-0} -ne 0 && ${rc:-0} -ne 23 && ${rc:-0} -ne 24 ]]; then
      die "  rsync failed with exit code ${rc:-0}"
    fi
    ok "  postbox media copied ($(du -sh "$acct_backup/postbox/media" 2>/dev/null | cut -f1))"
  else
    for expected in ${REQUIRED_MEDIA[@]+"${REQUIRED_MEDIA[@]}"}; do
      [[ "$d" != "$expected" ]] || die "Selected media directory disappeared before copy"
    done
  fi

  # 3c. Cached data (peer-specific cached blobs, e.g. profile info)
  if [[ -d "$d/cached" ]]; then
    log "  Copying cached data..."
    mkdir -p "$acct_backup/cached"
    ld_args=(); ld_path=$(_link_dest_args "$dir_name/cached/")
    [[ -n "$ld_path" ]] && ld_args=("$ld_path")
    rc=0
    rsync "${RSYNC_OPTS[@]}" ${ld_args[@]+"${ld_args[@]}"} "$d/cached/" "$acct_backup/cached/" || rc=$?
    if [[ ${rc:-0} -ne 0 && ${rc:-0} -ne 23 && ${rc:-0} -ne 24 ]]; then
      die "  rsync failed with exit code ${rc:-0}"
    fi
    ok "  cached data copied"
  fi

  # 3d. Network stats & notification key
  for extra in network-stats notificationsKey; do
    if [[ -e "$d/$extra" ]]; then
      cp -p "$d/$extra" "$acct_backup/"
    fi
  done
done

# Seal the copied files before any downstream decrypt/parse or archive step.
python3 "$(dirname "${BASH_SOURCE[0]}")/snapshot_manifest.py" create "$BACKUP_DIR"

# ── Summary ──────────────────────────────────────────────────────────────────
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
ok "Backup complete!"
ok "Location: $(_redact_path "$BACKUP_DIR")"
ok "Total size: $(du -sh "$BACKUP_DIR" 2>/dev/null | cut -f1)"
echo ""
if [[ -f "$BACKUP_DIR/.tempkeyEncrypted.v2" ]]; then
  local_saved_path="$(_redact_path "$BACKUP_DIR")"
  warn "Saved .tempkeyEncrypted.v2. It needs the device key from this Mac's Keychain; run decrypt on the Mac that runs Telegram to read it automatically."
  warn "  From the repository root: ./tg-viewer decrypt '$local_saved_path' then ./tg-viewer parse '$local_saved_path'"
  warn "  Start the UI with: ./tg-viewer webui '$local_saved_path/parsed_data'"
  warn "  Do not run 'full' on a saved backup: it backs up live Telegram data first and would create a new snapshot inside this one."
else
  log "Next steps:"
  log "  • From the repository root, run './tg-viewer decrypt' and then './tg-viewer parse' with the backup directory as their argument."
  log "  • Run './tg-viewer webui' with the resulting parsed_data directory."
  log ""
  log "Or simply use: './tg-viewer full' to run the complete workflow automatically"
fi
echo ""

# ── Optional: create a compressed archive ─────────────────────────────────────
if [[ "$BATCH_MODE" == false ]]; then
  read -rp "Also create a .tar.gz archive? [y/N] " compress
  if [[ "$compress" == "y" || "$compress" == "Y" ]]; then
    ARCHIVE="$DEST/tg_$TIMESTAMP.tar.gz"
    log "Compressing..."
    tar -czf "$ARCHIVE" -C "$DEST" "tg_$TIMESTAMP"
    ok "Archive: $(_redact_path "$ARCHIVE") ($(du -sh "$ARCHIVE" | cut -f1))"
  fi
fi
