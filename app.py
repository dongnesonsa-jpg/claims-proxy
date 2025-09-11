# app.py — 손해사정 도우미 프록시 (국가법령정보 + KCD)
import os, re, time
from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import httpx, xmltodict
from urllib.parse import quote_plus
from contextlib import asynccontextmanager

# ─────────────────────────────────────────────
# FastAPI + 전역 httpx 클라이언트
# ─────────────────────────────────────────────
KCD_COMMON_HEADERS = {
    "User-Agent": "claims-proxy/1.3",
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
LAW_OC = os.getenv("LAW_OC", "")
LAW_BASE = "https://www.law.go.kr/DRF"

@app.get("/cases")
async def cases(query: str, page: int = 1, display: int = 5, only_supreme: bool = True):
    params = {
        "OC": LAW_OC, "target": "prec", "type": "JSON",
        "search": "2", "query": query, "sort": "ddes",
        "page": str(page), "display": str(display),
        "prncYd": "20160101~20251231"
    }
    if only_supreme:
        params["org"] = "400201"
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
# KCD (질병명/코드) — 공공데이터포털 (HIRA 질병정보서비스)
# ─────────────────────────────────────────────
import re, xmltodict
from urllib.parse import quote_plus
from fastapi import Query, HTTPException

KCD_KEY_DECODED = (os.getenv("KCD_API_KEY") or "").strip()
KCD_KEY_ENCODED = (os.getenv("KCD_API_KEY_ENC") or "").strip()

if not (KCD_KEY_DECODED or KCD_KEY_ENCODED):
    raise RuntimeError("KCD keys not set. Render 환경변수에 KCD_API_KEY 또는 KCD_API_KEY_ENC 넣으세요.")

# 키 후보(원본/URL-encoded/ENC 환경변수) 순서대로 시도
TRIAL_KEYS = []
if KCD_KEY_DECODED:
    TRIAL_KEYS.append(("decoded_env", KCD_KEY_DECODED))
    TRIAL_KEYS.append(("decoded_quoted", quote_plus(KCD_KEY_DECODED)))
if KCD_KEY_ENCODED:
    TRIAL_KEYS.append(("encoded_env", KCD_KEY_ENCODED))

# 엔드포인트 (service1 우선)
KCD_ENDPOINTS = [
    "https://apis.data.go.kr/B551182/diseaseInfoService1/getDissNameCodeList",
    "https://apis.data.go.kr/B551182/diseaseInfoService/getDissNameCodeList",
]

# ---------- 전처리: 한글 질병명 자동 분절/변형 ----------
_KO_TOKENS = [
    # 해부학/부위
    "요추","경추","흉추","천추","요부","경부","흉부","요", "경", "흉",
    "무릎","견관절","고관절","척추","디스크","추간판","수지","수부","족부","팔부","다리","둔부","흉곽",
    # 손상/병변
    "골절","염좌","탈구","타박상","파열","손상","염증","좌상","열상","건염","관절염","신경병증","협착","탈출증",
]

def _split_korean_condition(q: str) -> list[str]:
    """붙여쓴 한글 질병명을 부위/손상 어휘를 기준으로 분절해 후보 쿼리 생성."""
    q = (q or "").strip()
    if not q:
        return []
    cands = set()
    cands.add(q)

    # 1) 사전 어휘에 맞춰 공백 삽입
    s = q
    for t in _KO_TOKENS:
        s = s.replace(t, f" {t} ")
    norm = " ".join(s.split())
    if norm != q:
        cands.add(norm)

    # 2) 사전 토큰이 포함되면 토큰 단독 검색도 추가 (요추, 골절 등)
    for t in _KO_TOKENS:
        if t in q:
            cands.add(t)

    # 3) 2~3글자 단위 n-gram(짧은 보조 검색)
    hangul = re.sub(r"[^가-힣]", "", q)
    for n in (3, 2):
        for i in range(0, max(0, len(hangul)-n+1)):
            cands.add(hangul[i:i+n])

    # 길이/중복 정리
    cands = [x for x in cands if x and len(x) >= 2]
    # 우선순위: 원문 → 분절형 → 토큰/엔그램
    def _score(x: str):
        if x == q: return (0, -len(x))
        if x == norm: return (1, -len(x))
        return (2, -len(x))
    return sorted(cands, key=_score)[:6]   # 과도 호출 방지: 최대 6개만
# ------------------------------------------------------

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

def _attempt_param_sets(query_text: str, page: int, size: int):
    """
    문서/사례에 맞춘 파라미터 조합 자동 시도:
    - searchText: 전처리된 후보들을 순차 시도
    - diseaseType: SICK_NM (이름) / SICK_CD (코드)
    - sickType: 1
    - medTp: 1(의과) → 2(한방)
    """
    if _is_kcd_code(query_text):
        # 코드면 변형 없이 코드 검색만
        candidates = [query_text.strip().upper()]
        disease_types = ["SICK_CD"]
    else:
        candidates = _split_korean_condition(query_text)
        disease_types = ["SICK_NM"]

    for searchText in candidates:
        for diseaseType in disease_types:
            for medTp in (1, 2):
                yield {
                    "searchText": searchText,
                    "diseaseType": diseaseType,
                    "sickType": 1,
                    "medTp": medTp,
                    "pageNo": page,
                    "numOfRows": size,
                    "_type": "json",
                }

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
        for base in KCD_ENDPOINTS:
            for p in _attempt_param_sets(disease, page, size):
                params = {"serviceKey": key, "ServiceKey": key, **p}
                try:
                    r = await cx.get(base, params=params)
                    text = r.text
                    rec = {"url": str(r.url), "status": r.status_code, "key_kind": kname,
                           "searchText": p["searchText"], "diseaseType": p["diseaseType"], "medTp": p["medTp"]}
                    if r.status_code != 200:
                        tried.append({**rec, "note": "http_not_200"})
                        continue
                    if _looks_like_json(text):
                        js = r.json()
                        items = js.get("response", {}).get("body", {}).get("items", {}).get("item")
                        if items:
                            return {"ok": True, "chosen": base, "key_kind": kname, "params": rec, "json_first": text[:700]}
                        tried.append({**rec, "note": "json_no_items"})
                    else:
                        parsed = xmltodict.parse(text)
                        body = (parsed.get("response") or {}).get("body") or {}
                        items = (body.get("items") or {}).get("item")
                        if items:
                            return {"ok": True, "chosen": base, "key_kind": kname, "params": rec, "xml_first": text[:700]}
                        cmm = (parsed.get("OpenAPI_ServiceResponse") or {}).get("cmmMsgHeader") or {}
                        tried.append({**rec, "errMsg": cmm.get("errMsg"), "returnReasonCode": cmm.get("returnReasonCode")})
                except Exception as e:
                    tried.append({**rec, "exception": str(e)})
    return {"ok": False, "error": "kcd_debug_failed", "tried": tried[:14]}

@app.get("/kcd")
async def kcd_search(disease: str = Query(...), page: int = 1, size: int = 10, raw: int = 0):
    cx = app.state.httpx
    seen = {}  # kcdCode 기준 중복 제거
    merged = []

    for kname, key in TRIAL_KEYS:
        for base in KCD_ENDPOINTS:
            for p in _attempt_param_sets(disease, page, size):
                params = {"serviceKey": key, "ServiceKey": key, **p}
                try:
                    r = await cx.get(base, params=params)
                    text = r.text
                    if r.status_code != 200:
                        continue
                    if _looks_like_json(text):
                        js = r.json()
                        items = js.get("response", {}).get("body", {}).get("items", {}).get("item")
                    else:
                        parsed = xmltodict.parse(text)
                        items = (parsed.get("response") or {}).get("body", {}).get("items", {}).get("item")
                    if not items:
                        continue
                    for it in _normalize_kcd_items(items):
                        code = it.get("kcdCode")
                        if code and code not in seen:
                            seen[code] = True
                            merged.append(it)
                    # 충분히 모였으면 조기 반환
                    if len(merged) >= size:
                        return {"query": disease, "results": merged[:size], "used": {"endpoint": base, "params": p}}
                except Exception:
                    continue

    if merged:
        return {"query": disease, "results": merged, "used": "merged_partial"}

    raise HTTPException(502, "KCD fetch failed — check key/params/endpoints.")
