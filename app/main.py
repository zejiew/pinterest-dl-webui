import os
import subprocess
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

from app.browser_manager import BrowserManager
from app.downloader import DOWNLOADS_ROOT, DownloadManager

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Pinterest 预览与收藏夹下载器")
browser_manager = BrowserManager()
download_manager = DownloadManager()

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class ExtractRequest(BaseModel):
    url: str
    max_scrolls: int = Field(default=5, ge=0, le=30)


class DownloadItem(BaseModel):
    id: str
    thumb_url: str = ""
    orig_url: str = ""
    fallback_url: str = ""
    title: str = ""


class DownloadRequest(BaseModel):
    items: List[DownloadItem]
    subfolder: str = "pinterest"
    prefer_original: bool = True


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/auth/status")
async def auth_status():
    return await browser_manager.check_auth_status()


@app.post("/api/auth/login")
async def auth_login():
    return await browser_manager.open_login_browser()


@app.post("/api/auth/complete")
async def auth_complete():
    await browser_manager.close_login_browser()
    return await browser_manager.check_auth_status()


@app.post("/api/auth/logout")
async def auth_logout():
    return await browser_manager.logout()


@app.post("/api/extract")
async def extract_pins(req: ExtractRequest):
    url = req.url.strip()
    if not url.startswith("http"):
        raise HTTPException(status_code=400, detail="请输入有效的 http/https Pinterest 链接")
    if "pinterest." not in url and "pin.it" not in url:
        raise HTTPException(status_code=400, detail="仅支持 Pinterest 链接")
    try:
        return await browser_manager.extract_pins(url, max_scrolls=req.max_scrolls)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"解析失败: {exc}") from exc


@app.get("/api/boards")
async def get_boards():
    try:
        return await browser_manager.get_user_boards()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"获取收藏夹失败: {exc}") from exc


@app.post("/api/download")
async def start_download(req: DownloadRequest):
    if not req.items:
        raise HTTPException(status_code=400, detail="请先勾选至少一张图片")
    task = download_manager.start_download(
        items=[item.model_dump() for item in req.items],
        subfolder=req.subfolder,
        prefer_original=req.prefer_original,
    )
    return {
        "task_id": task.task_id,
        "total": task.total,
        "folder": str(task.folder),
    }


@app.get("/api/download/{task_id}")
async def get_download_status(task_id: str):
    task = download_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="下载任务不存在")
    return {
        "task_id": task.task_id,
        "status": task.status,
        "total": task.total,
        "completed": task.completed,
        "failed": task.failed,
        "current_file": task.current_file,
        "folder": str(task.folder),
        "errors": task.errors[:10],
    }


@app.post("/api/open-folder")
async def open_folder(subfolder: Optional[str] = None):
    target = DOWNLOADS_ROOT / subfolder if subfolder else DOWNLOADS_ROOT
    if not target.exists():
        target = DOWNLOADS_ROOT
    target.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.Popen(["explorer", str(target)])
    return {"opened": str(target)}


@app.get("/api/proxy-img")
async def proxy_img(url: str):
    if not url.startswith("http") or "pinimg.com" not in url:
        raise HTTPException(status_code=400, detail="Invalid image URL")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Referer": "https://www.pinterest.com/",
    }
    async with httpx.AsyncClient(headers=headers, timeout=15.0, follow_redirects=True) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            raise HTTPException(status_code=resp.status_code, detail="Image fetch failed")
        return Response(
            content=resp.content,
            media_type=resp.headers.get("content-type", "image/jpeg"),
            headers={"Cache-Control": "public, max-age=3600"},
        )
