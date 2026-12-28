"""Make docs/demo.gif and docs/demo.mp4 from index.html: uv run python docs/video/render.py

It needs Google Chrome and ffmpeg. With times (`render.py 2 5.5`), it only saves these frames and prints their folder."""
import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright

HERE = Path(__file__).resolve().parent
DOCS = HERE.parent
FPS, PAGES = 30, 4


async def shoot(times: list[float], out: Path) -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome")

        async def worker(k: int) -> None:
            page = await browser.new_page(viewport={"width": 1280, "height": 720}, device_scale_factor=1.5)
            await page.goto((HERE / "index.html").as_uri() + "#still")
            for i in range(k, len(times), PAGES):
                await page.evaluate("t => seek(t)", times[i])
                await page.screenshot(path=out / f"{i:04}.jpg", type="jpeg", quality=95)
        await asyncio.gather(*(worker(k) for k in range(PAGES)))
        await browser.close()


def ffmpeg(out: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(out / "%04d.jpg"), *args])


def main() -> None:
    out = Path(tempfile.mkdtemp(prefix="agent-video-"))
    if stills := [float(t) for t in sys.argv[1:]]:
        asyncio.run(shoot(stills, out))
        return print(out)
    asyncio.run(shoot([i / FPS for i in range(25 * FPS)], out))
    jobs = [ffmpeg(out, "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(DOCS / "demo.mp4")),
            ffmpeg(out, "-vf", "fps=20,scale=1000:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=160:stats_mode=diff[p];"
                   "[b][p]paletteuse=dither=none:diff_mode=rectangle", str(DOCS / "demo.gif"))]
    if any(j.wait() for j in jobs):
        sys.exit("ffmpeg failed")


if __name__ == "__main__":
    main()
