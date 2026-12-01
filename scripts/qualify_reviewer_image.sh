#!/usr/bin/env bash
set -euo pipefail
image=${1:?Pass the image reference}
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/wh-release.XXXXXX")
vol=$(docker volume create --label purpose=wormhole-reviewer-release-test)
trap 'docker volume rm "$vol" >/dev/null' EXIT
chmod 0755 "$work"
cp scripts/reviewer_container_probe.py "$work/"
python3 - "$work/source-inventory.json" <<'PY'
import hashlib
import json
from pathlib import Path
import sys
files = [Path(p) for p in ('manage.py', 'pyproject.toml', 'uv.lock')]
for root in ('core', 'wormhole', 'static', 'templates'):
    files.extend(p for p in sorted(Path(root).rglob('*')) if p.is_file() and '__pycache__' not in p.parts)
rows = []
for path in files:
    data = path.read_bytes()
    rows.append(dict(path=path.as_posix(), bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
Path(sys.argv[1]).write_text(json.dumps({'files': rows}))
PY
chmod 0644 "$work/"*
id=$(docker image inspect --format '{{.Id}}' "$image")
[[ "$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Config.User}}' "$id")" == 'linux/amd64 10001:10001' ]]
base=(--rm --pull never --platform linux/amd64 --network none --read-only --cap-drop ALL --security-opt no-new-privileges --mount "type=volume,src=$vol,dst=/fixture")
docker run "${base[@]}" --user 0:0 --cap-add CHOWN --cap-add FOWNER "$id" sh -euc 'test -z "$(ls -A /fixture)"; mkdir -p /fixture/state /fixture/archive/incoming/movies /fixture/curated /fixture/trash; printf "%032d\n" 0 | tr 0 3 > /fixture/archive/.wormhole-archive-id; chown -R 10001:10001 /fixture'
for mode in exercise fresh; do
  docker run "${base[@]}" --tmpfs /tmp:rw,nosuid,nodev,mode=1777 --mount "type=bind,src=$work,dst=/qualification,readonly" "$id" python /qualification/reviewer_container_probe.py "$mode"
done
