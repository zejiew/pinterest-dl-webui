import asyncio
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
DOWNLOADS_ROOT = BASE_DIR / "downloads"

SAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def sanitize_name(name: str, default: str = "pinterest") -> str:
    cleaned = SAFE_NAME_RE.sub("_", (name or "").strip()).strip(". ")
    return cleaned[:80] if cleaned else default


def _candidate_urls(item: Dict[str, str], prefer_original: bool) -> List[str]:
    urls: List[str] = []
    if prefer_original and item.get("orig_url"):
        orig = item["orig_url"]
        urls.append(orig)
        # If orig was synthesized from jpg, sometimes original on Pinterest is png or webp
        if "/originals/" in orig and orig.lower().endswith(".jpg"):
            urls.append(orig[:-4] + ".png")
            urls.append(orig[:-4] + ".webp")
    for key in ("fallback_url", "thumb_url"):
        u = item.get(key)
        if u and u not in urls:
            urls.append(u)
    return urls


@dataclass
class DownloadTask:
    task_id: str
    folder: Path
    total: int
    completed: int = 0
    failed: int = 0
    status: str = "running"  # running | done
    current_file: str = ""
    errors: List[str] = field(default_factory=list)


class DownloadManager:
    """Manages concurrent batch downloads of Pinterest images."""

    def __init__(self) -> None:
        DOWNLOADS_ROOT.mkdir(parents=True, exist_ok=True)
        self.tasks: Dict[str, DownloadTask] = {}

    def start_download(
        self,
        items: List[Dict[str, str]],
        subfolder: str = "pinterest",
        prefer_original: bool = True,
    ) -> DownloadTask:
        task_id = uuid.uuid4().hex[:10]
        target_dir = DOWNLOADS_ROOT / sanitize_name(subfolder, "pinterest")
        target_dir.mkdir(parents=True, exist_ok=True)

        task = DownloadTask(task_id=task_id, folder=target_dir, total=len(items))
        self.tasks[task_id] = task
        asyncio.create_task(self._run_task(task, items, prefer_original))
        return task

    async def _run_task(
        self,
        task: DownloadTask,
        items: List[Dict[str, str]],
        prefer_original: bool,
    ) -> None:
        semaphore = asyncio.Semaphore(6)
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.pinterest.com/",
        }

        async with httpx.AsyncClient(headers=headers, timeout=30.0, follow_redirects=True) as client:
            async def download_one(idx: int, item: Dict[str, str]) -> None:
                async with semaphore:
                    pin_id = sanitize_name(str(item.get("id") or idx), f"pin_{idx}")
                    title_part = sanitize_name(item.get("title") or "", "")
                    candidates = _candidate_urls(item, prefer_original)

                    saved = False
                    last_err = ""
                    for url in candidates:
                        try:
                            resp = await client.get(url)
                            if resp.status_code == 200 and resp.content:
                                ext = Path(urlparse(url).path).suffix.lower()
                                if ext not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
                                    ctype = resp.headers.get("content-type", "")
                                    if "png" in ctype:
                                        ext = ".png"
                                    elif "webp" in ctype:
                                        ext = ".webp"
                                    elif "gif" in ctype:
                                        ext = ".gif"
                                    else:
                                        ext = ".jpg"

                                filename = f"{pin_id}_{title_part}{ext}" if title_part else f"{pin_id}{ext}"
                                filepath = task.folder / filename
                                # Avoid overwriting different pins with same truncated name
                                if filepath.exists() and filepath.stat().st_size == len(resp.content):
                                    saved = True
                                    task.current_file = filename
                                    break
                                filepath.write_bytes(resp.content)
                                task.current_file = filename
                                saved = True
                                break
                            last_err = f"HTTP {resp.status_code} ({url})"
                        except Exception as exc:
                            last_err = str(exc)

                    if saved:
                        task.completed += 1
                    else:
                        task.failed += 1
                        task.errors.append(f"{pin_id}: {last_err}")

            await asyncio.gather(*(download_one(i, it) for i, it in enumerate(items, 1)))

        task.status = "done"

    def get_task(self, task_id: str) -> Optional[DownloadTask]:
        return self.tasks.get(task_id)
