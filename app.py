# app.py — 손해사정 도우미 프록시 (국가법령정보 + KCD)
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
import httpx
import os
import traceback
import xmltodict
from urllib.parse import quote_plus


# ─────────────────────────────────────────────────────────
# 기본 FastAPI 세팅
# ─────────────────────────────────────────────────────────
app = FastAPI(title="Claims Assistant Proxy")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

# 헬스체크/웜업용
@app.get("/")
def health():
    return {"ok": True}


# ─────────────────────────────────────────────────────────
# 국가법령정보 (DRF) — 판례/법령
# ─────────────────────────────────────────────────────────
LAW_OC = os.getenv("LAW_OC", "")           # 국가법령정보 기관코드(OC)
LAW_BASE = "http://www.law.go.kr/DRF"      # 원본은 http (우리가 https로 감싸서 제공)

# 판례 목록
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

# 판례 본문
@app.get("/case_body")
async def case_body(id: str):
    params = {"OC": LAW_OC, "target": "prec", "type": "JSON", "ID": id}
    async with httpx.AsyncClient(timeout=15) as cx:
        r = await cx.get(f"{LAW_BASE}/lawService.do", params=params)
        return r.json()

# 법령 목록
@app.get("/laws")
async def laws(query: str, page: int = 1, display: int = 5):
    params = {"OC": LAW_OC, "target": "law", "type": "JSON",
              "search": "1", "query": query, "page": str(page), "display": str(display)}
    async with httpx.AsyncClient(timeout=15) as cx:
        r = await cx.get(f"{LAW_BASE}/lawSearch.do", params=params)
        return r.json()

# 법령 본문(현행 전체 eflaw)
@app.get("/lawtext")
async def lawtext(id: str):
    params = {"OC": LAW_OC, "target": "eflaw", "type": "JSON", "ID": id}
    async with httpx.AsyncClient(timeout=20) as cx:
        r = await cx.get(f"{LAW_BASE}/lawService.do", params=params)
        return r.json()


# ─────────────────────────────────────────────────────────
# KCD(질병명/코드) — 공공데이터포털
# ─────────────────────────────────────────────────────────
KCD_API_KEY = (os.getenv("KCD_API_KEY", "") or "").strip()       # Decoding 키
KCD_API_KEY_ENC = (os.getenv("KCD_API_KEY_ENC", "") or "").strip()  # Encoding 키 (있으면 우선 사용)

# 인코딩 키 자동 생성 (Encoding 키가 없으면 Decoding 키를 quote_plus로 변환)
if not KCD_API_KEY_ENC and KCD_API_KEY:
    KCD_API_KEY_ENC = quote_plus(KCD_API_KEY)

KCD_BASES = [
    "http://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "http://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
]

KCD_COMMON_HEADERS = {
    "User-Agent": "claims-proxy/1.0",
    "Accept": "application/json, text/plain, */*",
}

def _looks_like_json(text: str) -> bool:
    t = text.lstrip()
    return t.startswith("{") or t.startswith("[")

def _normalize_kcd_items(items):
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in (items or []):
        out.append({
            "kcdCode": it.get("sickCd") or it.get("kcdCd") or it.get("code"),
            "diseaseName": it.get("sickNm") or it.get("kcdNm") or it.get("name"),
            "engName": it.get("engNm"),
        })
    return out

# 환경변수 확인용
@app.get("/_debug_kcd_env")
def debug_kcd_env():
    raw = KCD_API_KEY or ""
    enc = KCD_API_KEY_ENC or ""
    return {
        "has_raw": bool(raw),
        "has_enc": bool(enc),
        "len_raw": len(raw),
        "len_enc": len(enc),
        "raw_starts": raw[:5], "raw_ends": raw[-5:],
        "enc_starts": enc[:5], "enc_ends": enc[-5:],
    }

# KCD 디버그
@app.get("/kcd_debug")
async def kcd_debug(
    disease: str = Query(..., description="질병명 예: 요추골절"),
    page: int = 1,
    size: int = 10,
    _force_http: int = 0,
):
    params = {
        "serviceKey": KCD_API_KEY_ENC,
        "diseaseNm": disease,
        "pageNo": page,
        "numOfRows": size,
        "_type": "json",
    }
    tried = []
    bases = KCD_BASES if _force_http == 0 else [u for u in KCD_BASES if u.startswith("http://")]

    async with httpx.AsyncClient(timeout=25, verify=False, follow_redirects=True, headers=KCD_COMMON_HEADERS) as cx:
        for base in bases:
            try:
                r = await cx.get(base, params=params)
                tried.append({"url": str(r.url), "status": r.status_code, "ct": r.headers.get("content-type")})
                if r.status_code == 200:
                    return {"ok": True, "url": str(r.url), "status": r.status_code, "text_first_1000": r.text[:1000]}
            except Exception as e:
                tried.append({"url": base, "error": str(e)})
    return {"ok": False, "error": "no_200_response", "tried": tried}

# KCD 표준화 검색
@app.get("/kcd")
async def kcd_search(
    disease: str = Query(..., description="질병명칭 예: 요추골절, 추간판탈출증"),
    page: int = 1,
    size: int = 10,
    raw: int = 0,
    _force_http: int = 0,
):
    params = {
        "serviceKey": KCD_API_KEY_ENC,
        "diseaseNm": disease,
        "pageNo": page,
        "numOfRows": size,
        "_type": "json",
    }
    tried = []
    bases = KCD_BASES if _force_http == 0 else [u for u in KCD_BASES if u.startswith("http://")]

    async with httpx.AsyncClient(timeout=25, verify=False, follow_redirects=True, headers=KCD_COMMON_HEADERS) as cx:
        for base in bases:
            try:
                r = await cx.get(base, params=params)
                tried.append({"url": str(r.url), "status": r.status_code, "ct": r.headers.get("content-type")})
                if r.status_code != 200:
                    continue

                text = r.text
                # JSON 처리
                if "application/json" in (r.headers.get("content-type", "") or "") or _looks_like_json(text):
                    js = r.json()
                    items = js.get("response", {}).get("body", {}).get("items", {}).get("item", [])
                    results = _normalize_kcd_items(items)
                    return {"query": disease, "page": page, "size": size, "results": results, "used": str(r.url), "raw": js if raw else None}

                # XML 처리
                parsed = xmltodict.parse(text)
                body = (parsed.get("response") or {}).get("body") or {}
                items = (body.get("items") or {}).get("item", [])
                results = _normalize_kcd_items(items)
                return {"query": disease, "page": page, "size": size, "results": results, "used": str(r.url), "raw": parsed if raw else None}
            except Exception as e:
                tried.append({"url": base, "error": str(e)})
    return {"error": "kcd_fetch_failed", "tried": tried}
