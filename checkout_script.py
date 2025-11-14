# checkout_script.py (ВЕРСИЯ "ТРЕЙДЕР PRO" с категорией "Утиль")

import asyncio
import re
import logging
import random
from typing import Dict, Any, List, Union

import httpx
from bs4 import BeautifulSoup
from starlette.websockets import WebSocketDisconnect
from websockets.exceptions import ConnectionClosedOK

logger = logging.getLogger(__name__)

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
async def send_log(websocket, message):
    logger.info(message)
    if websocket:
        try: await websocket.send_text(message)
        except (WebSocketDisconnect, ConnectionClosedOK, RuntimeError):
            logger.warning(f"Не удалось отправить лог клиенту: {message}")

# --- ИЗМЕНЕНИЕ №1: Добавлен параметр `notify_admin` ---
async def send_telegram_message(text: str, token: str, user_chat_id: str, admin_chat_id: str, notify_admin: bool = False):
    if not token or not user_chat_id:
        logger.error("ОШИБКА TELEGRAM: Токен бота или ID чата пользователя не предоставлены. Сообщение не отправлено.")
        return

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload_user = {"chat_id": user_chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            # --- Отправка пользователю (всегда) ---
            logger.info(f"Попытка отправки сообщения пользователю (ID: {user_chat_id})...")
            response_user = await client.post(url, data=payload_user)
            
            if response_user.status_code != 200:
                logger.error(f"ОШИБКА TELEGRAM (ПОЛЬЗОВАТЕЛЬ): Telegram API вернул статус {response_user.status_code}.")
                logger.error(f"ОТВЕТ TELEGRAM: {response_user.text}")
            else:
                logger.info("Сообщение пользователю успешно отправлено (статус 200 ОК).")

            # --- Отправка админу (только если `notify_admin`=True) ---
            if notify_admin and admin_chat_id and admin_chat_id != user_chat_id:
                report_text = f"<b>ОТЧЕТ ДЛЯ АДМИНА:</b>\n\n{text}"
                payload_admin = {"chat_id": admin_chat_id, "text": report_text, "parse_mode": "HTML", "disable_web_page_preview": True}
                
                logger.info(f"Попытка отправки отчета админу (ID: {admin_chat_id})...")
                response_admin = await client.post(url, data=payload_admin)

                if response_admin.status_code != 200:
                    logger.error(f"ОШИБКА TELEGRAM (АДМИН): Telegram API вернул статус {response_admin.status_code}.")
                    logger.error(f"ОТВЕТ TELEGRAM: {response_admin.text}")
                else:
                    logger.info("Отчет админу успешно отправлен (статус 200 ОК).")

    except httpx.RequestError as e:
        logger.error(f"СЕТЕВАЯ ОШИБКА при отправке в Telegram: {e}")
    except Exception as e:
        logger.error(f"НЕПРЕДВИДЕННАЯ ОШИБКА в send_telegram_message: {e}")

def parse_price(text: str) -> float:
    if not text: raise ValueError("Empty price text")
    text = text.replace("\xa0", "").replace("₽", "").strip()
    digits = re.findall(r"\d+\.?\d*", text)
    if not digits: raise ValueError(f"Не удалось распарсить цену из: {text}")
    return float("".join(digits))

# --- ФУНКЦИИ ПОЛУЧЕНИЯ ДАННЫХ ---
async def get_product_data(product_url: str, user_agent: str, websocket) -> Union[dict, None]:
    try:
        async with httpx.AsyncClient(timeout=10.0, headers={'User-Agent': user_agent}, verify=False) as client:
            response = await client.get(product_url)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            original_price = None
            original_price_span = soup.select_one("span.mod-class.price.compare")
            if original_price_span:
                original_price = parse_price(original_price_span.get_text(strip=True))
            else:
                current_price_span = soup.select_one("div#modificationPrice span.mod-class.price:not(.compare)")
                if current_price_span: original_price = parse_price(current_price_span.get_text(strip=True))
            if original_price:
                await send_log(websocket, f"Данные для {product_url}: Цена={original_price} ₽")
                return {"price": original_price}
            await send_log(websocket, f"[WARNING] Не удалось получить данные для {product_url}.")
            return None
    except Exception as e:
        await send_log(websocket, f"[ERROR] Ошибка при получении данных для {product_url}: {e}")
        return None

async def fetch_current_price(product_url: str, user_agent: str) -> Union[float, None]:
    try:
        async with httpx.AsyncClient(timeout=10.0, headers={'User-Agent': user_agent}, verify=False) as client:
            response = await client.get(product_url)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            selected_option = soup.select_one("select#modSelect option[selected]")
            if selected_option:
                if 'data-f-discount-price' in selected_option.attrs and selected_option['data-f-discount-price']:
                    return parse_price(selected_option['data-f-discount-price'])
                if 'data-price' in selected_option.attrs:
                    return parse_price(selected_option['data-price'])
            price_span = soup.select_one("div#modificationPrice span.mod-class.price:not(.compare)")
            if price_span: return parse_price(price_span.get_text(strip=True))
            return None
    except Exception: return None

# --- ИНТЕЛЛЕКТУАЛЬНЫЙ МОНИТОР ---
async def monitor_product(websocket, settings, product_url, product_data, category, found_products):
    product_name = product_url.split('/')[-2]
    original_price = product_data['price']
    
    discount_thresholds = settings['discount_thresholds']
    expensive_item_price = settings['expensive_item_price']
    
    target_discount_percent, strategy = 0.0, ""
    if original_price >= expensive_item_price:
        target_discount_percent = discount_thresholds['expensive']
        strategy = f"ДОРОГОЙ ТОВАР ({target_discount_percent}%)"
    else:
        target_discount_percent = discount_thresholds.get(category, 50.0)
        strategy = f"Категория '{category.upper()}' ({target_discount_percent}%)"

    discount_price = original_price * (1 - (target_discount_percent / 100.0))
    await send_log(websocket, f"Мониторинг '{product_name}': Стратегия: {strategy}. Цель <= {discount_price:.2f} ₽")

    while True:
        if product_url in found_products:
            await send_log(websocket, f"Монитор для {product_name} останавливается.")
            return
        current_price = await fetch_current_price(product_url, settings['user_agent'])
        await send_log(websocket, f"Монитор '{product_name}': Текущая цена = {current_price} ₽ (Цель <= {discount_price:.2f} ₽)")
        if current_price and current_price <= discount_price:
            found_products.add(product_url)
            await send_log(websocket, f"!!! СКИДКА ({strategy}): {current_price} ₽ для {product_name} !!!")
            message = (f"🚨 <b>СИГНАЛ! ({product_name})</b>\n\n"
                       f"<b>Стратегия:</b> {strategy}\n"
                       f"<b>Цена:</b> {current_price} ₽ (было {original_price} ₽)\n\n"
                       f"👇 <b>ССЫЛКА НА ТОВАР</b> 👇\n"
                       f"<a href='{product_url}'><b>ПЕРЕЙТИ К ТОВАРУ</b></a>")
            # --- ИЗМЕНЕНИЕ №2: Сообщение о скидке админу НЕ отправляется ---
            # (так как notify_admin=False по умолчанию)
            await send_telegram_message(message, settings['telegram_bot_token'], settings['user_telegram_chat_id'], settings['admin_telegram_chat_id'])
            await send_log(websocket, f"Сигнал для {product_name} отправлен. Монитор завершает работу.")
            return
        await asyncio.sleep(random.uniform(2, 3))

# --- ГЛАВНАЯ УПРАВЛЯЮЩАЯ ФУНКЦИЯ ---
async def run_main_script(websocket, settings):
    await send_log(websocket, "Скрипт запущен в режиме 'Трейдер PRO'...")
    DEFAULT_USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    user_agent = settings.get('user_agent') or DEFAULT_USER_AGENT
    settings['user_agent'] = user_agent
    
    # --- ИЗМЕНЕНИЕ №3: Явно разрешаем отправку этого сообщения админу ---
    await send_telegram_message(
        "✅ Скрипт-трейдер PRO запущен!", 
        token=settings['telegram_bot_token'], 
        user_chat_id=settings['user_telegram_chat_id'], 
        admin_chat_id=settings['admin_telegram_chat_id'],
        notify_admin=True
    )
    
    liquid_urls = settings.get('liquid_urls', [])
    illiquid_urls = settings.get('illiquid_urls', [])
    trash_urls = settings.get('trash_urls', [])
    all_urls = liquid_urls + illiquid_urls + trash_urls
    
    if not all_urls:
        await send_log(websocket, "Ошибка: Не переданы ссылки на товары.")
        return

    await send_log(websocket, f"Начинаю быструю загрузку данных для {len(all_urls)} товаров...")
    data_fetching_tasks = [get_product_data(url, user_agent, websocket) for url in all_urls]
    results = await asyncio.gather(*data_fetching_tasks)
    all_products_data = {url: data for url, data in zip(all_urls, results) if data}
    await send_log(websocket, f"Данные успешно загружены для {len(all_products_data)} товаров.")

    found_products = set()
    
    liquid_monitors = [asyncio.create_task(monitor_product(websocket, settings, url, all_products_data[url], 'liquid', found_products)) for url in liquid_urls if url in all_products_data]
    illiquid_monitors = [asyncio.create_task(monitor_product(websocket, settings, url, all_products_data[url], 'illiquid', found_products)) for url in illiquid_urls if url in all_products_data]
    trash_monitors = [asyncio.create_task(monitor_product(websocket, settings, url, all_products_data[url], 'trash', found_products)) for url in trash_urls if url in all_products_data]
    
    monitoring_tasks = liquid_monitors + illiquid_monitors + trash_monitors
    
    if not monitoring_tasks:
        await send_log(websocket, "Не удалось запустить ни одного монитора.")
        return

    await send_log(websocket, f"Запущено {len(monitoring_tasks)} интеллектуальных мониторов.")
    try:
        await asyncio.gather(*monitoring_tasks)
    except asyncio.CancelledError:
        await send_log(websocket, "Задачи были отменены.")
    await send_log(websocket, "Все мониторы завершили работу.")