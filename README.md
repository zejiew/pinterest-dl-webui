# Pinterest 预览与收藏夹下载器

一个本地运行的 Pinterest 图片预览、勾选与收藏夹批量下载工具（基于 FastAPI + Playwright + 原生 Web UI）。

## 效果预览

![效果预览](assets/preview.jpg)

## 功能特点

1. **链接解析与网格预览**：支持 `news_hub`、画板（Board）、Pin、搜索结果等 Pinterest 链接，自动滚动加载并提取高清图片（优先获取 `originals` 原图地址）。
2. **勾选与批量下载**：支持单张勾选、全选、取消全选、反选、点击查看大图预览，并并发下载到本地 `downloads/` 目录。
3. **账号登录与收藏夹下载**：通过内置受控浏览器窗口登录 Pinterest 账号（支持密码、Google 登录、2FA 等所有官方登录方式），登录态持久化保存在本地 `browser_profile/`，可一键拉取个人收藏夹（Boards）与全部已保存图片（All Pins）。

## 启动方式

双击 `start.bat`，或在命令行运行：

```bash
pip install -r requirements.txt
python run.py
```

启动后会自动打开 `http://127.0.0.1:8765`。
