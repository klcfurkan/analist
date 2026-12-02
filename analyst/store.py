"""Opslag van alle data als JSON-bestanden in een map (op GitHub: de data-branch).

Elke workflow schrijft zijn eigen bestanden, zodat twee gelijktijdige runs
elkaar niet in de weg zitten:
  planner: calendar.json, news.json, market.json, schedule.json, status.json
  window:  done.json, index.json, reports/<id>.json, window.json, tracker.json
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

    _IDENT = {"GIT_AUTHOR_NAME": "github-actions[bot]", "GIT_COMMITTER_NAME": "github-actions[bot]",
              "GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
              "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com"}

    def _git(self, *args, check=True):
        # vaste identiteit: ook rebase en autostash maken commits en falen anders op een kale runner
        return subprocess.run(["git", "-C", str(self.root), *args], check=check,
                              capture_output=True, text=True, env={**os.environ, **self._IDENT})

    def _clean_rebase(self):
        """Een vastgelopen rebase afbreken, anders mislukt daarna elke pull en push."""
        if (self.root / ".git" / "rebase-merge").exists() or (self.root / ".git" / "rebase-apply").exists():
            self._git("rebase", "--abort", check=False)

    def _sync(self):
        """Haalt de laatste data-branch op en zet eigen commits erbovenop.

        --autostash: niet-gecommitte bestanden (bijv. window.json) blokkeren de pull niet.
        -X theirs: bij een conflict wint de eigen, nieuwere versie van het bestand.
        """
        self._clean_rebase()
        r = self._git("pull", "-q", "--rebase", "--autostash", "-X", "theirs", "origin", "data", check=False)
        if r.returncode != 0:
            print(f"Bijwerken mislukt: {r.stderr.strip()[:300]}")
            self._clean_rebase()
        return r.returncode == 0

    def pull(self):
        if self.publish_enabled:
            self._sync()

    def publish(self, message):
        """Commit en push de data-map. Probeert opnieuw als een andere run net pushte."""
        if not self.publish_enabled:
            return True
        self._clean_rebase()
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
            self._sync()
        print("WAARSCHUWING: pushen naar de data-branch is niet gelukt")
        return False
