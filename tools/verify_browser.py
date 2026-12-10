"""Optional Chromium smoke test. Requires Playwright and Chromium."""
import io
import os
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from PIL import Image
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
LABELS = {
    "editor": "新增梗圖",
    "save": "儲存",
    "duplicate": "這張圖片已在收藏中。",
    "edit": "編輯",
    "delete": "刪除",
    "confirm": "確認刪除",
    "download": "下載",
}


@contextmanager
def service(directory):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-m", "uvicorn", "app:local_app", "--factory", "--port", str(port)]
    environment = {**os.environ, "DATA_DIR": str(directory), "APP_MODE": "development", "STORAGE_BACKEND": "local"}
    with subprocess.Popen(command, cwd=ROOT, env=environment) as process:
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("The service stopped before startup.")
                try:
                    with urlopen(address, timeout=0.5):
                        break
                except (URLError, TimeoutError):
                    time.sleep(0.1)
            else:
                raise RuntimeError("The service did not start.")
            yield address
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def fixture(directory, name, color):
    path = directory / name
    Image.new("RGBA", (1600, 800), color).save(path)
    return path


def simulate_file(page, source, event):
    page.evaluate(
        """([bytes, event]) => {
            const data = new DataTransfer();
            data.items.add(new File([new Uint8Array(bytes)], 'fixture.png', {type: 'image/png'}));
            if (event === 'paste') {
                document.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, cancelable: true}));
            } else {
                document.querySelector('#drop').dispatchEvent(new DragEvent('drop', {dataTransfer: data, cancelable: true}));
            }
        }""",
        [list(source.read_bytes()), event],
    )


def save(page, title):
    expect(page.locator("#draft")).to_be_visible()
    page.locator("#title").fill(title)
    page.get_by_role("button", name=LABELS["save"], exact=True).click()


def search(page, query):
    page.locator("#query").fill(query)
    page.locator("#query").press("Enter")


def main():
    with tempfile.TemporaryDirectory(prefix="monkey-meme-browser-") as temporary, sync_playwright() as runtime:
        directory = Path(temporary)
        database = directory / "data"
        red = fixture(directory, "red.png", "#ff000055")
        blue = fixture(directory, "blue.png", "#0000ffff")
        green = fixture(directory, "green.png", "#00ff00ff")
        browser = runtime.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844}, color_scheme="dark")
        with service(database) as url:
            page.goto(url)
            page.locator("#add").click()
            page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {
                configurable: true, value: {read: async () => { throw new Error('denied'); }}
            })""")
            page.locator("#paste-image").click()
            expect(page.locator("#entry-status")).to_contain_text("選擇圖片")
            page.evaluate(
                """(bytes) => Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
                    read: async () => [{types: ['image/png'], getType: async () =>
                        new Blob([new Uint8Array(bytes)], {type: 'image/png'})}]
                }})""",
                list(red.read_bytes()),
            )
            page.locator("#paste-image").click()
            expect(page.locator("#draft")).to_be_visible()
            page.locator("#close-editor").click()
            simulate_file(page, red, "paste")
            save(page, "Cat")
            expect(page.locator("article")).to_have_count(1)
            assert page.locator("#grid").evaluate(
                "(grid) => getComputedStyle(grid).gridTemplateColumns.split(' ').length"
            ) == 2
            assert page.locator("body").evaluate("(body) => getComputedStyle(body).backgroundColor") == "rgb(23, 27, 23)"
            page.locator("#add").click()
            page.locator("#file").set_input_files(red)
            save(page, "Duplicate")
            expect(page.locator("#entry-status")).to_have_text(LABELS["duplicate"])
            page.locator("#close-editor").click()
            page.locator("#add").click()
            page.locator("#file").set_input_files(blue)
            save(page, "Blue Cat")
            expect(page.locator("article")).to_have_count(2)
            page.locator("#add").click()
            simulate_file(page, green, "drop")
            save(page, "Green")
            expect(page.locator("article")).to_have_count(3)
            search(page, "cAT")
            expect(page.locator("article h3")).to_have_text(["Cat", "Blue Cat"])
            first = page.locator("article").first
            first.locator(".preview").click()
            expect(page.locator("#viewer-title")).to_have_text("Cat")
            page.locator("#close-viewer").click()
            with page.expect_download() as progress:
                first.get_by_role("link", name=LABELS["download"]).click()
            with Image.open(io.BytesIO(progress.value.path().read_bytes())) as image:
                assert image.size == (1280, 640) and image.format == "WEBP"
            first.get_by_role("button", name=LABELS["edit"]).click()
            page.locator("#title").fill("Renamed Cat")
            page.locator("#tags").fill("animal, fixture")
            page.locator("#notes").fill("Browser validation")
            page.get_by_role("button", name=LABELS["save"], exact=True).click()
            expect(page.get_by_role("heading", name="Renamed Cat")).to_be_visible()

        with service(database) as url:
            page.goto(url)
            search(page, "renamed fixture validation")
            expect(page.locator("article h3")).to_have_text(["Renamed Cat"])
            page.get_by_role("button", name=LABELS["delete"], exact=True).click()
            page.locator("#confirm").press("Escape")
            expect(page.locator("article")).to_have_count(1)
            page.get_by_role("button", name=LABELS["delete"], exact=True).click()
            page.get_by_role("button", name=LABELS["confirm"], exact=True).click()
            expect(page.locator("article")).to_have_count(0)
            expect(page.locator("#stats")).to_contain_text("2")
        browser.close()
    print("Chromium browser smoke test passed.")


if __name__ == "__main__":
    main()
