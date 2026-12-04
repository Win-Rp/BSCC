import asyncio
import logging
from contextlib import suppress

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.routers import admin, orders, support, tasks
from app.database import init_db
from app.services.orders import close_recent_expired_alipay_offers


app = FastAPI(title="BSCC 标书查重系统 API", version="0.1.0")
logger = logging.getLogger("bscc.orders")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173", "http://localhost:5173",
        "http://127.0.0.1:5174", "http://localhost:5174",
        "http://127.0.0.1:5175", "http://localhost:5175",
        "https://biaoshu.mxitx.com"
    ],
    allow_origin_regex=r"^(https?://.*|chrome-extension://.*|edge-extension://.*)$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def on_startup() -> None:
    init_db()
    app.state.promo_expiry_worker = asyncio.create_task(close_expired_offers())


@app.on_event("shutdown")
async def on_shutdown() -> None:
    worker = app.state.promo_expiry_worker
    worker.cancel()
    with suppress(asyncio.CancelledError):
        await worker


async def close_expired_offers() -> None:
    # 支付宝付款码的有效期按整分钟设置，在页面截止后主动关单。
    while True:
        try:
            await asyncio.to_thread(close_recent_expired_alipay_offers)
        except Exception:
            logger.exception("关闭已到期的支付宝优惠订单失败")
        await asyncio.sleep(2)


@app.get("/api/health")
def health() -> dict:
    return {"success": True, "data": {"status": "ok"}, "error": None}


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request, exc: StarletteHTTPException):
    if isinstance(exc.detail, dict) and "success" in exc.detail:
        return JSONResponse(status_code=exc.status_code, content=exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"success": False, "data": None, "error": {"code": "HTTP_ERROR", "message": str(exc.detail)}},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={"success": False, "data": None, "error": {"code": "VALIDATION_ERROR", "message": "请求参数错误"}},
    )


app.include_router(tasks.router, prefix="/api")
app.include_router(orders.router, prefix="/api")
app.include_router(support.router, prefix="/api")
app.include_router(admin.router, prefix="/api/admin")

if __name__ == "__main__":
    import uvicorn
    # Keep `python -m app.main` single-process on Windows/Trae terminals.
    uvicorn.run(app, host="127.0.0.1", port=8000)
