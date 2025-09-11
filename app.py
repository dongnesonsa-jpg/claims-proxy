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

# ===== KCD (질병명/코드) 영역: 여기부터 붙여넣기 =====
import os
import httpx
import xmltodict
import traceback
from fastapi import Query

KCD_API_KEY = os.getenv("KCD_API_KEY", "")

# 공공데이터포털 안내가 케이스마다 달라서, 가능한 엔드포인트를 전부 시도
KCD_BASES = [
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCdList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCdList",
]

def _looks_like_json(text: str) -> bool:
    t = text.lstrip()
    return t.startswith("{") or t.startswith("[")

def _normalize_kcd_items(items):
    """API 원문 item들을 통일된 구조로 정규화"""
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

@app.get("/_debug_kcd_env")
def debug_kcd_env():
    """환경변수 KCD_API_KEY 상태 간단 확인(보안상 일부만 노출)"""
    raw = KCD_API_KEY or ""
    trimmed = raw.strip()
    return {
        "has_key": bool(raw),
        "len_raw": len(raw),
        "len_trimmed": len(trimmed),
        "starts_with": trimmed[:5],
        "ends_with": trimmed[-5:],
    }

@app.get("/kcd_debug")
async def kcd_debug(
    disease: str = Query(..., description="질병명 예: 요추골절"),
    page: int = 1,
    size: int = 10
):
    """
    KCD 원문 확인용(파싱 없이 첫 1500자만 반환). 어떤 엔드포인트가 정상인지 진단할 때 사용.
    """
    try:
        params = {
            "serviceKey": KCD_API_KEY,   # 반드시 'Decoding(원문) 인증키'
            "diseaseNm": disease,
            "pageNo": page,
            "numOfRows": size,
            "_type": "json",             # JSON 우선 요청
        }
        tried = []
        async with httpx.AsyncClient(timeout=25) as cx:
            for base in KCD_BASES:
                r = await cx.get(base, params=params)
                tried.append({"url": str(r.url), "status": r.status_code, "ct": r.headers.get("content-type")})
                if r.status_code == 200:
                    return {
                        "ok": True,
                        "chosen": {"url": str(r.url), "status": r.status_code, "ct": r.headers.get("content-type")},
                        "tried": tried,
                        "text_first_1500": r.text[:1500],
                    }
        return {"ok": False, "error": "no_200_response", "tried": tried}
    except Exception:
        return {"ok": False, "error": "kcd_debug_exception", "trace": traceback.format_exc()}

@app.get("/kcd")
async def kcd_search(
    disease: str = Query(..., description="질병명칭 예: 요추골절, 추간판탈출증"),
    page: int = 1,
    size: int = 10,
    raw: int = 0,   # raw=1 이면 원문도 함께 반환
):
    """
    KCD 질병명칭/코드 조회.
    - 여러 후보 엔드포인트를 순차 시도
    - JSON 응답 우선 파싱, 실패하면 XML 파싱
    - 정규화된 리스트(results) 반환
    """
    params = {
        "serviceKey": KCD_API_KEY,
        "diseaseNm": disease,
        "pageNo": page,
        "numOfRows": size,
        "_type": "json",
    }
    tried = []
    async with httpx.AsyncClient(timeout=25) as cx:
        for base in KCD_BASES:
            r = await cx.get(base, params=params)
            tried.append({"url": str(r.url), "status": r.status_code, "ct": r.headers.get("content-type")})
            if r.status_code != 200:
                continue

            text = r.text

            # 1) JSON 파싱 시도
            if "application/json" in (r.headers.get("content-type", "")) or _looks_like_json(text):
                try:
                    js = r.json()
                    items = js.get("response", {}).get("body", {}).get("items", {}).get("item", [])
                    results = _normalize_kcd_items(items)
                    payload = {"query": disease, "page": page, "size": size, "results": results, "used": str(r.url)}
                    if raw == 1:
                        payload["raw"] = js
                    return payload
                except Exception:
                    # JSON 구조가 다른 경우를 대비해 XML로도 시도
                    pass

            # 2) XML 파싱 시도
            try:
                parsed = xmltodict.parse(text)
                body = (parsed.get("response") or {}).get("body") or {}
                items = (body.get("items") or {}).get("item")
                results = _normalize_kcd_items(items)
                if results:
                    payload = {"query": disease, "page": page, "size": size, "results": results, "used": str(r.url)}
                    if raw == 1:
                        payload["raw"] = parsed
                    return payload
            except Exception:
                pass

    # 모두 실패 → 진단 정보 반환
    return {
        "error": "kcd_fetch_failed",
        "hint": "serviceKey(Decoding) / 엔드포인트 / 응답형식 확인 필요",
        "tried": tried[:4],
    }
# ===== KCD 영역 끝 =====
