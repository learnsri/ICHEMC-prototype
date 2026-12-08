"""No dead links, missing assets or server errors reachable from any role's pages."""
import re

import pytest

from tests.conftest import Client

ROLES = [None, "participant", "author", "reviewer1", "editor", "admin"]
SEEDS = ["/", "/dashboard", "/admin", "/editor/submissions", "/submissions", "/reviews", "/inbox", "/help", "/connections", "/conferences", "/journals"]
SKIP = ("/auth/logout", "/demo/", "/static/", "/admin/demo/reset?", "mailto:")


@pytest.mark.parametrize("who", ROLES)
def test_every_reachable_link_and_asset_resolves(app, who):
    c = Client(app)
    if who:
        c.switch(who)
    seen, todo, problems = set(), list(SEEDS), []
    while todo and len(seen) < 700:
        path = todo.pop(0)
        if path in seen:
            continue
        seen.add(path)
        r = c.get(path)
        if r.status_code >= 500 or (r.status_code == 404 and path not in SEEDS and "/verify/" not in path):
            problems.append((path, r.status_code))
            continue
        if r.status_code != 200 or "text/html" not in r.content_type:
            continue
        html = r.get_data(as_text=True)
        for ref in re.findall(r'(?:href|src)="(/[^"#]*)"', html):
            if ref.startswith("//") or any(ref.startswith(s) for s in SKIP) or ref in seen:
                continue
            if ref.startswith(("/static", "/media")):
                seen.add(ref)
                sr = c.get(ref)
                if sr.status_code not in (200, 302):
                    problems.append((ref, sr.status_code))
                continue
            todo.append(ref)
    assert not problems, problems[:10]
    assert len(seen) > 20
