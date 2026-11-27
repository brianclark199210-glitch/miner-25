#!/bin/bash
# The host's direct exit and extender. No proxy file: a proxy strategy makes
# the extender hint fail with "no direct path".
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
export URNETWORK_STATE_DIR="${DIRECT_STATE_DIR:-$HOME/.urnetwork-direct}"
export URNETWORK_PORT_MAPPING=0
if [[ -f "$URNETWORK_STATE_DIR/proxy" ]]; then
  echo "direct extender refuses a proxy file in $URNETWORK_STATE_DIR" >&2
  exit 1
fi
provider="${PROVIDER:-$HOME/.local/bin/provider}"
if [[ ! -x "$provider" ]]; then
  provider="$HOME/.local/share/urnetwork-provider/bin/urnetwork"
fi
exec "$provider" provide \
  --api_url=https://api.bringyour.com \
  --connect_url=wss://connect.bringyour.com \
  --allow-client-registration \
  --port=0
