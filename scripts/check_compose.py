"""Regression: assert Docker Compose's actual parsed tmpfs, not YAML text."""

import json
import os
from pathlib import Path
import subprocess
import tempfile

with tempfile.TemporaryDirectory(
    dir=os.environ["WORMHOLE_TEST_TMPDIR"], prefix="compose-fixture-"
) as temporary:
    fixture = Path(temporary)
    empty = fixture / "empty.env"
    empty.write_text("")
    env = {
        **os.environ,
        "WORMHOLE_SECRET_KEY": "synthetic-compose-secret-not-real",
        "WORMHOLE_ARCHIVE_ID": "4" * 32,
        "WORMHOLE_STATE_PATH": str(fixture),
        "WORMHOLE_ARCHIVE_PATH": str(fixture),
    }
    result = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(empty),
            "-f",
            "compose.yaml",
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    print(result.stdout)
    print(result.stderr)
    result.check_returncode()
    data = json.loads(result.stdout)
    for name in ("portal", "admin"):
        assert data["services"][name]["tmpfs"] == ["/tmp:size=64m,mode=1777"], data[
            "services"
        ][name]["tmpfs"]
    print("Both actual Compose tmpfs entries preserve comma options as one mount")
