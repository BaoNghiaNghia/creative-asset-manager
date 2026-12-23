#!/usr/bin/env bash
# Manage scoped Bearer credentials for the CAM Stateless Streamable HTTP MCP server.

if [[ "${BASH_SOURCE[0]}" != "$0" ]]; then
  echo "ERROR: Do not source this script. Run it directly with sudo." >&2
  return 2
fi

set -Eeuo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="${CAM_PRODUCTION_ENV_FILE:-/etc/creative-asset-manager/production.env}"
PYTHON=""

usage() {
  cat <<'EOF'
Usage:
  sudo scripts/cam-mcp-key.sh create --name "ClientName" [options]
  sudo scripts/cam-mcp-key.sh list [--tenant-id ID]
  sudo scripts/cam-mcp-key.sh revoke <CREDENTIAL_ID> [--reason TEXT]

Options for create:
  --name TEXT               Friendly label for the AI client or system (required)
  --permissions CSV         Default: assets.read,search.read
  --rate-limit N            Requests per minute (1..1200, default: 60)
  --expires-in-days N       Optional TTL in days
  --tenant-id ID            Explicit tenant ID (auto-detected when omitted)
  --tenant-slug SLUG        Explicit tenant slug
  --user-id ID              Explicit owner user ID (auto-detected when omitted)
  --user-email EMAIL        Explicit owner user email
  --dry-run                 Preview without writing to PostgreSQL
  --json                    Print raw JSON instead of formatted setup snippet
EOF
}

if (($# == 0)) || [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ ! -f "$ENV_FILE" ]]; then
  if [[ -f "$ROOT/.env.local" ]]; then
    ENV_FILE="$ROOT/.env.local"
  elif [[ -f "$ROOT/.env" ]]; then
    ENV_FILE="$ROOT/.env"
  else
    ENV_FILE=""
  fi
fi

for candidate in "$ROOT/apps/api/.venv/bin/python" "$ROOT/.venv/bin/python"; do
  if [[ -x "$candidate" ]]; then
    PYTHON="$candidate"
    break
  fi
done

[[ -n "$PYTHON" ]] || {
  echo "ERROR: CAM Python virtual environment not found under $ROOT." >&2
  exit 1
}

SUBCOMMAND="$1"
shift

CLI_ARGS=()
case "$SUBCOMMAND" in
  create|create-key)
    CLI_ARGS+=(create-key --auto-owner)
    HAS_DRY_RUN=false
    HAS_CONFIRM=false
    HAS_JSON=false
    HAS_PRETTY=false
    while (($#)); do
      case "$1" in
        --dry-run) HAS_DRY_RUN=true; CLI_ARGS+=("$1"); shift ;;
        --confirm) HAS_CONFIRM=true; CLI_ARGS+=("$1"); shift ;;
        --json) HAS_JSON=true; shift ;;
        --pretty) HAS_PRETTY=true; CLI_ARGS+=("$1"); shift ;;
        *) CLI_ARGS+=("$1"); shift ;;
      esac
    done
    if [[ "$HAS_DRY_RUN" == false && "$HAS_CONFIRM" == false ]]; then
      CLI_ARGS+=(--confirm)
    fi
    if [[ "$HAS_JSON" == false && "$HAS_PRETTY" == false ]]; then
      CLI_ARGS+=(--pretty)
    fi
    ;;
  list|list-keys)
    CLI_ARGS+=(list-keys "$@")
    ;;
  revoke|revoke-key)
    CLI_ARGS+=(revoke-key)
    HAS_CONFIRM=false
    if (($# > 0)) && [[ "$1" != -* ]]; then
      CLI_ARGS+=(--credential-id "$1")
      shift
    fi
    while (($#)); do
      if [[ "$1" == "--confirm" ]]; then
        HAS_CONFIRM=true
      fi
      CLI_ARGS+=("$1")
      shift
    done
    if [[ "$HAS_CONFIRM" == false ]]; then
      CLI_ARGS+=(--confirm)
    fi
    ;;
  *)
    echo "ERROR: Unknown command: $SUBCOMMAND" >&2
    usage >&2
    exit 2
    ;;
esac

CAM_PROJECT_ROOT="$ROOT" CAM_ENV_FILE="$ENV_FILE" exec "$PYTHON" - "${CLI_ARGS[@]}" <<'PYLAUNCHER'
import os
from pathlib import Path
import sys

project_root = Path(os.environ["CAM_PROJECT_ROOT"]).resolve()
env_file = os.environ.get("CAM_ENV_FILE", "").strip()
if env_file:
    env_path = Path(env_file).resolve(strict=True)
    tools_dir = project_root.joinpath("deploy", "tools")
    sys.path.insert(0, str(tools_dir))
    from production_env import parse_environment_file, validate_file_security

    if os.geteuid() == 0 and env_path.stat().st_uid == 0:
        validate_file_security(env_path, expected_owner_uid=0)
    for key, value in parse_environment_file(env_path).items():
        os.environ.setdefault(key, value)

sys.path.insert(0, str(project_root.joinpath("apps", "api")))
from app.operations.mcp_cli import main

raise SystemExit(main(sys.argv[1:]))
PYLAUNCHER
