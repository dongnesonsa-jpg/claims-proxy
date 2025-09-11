# app.py — 손해사정 도우미 프록시 (국가법령정보 + KCD + ICD-11)
import os
import httpx
import xmltodict
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware

# ===================== 환경변수 =====================
LAW_OC = os.getenv("LAW_OC", "")                 # 국가법령정보 기관코드(OC)
KCD_API_KEY = os.getenv("KCD_API_KEY", "")       # 공공데이터포털(보건질병) Decoding 키
WHO_ICD_API_KEY = os.getenv("WHO_ICD_API_KEY", "")  # WHO ICD-11 키(선택)

# ===================== 상수 =====================
# 국가법령정보(원본은 http) — 프록시가 https로 감싸줌
LAW_BASE = "http://www.law.go.kr/DRF"

# WHO ICD-11 검색 (선택)
ICD11_BASE = "https://id.who.int/icd/release/11/2024-05/mms/search"

# ===================== FastAPI =====================
app = FastAPI(title="Claims Assistant Proxy")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ===================== 헬스체크 =====================
@app.get("/")
async def root():
    return {"ok": True, "service": "claims-proxy"}

# ===================== 국가법령정보 =====================
# 판례 목록
@app.get("/cases")
async def cases(
    query: str,
    page: int = 1,
    display: int = 5,
    only_supreme: bool = True
):
    params = {
        "OC": LAW_OC,
        "target": "prec",
        "type": "JSON",
        "search": "2",             # 전문/요지 검색
        "query": query,
        "sort": "ddes",            # 최신순
        "page": str(page),
        "display": str(display),
        "prncYd": "20160101~20251231"  # 기간 필터(예시)
    }
    if only_supreme:
        params["org"] = "400201"  # 대법원만
    async with httpx.AsyncClient(timeout=20) as cx:
        r = await cx.get(f"{LAW_BASE}/lawSearch.do", params=params)
        r.raise_for_status()
        return r.json()

# 판례 본문
@app.get("/case_body")
async def case_body(id: str):
    params = {"OC": LAW_OC, "target": "prec", "type": "JSON", "ID": id}
    async with httpx.AsyncClient(timeout=20) as cx:
        r = await cx.get(f"{LAW_BASE}/lawService.do", params=params)
        r.raise_for_status()
        return r.json()

# 법령 목록
@app.get("/laws")
async def laws(query: str, page: int = 1, display: int = 5):
    params = {
        "OC": LAW_OC,
        "target": "law",
        "type": "JSON",
        "search": "1",
        "query": query,
        "page": str(page),
        "display": str(display),
    }
    async with httpx.AsyncClient(timeout=20) as cx:
        r = await cx.get(f"{LAW_BASE}/lawSearch.do", params=params)
        r.raise_for_status()
        return r.json()

# 법령 본문(현행 전체 eflaw)
@app.get("/lawtext")
async def lawtext(id: str):
    params = {"OC": LAW_OC, "target": "eflaw", "type": "JSON", "ID": id}
    async with httpx.AsyncClient(timeout=25) as cx:
        r = await cx.get(f"{LAW_BASE}/lawService.do", params=params)
        r.raise_for_status()
        return r.json()

# ===================== KCD (질병명/코드) =====================
# 공공데이터포털 REST(JSON) 호출 → 정규화 반환
@app.get("/kcd")
async def kcd_search(
    disease: str = Query(..., description="질병명칭 예: 요추골절, 추간판탈출증"),
    page: int = 1,
    size: int = 10,
    raw: int = 0,  # 1이면 원문도 함께 반환(디버그용)
):
    """
    KCD 질병명칭/코드 조회 (REST JSON)
    문서: /B551182/diseaseInfoService1/getDissNameCodeList
    """
    base = "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList"
    params = {
        "serviceKey": KCD_API_KEY,   # 반드시 Decoding 키(원본)
        "diseaseNm": disease,
        "pageNo": page,
        "numOfRows": size,
        "_type": "json",             # 가능하면 JSON 응답
    }

    async with httpx.AsyncClient(timeout=25) as cx:
        r = await cx.get(base, params=params)
        text = r.text

    # 1차: JSON으로 파싱
    try:
        js = await _safe_json(r)
        items = js.get("response", {}).get("body", {}).get("items", {}).get("item", [])
        if isinstance(items, dict):
            items = [items]
        results = [{
            "kcdCode": it.get("sickCd") or it.get("kcdCd") or it.get("code"),
            "diseaseName": it.get("sickNm") or it.get("kcdNm") or it.get("name"),
            "engName": it.get("engNm"),
        } for it in items]
        payload = {"query": disease, "page": page, "size": size, "results": results}
        if raw == 1:
            payload["raw"] = js
        return payload
    except Exception:
        pass

    # 2차: XML로 파싱 시도(혹시 JSON 미지원 인스턴스 대비)
    try:
        parsed = xmltodict.parse(text)
        body = parsed.get("response", {}).get("body", {})
        items = (body.get("items") or {}).get("item")
        if items:
            if isinstance(items, dict):
                items = [items]
            results = [{
                "kcdCode": it.get("sickCd") or it.get("kcdCd") or it.get("code"),
                "diseaseName": it.get("sickNm") or it.get("kcdNm") or it.get("name"),
                "engName": it.get("engNm"),
            } for it in items]
            payload = {"query": disease, "page": page, "size": size, "results": results}
            if raw == 1:
                payload["raw"] = parsed
            return payload
    except Exception:
        pass

    # 모두 실패 → 원문 일부를 돌려 디버깅
    return {"error": "kcd_fetch_failed", "hint": "serviceKey/endpoint 확인", "sample": text[:800]}

async def _safe_json(r: httpx.Response):
    # 일부 케이스에서 200이지만 JSON이 아닐 수 있어 보호 파싱
    ct = r.headers.get("content-type", "")
    if "application/json" in ct:
        return r.json()
    # 그래도 시도
    return r.json()

# ===================== ICD-11 (선택) =====================
@app.get("/icd11")
async def icd11(q: str, limit: int = 8):
    headers = {"Accept-Language": "ko"}
    if WHO_ICD_API_KEY:
        headers["Authorization"] = f"Bearer {WHO_ICD_API_KEY}"
    params = {"q": q, "flatResults": "true", "limit": str(limit)}
    async with httpx.AsyncClient(timeout=20, headers=headers) as cx:
        r = await cx.get(ICD11_BASE, params=params)
        r.raise_for_status()
        return r.json()
# --- KCD 원문 디버그용: 파싱 없이 그대로 보여주기 ---
@app.get("/kcd_debug")
async def kcd_debug(
    disease: str = Query(..., description="질병명 예: 요추골절"),
    page: int = 1,
    size: int = 10
):
    base = "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList"
    params = {
        "serviceKey": KCD_API_KEY,  # 반드시 Decoding 키
        "diseaseNm": disease,
        "pageNo": page,
        "numOfRows": size,
        "_type": "json"
    }
    async with httpx.AsyncClient(timeout=25) as cx:
        r = await cx.get(base, params=params)

    # 원문 그대로 반환 (JSON 파싱 시도 안 함)
    return {
        "status": r.status_code,
        "url": r.url.__str__(),
        "headers": dict(r.headers),
        "text": r.text[:1500]  # 원문 앞 1500자만
    }
import traceback

@app.get("/kcd_debug")
async def kcd_debug(
    disease: str = Query(..., description="질병명 예: 요추골절"),
    page: int = 1,
    size: int = 10
):
    try:
        base = "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList"
        params = {
            "serviceKey": KCD_API_KEY,  # 반드시 Decoding(원문) 키
            "diseaseNm": disease,
            "pageNo": page,
            "numOfRows": size,
            "_type": "json"
        }
        async with httpx.AsyncClient(timeout=25) as cx:
            r = await cx.get(base, params=params)
        # 예외 없이 여기까지 왔다면, 원문을 잘라서 그대로 돌려준다
        return {
            "ok": True,
            "status": r.status_code,
            "url": str(r.url),
            "content_type": r.headers.get("content-type"),
            "text_first_1500": r.text[:1500]
        }
    except Exception:
        # 어떤 예외가 났는지 그대로 돌려준다 (500 안 나고 JSON으로 받기 위함)
        return {
            "ok": False,
            "error": "kcd_debug_exception",
            "trace": traceback.format_exc()
        }
@app.get("/_debug_kcd_env")
def debug_kcd_env():
    # 앞뒤 공백을 제거한 버전과 원본 길이를 모두 보여줌
    raw = KCD_API_KEY or ""
    trimmed = raw.strip()
    return {
        "has_key": bool(raw),
        "len_raw": len(raw),
        "len_trimmed": len(trimmed),
        "starts_with": trimmed[:5],
        "ends_with": trimmed[-5:]
    }
