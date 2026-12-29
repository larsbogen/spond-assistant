import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "integrations"


@pytest.mark.parametrize("command", ["family", "deadlines", "transport", "coach", "morning"])
def test_script_commands_are_read_only(tmp_path, command):
    home = tmp_path / "fake home"
    config = home / ".config" / "spond-assistant"
    config.mkdir(parents=True)
    (config / "use-apple-calendar").touch()
    cli = home / "spond"
    cli.write_text("""#!/bin/bash
set -eu
[[ "$SPOND_READ_ONLY" == true && -z "${TODOIST_API_TOKEN:-}" && -z "${MCP_AUTH_TOKEN:-}" ]]
printf '%s\\n' "$@"
""")
    cli.chmod(0o700)
    script = ROOT / "raycast" / f"{command}.sh"
    assert "@raycast.mode fullOutput" in script.read_text() and os.access(script, os.X_OK)
    env = {
        "HOME": str(home),
        "PATH": "/bin:/usr/bin",
        "SPOND_CLI": str(cli),
        "SPOND_USERNAME": "u",
        "SPOND_PASSWORD": "p",
        "SPOND_READ_ONLY": "false",
        "TODOIST_API_TOKEN": "fake",
        "MCP_AUTH_TOKEN": "fake",
    }
    result = subprocess.run(
        [script, "test team", "--confirm"], text=True, capture_output=True, env=env, check=True
    )
    args = result.stdout.splitlines()
    expected = [command]
    if command == "coach":
        expected.append("--group=test team")
    expected.append("--text")
    if command in {"transport", "morning"}:
        expected.append("--apple-calendar")
    assert args == expected
    invalid = subprocess.run(
        [ROOT / "raycast-run", "message", "--confirm"], capture_output=True, env=env
    )
    assert invalid.returncode == 64
