"""Atomic page-level cache for derived eligibility table rows."""

from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import pymupdf


TABLE_VERSION = "eligibility-grid-2"


class TableCache:
    def __init__(self, directory: Path, document_sha256: str, *, version: str = TABLE_VERSION, configuration: str = "grid-text-v1"):
        if not re.fullmatch(r"[a-f0-9]{64}", document_sha256):
            raise ValueError("Invalid document digest for table cache")
        fingerprint = sha256(f"{version}:{pymupdf.VersionBind}:{configuration}".encode()).hexdigest()[:20]
        self.directory = directory / document_sha256 / fingerprint

    def get(self, page: int) -> list[str] | None:
        try:
            path = self.directory / f"{page}.json"
            if path.stat().st_size > 2_000_000:
                return None
            rows = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(rows, list) and all(isinstance(row, str) for row in rows):
                return rows
        except (OSError, ValueError):
            pass
        return None

    def put(self, page: int, rows: list[str]) -> None:
        temporary = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.directory, suffix=".tmp", delete=False, mode="w", encoding="utf-8") as handle:
                temporary = Path(handle.name)
                json.dump(rows, handle, ensure_ascii=False)
            temporary.replace(self.directory / f"{page}.json")
        except OSError:
            # The original PDF remains authoritative if caching is unavailable.
            pass
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass


def table_strategy(page, paths, text: str) -> str | None:
    horizontal, vertical = set(), set()
    for path in paths:
        for item in path["items"]:
            if item[0] == "re":
                rect = item[1]
                if rect.width >= 14 and rect.height >= 4:
                    horizontal.update((round(rect.y0), round(rect.y1)))
                    vertical.update((round(rect.x0), round(rect.x1)))
            elif item[0] == "l":
                a, b = item[1:3]
                if abs(a.y - b.y) < 1 and abs(a.x - b.x) >= 14:
                    horizontal.add(round(a.y))
                if abs(a.x - b.x) < 1 and abs(a.y - b.y) >= 8:
                    vertical.add(round(a.x))
    if len(horizontal) >= 2 and len(vertical) >= 2:
        return "lines"
    if not re.search(r"\b(?:criteria|threshold|minimum|turnover|qualification)\b", text, re.I):
        return None
    lines = {}
    for word in page.get_text("words"):
        lines.setdefault(round(word[1] / 3), []).append(word)
    anchors = {}
    for words in lines.values():
        words.sort()
        for index, word in enumerate(words[1:], 1):
            if word[0] - words[index - 1][2] >= 25:
                key = round(word[0] / 5)
                anchors[key] = anchors.get(key, 0) + 1
    return "text" if any(count >= 3 for count in anchors.values()) else None
