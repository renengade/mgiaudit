#!/bin/sh
set -eu

log() { printf '[mgiaudit] %s\n' "$*"; }
fail() { printf '[mgiaudit] ERROR: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || fail "$2"; }

need docker "Docker is required: https://docs.docker.com/get-docker/"
need curl "curl is required."
need tar "tar is required."
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is required (docker compose)."
docker info >/dev/null 2>&1 || fail "Docker daemon is not running or current user cannot access it."

install_dir="${MGIAUDIT_INSTALL_DIR:-$HOME/.mgiaudit-install}"
repo="${MGIAUDIT_REPO:-https://github.com/renengade/mgiaudit}"
ref="${MGIAUDIT_REF:-main}"
repo="${repo%/}"
archive_url="$repo/archive/$ref.tar.gz"

tmp_dir="$(mktemp -d "${TMPDIR:-/tmp}/mgiaudit-install.XXXXXX")"
cleanup() { rm -rf "$tmp_dir"; }
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

log "Downloading MGI Audit ($ref)..."
curl -fsSL "$archive_url" -o "$tmp_dir/source.tar.gz" || fail "Failed to download $archive_url"
mkdir -p "$tmp_dir/extract"
tar -xzf "$tmp_dir/source.tar.gz" -C "$tmp_dir/extract" || fail "Failed to extract the downloaded archive."

src_dir=""
for candidate in "$tmp_dir/extract"/*; do
    if [ -d "$candidate" ]; then
        src_dir="$candidate"
        break
    fi
done
[ -n "$src_dir" ] || fail "Downloaded archive is empty."
[ -f "$src_dir/docker-compose.yml" ] || fail "docker-compose.yml not found in the downloaded archive."

mkdir -p "$install_dir"
log "Installing to $install_dir..."
cp -R "$src_dir/." "$install_dir/"

env_file="$install_dir/.env"
if [ ! -f "$env_file" ]; then
    [ -f "$install_dir/.env.example" ] || fail ".env.example not found in the downloaded archive."
    cp "$install_dir/.env.example" "$env_file"
    log "Created $env_file (edit it to change port/auth settings)."
else
    log "Keeping existing $env_file."
fi

port=8080
configured_port="$(sed -n 's/^[[:space:]]*MGIAUDIT_HTTP_PORT[[:space:]]*=[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$env_file" | tail -n 1)"
if [ -n "$configured_port" ]; then
    port="$configured_port"
fi

log "Pulling published image..."
(cd "$install_dir" && docker compose pull) || fail "docker compose pull failed. Check access to ghcr.io/renengade/mgiaudit:latest."
log "Starting containers..."
(cd "$install_dir" && docker compose up -d) || fail "docker compose up failed."

log "Waiting for http://127.0.0.1:$port/api/health ..."
ready=0
attempt=0
while [ "$attempt" -lt 60 ]; do
    if curl -fsS --max-time 3 "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then
        ready=1
        break
    fi
    attempt=$((attempt + 1))
    sleep 2
done

if [ "$ready" -ne 1 ]; then
    (cd "$install_dir" && docker compose logs --tail=100 app proxy sandbox) || true
    fail "Service did not become healthy. Check: cd \"$install_dir\" && docker compose logs -f app sandbox"
fi

cat <<EOF
[mgiaudit] Ready: http://127.0.0.1:$port
[mgiaudit] Install dir: $install_dir
[mgiaudit] Config: $env_file
[mgiaudit] Logs: cd "$install_dir" && docker compose logs -f app sandbox
[mgiaudit] Stop: cd "$install_dir" && docker compose down
EOF
