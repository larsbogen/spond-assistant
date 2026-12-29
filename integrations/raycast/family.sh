#!/bin/bash
# @raycast.schemaVersion 1
# @raycast.title Spond · Familieuken
# @raycast.mode fullOutput
# @raycast.packageName Spond
# @raycast.icon 📅
set -euo pipefail
exec "$(dirname "$0")/../raycast-run" family
