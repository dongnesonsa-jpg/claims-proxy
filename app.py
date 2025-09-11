# app.py — 손해사정 도우미 프록시 (국가법령정보 + KCD)
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from urllib.parse import quote_plus
import httpx
import os
import traceback
import xmltodict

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
#  - Decoding 키만 넣어도 자동으로 Encoding하여 호출
#  - HTTPS TLS 이슈 대비: HTTP 우선 → 실패 시 HTTPS도 시도
#  - 응답은 대부분 XML이므로 XML 파싱을 기본으로 처리 (JSON 오면 그대로)
# ─────────────────────────────────────────────────────────

# (환경변수) Decoding 키가 보통 들어옴. 인코딩된 키가 별도로 있으면 우선 사용.
KCD_API_KEY_RAW = os.getenv("KCD_API_KEY", "")       # Decoding(평문) 키
KCD_API_KEY_ENC = os.getenv("KCD_API_KEY_ENC", "")   # Encoding(퍼센트 인코딩) 키

def get_kcd_service_key() -> str:
    """Encoding 키가 있으면 그대로, 없으면 Decoding 키를 URL 인코딩해서 사용"""
    if KCD_API_KEY_ENC.strip():
        return KCD_API_KEY_ENC.strip()
    return quote_plus(KCD_API_KEY_RAW.strip()) if KCD_API_KEY_RAW else ""

# HTTP 우선(일부 환경 TLS 핸드셰이크 에러 회피), 필요시 HTTPS도 시도
KCD_BASES = [
    # HTTP
    "http://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "http://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "http://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCdList",
    "http://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCdList",
    # HTTPS (마지막에 시도)
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCdList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCdList",
]

KCD_COMMON_HEADERS = {
    "User-Agent": "claims-proxy/1.0",
    "Accept": "application/json, text/plain, */*",
}

def _looks_like_json(text: str) -> bool:
    t = text.lstrip()
    return t.startswith("{") or t.startswith("[")

def _normalize_kcd_items(items):
    """응답에서 공통 필드만 추출해 표준화"""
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

# 환경변수 확인용(보안상 앞/뒤 5자리 정도만 노출)
@app.get("/_debug_kcd_env")
def debug_kcd_env():
    raw = KCD_API_KEY_RAW or ""
    trimmed = raw.strip()
    return {
        "has_key": bool(raw),
        "len_raw": len(raw),
        "len_trimmed": len(trimmed),
        "starts_with": trimmed[:5],
        "ends_with": trimmed[-5:],
        "has_enc_key": bool(KCD_API_KEY_ENC.strip())
    }

# KCD 원문 확인(디버그) — 첫 1500자만 노출
@app.get("/kcd_debug")
async def kcd_debug(
    disease: str = Query(..., description="질병명 예: 요추골절"),
    page: int = 1,
    size: int = 10,
    _force_http: int = 0,   # 1 → HTTP만 강제
):
    try:
        params = {
            "serviceKey": get_kcd_service_key(),  # ✅ 자동 인코딩된 키 사용
            "diseaseNm": disease,
            "pageNo": page,
            "numOfRows": size,
            "_type": "json",                      # JSON 요청(무시될 수 있음)
        }
        tried = []

        bases = KCD_BASES
        if _force_http == 1:
            bases = [u for u in KCD_BASES if u.startswith("http://")]

        async with httpx.AsyncClient(
            timeout=25,
            verify=False,                 # HTTPS TLS 이슈 회피(공개 데이터라 허용)
            follow_redirects=True,
            headers=KCD_COMMON_HEADERS,
        ) as cx:
            for base in bases:
                try:
                    r = await cx.get(base, params=params)
                    tried.append({
                        "url": str(r.url),
                        "status": r.status_code,
                        "ct": r.headers.get("content-type"),
                    })
                    if r.status_code == 200:
                        return {
                            "ok": True,
                            "chosen": {
                                "url": str(r.url),
                                "status": r.status_code,
                                "ct": r.headers.get("content-type"),
                            },
                            "tried": tried,
                            "text_first_1500": r.text[:1500],
                        }
                except Exception as e:
                    tried.append({
                        "url": f"{base}?... (exception)",
                        "error": str(e),
                    })
        return {"ok": False, "error": "no_200_response", "tried": tried}
    except Exception:
        return {"ok": False, "error": "kcd_debug_exception", "trace": traceback.format_exc()}

# KCD 정규화 응답
@app.get("/kcd")
async def kcd_search(
    disease: str = Query(..., description="질병명칭 예: 요추골절, 추간판탈출증"),
    page: int = 1,
    size: int = 10,
    raw: int = 0,          # 1 → 원문도 포함
    _force_http: int = 0,  # 1 → HTTP만 강제
):
    params = {
        "serviceKey": get_kcd_service_key(),  # ✅ 자동 인코딩된 키 사용
        "diseaseNm": disease,
        "pageNo": page,
        "numOfRows": size,
        "_type": "json",   # 지원하면 JSON, 보통은 XML
    }
    tried = []

    bases = KCD_BASES
    if _force_http == 1:
        bases = [u for u in KCD_BASES if u.startswith("http://")]

    async with httpx.AsyncClient(
        timeout=25,
        verify=False,                 # HTTPS TLS 이슈 회피
        follow_redirects=True,
        headers=KCD_COMMON_HEADERS,
    ) as cx:
        for base in bases:
            try:
                r = await cx.get(base, params=params)
                tried.append({
                    "url": str(r.url),
                    "status": r.status_code,
                    "ct": r.headers.get("content-type"),
                })
                if r.status_code != 200:
                    continue

                text = r.text

                # 1) JSON 시도
                if "application/json" in (r.headers.get("content-type", "") or "") or _looks_like_json(text):
                    try:
                        js = r.json()
                        items = js.get("response", {}).get("body", {}).get("items", {}).get("item", [])
                        results = _normalize_kcd_items(items)
                        payload = {
                            "query": disease,
                            "page": page,
                            "size": size,
                            "results": results,
                            "used": str(r.url),
                        }
                        if raw == 1:
                            payload["raw"] = js
                        return payload
                    except Exception:
                        pass

                # 2) XML 파싱 (기본)
                try:
                    parsed = xmltodict.parse(text)
                    body = (parsed.get("response") or {}).get("body") or {}
                    items = (body.get("items") or {}).get("item", [])
                    results = _normalize_kcd_items(items)
                    payload = {
                        "query": disease,
                        "page": page,
                        "size": size,
                        "results": results,
                        "used": str(r.url),
                    }
                    if raw == 1:
                        payload["raw"] = parsed
                    return payload
                except Exception as e:
                    tried.append({"url": str(r.url), "xml_error": str(e)})
            except Exception as e:
                tried.append({"url": base, "error": str(e)})

    return {
        "error": "kcd_fetch_failed",
        "hint": "serviceKey(Encoding)/엔드포인트/응답형식 확인 필요",
        "tried": tried[:8],
    }
