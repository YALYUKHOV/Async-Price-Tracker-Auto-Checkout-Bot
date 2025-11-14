# main.py

import asyncio
import sys
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
import logging
import os
import re
from dotenv import load_dotenv
from fastapi import FastAPI, WebSocket, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import checkout_script

load_dotenv()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
ADMIN_CHAT_ID = os.getenv("ADMIN_TELEGRAM_CHAT_ID")
if not TELEGRAM_BOT_TOKEN or not ADMIN_CHAT_ID:
    raise ValueError("КРИТИЧЕСКАЯ ОШИБКА: TELEGRAM_BOT_TOKEN и ADMIN_TELEGRAM_CHAT_ID должны быть установлены!")

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

app = FastAPI()
templates = Jinja2Templates(directory="templates")
script_task = None

def parse_urls(urls_string: str) -> list[str]:
    urls = re.sub(r'[\n\r]+', ',', urls_string)
    return [url.strip() for url in urls.split(',') if url.strip()]

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.post("/start-script")
async def start_script_endpoint(
    request: Request,
    liquid_urls: str = Form(""),
    illiquid_urls: str = Form(""),
    trash_urls: str = Form(""), # НОВОЕ ПОЛЕ
    user_telegram_chat_id: str = Form(...),
    liquid_discount: float = Form(...),
    illiquid_discount: float = Form(...),
    trash_discount: float = Form(...), # НОВОЕ ПОЛЕ
    expensive_discount: float = Form(...),
    expensive_price: float = Form(...)
):
    global script_task
    if script_task and not script_task.done():
        return JSONResponse(content={"status": "error", "message": "Скрипт уже запущен."}, status_code=400)

    parsed_liquid_urls = parse_urls(liquid_urls)
    parsed_illiquid_urls = parse_urls(illiquid_urls)
    parsed_trash_urls = parse_urls(trash_urls) # НОВОЕ ПОЛЕ

    if not parsed_liquid_urls and not parsed_illiquid_urls and not parsed_trash_urls:
        return JSONResponse(content={"status": "error", "message": "Не указано ни одной ссылки."}, status_code=400)

    settings = {
        "liquid_urls": parsed_liquid_urls,
        "illiquid_urls": parsed_illiquid_urls,
        "trash_urls": parsed_trash_urls, # НОВОЕ ПОЛЕ
        "telegram_bot_token": TELEGRAM_BOT_TOKEN,
        "user_telegram_chat_id": user_telegram_chat_id,
        "admin_telegram_chat_id": ADMIN_CHAT_ID,
        "discount_thresholds": {
            'liquid': liquid_discount,
            'illiquid': illiquid_discount,
            'trash': trash_discount, # НОВОЕ ПОЛЕ
            'expensive': expensive_discount
        },
        "expensive_item_price": expensive_price
    }
    return JSONResponse(content={"status": "ready", "settings": settings})

@app.post("/stop-script")
async def stop_script_endpoint():
    global script_task
    if script_task and not script_task.done():
        script_task.cancel()
        script_task = None
        logger.info("Скрипт остановлен по запросу пользователя.")
        return {"status": "stopped"}
    return {"status": "not_running"}

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    settings = await websocket.receive_json()
    global script_task
    async def run_and_log():
        try:
            await checkout_script.run_main_script(websocket, settings)
        except asyncio.CancelledError:
            await checkout_script.send_log(websocket, "--- ЗАДАЧА ОСТАНОВЛЕНА ПОЛЬЗОВАТЕЛЕМ ---")
        except Exception as e:
            error_msg = f"КРИТИЧЕСКАЯ ОШИБКА: {e}"
            logger.exception("Ошибка в задаче checkout_script")
            await checkout_script.send_log(websocket, error_msg)
        finally:
            await checkout_script.send_log(websocket, "--- СКРИПТ ЗАВЕРШИЛ РАБОТУ ---")
    script_task = asyncio.create_task(run_and_log())
    try:
        await script_task
    except asyncio.CancelledError: logger.info("Главная задача WebSocket была отменена.")
    finally:
        if websocket.client_state.name == 'CONNECTED': await websocket.close()
        script_task = None