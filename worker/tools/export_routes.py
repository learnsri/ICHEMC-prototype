"""Dump the Flask url_map (reference implementation) to worker/src/gen/routes.json."""
import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from ichemc import create_app

app = create_app({"INSTANCE_DIR": tempfile.mkdtemp(prefix="ichemc-routes-")})
rules = []
for r in sorted(app.url_map.iter_rules(), key=lambda r: r.rule):
    if r.endpoint == "static":
        continue
    rules.append({"endpoint": r.endpoint, "rule": r.rule, "methods": sorted(m for m in r.methods if m not in ("HEAD", "OPTIONS")),
                  "defaults": r.defaults or {}})
out = Path(__file__).resolve().parents[1] / "src" / "gen" / "routes.json"
out.write_text(json.dumps(rules, indent=1), encoding="utf-8")
print(len(rules), "rules ->", out)
