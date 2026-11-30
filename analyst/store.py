"""Opslag van alle data als JSON-bestanden in een map (op GitHub: de data-branch).

Elke workflow schrijft zijn eigen bestanden, zodat twee gelijktijdige runs
elkaar niet in de weg zitten:
  planner: calendar.json, news.json, market.json, schedule.json, status.json
  window:  done.json, index.json, reports/<id>.json, window.json
"""
import json
import os
import subprocess
from pathlib import Path


class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "reports").mkdir(exist_ok=True)
        # alleen publiceren (git push) als dat expliciet aan staat
        self.publish_enabled = os.environ.get("ANALIST_PUBLISH") == "1"

    def read(self, name, default=None):
        p = self.root / name
        if not p.exists():
            return default
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def write(self, name, obj):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    # ---------- git ----------

    def _git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.root), *args], check=check,
                              capture_output=True, text=True)

    def pull(self):
        if self.publish_enabled:
            self._git("pull", "-q", "--rebase", "origin", "data", check=False)

    def publish(self, message):
        """Commit en push de data-map. Probeert opnieuw als een andere run net pushte."""
        if not self.publish_enabled:
            return True
        self._git("add", "-A")
        if self._git("diff", "--cached", "--quiet", check=False).returncode == 0:
            print(f"Publiceren '{message}': niets veranderd")
            return True
        self._git("-c", "user.name=github-actions[bot]",
                  "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                  "commit", "-q", "-m", message)
        for attempt in range(5):
            res = self._git("push", "-q", "origin", "HEAD:data", check=False)
            if res.returncode == 0:
                print(f"Gepubliceerd: '{message}'" + (f" (poging {attempt + 1})" if attempt else ""))
                return True
            print(f"Pushen mislukt (poging {attempt + 1}): {res.stderr.strip()[:200]}")
            pull = self._git("pull", "-q", "--rebase", "origin", "data", check=False)
            if pull.returncode != 0:
                print(f"Bijwerken mislukt: {pull.stderr.strip()[:200]}")
        print("WAARSCHUWING: pushen naar de data-branch is niet gelukt")
        return False
