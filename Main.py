import os
import httpx
from fastapi import FastAPI, Request
from google import genai

app = FastAPI()

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

client = genai.Client(api_key=GEMINI_API_KEY)

@app.get("/")
async def health():
    return {"status": "ok"}

@app.post("/webhook")
async def handle_trade(request: Request):
    trade_data = await request.json()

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

    message = f"AI TRADE REVIEW: {symbol}\n\nResult: {profit}\n\n{ai_insight}"

    telegram_url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    async with httpx.AsyncClient() as http_client:
        await http_client.post(
            telegram_url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
            },
        )

    return {"status": "analyzed"}
