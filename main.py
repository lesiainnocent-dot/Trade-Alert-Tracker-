from datetime import datetime, timezone
import os
from fastapi import FastAPI, Request
from google import genai
import httpx
from supabase import create_client

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None
supabase = (
    create_client(SUPABASE_URL, SUPABASE_KEY)
    if SUPABASE_URL and SUPABASE_KEY
    else None
)

DIAGNOSTIC_EVENTS = {"TEST", "TEST_OOB", "PING", "DIAGNOSTIC"}
DIAGNOSTIC_TICKETS = {0, 999999}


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


def _to_iso_timestamp(value):
    if value is None or value == "" or value == 0 or value == "0":
        return None

    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return None

    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or cleaned == "0":
            return None
        try:
            ts = float(cleaned)
            if ts <= 0:
                return None
            return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.isoformat()
        except ValueError:
            return None

    return None


@app.get("/")
async def health():
    return {"status": "ok"}


@app.get("/pair-guide")
async def pair_guide(month: int | None = None):
    if supabase is None:
        return {"best": "", "ignore": "", "error": "missing_supabase_env"}

    target_month = month or datetime.now(timezone.utc).month

    try:
        res = (
            supabase.table("trades")
            .select("symbol, profit, close_time, open_time")
            .execute()
        )
        rows = res.data or []
    except Exception as e:
        return {"best": "", "ignore": "", "error": str(e)}

    pnl_by_symbol: dict[str, float] = {}
    for row in rows:
        raw_ts = row.get("close_time") or row.get("open_time")
        iso_ts = _to_iso_timestamp(raw_ts)
        if not iso_ts:
            continue
        try:
            dt = datetime.fromisoformat(iso_ts)
        except ValueError:
            continue
        if dt.month != target_month:
            continue

        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol or symbol == "UNKNOWN":
            continue
        pnl = _to_float(row.get("profit"), 0.0)
        pnl_by_symbol[symbol] = pnl_by_symbol.get(symbol, 0.0) + pnl

    if not pnl_by_symbol:
        return {"month": target_month, "best": "", "ignore": "", "csv": ""}

    ranked = sorted(pnl_by_symbol.items(), key=lambda x: x[1], reverse=True)
    best_pair = ranked[0][0]
    ignore_pair = ranked[-1][0] if len(ranked) > 1 else ""

    return {
        "month": target_month,
        "best": best_pair,
        "ignore": ignore_pair,
        "csv": f"{best_pair},{ignore_pair}",
    }


@app.post("/webhook")
async def handle_trade(request: Request):
    try:
        trade_data = await request.json()
    except Exception as e:
        return {"status": "error", "detail": f"invalid_json: {e}"}

    ticket = _to_int(trade_data.get("ticket"))
    account = _to_int(trade_data.get("account"))
    account_label = str(trade_data.get("account_label") or "").strip()
    broker = str(trade_data.get("broker") or "").strip()
    server = str(trade_data.get("server") or "").strip()
    currency = str(trade_data.get("currency") or "").strip()
    balance = _to_float(trade_data.get("balance"))
    equity = _to_float(trade_data.get("equity"))
    account_tag = account_label or (
        f"{account} ({server})" if server else str(account or "unknown")
    )

    event_name = str(
        trade_data.get("event") or trade_data.get("status") or "closed"
    ).strip()
    event_upper = event_name.upper()

    # Quiet heartbeat / online check-ins without affecting TEST_OOB (999999)
    if event_upper == "HOLD_ALERT" or ticket == 0:
        return {"status": "ignored", "reason": "heartbeat_filtered"}

    raw_order_type = (
        trade_data.get("order_type")
        or trade_data.get("type")
        or trade_data.get("side")
    )
    order_type = str(raw_order_type).strip().upper() if raw_order_type else "UNKNOWN"

    is_diagnostic = (
        event_upper in DIAGNOSTIC_EVENTS
        or (ticket is not None and ticket in DIAGNOSTIC_TICKETS)
    )

    db_status = "missing_ticket"

    if is_diagnostic:
        db_status = "skipped_diagnostic"
    elif supabase is not None and ticket is not None:
        row = {
            "ticket": ticket,
            "account": account,
            "account_label": account_label or None,
            "broker": broker or None,
            "server": server or None,
            "currency": currency or None,
            "balance": balance,
            "equity": equity,
            "symbol": trade_data.get("symbol") or "UNKNOWN",
            "order_type": order_type,
            "lots": _to_float(trade_data.get("lots")),
            "open_price": _to_float(trade_data.get("open_price")),
            "close_price": _to_float(trade_data.get("close_price")),
            "profit": _to_float(trade_data.get("profit"), 0.0),
            "commission": _to_float(trade_data.get("commission"), 0.0),
            "swap": _to_float(trade_data.get("swap"), 0.0),
            "open_time": _to_iso_timestamp(trade_data.get("open_time")),
            "close_time": _to_iso_timestamp(trade_data.get("close_time")),
            "status": event_name,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        row = {k: v for k, v in row.items() if v is not None}

        try:
            supabase.table("trades").upsert(row, on_conflict="ticket").execute()
            db_status = "upserted"
        except Exception as e:
            db_status = f"error: {str(e)}"
    elif supabase is None:
        db_status = "skipped_missing_env"

    if event_upper == "HISTORY":
        return {"status": "synced", "db": db_status, "telegram": "skipped_history"}

    account_meta = f" | Bal: {balance} | Eq: {equity} {currency}".strip()

    prompt = f"""
    Analyze this MT4 trade event ({event_name}) from account {account_tag}{account_meta}:
    {trade_data}

    Provide a concise breakdown:
    - Was it executed well according to trend following?
    - Identify any obvious errors (holding too long, cutting too early).
    - Rate the trade setup quality out of 5.
    Keep the feedback actionable and direct.
    """

    ai_insight = "AI analysis skipped (missing GEMINI_API_KEY)"
    if client is not None:
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
            )
            ai_insight = response.text or "Empty AI response"
        except Exception as e:
            ai_insight = f"AI analysis failed to generate: {str(e)}"

    symbol = trade_data.get("symbol", "Trade")
    profit = trade_data.get("profit", "Unknown")

    message = (
        f"AI TRADE REVIEW ({event_upper}): {symbol}\n"
        f"Account: {account_tag}\n"
        f"Balance: {balance if balance is not None else 'N/A'} | "
        f"Equity: {equity if equity is not None else 'N/A'} {currency}\n\n"
        f"Result: {profit}\n"
        f"DB Sync: {db_status}\n\n"
        f"{ai_insight}"
    )
    if len(message) > 4000:
        message = message[:3997] + "..."

    tg_status = "skipped"
    if TELEGRAM_TOKEN and TELEGRAM_CHAT_ID:
        telegram_url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        async with httpx.AsyncClient(timeout=15.0) as http_client:
            resp = await http_client.post(
                telegram_url,
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "text": message,
                },
            )
            tg_status = f"http_{resp.status_code}"
            if resp.status_code >= 400:
                print("Telegram send error:", resp.status_code, resp.text)

    return {"status": "analyzed", "db": db_status, "telegram": tg_status}
