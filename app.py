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
import os, httpx, xmltodict, traceback
from urllib.parse import quote_plus
from fastapi import Query

# 기본 키(Decoding) + 선택 키(Encoding)를 모두 받아서 시험
KCD_KEY_DECODED = (os.getenv("KCD_API_KEY") or "").strip()
KCD_KEY_ENCODED = (os.getenv("KCD_API_KEY_ENC") or "").strip()

# 둘 다 비어있지 않으면 우선순위는: 환경변수로 준 것을 먼저,
# 둘 중 하나만 줬다면 나머지는 코드에서 유도(Decoding → Encoding)
TRIAL_KEYS = []
if KCD_KEY_DECODED:
    TRIAL_KEYS.append(("decoded_env", KCD_KEY_DECODED))
    TRIAL_KEYS.append(("decoded_quoted", quote_plus(KCD_KEY_DECODED)))
if KCD_KEY_ENCODED:
    TRIAL_KEYS.append(("encoded_env", KCD_KEY_ENCODED))

# HTTP/HTTPS + service / service1 + Code/CodeList 네 가지를 다 시도
KCD_BASES = [
    # HTTP
    "http://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "http://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "http://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCdList",
    "http://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCdList",
    # HTTPS
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCdList",
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCdList",
]

KCD_COMMON_HEADERS = {
    "User-Agent": "claims-proxy/1.1",
    "Accept": "application/json, text/plain, */*",
}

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

@app.get("/_debug_kcd_env")
def debug_kcd_env():
    def mask(s):
        s = s or ""
        return {"len": len(s), "head5": s[:5], "tail5": s[-5:], "empty": not bool(s)}
    return {
        "decoded": mask(KCD_KEY_DECODED),
        "encoded": mask(KCD_KEY_ENCODED),
        "trial_keys_len": len(TRIAL_KEYS),
    }

@app.get("/kcd_debug")
async def kcd_debug(
    disease: str = Query(..., description="질병명 예: 요추골절"),
    page: int = 1,
    size: int = 10,
    _force_http: int = 0,  # 1이면 HTTP만 시도
):
    tried = []
    bases = [u for u in KCD_BASES if not (_force_http == 1 and u.startswith("https://"))]
    # 키 후보가 하나도 없으면 Decoding키만 환경변수 확인
    keys = TRIAL_KEYS or [("decoded_env_only", KCD_KEY_DECODED)]

    async with httpx.AsyncClient(
        timeout=25, verify=False, follow_redirects=True, headers=KCD_COMMON_HEADERS
    ) as cx:
        for kname, key in keys:
            if not key:
                continue
            for base in bases:
                params = {
                    "serviceKey": key,          # 현재 키 후보
                    "diseaseNm": disease,
                    "pageNo": page,
                    "numOfRows": size,
                    "_type": "json",            # 일부 엔드포인트는 무시
                }
                try:
                    r = await cx.get(base, params=params)
                    rec = {
                        "url": str(r.url),
                        "status": r.status_code,
                        "ct": r.headers.get("content-type"),
                        "key_kind": kname,
                    }
                    if r.status_code != 200:
                        tried.append({**rec, "note": "http_status_not_200"})
                        continue

                    text = r.text

                    # 1) JSON 시도
                    if _looks_like_json(text) or "application/json" in (rec["ct"] or ""):
                        try:
                            js = r.json()
                            # 정상 아이템인지 확인
                            items = js.get("response", {}).get("body", {}).get("items", {}).get("item")
                            if items:
                                return {"ok": True, "chosen": rec, "json_first_800": text[:800]}
                            # OpenAPI_ServiceResponse 형태의 에러도 JSON으로 올 수 있음
                            tried.append({**rec, "json_no_items": True, "json_first_800": text[:800]})
                            continue
                        except Exception as e:
                            tried.append({**rec, "json_parse_error": str(e)})

                    # 2) XML 시도
                    try:
                        parsed = xmltodict.parse(text)
                        # 정상 케이스
                        body = (parsed.get("response") or {}).get("body") or {}
                        items = (body.get("items") or {}).get("item")
                        if items:
                            return {"ok": True, "chosen": rec, "xml_first_800": text[:800]}
                        # 에러 케이스(OpenAPI_ServiceResponse)
                        cmm = (parsed.get("OpenAPI_ServiceResponse") or {}).get("cmmMsgHeader") or {}
                        if cmm:
                            rec["errMsg"] = cmm.get("errMsg")
                            rec["returnReasonCode"] = cmm.get("returnReasonCode")
                        tried.append({**rec, "xml_no_items": True, "xml_first_800": text[:800]})
                    except Exception as e:
                        tried.append({**rec, "xml_parse_error": str(e)})

                except Exception as e:
                    tried.append({"url": f"{base}?...", "key_kind": kname, "exception": str(e)})

    return {"ok": False, "error": "kcd_debug_failed", "tried": tried}

@app.get("/kcd")
async def kcd_search(
    disease: str = Query(..., description="질병명칭 예: 요추골절, 추간판탈출증"),
    page: int = 1,
    size: int = 10,
    raw: int = 0,
    _force_http: int = 0,
):
    tried = []
    bases = [u for u in KCD_BASES if not (_force_http == 1 and u.startswith("https://"))]
    keys = TRIAL_KEYS or [("decoded_env_only", KCD_KEY_DECODED)]

    async with httpx.AsyncClient(
        timeout=25, verify=False, follow_redirects=True, headers=KCD_COMMON_HEADERS
    ) as cx:
        for kname, key in keys:
            if not key:
                continue
            for base in bases:
                params = {
                    "serviceKey": key,
                    "diseaseNm": disease,
                    "pageNo": page,
                    "numOfRows": size,
                    "_type": "json",
                }
                try:
                    r = await cx.get(base, params=params)
                    meta = {"url": str(r.url), "status": r.status_code, "ct": r.headers.get("content-type"), "key_kind": kname}
                    if r.status_code != 200:
                        tried.append({**meta, "note": "http_status_not_200"})
                        continue

                    text = r.text

                    # JSON 파싱
                    if _looks_like_json(text) or "application/json" in (meta["ct"] or ""):
                        try:
                            js = r.json()
                            items = js.get("response", {}).get("body", {}).get("items", {}).get("item")
                            if items:
                                results = _normalize_kcd_items(items)
                                payload = {"query": disease, "page": page, "size": size, "results": results, "used": meta}
                                if raw == 1:
                                    payload["raw"] = js
                                return payload
                            tried.append({**meta, "json_no_items": True})
                            continue
                        except Exception as e:
                            tried.append({**meta, "json_parse_error": str(e)})

                    # XML 파싱
                    try:
                        parsed = xmltodict.parse(text)
                        body = (parsed.get("response") or {}).get("body") or {}
                        items = (body.get("items") or {}).get("item")
                        if items:
                            results = _normalize_kcd_items(items)
                            payload = {"query": disease, "page": page, "size": size, "results": results, "used": meta}
                            if raw == 1:
                                payload["raw"] = parsed
                            return payload
                        # 에러 메시지 수집
                        cmm = (parsed.get("OpenAPI_ServiceResponse") or {}).get("cmmMsgHeader") or {}
                        if cmm:
                            meta["errMsg"] = cmm.get("errMsg")
                            meta["returnReasonCode"] = cmm.get("returnReasonCode")
                        tried.append({**meta, "xml_no_items": True})
                    except Exception as e:
                        tried.append({**meta, "xml_parse_error": str(e)})

                except Exception as e:
                    tried.append({"url": f"{base}?...", "key_kind": kname, "exception": str(e)})

    return {
        "error": "kcd_fetch_failed",
        "hint": "serviceKey 인코딩/디코딩, 엔드포인트(service/service1), HTTP/HTTPS 조합을 시험 중입니다.",
        "tried": tried[:12],
    }
