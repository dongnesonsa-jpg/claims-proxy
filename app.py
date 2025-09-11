# app.py — 손해사정 도우미 프록시 (국가법령정보 + KCD)
import os, json, re, time
from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
import httpx, xmltodict
from urllib.parse import quote_plus
from contextlib import asynccontextmanager

# ─────────────────────────────────────────────
# 기본 FastAPI + 전역 httpx 클라이언트
# ─────────────────────────────────────────────
KCD_COMMON_HEADERS = {
    "User-Agent": "claims-proxy/1.2",
    "Accept": "application/json, text/plain, */*",
}

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.httpx = httpx.AsyncClient(
        timeout=25,
        verify=True,
        follow_redirects=True,
        headers=KCD_COMMON_HEADERS,
    )
    yield
    await app.state.httpx.aclose()

app = FastAPI(title="Claims Assistant Proxy", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

@app.get("/")
def health():
    return {"ok": True, "ts": time.time()}

# ─────────────────────────────────────────────
# 국가법령정보 (DRF) — 판례/법령
# ─────────────────────────────────────────────
LAW_OC = os.getenv("LAW_OC", "")  # Render 환경변수에 넣어야 함
LAW_BASE = "https://www.law.go.kr/DRF"  # http 대신 https 고정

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
    r = await app.state.httpx.get(f"{LAW_BASE}/lawSearch.do", params=params)
    return r.json()

@app.get("/case_body")
async def case_body(id: str):
    params = {"OC": LAW_OC, "target": "prec", "type": "JSON", "ID": id}
    r = await app.state.httpx.get(f"{LAW_BASE}/lawService.do", params=params)
    return r.json()

@app.get("/laws")
async def laws(query: str, page: int = 1, display: int = 5):
    params = {"OC": LAW_OC, "target": "law", "type": "JSON",
              "search": "1", "query": query, "page": str(page), "display": str(display)}
    r = await app.state.httpx.get(f"{LAW_BASE}/lawSearch.do", params=params)
    return r.json()

@app.get("/lawtext")
async def lawtext(id: str):
    params = {"OC": LAW_OC, "target": "eflaw", "type": "JSON", "ID": id}
    r = await app.state.httpx.get(f"{LAW_BASE}/lawService.do", params=params)
    return r.json()

# ─────────────────────────────────────────────
# KCD(질병명/코드) — 공공데이터포털
# ─────────────────────────────────────────────
KCD_KEY_DECODED = (os.getenv("KCD_API_KEY") or "").strip()
KCD_KEY_ENCODED = (os.getenv("KCD_API_KEY_ENC") or "").strip()

if not (KCD_KEY_DECODED or KCD_KEY_ENCODED):
    raise RuntimeError("KCD keys not set. Render 환경변수에 KCD_API_KEY 또는 KCD_API_KEY_ENC 넣으세요.")

TRIAL_KEYS = []
if KCD_KEY_DECODED:
    TRIAL_KEYS.append(("decoded_env", KCD_KEY_DECODED))
    TRIAL_KEYS.append(("decoded_quoted", quote_plus(KCD_KEY_DECODED)))
if KCD_KEY_ENCODED:
    TRIAL_KEYS.append(("encoded_env", KCD_KEY_ENCODED))

KCD_PRIMARY = "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList"
KCD_FALLBACKS = [
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCdList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCdList",
]

def _looks_like_json(text: str) -> bool:
    t = (text or "").lstrip()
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

def _is_kcd_code(s: str) -> bool:
    return bool(re.match(r"^[A-Z]\d{2}(\.\d)?$", s.strip().upper()))

@app.get("/_debug_kcd_env")
def debug_kcd_env():
    def mask(s):
        return {"len": len(s or ""), "head5": (s or "")[:5], "tail5": (s or "")[-5:], "empty": not bool(s)}
    return {"decoded": mask(KCD_KEY_DECODED), "encoded": mask(KCD_KEY_ENCODED), "trial_keys_len": len(TRIAL_KEYS)}

@app.get("/kcd_debug")
async def kcd_debug(disease: str = Query(...), page: int = 1, size: int = 5):
    tried = []
    cx = app.state.httpx
    for kname, key in TRIAL_KEYS:
        for base in [KCD_PRIMARY] + KCD_FALLBACKS:
            params = {
                "serviceKey": key,
                "pageNo": page, "numOfRows": size,
                "_type": "json",
            }
            if _is_kcd_code(disease):
                params["diseaseCd"] = disease.upper()
            else:
                params["diseaseNm"] = disease
            try:
                r = await cx.get(base, params=params)
                text = r.text
                if r.status_code != 200:
                    tried.append({"url": str(r.url), "status": r.status_code, "note": "http_not_200"})
                    continue
                if _looks_like_json(text):
                    js = r.json()
                    items = js.get("response", {}).get("body", {}).get("items", {}).get("item")
                    if items:
                        return {"ok": True, "chosen": base, "key_kind": kname, "json_first": text[:500]}
                    tried.append({"url": str(r.url), "note": "json_no_items"})
                else:
                    parsed = xmltodict.parse(text)
                    body = (parsed.get("response") or {}).get("body") or {}
                    items = (body.get("items") or {}).get("item")
                    if items:
                        return {"ok": True, "chosen": base, "key_kind": kname, "xml_first": text[:500]}
                    cmm = (parsed.get("OpenAPI_ServiceResponse") or {}).get("cmmMsgHeader") or {}
                    tried.append({"url": str(r.url), "errMsg": cmm.get("errMsg")})
            except Exception as e:
                tried.append({"url": base, "exception": str(e)})
    return {"ok": False, "error": "kcd_debug_failed", "tried": tried}

@app.get("/kcd")
async def kcd_search(disease: str = Query(...), page: int = 1, size: int = 10, raw: int = 0):
    cx = app.state.httpx
    for kname, key in TRIAL_KEYS:
        for base in [KCD_PRIMARY] + KCD_FALLBACKS:
            params = {"serviceKey": key, "pageNo": page, "numOfRows": size, "_type": "json"}
            if _is_kcd_code(disease):
                params["diseaseCd"] = disease.upper()
            else:
                params["diseaseNm"] = disease
            try:
                r = await cx.get(base, params=params)
                text = r.text
                if r.status_code != 200:
                    continue
                if _looks_like_json(text):
                    js = r.json()
                    items = js.get("response", {}).get("body", {}).get("items", {}).get("item")
                    if items:
                        return {"query": disease, "results": _normalize_kcd_items(items), "used_url": str(r.url)}
                else:
                    parsed = xmltodict.parse(text)
                    items = (parsed.get("response") or {}).get("body", {}).get("items", {}).get("item")
                    if items:
                        return {"query": disease, "results": _normalize_kcd_items(items), "used_url": str(r.url)}
            except Exception:
                continue
    raise HTTPException(502, "KCD fetch failed — check key or params.")
