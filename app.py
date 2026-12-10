import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, File, Form, HTTPException, Path as ApiPath, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from drive_storage import DriveAuthError, DriveError, DriveMissing
from library import DuplicateImage, ImageNotFound, Library, LocalStorage, MAX_BYTES, prepare
from security import AccessVerifier, RateLimit
from settings import ROOT, access_settings, configure, data_dir, drive

ItemID = Annotated[int, ApiPath(ge=1, le=2**63 - 1)]


class Metadata(BaseModel):
    title: str = Field(max_length=200)
    tags: list[Annotated[str, Field(max_length=60)]] = Field(default_factory=list, max_length=30)
    notes: str = Field(default="", max_length=4000)

    def cleaned(self):
        title = self.title.strip()
        if not title:
            raise HTTPException(422, "請輸入標題。")
        return title, list(dict.fromkeys(tag.strip() for tag in self.tags if tag.strip())), self.notes.strip()


def create_app(data_dir: Path, *, storage=None, access=None):
    local = LocalStorage(data_dir / "images")
    library = Library(data_dir / "collection.sqlite3", storage if storage is not None else local,
                      thumbnails=local if storage is not None else None)
    if storage is not None:
        mapping = storage.ids()
        if any(row["file_key"] not in mapping for row in library.records()):
            raise DriveError("Run migrate-to-drive and check the collection before enabling Drive.")
    elif any(
        not local.exists(row["file_key"])
        and (row["file_key"].startswith("drive-") or (data_dir / "drive-index.sqlite3").exists())
        for row in library.records()
    ):
        raise DriveError("Run export-to-local before switching the collection to local storage.")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    requests = RateLimit(180, 360)
    writes = RateLimit(15, 30)
    active_writes = 0

    @app.middleware("http")
    async def protected_request(request: Request, call_next):
        nonlocal active_writes

        async def dispatch():
            nonlocal active_writes
            host = request.headers.get("host", "")
            if access:
                if host != access.settings.host:
                    return Response(status_code=400)
                if not requests.allow():
                    return Response(status_code=429, headers={"Retry-After": "5"})
                token = request.headers.get("cf-access-jwt-assertion")
                if not await run_in_threadpool(access.valid, token):
                    return Response(status_code=403)
                expected_origin = f"https://{host}"
            else:
                name, _, port = host.partition(":")
                if name not in {"localhost", "127.0.0.1"} or (port and not (port.isascii() and port.isdecimal())):
                    return Response(status_code=400)
                expected_origin = f"http://{host}"

            write = request.method not in {"GET", "HEAD"}
            if write:
                origin = request.headers.get("origin")
                if (request.headers.get("x-monkey-meme") != "1"
                        or request.headers.get("sec-fetch-site") == "cross-site"
                        or (access and origin != expected_origin)
                        or (origin is not None and origin != expected_origin)):
                    return Response(status_code=403)
                if access and (active_writes >= 2 or not writes.allow()):
                    return Response(status_code=429, headers={"Retry-After": "5"})

                if request.method in {"POST", "PATCH", "PUT", "DELETE"}:
                    length = request.headers.get("content-length", "0" if request.method == "DELETE" else "")
                    if (request.headers.get("transfer-encoding") or not length.isascii()
                            or not length.isdecimal() or len(length) > 9):
                        return Response(status_code=411)
                    limit = MAX_BYTES + 65_536 if request.method == "POST" else 65_536
                    if int(length) > limit:
                        return Response(status_code=413)

                active_writes += 1
                try:
                    return await call_next(request)
                finally:
                    active_writes -= 1
            return await call_next(request)

        response = await dispatch()
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        response.headers["CDN-Cache-Control"] = "no-store"
        response.headers["Cloudflare-CDN-Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        return JSONResponse({"detail": "請檢查輸入格式或欄位上限。"}, status_code=422)

    @app.exception_handler(DriveError)
    async def drive_failure(request: Request, error: DriveError):
        detail = "雲端儲存暫時無法使用。請先確認收藏與檔案狀態。"
        if isinstance(error, DriveAuthError):
            detail = "Google Drive 授權失效或權限不足，請由管理者檢查授權。"
        if isinstance(error, DriveMissing):
            detail = "雲端檔案不存在或無法存取。請由管理者執行一致性檢查。"
        return JSONResponse({"detail": detail}, status_code=503)

    @app.exception_handler(DuplicateImage)
    async def duplicate_image(request: Request, error: DuplicateImage):
        return JSONResponse({"detail": "這張圖片已在收藏中。"}, status_code=409)

    @app.exception_handler(ImageNotFound)
    async def missing_image(request: Request, error: ImageNotFound):
        return JSONResponse({"detail": "找不到圖片。"}, status_code=404)

    @app.get("/")
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/api/memes")
    def search(q: str = "", page: int = 1):
        if len(q) > 300 or len(q.split()) > 12 or not 1 <= page <= 1_000_000:
            raise HTTPException(422, "搜尋條件超過限制。")
        return library.search(q, page)

    @app.post("/api/memes", status_code=201)
    def add(image: Annotated[UploadFile, File()], metadata: Annotated[str, Form()]):
        try:
            fields = Metadata.model_validate_json(metadata).cleaned()
        except ValidationError:
            raise HTTPException(422, "標題、標籤或備註格式不符。") from None
        try:
            prepared = prepare(image.file.read(MAX_BYTES + 1))
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return library.add(fields, prepared)

    @app.patch("/api/memes/{item_id}")
    def edit(item_id: ItemID, metadata: Metadata):
        return library.edit(item_id, metadata.cleaned())

    @app.delete("/api/memes/{item_id}", status_code=204)
    def delete(item_id: ItemID):
        library.delete(item_id)

    @app.get("/api/memes/{item_id}/image")
    def image(item_id: ItemID, thumb: bool = False, download: bool = False):
        content = library.image(item_id, thumb)
        headers = {"Content-Disposition": f'attachment; filename="meme-{item_id}.webp"'} if download else {}
        return Response(content, media_type="image/webp", headers=headers)

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    return app


def local_app():
    configure()
    access = access_settings()
    directory = data_dir()
    backend = os.getenv("STORAGE_BACKEND", "local")
    if backend not in {"local", "google_drive"}:
        raise ValueError("STORAGE_BACKEND must be local or google_drive.")
    storage = drive(directory) if backend == "google_drive" else None
    if storage is not None:
        storage.verify_folder()
    return create_app(directory, storage=storage, access=AccessVerifier(access) if access is not None else None)


if __name__ == "__main__":
    import uvicorn

    configure()
    port = int(os.getenv("APP_PORT", "8765"))
    if not 1 <= port <= 65535:
        raise ValueError("APP_PORT must be between 1 and 65535.")
    uvicorn.run(local_app(), host="127.0.0.1", port=port, proxy_headers=False, access_log=False)
