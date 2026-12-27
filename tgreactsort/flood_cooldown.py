"""Respect Telegram's server-specified FLOOD_WAIT and increase delay for repeated limits."""
import json
import time
from pathlib import Path


class FloodCooldown:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.until = 0.0
        self.last_flood = 0.0
        self.streak = 0
        if self.path and self.path.exists():
            try:
                data = json.loads(self.path.read_text())
                self.until = float(data['until'])
                self.last_flood = float(data['last_flood'])
                self.streak = int(data['streak'])
            except (ValueError, KeyError, TypeError):
                pass

    def record(self, server_seconds):
        now = time.time()
        self.streak = self.streak + 1 if now - self.last_flood < 600 else 1
        self.last_flood = now
        # Telegram specifies the minimum wait. Repeated short waits get a local backoff of
        # 60, 120, 240, and finally 300 seconds, with the server's longer value always honored.
        backoff = min(300, 30 * 2 ** min(self.streak - 1, 4)) if self.streak > 1 else 0
        self.until = max(self.until, now + max(1, server_seconds, backoff) + 2)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'until': self.until, 'last_flood': self.last_flood, 'streak': self.streak}))
            temporary.chmod(0o600)
            temporary.replace(self.path)
        return self.until

    def remaining(self):
        return max(0.0, self.until - time.time())
