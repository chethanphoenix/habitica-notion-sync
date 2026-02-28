#!/usr/bin/env python3
"""Write .env from env.json (flat key-value). Used by VS Code launch preLaunchTask."""
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
env_json = root / "env.json"
env_file = root / ".env"

if not env_json.exists():
    print(f"env.json not found at {env_json}", file=sys.stderr)
    sys.exit(1)

data = json.loads(env_json.read_text())
if not isinstance(data, dict):
    print("env.json must be a JSON object (key-value).", file=sys.stderr)
    sys.exit(1)

lines = []
for k, v in data.items():
    if v is None:
        v = ""
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    lines.append(f'{k}="{s}"')
env_file.write_text("\n".join(lines) + "\n")
print(f"Wrote {len(lines)} vars to .env from env.json")
