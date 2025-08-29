# app.py — 국가법령정보 API 프록시(HTTPS) + ICD-11 패스스루
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import httpx, os

LAW_OC = os.getenv("LAW_OC", "")           # 국가법령정보 기관코드(OC)
LAW_BASE = "http://www.law.go.kr/DRF"     # 원본은 http (프록시가 https로 감싸줌)

ICD11_BASE = "https://id.who.int/icd/release/11/2024-05/mms/search"
ICD11_KEY  = os.getenv("WHO_ICD_API_KEY", "")

app = FastAPI(title="Claims Assistant Proxy")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# --- 판례 목록 ---
@app.get("/cases")
async def cases(query: str, page: int = 1, display: int = 5, only_supreme: bool = True):
    params = {
        "OC": LAW_OC, "target": "prec", "type": "JSON",
        "search": "2", "query": query, "sort": "ddes",
        "page": str(page), "display": str(display),
        "prncYd": "20160101~20251231"
    }
    if only_supreme:
        params["org"] = "400201"  # 대법원
    async with httpx.AsyncClient(timeout=15) as cx:
        r = await cx.get(f"{LAW_BASE}/lawSearch.do", params=params)
        return r.json()

# --- 판례 본문 ---
@app.get("/case_body")
async def case_body(id: str):
    params = {"OC": LAW_OC, "target": "prec", "type": "JSON", "ID": id}
    async with httpx.AsyncClient(timeout=15) as cx:
        r = await cx.get(f"{LAW_BASE}/lawService.do", params=params)
        return r.json()

# --- 법령 목록 ---
@app.get("/laws")
async def laws(query: str, page: int = 1, display: int = 5):
    params = {"OC": LAW_OC, "target": "law", "type": "JSON",
              "search": "1", "query": query, "page": str(page), "display": str(display)}
    async with httpx.AsyncClient(timeout=15) as cx:
        r = await cx.get(f"{LAW_BASE}/lawSearch.do", params=params)
        return r.json()

# --- 법령 본문(현행 전체 eflaw) ---
@app.get("/lawtext")
async def lawtext(id: str):
    params = {"OC": LAW_OC, "target": "eflaw", "type": "JSON", "ID": id}
    async with httpx.AsyncClient(timeout=20) as cx:
        r = await cx.get(f"{LAW_BASE}/lawService.do", params=params)
        return r.json()

# --- ICD-11 검색(WHO 공식 API 패스스루) ---
@app.get("/icd11")
async def icd11(q: str, limit: int = 8):
    headers = {"Accept-Language": "ko"}
    if ICD11_KEY:
        headers["Authorization"] = f"Bearer {ICD11_KEY}"
    params = {"q": q, "flatResults": "true", "limit": str(limit)}
    async with httpx.AsyncClient(timeout=20, headers=headers) as cx:
        r = await cx.get(ICD11_BASE, params=params)
        return r.json()
