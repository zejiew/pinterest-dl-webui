import asyncio
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from playwright.async_api import async_playwright, BrowserContext, Page, Response

BASE_DIR = Path(__file__).resolve().parent.parent
PROFILE_DIR = BASE_DIR / "browser_profile"

PINIMG_SIZE_RE = re.compile(r"/(236x|474x|564x|736x|1200x|originals)/")
PIN_ID_HREF_RE = re.compile(r"/pin/(\d+)")
AVATAR_SKIP_RE = re.compile(r"/(30x30|50x50|75x75|140x140_RS)/|user_avatar|default_avatar", re.I)


def detect_browser_channel() -> Optional[str]:
    """Detect installed Chromium-based browser channel on Windows."""
    edge_paths = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    chrome_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    if any(os.path.exists(p) for p in edge_paths):
        return "msedge"
    if any(os.path.exists(p) for p in chrome_paths):
        return "chrome"
    return None


def upgrade_pinimg_url(url: str, target_size: str = "originals") -> str:
    """Upgrade a pinimg.com URL to a target resolution (e.g. originals or 736x)."""
    if not url or "pinimg.com" not in url:
        return url
    return PINIMG_SIZE_RE.sub(f"/{target_size}/", url, count=1)


def _extract_pins_from_json(obj: Any, found: Dict[str, Dict[str, Any]]) -> None:
    """Recursively walk Pinterest API JSON to extract pin objects."""
    if isinstance(obj, dict):
        images = obj.get("images")
        if isinstance(images, dict) and ("orig" in images or "736x" in images or "564x" in images):
            orig_info = images.get("orig") or images.get("736x") or images.get("564x") or images.get("474x")
            thumb_info = images.get("564x") or images.get("474x") or images.get("736x") or orig_info
            if isinstance(orig_info, dict) and orig_info.get("url"):
                orig_url = orig_info["url"]
                thumb_url = thumb_info["url"] if isinstance(thumb_info, dict) and thumb_info.get("url") else orig_url
                pin_id = str(obj.get("id") or "")
                key = pin_id or orig_url.split("/")[-1]
                title = (
                    obj.get("grid_title")
                    or obj.get("title")
                    or obj.get("description")
                    or obj.get("seo_alt_text")
                    or ""
                )
                if isinstance(title, str):
                    title = title.strip()[:120]
                else:
                    title = ""
                found[key] = {
                    "id": pin_id or key,
                    "thumb_url": thumb_url,
                    "orig_url": orig_url,
                    "fallback_url": (images.get("736x") or {}).get("url") or thumb_url,
                    "title": title,
                    "width": orig_info.get("width") or 0,
                    "height": orig_info.get("height") or 0,
                    "pin_url": f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else "",
                    "source": "api",
                }
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _extract_pins_from_json(v, found)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _extract_pins_from_json(item, found)


def _extract_boards_from_json(obj: Any, found: Dict[str, Dict[str, Any]]) -> None:
    """Recursively walk Pinterest API JSON to extract board objects."""
    if isinstance(obj, dict):
        if obj.get("type") == "board" or (
            "pin_count" in obj and "url" in obj and "name" in obj and isinstance(obj.get("url"), str)
        ):
            board_url = obj.get("url", "")
            if board_url.startswith("/"):
                board_url = "https://www.pinterest.com" + board_url
            board_id = str(obj.get("id") or board_url)
            cover = ""
            for cover_key in ("image_cover_hd_url", "image_cover_url", "image_thumbnail_url"):
                if isinstance(obj.get(cover_key), str) and obj.get(cover_key):
                    cover = obj[cover_key]
                    break
            if not cover and isinstance(obj.get("cover_images"), list) and obj["cover_images"]:
                first = obj["cover_images"][0]
                if isinstance(first, dict):
                    cover = first.get("url", "")
            if not cover and isinstance(obj.get("pin_thumbnail_urls"), list) and obj["pin_thumbnail_urls"]:
                cover = obj["pin_thumbnail_urls"][0]

            if board_url and obj.get("name"):
                found[board_id] = {
                    "id": board_id,
                    "name": obj["name"],
                    "url": board_url,
                    "pin_count": obj.get("pin_count", 0),
                    "cover_url": cover,
                }
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _extract_boards_from_json(v, found)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _extract_boards_from_json(item, found)


class BrowserManager:
    """Manages Playwright persistent browser context for Pinterest auth and extraction."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._channel = detect_browser_channel()
        self._login_playwright = None
        self._login_context: Optional[BrowserContext] = None
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    @property
    def is_login_browser_open(self) -> bool:
        return self._login_context is not None

    async def _launch_context(self, headless: bool = True) -> Tuple[Any, BrowserContext]:
        pw = await async_playwright().start()
        args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
        ]
        if headless:
            # Pinterest returns HTTP 429 to headless fingerprints; use an off-screen real window.
            args.extend(["--window-position=-2400,-2400", "--window-size=1366,900"])
        kwargs: Dict[str, Any] = {
            "user_data_dir": str(PROFILE_DIR),
            "headless": False,
            "viewport": {"width": 1366, "height": 900},
            "args": args,
        }
        if self._channel:
            kwargs["channel"] = self._channel
        context = await pw.chromium.launch_persistent_context(**kwargs)
        return pw, context

    async def close_login_browser(self) -> None:
        if self._login_context is not None:
            try:
                await self._login_context.close()
            except Exception:
                pass
            self._login_context = None
        if self._login_playwright is not None:
            try:
                await self._login_playwright.stop()
            except Exception:
                pass
            self._login_playwright = None

    async def open_login_browser(self) -> Dict[str, Any]:
        """Open a visible browser window for the user to log in to Pinterest."""
        async with self._lock:
            await self.close_login_browser()
            pw, context = await self._launch_context(headless=False)
            self._login_playwright = pw
            self._login_context = context

            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto("https://www.pinterest.com/login/", wait_until="domcontentloaded", timeout=30000)

            def _on_close(_ctx: Any) -> None:
                self._login_context = None

            context.on("close", _on_close)
            return {
                "status": "opened",
                "message": "已在弹出的浏览器中打开 Pinterest 登录页，请完成登录后点击“检测登录状态”或关闭浏览器窗口。",
            }

    async def check_auth_status(self) -> Dict[str, Any]:
        """Check if the persistent profile has an authenticated Pinterest session."""
        async with self._lock:
            # If user still has the login window open, inspect it without closing it
            if self._login_context is not None:
                try:
                    cookies = await self._login_context.cookies("https://www.pinterest.com")
                    is_auth = any(c["name"] == "_auth" and c["value"] == "1" for c in cookies)
                    if is_auth:
                        # Close login window cleanly once authenticated? Let's keep or report
                        return {
                            "logged_in": True,
                            "login_window_open": True,
                            "username": await self._detect_username_from_context(self._login_context),
                        }
                    return {
                        "logged_in": False,
                        "login_window_open": True,
                        "username": None,
                    }
                except Exception:
                    await self.close_login_browser()

            pw, context = await self._launch_context(headless=True)
            try:
                cookies = await context.cookies("https://www.pinterest.com")
                is_auth = any(c["name"] == "_auth" and c["value"] == "1" for c in cookies)
                username = None
                if is_auth:
                    username = await self._detect_username_from_context(context)
                return {
                    "logged_in": is_auth,
                    "login_window_open": False,
                    "username": username,
                }
            finally:
                await context.close()
                await pw.stop()

    async def _detect_username_from_context(self, context: BrowserContext) -> Optional[str]:
        """Try to detect the logged-in user's Pinterest username via /me/ redirect."""
        page = await context.new_page()
        detected_username: Optional[str] = None
        try:
            await page.goto("https://www.pinterest.com/me/", wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(2000)
            path = urlparse(page.url).path.strip("/")
            if path:
                slug = path.split("/")[0]
                if slug and slug not in ("login", "me", "settings", "business", "ideas"):
                    detected_username = slug
        except Exception:
            pass
        finally:
            await page.close()
        return detected_username

    async def logout(self) -> Dict[str, Any]:
        """Clear saved browser profile to log out."""
        import shutil

        async with self._lock:
            await self.close_login_browser()
            if PROFILE_DIR.exists():
                shutil.rmtree(PROFILE_DIR, ignore_errors=True)
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            return {"status": "logged_out"}

    async def extract_pins(self, url: str, max_scrolls: int = 5) -> Dict[str, Any]:
        """Navigate to a Pinterest URL, scroll, and extract pins from API JSON + DOM."""
        async with self._lock:
            await self.close_login_browser()
            pw, context = await self._launch_context(headless=True)
            try:
                page = await context.new_page()
                api_pins: Dict[str, Dict[str, Any]] = {}

                async def on_response(res: Response) -> None:
                    if "pinterest.com" in res.url and ("/resource/" in res.url or "graphql" in res.url):
                        if res.status == 200 and "application/json" in (res.headers.get("content-type") or ""):
                            try:
                                data = await res.json()
                                _extract_pins_from_json(data, api_pins)
                            except Exception:
                                pass

                page.on("response", on_response)

                await page.goto(url, wait_until="domcontentloaded", timeout=35000)
                await page.wait_for_timeout(3000)

                page_title = await page.title()

                # Scroll to trigger lazy loading
                for _ in range(max(0, min(max_scrolls, 30))):
                    await page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 1.6))")
                    await page.wait_for_timeout(1400)

                # DOM fallback & supplement
                dom_imgs = await page.evaluate(
                    """() => {
                        const results = [];
                        const imgs = document.querySelectorAll('img');
                        for (const img of imgs) {
                            const src = img.currentSrc || img.src || '';
                            if (!src.includes('pinimg.com')) continue;
                            const rect = img.getBoundingClientRect();
                            const w = img.naturalWidth || rect.width || 0;
                            const h = img.naturalHeight || rect.height || 0;
                            if (w > 0 && w < 100) continue;
                            const anchor = img.closest('a[href*="/pin/"]');
                            const href = anchor ? anchor.getAttribute('href') : '';
                            results.push({
                                src,
                                srcset: img.srcset || '',
                                alt: img.alt || '',
                                w,
                                h,
                                href: href || ''
                            });
                        }
                        return results;
                    }"""
                )

                merged: Dict[str, Dict[str, Any]] = dict(api_pins)
                existing_filenames = {
                    p["orig_url"].split("/")[-1]: k for k, p in merged.items()
                }

                for item in dom_imgs:
                    src = item["src"]
                    if AVATAR_SKIP_RE.search(src):
                        continue

                    # Pick highest resolution from srcset if available
                    best_src = src
                    if item.get("srcset"):
                        candidates = [s.strip().split(" ")[0] for s in item["srcset"].split(",") if s.strip()]
                        if candidates:
                            best_src = candidates[-1]

                    filename = best_src.split("/")[-1].split("?")[0]
                    if filename in existing_filenames:
                        continue

                    pin_id = ""
                    m = PIN_ID_HREF_RE.search(item.get("href") or "")
                    if m:
                        pin_id = m.group(1)

                    key = pin_id or filename
                    if key in merged:
                        continue

                    merged[key] = {
                        "id": key,
                        "thumb_url": best_src,
                        "orig_url": upgrade_pinimg_url(best_src, "originals"),
                        "fallback_url": upgrade_pinimg_url(best_src, "736x"),
                        "title": (item.get("alt") or "")[:120],
                        "width": int(item.get("w") or 0),
                        "height": int(item.get("h") or 0),
                        "pin_url": f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else "",
                        "source": "dom",
                    }
                    existing_filenames[filename] = key

                cookies = await context.cookies("https://www.pinterest.com")
                is_auth = any(c["name"] == "_auth" and c["value"] == "1" for c in cookies)

                return {
                    "url": url,
                    "title": page_title,
                    "logged_in": is_auth,
                    "count": len(merged),
                    "pins": list(merged.values()),
                }
            finally:
                await context.close()
                await pw.stop()

    async def get_user_boards(self) -> Dict[str, Any]:
        """Fetch the logged-in user's boards/collections."""
        async with self._lock:
            await self.close_login_browser()
            pw, context = await self._launch_context(headless=True)
            try:
                cookies = await context.cookies("https://www.pinterest.com")
                is_auth = any(c["name"] == "_auth" and c["value"] == "1" for c in cookies)
                if not is_auth:
                    return {"logged_in": False, "username": None, "boards": []}

                page = await context.new_page()
                boards_map: Dict[str, Dict[str, Any]] = {}
                detected_username: Optional[str] = None

                async def on_response(res: Response) -> None:
                    if "pinterest.com/resource/" in res.url and res.status == 200:
                        try:
                            data = await res.json()
                            _extract_boards_from_json(data, boards_map)
                        except Exception:
                            pass

                page.on("response", on_response)

                await page.goto("https://www.pinterest.com/me/", wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(2000)
                path = urlparse(page.url).path.strip("/")
                if path:
                    slug = path.split("/")[0]
                    if slug and slug not in ("login", "me", "settings", "business", "ideas"):
                        detected_username = slug

                if detected_username:
                    saved_url = f"https://www.pinterest.com/{detected_username}/_saved/"
                    await page.goto(saved_url, wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(3500)
                    for _ in range(3):
                        await page.evaluate("window.scrollBy(0, window.innerHeight * 1.5)")
                        await page.wait_for_timeout(1200)

                    # DOM fallback for boards
                    dom_boards = await page.evaluate(
                        """(uname) => {
                            const out = [];
                            const links = document.querySelectorAll('a[href]');
                            for (const a of links) {
                                const href = a.getAttribute('href') || '';
                                const parts = href.split('/').filter(Boolean);
                                if (parts.length === 2 && parts[0].toLowerCase() === uname.toLowerCase()) {
                                    const slug = parts[1];
                                    if (['_saved', '_boards', '_created', '_profile', '_pins', 'pins', 'followers', 'following'].includes(slug)) continue;
                                    const card = a.closest('[data-test-id="board-card"]') || a;
                                    const img = card.querySelector('img') || a.querySelector('img');
                                    const text = (a.innerText || '').trim().split('\\n')[0] || slug;
                                    out.push({
                                        name: text,
                                        url: 'https://www.pinterest.com' + href,
                                        cover_url: img ? (img.currentSrc || img.src || '') : ''
                                    });
                                }
                            }
                            return out;
                        }""",
                        detected_username,
                    )
                    for b in dom_boards:
                        if not any(existing["url"].rstrip("/") == b["url"].rstrip("/") for existing in boards_map.values()):
                            boards_map[b["url"]] = {
                                "id": b["url"],
                                "name": b["name"],
                                "url": b["url"],
                                "pin_count": None,
                                "cover_url": b["cover_url"],
                            }

                boards_list = list(boards_map.values())
                if detected_username:
                    boards_list.insert(
                        0,
                        {
                            "id": "all_pins",
                            "name": "All Pins (全部已保存)",
                            "url": f"https://www.pinterest.com/{detected_username}/_pins/",
                            "pin_count": None,
                            "cover_url": boards_list[0]["cover_url"] if boards_list else "",
                        },
                    )

                return {
                    "logged_in": True,
                    "username": detected_username,
                    "boards": boards_list,
                }
            finally:
                await context.close()
                await pw.stop()
