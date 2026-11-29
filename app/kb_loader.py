import csv
import io
import json
import logging
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)


class KBLoader:
    """Loads gym knowledge base from an optional CSV URL or local JSON with 5-min TTL cache."""

    def __init__(
        self,
        json_path: str | Path,
        csv_url: str = "",
        ttl_seconds: int = 300,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.json_path = Path(json_path)
        self.csv_url = csv_url.strip()
        self.ttl_seconds = ttl_seconds
        self._client = client
        self._cached_text: str | None = None
        self._expires_at: float = 0.0

    def clear_cache(self) -> None:
        self._cached_text = None
        self._expires_at = 0.0

    async def _fetch_csv_text(self) -> str | None:
        if not self.csv_url:
            return None
        try:
            if self._client is not None:
                resp = await self._client.get(
                    self.csv_url, follow_redirects=True, timeout=5.0
                )
            else:
                async with httpx.AsyncClient(follow_redirects=True, timeout=5.0) as client:
                    resp = await client.get(self.csv_url)
            resp.raise_for_status()
            rows = [
                " | ".join(cell.strip() for cell in row if cell.strip())
                for row in csv.reader(io.StringIO(resp.text))
                if any(cell.strip() for cell in row)
            ]
            return "\n".join(rows) if rows else None
        except Exception as exc:
            logger.warning("Failed to fetch KB CSV from %s; falling back to local JSON: %s", self.csv_url, exc)
            return None

    def _load_local_json_text(self) -> str:
        data = json.loads(self.json_path.read_text(encoding="utf-8"))
        return json.dumps(data, ensure_ascii=False, indent=2)

    async def get_kb_text(self) -> str:
        now = time.monotonic()
        if self._cached_text is not None and now < self._expires_at:
            return self._cached_text

        text = await self._fetch_csv_text()
        if not text:
            text = self._load_local_json_text()

        self._cached_text = text
        self._expires_at = now + self.ttl_seconds
        return text
