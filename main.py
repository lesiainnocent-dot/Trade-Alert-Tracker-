import os
from datetime import datetime, timezone
import httpx
from fastapi import FastAPI, Request
from google import genai
from supabase import create_client

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

client = genai.Client(api_key=GEMINI_API_KEY)
supabase = (
    create_client(SUPABASE_URL, SUPABASE_KEY)
    if SUPABASE_URL and SUPABASE_KEY
    else None
)


def _to_int(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_float(value, default=None):
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@app.get("/")
async def health():
    return {"status": "ok"}


@app.post("/webhook")
async def handle_trade(request: Request):
    trade_data = await request.json()

    ticket = _to_int(trade_data.get("ticket"))
    db_status = "missing_ticket"

    if supabase is not None and ticket is not None:
        row = {
            "ticket": ticket,
            "account": _to_int(trade_data.get("account")) or 1857983,
            "symbol": trade_data.get("symbol"),
            "order_type": trade_data.get("order_type") or trade_data.get("type"),
            "lots": _to_float(trade_data.get("lots")),
            "open_price": _to_float(trade_data.get("open_price")),
            "close_price": _to_float(trade_data.get("close_price")),
            "profit": _to_float(trade_data.get("profit"), 0.0),
            "commission": _to_float(trade_data.get("commission"), 0.0),
            "swap": _to_float(trade_data.get("swap"), 0.0),
            "open_time": trade_data.get("open_time"),
            "close_time": trade_data.get("close_time"),
            "status": trade_data.get("status", "closed"),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        # Drop None keys so optional columns don't overwrite with nulls if omitted
        row = {k: v for k, v in row.items() if v is not None}

        try:
            supabase.table("trades").upsert(row, on_conflict="ticket").execute()
            db_status = "upserted"
        except Exception as e:
            db_status = f"error: {str(e)}"
    elif supabase is None:
        db_status = "skipped_missing_env"

    prompt = f"""
    Analyze this closed trade from my MT4 terminal:
    {trade_data}

    Provide a concise breakdown:
    - Was it executed well according to trend following?
    - Identify any obvious errors (holding too long, cutting too early).
    - Rate the trade setup quality out of 5.
    Keep the feedback actionable and direct.
    """

    try:
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        ai_insight = response.text
    except Exception as e:
        ai_insight = f"AI analysis failed to generate: {str(e)}"

    symbol = trade_data.get("symbol", "Trade")
    profit = trade_data.get("profit", "Unknown")

    message = (
        f"AI TRADE REVIEW: {symbol}\n\n"
        f"Result: {profit}\n"
        f"DB Sync: {db_status}\n\n"
        f"{ai_insight}"
    )

    telegram_url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    async with httpx.AsyncClient() as http_client:
        await http_client.post(
            telegram_url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
            },
        )

    return {"status": "analyzed", "db": db_status}
