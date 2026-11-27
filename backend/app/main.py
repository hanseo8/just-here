from __future__ import annotations

import hashlib
import tempfile
import sqlite3
import os
from datetime import datetime
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import analytics
from . import admin_security
from . import deals
from . import duo
from . import engine
from . import guest_token
from . import google_places
from . import kakao
from . import location_search
from . import beta_campaign
from . import rewards
from . import payouts
from . import coupons
from . import account_requests
from . import account_deletion
from . import native_auth
from . import reward_identity
from .request_guard import RequestGuard
from . import share
from . import titles
from . import users
from . import weather as weather_api
from .radius import (
    KST,
    suggest_intent,
    suggest_intent_reason,
    suggest_meal_context,
    suggest_meal_reason,
)
from .seed import CENTER_LAT, CENTER_LNG, sample_taste_pairs

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

WEB_DIR = Path(__file__).resolve().parents[2] / "web"

app = FastAPI(title="그냥여기 MVP", version="0.3.0")
_ACTIVE_STORAGE_REQUESTS = 0
app.add_middleware(RequestGuard)
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def private_rewards_responses(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/v1/rewards", "/v1/merchant/", "/v1/admin/", "/v1/analytics/summary", "/v1/me", "/v1/auth/", "/v1/location/")):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if "Referrer-Policy" not in response.headers:
        response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.middleware("http")
async def hide_internal_review(request: Request, call_next):
    path = request.url.path.lower()
    review = (
        path.startswith("/review-songdo")
        or path.startswith("/v1/review/songdo")
        or path.endswith("/review-songdo.html")
        or path.endswith("/review-songdo.js")
    )
    if not review:
        return await call_next(request)
    from .verified_menus import review_exposed

    token = request.headers.get("x-admin-token")
    authorized = analytics.admin_token_ok(token) and (
        not admin_security.required() or admin_security.session_valid(request.headers.get('x-admin-session'))
    )
    if review_exposed() or authorized:
        return await call_next(request)
    return JSONResponse({"detail": "not found"}, status_code=404)


@app.on_event("startup")
def _bootstrap_verified_menus() -> None:
    try:
        from .verified_menus import bootstrap_persistent_catalog

        bootstrap_persistent_catalog()
    except Exception:
        return


@app.middleware("http")
async def storage_recovery_gate(request: Request, call_next):
    # Single-worker deployment: let admitted requests drain before file recovery.
    global _ACTIVE_STORAGE_REQUESTS
    if request.url.path in {"/health", "/v1/admin/storage", "/v1/admin/storage/backup"} or request.url.path.startswith('/v1/admin/account-deletions'):
        return await call_next(request)
    if (users.data_dir() / ".storage-maintenance").exists():
        return JSONResponse({"detail": "데이터 점검 중이에요. 잠시 후 다시 시도해 주세요."},
                            status_code=503, headers={"Retry-After": "60", "Cache-Control": "no-store"})
    _ACTIVE_STORAGE_REQUESTS += 1
    try:
        return await call_next(request)
    finally:
        _ACTIVE_STORAGE_REQUESTS -= 1


class SwipeBody(BaseModel):
    session_id: str
    card_id: str
    menu_id: str
    action: Literal["nope", "lets_go"]
    pack_id: str | None = None
    meal_context: Literal["meal", "late_night", "anju"] | None = None
    action_id: str | None = None
    epoch: int | None = None
    uid: str | None = None


class SessionStartBody(BaseModel):
    visit_radius_m: int = Field(default=700, ge=100, le=3000)
    lat: float
    lng: float
    intent: Literal["visit", "delivery"] = "visit"
    weather: Literal["clear", "rain", "snow", "hot", "cold"] = "clear"
    taste: list[str] = Field(default_factory=list)
    meal_context: Literal["meal", "late_night", "anju"] = "meal"
    uid: str | None = None


class GuestAuthBody(BaseModel):
    device_id: str = Field(min_length=1, max_length=128)
    firebase_uid: str | None = Field(default=None, max_length=256)


class KakaoLinkBody(BaseModel):
    guest_uid: str
    access_token: str


class KakaoCodeBody(BaseModel):
    guest_uid: str
    code: str
    redirect_uri: str


class NativeKakaoStartBody(BaseModel):
    guest_uid: str = Field(min_length=1, max_length=80)
    challenge: str = Field(pattern=r'^[a-f0-9]{64}$')


class NativeKakaoCompleteBody(BaseModel):
    guest_uid: str = Field(min_length=1, max_length=80)
    attempt_id: str = Field(min_length=20, max_length=80)
    verifier: str = Field(min_length=40, max_length=128)
    ticket: str = Field(min_length=40, max_length=128)


class TasteSyncBody(BaseModel):
    uid: str
    taste: list[str] = Field(default_factory=list)


class MealConfirmBody(BaseModel):
    uid: str
    menu_id: str = ""
    category: str = ""
    kind: str = ""
    place_name: str = ""
    eaten: bool


class UnlockBody(BaseModel):
    uid: str
    key: Literal["story_gold"]


class ExcludeBody(BaseModel):
    uid: str
    session_id: str | None = None
    kind: str = ""
    category: str = ""
    exclude: bool = True


class AnalyticsEventBody(BaseModel):
    event: str
    uid: str | None = None
    device_id: str | None = None
    props: dict = Field(default_factory=dict)


class RewardHandoffBody(BaseModel):
    uid: str


class RewardDecisionBody(BaseModel):
    approve: bool
    reason: str = ""


class PayoutRequestBody(BaseModel):
    uid: str
    receipt_id: str = Field(min_length=1, max_length=100)
    request_id: str = Field(min_length=8, max_length=100)
    bank: str = Field(min_length=1, max_length=40)
    account: str = Field(min_length=8, max_length=30)
    holder: str = Field(min_length=1, max_length=40)
    consent: bool


class PayoutDecisionBody(BaseModel):
    action: Literal["processing", "paid", "rejected"]
    reference: str = Field(default="", max_length=100)
    reason: str = Field(default="", max_length=240)
    no_transfer: bool = False


class BetaPayoutBody(BaseModel):
    uid: str = Field(min_length=1, max_length=160)
    request_id: str = Field(min_length=8, max_length=100)
    bank: str = Field(min_length=1, max_length=40)
    account: str = Field(min_length=8, max_length=30)
    holder: str = Field(min_length=1, max_length=40)
    consent: bool


def _guest_header(request: Request) -> str:
    return (request.headers.get("x-guest-token") or request.headers.get("X-Guest-Token") or "").strip()


def _require_uid(request: Request, uid: str) -> str:
    uid = (uid or "").strip()
    if not uid:
        raise HTTPException(401, "guest token required")
    payload = guest_token.verify(_guest_header(request))
    if not payload or payload.get("uid") != uid:
        raise HTTPException(401, "guest token required")
    return uid


def _stale_response(s: engine.Session) -> JSONResponse:
    cards, radius, gold = engine.present_feed(s)
    payload = _feed_payload(s, cards, radius, gold)
    payload["ok"] = False
    payload["stale"] = True
    return JSONResponse(status_code=409, content=payload)


def _optional_uid(request: Request, uid: str | None) -> str | None:
    if not uid:
        return None
    return _require_uid(request, uid)


def _verified_menu_status() -> dict:
    try:
        from .verified_menus import overlay_status

        return overlay_status()
    except Exception:
        return {"visit_overlay": False, "operational": False}


def _public_storage_status() -> dict:
    try:
        from . import storage

        return storage.public_status()
    except Exception:
        return {"ok": False, "persistent": False}


def _admin_storage_status() -> dict:
    try:
        from . import storage

        return {**storage.admin_snapshot(), "maintenance": {
            "enabled": (users.data_dir() / ".storage-maintenance").exists(),
            "active_requests": _ACTIVE_STORAGE_REQUESTS,
        }}
    except Exception as exc:
        return {"ok": False, "persistent": False, "error": str(exc)}


_ADMIN_NO_STORE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, private",
    "Pragma": "no-cache",
}


def _require_admin(request: Request, token: str | None = None) -> None:
    raw = request.headers.get("x-admin-token")
    if not analytics.admin_token_ok(raw):
        admin_security.alert('admin_denied')
        raise HTTPException(
            401,
            "admin token required",
            headers=_ADMIN_NO_STORE,
        )
    if admin_security.required() and not admin_security.session_valid(request.headers.get('x-admin-session')):
        admin_security.alert('otp_denied')
        raise HTTPException(401, 'admin second factor required', headers=_ADMIN_NO_STORE)


def _admin_json(payload: dict) -> JSONResponse:
    return JSONResponse(payload, headers=_ADMIN_NO_STORE)


def _require_rewards() -> None:
    current = rewards.status()
    if not current["enabled"]:
        raise HTTPException(503, detail={"error": "rewards_unavailable", **current})


def _strip(cards: list[dict]) -> list[dict]:
    return [{k: v for k, v in c.items() if not k.startswith("_")} for c in cards]


def _feed_payload(s: engine.Session, cards: list[dict], radius: int, gold: bool = False) -> dict:
    meta = engine.session_meta(s)
    pack = engine.pack_meta(s)
    if pack["adjust_needed"]:
        copy = "어떤 쪽으로 다시 골라볼까요?"
    elif s.intent == "delivery" and s.meal_context == "late_night":
        copy = "야식, 고르면 이 브랜드 주문 화면으로 이어져요"
    elif s.intent == "delivery" and s.meal_context == "anju":
        copy = "술안주, 고르면 이 브랜드 주문 화면으로 이어져요"
    elif s.intent == "delivery":
        copy = "고르면 이 브랜드 주문 화면으로 이어져요"
    elif s.meal_context == "late_night":
        copy = "야식, 한 장씩 골라볼게요"
    elif s.meal_context == "anju":
        copy = "술안주로 한 장씩 골라볼게요"
    else:
        copy = "오늘 뭐 먹을지, 한 장씩 골라볼게요"
    return {
        "session_id": s.id,
        "intent": s.intent,
        "meal_context": s.meal_context,
        "weather": s.weather,
        "effective_radius_m": radius,
        "perfect_slots_left": s.perfect_slots_left,
        "copy": copy,
        "tier": meta["tier"],
        "tier_label": meta["tier_label"],
        "hub_id": meta["hub_id"],
        "inventory_source": meta["inventory_source"],
        "kakao_enabled": meta["kakao_enabled"],
        "nudge": None,
        "cards": _strip(cards),
        "empty": len(cards) == 0 and not pack["adjust_needed"],
        **engine.empty_guide(s),
        **pack,
    }


def _build_persona(s: engine.Session, place: dict) -> dict:
    from .radius import haversine_m

    dist = haversine_m(s.lat, s.lng, place["lat"], place["lng"])
    # enrich price for flexer/value titles
    if "price_krw" not in place:
        from .place_meta import estimated_price_krw

        place = {**place, "price_krw": estimated_price_krw(place)}
    persona = titles.resolve_persona(
        intent=s.intent,
        weather=s.weather,
        left_swipe_count=s.left_swipe_count,
        right_swipe_count=s.right_swipe_count,
        decision_time_seconds=engine.decision_seconds(s),
        distance_m=dist,
        place=place,
        category_path=list(getattr(s, "category_path", []) or []),
        herbivore_streak=int(getattr(s, "herbivore_streak", 0) or 0),
        taste=list(s.taste or []),
    )
    return persona


def _receipt_title(s: engine.Session, place: dict) -> str:
    return _build_persona(s, place)["title"]


@app.get("/health")
def health():
    return {
        "ok": True,
        "service": "just-here-mvp",
        "kakao_enabled": kakao.kakao_configured(),
        "auth": "guest_first",
        "storage": _public_storage_status(),
    }


@app.get("/v1/google/place-photo")
def google_place_photo(token: str = Query(..., min_length=20, max_length=1600)):
    """현재 장소 사진을 서버에서 중계한다. 사진 파일은 서버에 저장하지 않는다."""
    result = google_places.fetch_photo(token)
    if not result:
        raise HTTPException(404, "place photo unavailable")
    content, media_type = result
    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/v1/google/place-photo/meta")
def google_place_photo_meta(token: str = Query(..., min_length=20, max_length=1600)):
    """사진 출처 표기와 Google 지도 연결을 위한 일회성 메타데이터."""
    result = google_places.metadata(token)
    if not result:
        raise HTTPException(404, "place photo unavailable")
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@app.post("/v1/analytics/event")
def analytics_event(body: AnalyticsEventBody):
    """클라이언트 퍼널 이벤트 수집 (공개, 허용 이벤트만)."""
    try:
        row = analytics.append_event(
            body.event,
            uid=body.uid or "",
            device_id=body.device_id or "",
            props=body.props or {},
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "ts": row["ts"]}


class LocationSearchBody(BaseModel):
    query: str = Field(min_length=2, max_length=80)


@app.post('/v1/location/search')
def search_location(body: LocationSearchBody):
    query = body.query.strip()
    if len(query) < 2 or any(ord(c) < 32 or ord(c) == 127 for c in query):
        raise HTTPException(400, '동네·역 이름이나 주소를 두 글자 이상 입력해 주세요.', headers={'Cache-Control': 'no-store'})
    try:
        results = location_search.search(query)
    except RuntimeError:
        raise HTTPException(503, '위치 검색을 잠시 사용할 수 없어요. 잠시 후 다시 검색하거나 현재 위치를 확인해 주세요.', headers={'Cache-Control': 'no-store'}) from None
    return JSONResponse({'results': results, 'source': 'kakao'}, headers={'Cache-Control': 'no-store'})


@app.get("/v1/analytics/summary")
def analytics_summary(
    request: Request,
    token: str | None = Query(None),
    days: int = Query(7, ge=1, le=30),
):
    """ADMIN_TOKEN 필요. CTO 대시보드용 집계."""
    _require_admin(request)
    return _admin_json(analytics.summarize(since_days=days))


class AdminLoginBody(BaseModel):
    otp: str = Field(default="", max_length=6)


@app.post("/v1/admin/auth")
def admin_login(request: Request, body: AdminLoginBody):
    if not analytics.admin_token_ok(request.headers.get('x-admin-token')):
        admin_security.alert('admin_denied')
        raise HTTPException(401, 'admin token required', headers=_ADMIN_NO_STORE)
    if not admin_security.required():
        return _admin_json({'two_factor_required': False, 'session_token': '', 'expires_in': 0})
    try:
        admin_security.key()
    except ValueError:
        raise HTTPException(503, 'admin second factor configuration unavailable', headers=_ADMIN_NO_STORE)
    try:
        session = admin_security.login(body.otp)
    except ValueError:
        admin_security.alert('otp_denied')
        raise HTTPException(401, 'invalid or reused second factor', headers=_ADMIN_NO_STORE)
    return _admin_json({'two_factor_required': True, 'session_token': session, 'expires_in': admin_security.TTL})


@app.post("/v1/admin/logout")
def admin_logout(request: Request):
    _require_admin(request)
    admin_security.revoke(request.headers.get('x-admin-session'))
    return _admin_json({'ok': True})


@app.get("/v1/admin/security")
def admin_security_status(request: Request):
    _require_admin(request)
    return _admin_json(admin_security.snapshot())


@app.get("/v1/admin/storage")
def admin_storage(request: Request, token: str | None = Query(None)):
    """경로·파일 상태·메모리 건수. 공개 /health에는 넣지 않는다."""
    _require_admin(request, token)
    return _admin_json(_admin_storage_status())


@app.get("/v1/admin/storage/backup")
def admin_storage_backup(request: Request, token: str | None = Query(None)):
    """사용자·이벤트·메뉴 파일 백업. 시크릿은 제외한다."""
    _require_admin(request, token)
    from . import storage

    return _admin_json(storage.backup_payload())


@app.get("/v1/review/songdo")
def review_songdo(
    taste: str = "",
    meal_context: str = "meal",
    prefer: str = "",
):
    """검수용. 운영 추천 랭킹에는 연결하지 않는다."""
    from .verified_menus import review_payload

    tastes = [part.strip() for part in taste.split(",") if part.strip()]
    return review_payload(
        taste=tastes or None,
        meal_context=meal_context or "meal",
        prefer=prefer or None,
    )


@app.get("/v1/meta")
def meta():
    return {
        "brand": "그냥여기",
        "copy": "오늘 점심은 그냥여기 어때?",
        "slogan": '메뉴 고민은 사치, 지금 당장 "그냥여기" 어때?',
        "hub": {
            "id": "hub_songdo",
            "label": "인천 송도",
            "lat": CENTER_LAT,
            "lng": CENTER_LNG,
            "radius_m": 4500,
        },
        "tiers": {
            "hub_full": "송도 풀경험 (큐레이션)",
            "national_light": "전국 라이트 (카카오/폴백)",
        },
        "kakao_enabled": kakao.kakao_configured(),
        "kakao_js_key": (os.getenv("KAKAO_JS_KEY") or "").strip() or None,
        "auth": {
            "mode": "guest_first",
            "firebase_ready": bool((os.getenv("FIREBASE_API_KEY") or "").strip()),
            "kakao_link": True,
            "kakao_client_secret_set": bool((os.getenv("KAKAO_CLIENT_SECRET") or "").strip()),
        },
        "taste_pairs": sample_taste_pairs(4),
        "personas": titles.catalog(),
        "logic_version": engine.LOGIC_VERSION,
        "verified_menus": _verified_menu_status(),
        "rewards": rewards.status(),
        "reward_identity": {"required": reward_identity.required(), "configured": bool(reward_identity.configured())},
    }


@app.post("/v1/auth/guest")
def auth_guest(body: GuestAuthBody):
    """1단계: 회원가입 없이 기기 기준 익명 uid 발급/재연결."""
    if body.firebase_uid:
        raise HTTPException(400, "unverified identity is not accepted")
    profile = users.STORE.ensure_guest(body.device_id)
    token = guest_token.issue(profile["uid"], body.device_id)
    return {
        "ok": True,
        "uid": profile["uid"],
        "auth_type": profile.get("auth_type"),
        "guest_token": token,
        "user": users.STORE.public_profile(profile["uid"]),
    }


def _finish_kakao_link(guest_uid: str, kakao_user: dict, device_id: str = "") -> dict:
    kakao_uid = f"kakao_{kakao_user['kakao_id']}"
    if not users.STORE.get(guest_uid):
        raise HTTPException(404, "guest user not found")
    # Preserve the guest identity if rewards cannot be migrated. A retry is safe.
    if (rewards.data_dir() / "rewards.sqlite3").exists():
        try:
            rewards.get_store().merge_uid(guest_uid, kakao_uid)
        except Exception as exc:
            if isinstance(exc, ValueError) and str(exc) == 'account_deletion_pending':
                raise HTTPException(409, "삭제 검토 중인 계정은 연결할 수 없어요. MY에서 삭제 요청을 철회한 뒤 다시 시도해 주세요.") from exc
            raise HTTPException(409, "포인트 기록을 연결하지 못했어요. 기존 계정은 유지됩니다. 잠시 후 다시 시도해 주세요.") from exc
    try:
        users.STORE.merge_guest_into(guest_uid, kakao_uid, auth_type="kakao")
    except KeyError:
        raise HTTPException(404, "guest user not found") from None
    if kakao_user.get("nickname"):
        try:
            users.STORE.set_nickname(kakao_uid, kakao_user["nickname"])
        except KeyError:
            pass
    return {
        "ok": True,
        "uid": kakao_uid,
        "auth_type": "kakao",
        "linked_from": guest_uid,
        "guest_token": guest_token.issue(kakao_uid, device_id),
        "user": users.STORE.public_profile(kakao_uid),
    }


@app.post("/v1/auth/kakao/link")
def auth_kakao_link(body: KakaoLinkBody, request: Request):
    """2단계: 액세스 토큰으로 익명 데이터 병합 (레거시)."""
    _require_uid(request, body.guest_uid)
    try:
        kakao_user = users.verify_kakao_access_token(body.access_token)
    except ValueError as e:
        raise HTTPException(401, f"kakao auth failed: {e}") from e
    return _finish_kakao_link(body.guest_uid, kakao_user)


@app.post('/v1/auth/kakao/native/start')
def native_kakao_start(body: NativeKakaoStartBody, request: Request):
    _require_uid(request, body.guest_uid)
    if not users.STORE.get(body.guest_uid):
        raise HTTPException(404, 'guest user not found')
    try:
        return native_auth.start(body.guest_uid, body.challenge, (os.getenv('KAKAO_REST_API_KEY') or '').strip())
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from None


@app.post('/v1/auth/kakao/native/complete')
def native_kakao_complete(body: NativeKakaoCompleteBody, request: Request):
    _require_uid(request, body.guest_uid)
    device = guest_token.verify(_guest_header(request)).get('did','')
    def finish(profile):
        target = f"kakao_{profile['kakao_id']}"
        current = users.STORE.get(body.guest_uid)
        if not current:
            raise HTTPException(404, 'guest user not found')
        # Retransmission after a lost response must not merge balances or logs twice.
        if body.guest_uid == target or current.get('linked_to') == target:
            return {'ok':True,'uid':target,'auth_type':'kakao',
                    'guest_token':guest_token.issue(target,device),
                    'user':users.STORE.public_profile(target)}
        return _finish_kakao_link(body.guest_uid, profile, device)
    try:
        return native_auth.complete(body.guest_uid,body.attempt_id,body.verifier,body.ticket,finish)
    except ValueError:
        raise HTTPException(401, 'native login proof invalid or expired') from None


@app.post("/v1/auth/kakao/code")
def auth_kakao_code(body: KakaoCodeBody, request: Request):
    """2단계: SDK v2 authorize 인가코드 → 토큰 교환 후 병합."""
    _require_uid(request, body.guest_uid)
    if not users.STORE.get(body.guest_uid):
        raise HTTPException(404, "guest user not found")
    try:
        kakao_user = users.exchange_kakao_auth_code(body.code, body.redirect_uri)
    except ValueError as e:
        raise HTTPException(401, detail={"error": "kakao_code_exchange", "message": str(e)}) from e
    return _finish_kakao_link(body.guest_uid, kakao_user)


@app.get("/v1/me")
def me(request: Request, uid: str = Query(...)):
    _require_uid(request, uid)
    profile = users.STORE.public_profile(uid)
    if not profile:
        raise HTTPException(404, "user not found")
    return {"ok": True, "user": profile}


@app.post("/v1/me/taste")
def me_taste(body: TasteSyncBody, request: Request):
    _require_uid(request, body.uid)
    try:
        users.STORE.set_taste(body.uid, body.taste)
    except KeyError:
        raise HTTPException(404, "user not found") from None
    return {"ok": True, "user": users.STORE.public_profile(body.uid)}


@app.post("/v1/me/meal")
def me_meal(body: MealConfirmBody, request: Request):
    """선택적 식사 확인 — 선택보다 강한 선호 신호. 안 골라도 된다."""
    uid = _require_uid(request, body.uid)
    action = "ate" if body.eaten else "skip_meal"
    try:
        users.STORE.append_swipe(
            uid,
            {
                "action": action,
                "menu_id": body.menu_id,
                "place_name": body.place_name,
                "category": body.category,
                "kind": body.kind,
            },
        )
    except KeyError:
        raise HTTPException(404, "user not found") from None
    return {"ok": True, "action": action}


@app.post("/v1/me/exclude")
def me_exclude(body: ExcludeBody, request: Request):
    """명시적 '안 먹어요'. 거절보다 강한 제외. 매번 묻지 않는다."""
    uid = _require_uid(request, body.uid)
    keys = engine.exclude_keys(body.kind, body.category)
    if not keys:
        raise HTTPException(400, "kind or category required")
    try:
        users.STORE.set_exclude(uid, keys, exclude=body.exclude)
    except KeyError:
        raise HTTPException(404, "user not found") from None
    s = engine.get_session(body.session_id) if body.session_id else None
    if s:
        engine.apply_exclude(s, keys, exclude=body.exclude)
        cards, radius, gold = engine.present_feed(s)
        payload = _feed_payload(s, cards, radius, gold)
        payload["ok"] = True
        payload["exclude_categories"] = sorted(s.exclude_cats)
        return payload
    profile = users.STORE.public_profile(uid) or {}
    prefs = profile.get("preferences") or {}
    return {
        "ok": True,
        "exclude_categories": list(prefs.get("exclude_categories") or []),
    }


@app.post("/v1/me/unlock")
def me_unlock(body: UnlockBody, request: Request):
    """영수증 코스메틱 해금 (스토리 인증 보상 등)."""
    _require_uid(request, body.uid)
    if not users.STORE.get(body.uid):
        raise HTTPException(404, "user not found")
    profile = users.STORE.add_unlock(body.uid, body.key)
    return {"ok": True, "unlocks": profile.get("unlocks") or []}


@app.get("/v1/context")
def context(
    weather: Literal["clear", "rain", "snow", "hot", "cold"] | None = None,
    hour: int | None = Query(default=None, ge=0, le=23),
    lat: float | None = None,
    lng: float | None = None,
):
    """날씨·시각 기반 스마트 토글. lat/lng 있으면 Open-Meteo로 실날씨 패치."""
    now = datetime.now(KST)
    h = now.hour if hour is None else hour
    wx_meta: dict = {"source": "manual", "ok": True}
    flag: Literal["clear", "rain", "snow", "hot", "cold"]
    if weather is not None:
        flag = weather
    elif lat is not None and lng is not None:
        wx_meta = weather_api.fetch_weather(lat, lng)
        flag = wx_meta["weather"]  # type: ignore[assignment]
    else:
        flag = "clear"
        wx_meta = {"source": "default", "ok": True}

    intent = suggest_intent(flag, h)
    return {
        "weather": flag,
        "hour": h,
        "local_time": now.isoformat(),
        "suggested_intent": intent,
        "reason": suggest_intent_reason(flag, h, intent),
        "suggested_meal_context": suggest_meal_context(h),
        "meal_reason": suggest_meal_reason(h, suggest_meal_context(h)),
        "weather_meta": {
            "source": wx_meta.get("source"),
            "ok": wx_meta.get("ok", True),
            "temp_c": wx_meta.get("temp_c"),
            "wmo_code": wx_meta.get("wmo_code"),
        },
    }


@app.post("/v1/session")
def start_session(body: SessionStartBody, request: Request):
    uid = _optional_uid(request, body.uid)
    taste = list(body.taste or [])
    signals = None
    if uid:
        stored = users.STORE.get_taste(uid)
        if taste:
            try:
                users.STORE.set_taste(uid, taste)
            except KeyError:
                pass
        else:
            taste = stored
        try:
            signals = users.STORE.taste_signals(uid)
        except KeyError:
            signals = None
    s = engine.create_session(
        body.lat,
        body.lng,
        body.intent,
        body.weather,
        taste,
        meal_context=body.meal_context,
        visit_radius_m=body.visit_radius_m,
    )
    engine.apply_profile(s, signals, stored_taste=taste)
    cards, radius, gold = engine.present_feed(s)
    return _feed_payload(s, cards, radius, gold)


@app.get("/v1/feed")
def feed(
    session_id: str = Query(...),
    intent: Literal["visit", "delivery"] | None = None,
    weather: Literal["clear", "rain", "snow", "hot", "cold"] | None = None,
    meal_context: Literal["meal", "late_night", "anju"] | None = None,
    lat: float | None = None,
    lng: float | None = None,
):
    with engine.lock_session(session_id):
        return _feed_locked(
            session_id,
            intent=intent,
            weather=weather,
            meal_context=meal_context,
            lat=lat,
            lng=lng,
        )


def _feed_locked(
    session_id: str,
    *,
    intent: str | None,
    weather: str | None,
    meal_context: str | None,
    lat: float | None,
    lng: float | None,
):
    s = engine.get_session(session_id)
    if not s:
        raise HTTPException(404, "session not found")

    moved = False
    if lat is not None and lng is not None:
        moved = engine.reanchor_session(s, lat, lng)

    if intent and intent != s.intent:
        # 방문은 카카오 재고, 배달은 프랜차이즈 카탈로그 — 둘 다 이미 있어 재조회 X
        engine.apply_intent(s, intent)
    if meal_context and meal_context != s.meal_context:
        engine.apply_meal_context(s, meal_context)
    if weather and weather != s.weather:
        s.weather = weather
        if not moved:
            engine.refresh_inventory(s)

    cards, radius, gold = engine.present_feed(s)
    return _feed_payload(s, cards, radius, gold)


class DuoCreateBody(BaseModel):
    lat: float
    lng: float
    intent: Literal["visit", "delivery"] = "visit"
    weather: Literal["clear", "rain", "snow", "hot", "cold"] = "clear"
    taste: list[str] = Field(default_factory=list)
    host_name: str = "호스트"


class DuoJoinBody(BaseModel):
    taste: list[str] = Field(default_factory=list)
    guest_name: str = "게스트"


@app.post("/v1/duo")
def duo_create(body: DuoCreateBody, request: Request):
    if len(body.taste) < 1:
        raise HTTPException(400, "taste required")
    room = duo.create_room(
        lat=body.lat,
        lng=body.lng,
        intent=body.intent,
        weather=body.weather,
        host_taste=body.taste,
        host_name=body.host_name,
    )
    return duo.payload(room, str(request.base_url))


@app.get("/v1/duo/{duo_id}")
def duo_get(duo_id: str, request: Request):
    room = duo.get_room(duo_id)
    if not room:
        raise HTTPException(404, "duo not found")
    return duo.payload(room, str(request.base_url))


@app.post("/v1/duo/{duo_id}/join")
def duo_join(duo_id: str, body: DuoJoinBody, request: Request):
    if len(body.taste) < 1:
        raise HTTPException(400, "taste required")
    try:
        room = duo.join_room(
            duo_id, guest_taste=body.taste, guest_name=body.guest_name
        )
    except KeyError:
        raise HTTPException(404, "duo not found") from None
    return duo.payload(room, str(request.base_url))


@app.get("/duo/{duo_id}")
def duo_landing(duo_id: str):
    path = WEB_DIR / "duo.html"
    if not path.exists():
        raise HTTPException(404, "duo page missing")
    return FileResponse(path)


class ShareReceiptBody(BaseModel):
    title: str
    place_name: str
    menu_name: str
    intent: Literal["visit", "delivery"] = "visit"
    tier: str = ""
    session_id: str | None = None
    sub_text: str = ""
    theme: str = "bg_basic"
    match_reason: str = ""
    persona_id: str = ""
    sticker: str = "🛋️"
    asset_id: str = "bg_basic"


@app.post("/v1/share/receipt")
def create_share_receipt(body: ShareReceiptBody, request: Request):
    if engine.is_preview_session_id(body.session_id):
        raise HTTPException(400, "design preview is isolated")
    r = share.create_receipt(
        title=body.title,
        place_name=body.place_name,
        menu_name=body.menu_name,
        intent=body.intent,
        tier=body.tier,
        sub_text=body.sub_text,
        theme=body.theme,
        match_reason=body.match_reason,
        persona_id=body.persona_id,
        sticker=body.sticker,
        asset_id=body.asset_id or body.theme,
    )
    return share.share_payload(r, str(request.base_url))


@app.get("/v1/share/receipt/{receipt_id}")
def get_share_receipt(receipt_id: str, request: Request):
    r = share.get_receipt(receipt_id)
    if not r:
        raise HTTPException(404, "receipt not found")
    return share.share_payload(r, str(request.base_url))


@app.get("/r/{receipt_id}")
def receipt_landing(receipt_id: str):
    path = WEB_DIR / "receipt.html"
    if not path.exists():
        raise HTTPException(404, "receipt page missing")
    # id는 프론트에서 pathname으로 읽음
    return FileResponse(path)


def _replay_or_stale(s: engine.Session, replay: dict | None):
    if replay and replay.get("kind") == "lets_go" and replay.get("payload"):
        return replay["payload"]
    cards, radius, gold = engine.present_feed(s)
    payload = _feed_payload(s, cards, radius, gold)
    if replay:
        payload["replayed"] = True
        payload["action_id"] = replay.get("action_id")
    return payload


@app.post("/v1/swipe")
def swipe(body: SwipeBody, request: Request):
    with engine.lock_session(body.session_id):
        return _swipe_locked(body, request)


def _reject_preview(session_id: str | None):
    if engine.is_preview_session_id(session_id):
        raise HTTPException(400, "design preview is isolated")


def _swipe_locked(body: SwipeBody, request: Request):
    _reject_preview(body.session_id)
    s = engine.get_session(body.session_id)
    if not s:
        raise HTTPException(404, "session not found")
    replay = engine.peek_action(s, body.action_id)
    if replay and replay.get("kind") == body.action:
        return _replay_or_stale(s, replay)
    place = engine.find_place(s, body.menu_id)
    if not place:
        raise HTTPException(404, "menu not found")
    if not engine.accept_action(
        s,
        menu_id=body.menu_id,
        pack_id=body.pack_id,
        meal_context=body.meal_context,
        epoch=body.epoch,
        require_card=True,
    ):
        return _stale_response(s)

    uid = _optional_uid(request, body.uid)
    if uid:
        try:
            users.STORE.append_swipe(
                uid,
                {
                    "action": body.action,
                    "action_id": engine.normalize_action_id(body.action_id),
                    "menu_id": body.menu_id,
                    "place_id": place.get("place_id"),
                    "place_name": place.get("name"),
                    "category": place.get("category"),
                    "kind": place.get("kind") or engine._visit_kind(place),
                    "tags": place.get("tags") or [],
                    "intent": s.intent,
                    "meal_context": s.meal_context,
                    "weather": s.weather,
                    "pack_id": s.pack_id,
                    "logic_version": engine.LOGIC_VERSION,
                    "verified_menu_id": place.get("verified_menu_id") or "",
                    "menu_verified": bool(place.get("menu_verified")),
                },
            )
        except KeyError:
            pass

    if body.action == "nope":
        engine.apply_nope(s, place)
        cards, radius, gold = engine.present_feed(s)
        payload = _feed_payload(s, cards, radius, gold)
        engine.store_action(
            s,
            body.action_id,
            {"kind": "nope", "action_id": engine.normalize_action_id(body.action_id), "menu_id": body.menu_id},
        )
        return payload

    handoff = engine.apply_lets_go(s, place)
    persona = _build_persona(s, place)
    title = persona["title"]
    if uid:
        try:
            users.STORE.earn_title(uid, title, persona.get("id") or "")
        except KeyError:
            pass
    display_menu = engine.card_menu_name(place)
    receipt = share.create_receipt(
        title=title,
        place_name=place["name"],
        menu_name=display_menu,
        intent=s.intent,
        tier=s.tier,
        sub_text=persona["sub_text"],
        theme=persona["theme"],
        match_reason=persona["match_reason"],
        persona_id=persona["id"],
        sticker=persona.get("sticker", "🛋️"),
        asset_id=persona.get("asset_id", persona["theme"]),
    )
    reward_offer = None
    if uid and s.intent == "visit" and rewards.enabled() and not engine.is_preview_session_id(s.id) and (rewards.claim_limit() > 0 or beta_campaign.progress(rewards.get_store(),uid)['enrolled']):
        try:
            attribution = rewards.get_store().create_attribution(
                uid=uid,
                session_id=s.id,
                place_id=str(place.get("place_id") or ""),
                place_name=str(place.get("name") or ""),
                menu_id=str(place.get("menu_id") or body.menu_id),
                menu_name=display_menu,
                intent=s.intent,
            )
            reward_offer = {
                "attribution_id": attribution["id"],
                "points": beta_campaign.PER_RECEIPT if beta_campaign.progress(rewards.get_store(),uid)['enrolled'] else rewards.REWARD_POINTS,
                "expires_at": attribution["expires_at"],
                "status": "eligible",
                "pilot": rewards.pilot_terms(),
            }
            try:
                analytics.append_event(
                    "reward_offer",
                    uid=uid,
                    props={"session_id": s.id, "attribution_id": attribution["id"]},
                )
            except Exception:
                pass
        except Exception:
            reward_offer = None
    payload = {
        "ok": True,
        "action": "lets_go",
        "perfect_slots_left": s.perfect_slots_left,
        "tier": s.tier,
        "handoff": handoff,
        "receipt_title": title,
        "persona": persona,
        "place_name": place["name"],
        "menu_name": display_menu,
        "menu_id": place.get("menu_id") or body.menu_id,
        "category": place.get("category") or "",
        "kind": place.get("kind") or engine._visit_kind(place),
        "menu_verified": bool(place.get("menu_verified")),
        "menu_source": place.get("menu_source")
        or ("typical" if s.intent == "delivery" else "inferred"),
        "verified_menu_id": place.get("verified_menu_id") or "",
        "pack_id": s.pack_id,
        "logic_version": engine.LOGIC_VERSION,
        "receipt": share.share_payload(receipt, str(request.base_url)),
        "reward_offer": reward_offer,
        "replayed": False,
    }
    engine.store_action(
        s,
        body.action_id,
        {"kind": "lets_go", "action_id": engine.normalize_action_id(body.action_id), "payload": payload},
    )
    return payload


@app.post("/v1/rewards/attributions/{attribution_id}/handoff")
def reward_handoff(attribution_id: str, body: RewardHandoffBody, request: Request):
    _require_rewards()
    uid = _require_uid(request, body.uid)
    try:
        rewards.get_store().mark_handoff(attribution_id, uid)
    except KeyError:
        raise HTTPException(404, "attribution not found") from None
    return {"ok": True}


@app.post("/v1/rewards/receipts")
async def reward_receipt_submit(
    request: Request,
    uid: str = Form(...),
    attribution_id: str = Form(...),
    purchased_at: str = Form(...),
    amount_krw: int = Form(...),
    approval_number: str = Form(...),
    review_return: str = Form(...),
    review_tags: str = Form(""),
    review_note: str = Form(""),
    photo_reuse_consent: bool = Form(False),
    image: UploadFile = File(...),
):
    _require_rewards()
    uid = _require_uid(request, uid)
    content_type = str(image.content_type or "").split(";", 1)[0].lower()
    content = await image.read(rewards.MAX_IMAGE_BYTES + 1)
    try:
        row = rewards.get_store().submit_receipt(
            uid=uid,
            attribution_id=attribution_id,
            purchased_at=purchased_at,
            amount_krw=amount_krw,
            approval_number=approval_number,
            content_type=content_type,
            image=content,
            review_return=review_return,
            review_tags=[part.strip() for part in review_tags.split(",") if part.strip()],
            review_note=review_note,
            photo_reuse_consent=photo_reuse_consent,
        )
    except KeyError:
        raise HTTPException(404, "attribution not found") from None
    except ValueError as exc:
        code = str(exc)
        status_code = 409 if code == "duplicate_or_daily_limit" else 400
        raise HTTPException(status_code, code) from exc
    try:
        analytics.append_event(
            "receipt_submit",
            uid=uid,
            props={"receipt_id": row["id"], "attribution_id": attribution_id},
        )
    except Exception:
        pass
    return {"ok": True, "receipt": row}


@app.get("/v1/rewards/receipts/{receipt_id}/image")
def my_reward_image(receipt_id: str, request: Request, uid: str = Query(...)):
    uid = _require_uid(request, uid)
    store = rewards.get_store()
    try:
        store.get_receipt(receipt_id, uid=uid)
        path, content_type = store.image_path(receipt_id)
    except (KeyError, ValueError):
        raise HTTPException(404, "receipt image not found") from None
    if not path.is_file():
        raise HTTPException(404, "receipt image no longer available")
    return FileResponse(path, media_type=content_type, headers=_ADMIN_NO_STORE)


class RewardIdentityBody(BaseModel):
    uid: str = Field(min_length=1, max_length=160)
    consent: bool = False
    identity_verification_id: str = Field(default='', max_length=100)


@app.post('/v1/rewards/identity/start')
def reward_identity_start(body: RewardIdentityBody, request: Request):
    uid = _require_uid(request, body.uid)
    if not body.consent:
        raise HTTPException(400, 'phone_identity_consent_required')
    try:
        return _admin_json(reward_identity.start(rewards.get_store(), uid))
    except ValueError as exc:
        raise HTTPException(503 if str(exc)=='phone_identity_not_configured' else 429, str(exc)) from None


@app.post('/v1/rewards/identity/complete')
def reward_identity_complete(body: RewardIdentityBody, request: Request):
    uid = _require_uid(request, body.uid)
    store = rewards.get_store()
    try:
        target = reward_identity.complete(store, uid, body.identity_verification_id)
        if not users.STORE.get(uid) or not users.STORE.get(target):
            raise ValueError('phone_identity_user_missing')
        if target != uid:
            store.merge_uid(uid, target)
            users.STORE.merge_guest_into(uid, target, auth_type='phone')
    except (ValueError, sqlite3.IntegrityError) as exc:
        code = str(exc) if isinstance(exc,ValueError) else 'phone_identity_account_conflict'
        raise HTTPException(409, code) from None
    verified = guest_token.verify(request.headers.get('X-Guest-Token')) or {}
    return _admin_json({'ok':True, 'uid':target, 'auth_type':'phone',
        'guest_token':guest_token.issue(target,verified.get('did','')), 'identity':reward_identity.status(store,target)})


def _my_reward_titles(uid):
    profile = users.STORE.public_profile(uid) or {}
    by_id = {row['id']: row for row in titles.catalog()}
    by_name = {row['title']: row for row in by_id.values()}
    result, seen = [], set()
    for value in [*(profile.get('title_ids') or []), *(profile.get('earned_titles') or [])]:
        row = by_id.get(str(value)) or by_name.get(str(value))
        item = {k:row[k] for k in ('id','title','sub_text')} if row else {'id':'','title':str(value),'sub_text':''}
        if item['title'] and item['title'] not in seen:
            result.append(item); seen.add(item['title'])
    return result


@app.get("/v1/rewards/me")
def reward_me(request: Request, uid: str = Query(...)):
    uid = _require_uid(request, uid)
    if not (rewards.data_dir() / "rewards.sqlite3").exists():
        current = rewards.status()
        if not current["enabled"]:
            return _admin_json({"ok": True, "balance": 0, "pending_points": 0,
                                "receipts": [], "eligible_attributions": [], "payouts": [], "my_titles": _my_reward_titles(uid),
                                "pilot": rewards.pilot_terms(), "reward_config": current,
                                "payout_config": payouts.status()})
    store = rewards.get_store()
    return _admin_json({"ok": True, **store.list_for_user(uid), "my_titles": _my_reward_titles(uid), "beta": beta_campaign.progress(store,uid), "beta_application": beta_campaign.application_status(store,uid), "identity": reward_identity.status(store,uid), "pilot": rewards.pilot_terms(), "reward_config": rewards.status(), "payout_config": payouts.status(), "payouts": payouts.listing(store, uid)})


class AccountDeletionBody(BaseModel):
    uid: str = Field(min_length=1, max_length=160)
    confirm: bool


@app.get("/v1/me/deletion")
def my_deletion(request: Request, uid: str = Query(...)):
    uid = _require_uid(request, uid)
    if not (rewards.data_dir() / "rewards.sqlite3").exists():
        return _admin_json({"ok": True, "request": None})
    return _admin_json({"ok": True, "request": account_requests.user_status(rewards.get_store(), uid)})


@app.post("/v1/me/deletion")
def request_account_deletion(body: AccountDeletionBody, request: Request):
    uid = _require_uid(request, body.uid)
    if not body.confirm:
        raise HTTPException(400, "explicit_confirmation_required")
    if not (rewards.status()["persistent"] or os.environ.get("RECEIPT_REWARDS_ALLOW_VOLATILE", "").lower() == "on"):
        raise HTTPException(503, "persistent_storage_required")
    store=rewards.get_store()
    return _admin_json({"ok": True, "request": account_requests.submit(store, uid),
                        "tracking":account_requests.issue_receipt(store,uid)})


@app.post('/v1/me/deletion/receipt')
def deletion_tracking_receipt(body: AccountDeletionBody, request: Request):
    uid=_require_uid(request,body.uid)
    if not body.confirm:
        raise HTTPException(400,'explicit_confirmation_required')
    try:
        tracking=account_requests.issue_receipt(rewards.get_store(),uid)
    except ValueError:
        raise HTTPException(404,'deletion_request_not_found') from None
    return _admin_json({'ok':True,'tracking':tracking})


class DeletionTrackingBody(BaseModel):
    request_id: str = Field(min_length=1,max_length=100)
    receipt: str = Field(min_length=40,max_length=100)


@app.post('/v1/me/deletion/status')
def deletion_tracking_status(body: DeletionTrackingBody):
    if not (rewards.data_dir()/'rewards.sqlite3').exists():
        raise HTTPException(404,'deletion_receipt_invalid')
    try:
        result=account_requests.receipt_status(rewards.get_store(),body.request_id,body.receipt)
    except ValueError:
        raise HTTPException(404,'deletion_receipt_invalid') from None
    return _admin_json({'ok':True,'request':result})


@app.post("/v1/me/deletion/withdraw")
def withdraw_account_deletion(body: AccountDeletionBody, request: Request):
    uid = _require_uid(request, body.uid)
    if not body.confirm:
        raise HTTPException(400, "explicit_confirmation_required")
    try:
        result = account_requests.withdraw(rewards.get_store(), uid)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, "request": result})


@app.get("/v1/admin/account-deletions/{request_id}/preflight")
def deletion_preflight(request_id: str, request: Request):
    _require_admin(request)
    try:
        result = account_requests.preflight(rewards.get_store(), request_id)
        result['active_data_execution'] = account_deletion.preview(rewards.get_store(), request_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return _admin_json({"ok": True, **result})


@app.get("/v1/admin/account-deletions")
def deletion_queue(request: Request):
    _require_admin(request)
    return _admin_json({"ok": True, "requests": account_requests.queue(rewards.get_store())})


@app.get('/v1/admin/account-deletions/registry')
def account_deletion_registry(request: Request):
    _require_admin(request)
    try:
        result=users.STORE.deletion_registry()
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return _admin_json({'ok':True,'deletion_registry':result})


@app.post("/v1/admin/account-deletions/{request_id}/review")
def review_deletion(request_id: str, request: Request):
    _require_admin(request)
    try:
        account_requests.reviewing(rewards.get_store(), request_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    return _admin_json({"ok": True})


class AccountDeletionExecuteBody(BaseModel):
    confirm_request_id: str = Field(min_length=1,max_length=100)
    confirm_permanent: bool = False


@app.post('/v1/admin/account-deletions/{request_id}/execute')
def execute_account_deletion(request_id: str, body: AccountDeletionExecuteBody, request: Request):
    _require_admin(request)
    if not admin_security.required():
        raise HTTPException(503,'deletion_admin_2fa_required')
    if not (rewards.status()['persistent'] or os.getenv('RECEIPT_REWARDS_ALLOW_VOLATILE','').lower()=='on'):
        raise HTTPException(503,'persistent_storage_required')
    actor=hashlib.sha256((request.headers.get('x-admin-token') or '').encode()).hexdigest()[:12]
    try:
        result=account_deletion.execute(rewards.get_store(),request_id,actor=actor,
            confirm_request_id=body.confirm_request_id,confirm_permanent=body.confirm_permanent,
            drained=_ACTIVE_STORAGE_REQUESTS==0)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return _admin_json({'ok':True,**result})


class CouponIssueBody(BaseModel):
    uid: str = Field(min_length=1, max_length=160)
    merchant_id: str = Field(min_length=1, max_length=100)
    merchant_name: str = Field(min_length=1, max_length=100)
    benefit: str = Field(min_length=1, max_length=200)
    terms: str = Field(min_length=1, max_length=1000)
    contract_reference: str = Field(min_length=1, max_length=200)
    expires_at: str = Field(min_length=1, max_length=50)
    request_id: str = Field(min_length=8, max_length=100)


class CouponActionBody(BaseModel):
    merchant_id: str = Field(min_length=1, max_length=100)
    action: Literal["used", "cancelled"]


@app.get("/v1/rewards/coupons")
def my_coupons(request: Request, uid: str = Query(...)):
    uid = _require_uid(request, uid)
    if not (rewards.data_dir() / "rewards.sqlite3").exists():
        return _admin_json({"ok": True, "coupons": []})
    return _admin_json({"ok": True, "coupons": coupons.listing(rewards.get_store(), uid)})


def _require_coupons():
    if not coupons.enabled() or not (rewards.status()["persistent"] or os.environ.get("RECEIPT_REWARDS_ALLOW_VOLATILE", "").lower() == "on"):
        raise HTTPException(503, "partner_coupons_unavailable")


@app.post("/v1/admin/coupons")
def issue_partner_coupon(body: CouponIssueBody, request: Request):
    _require_admin(request)
    _require_coupons()
    try:
        result = coupons.issue(rewards.get_store(), body.model_dump(), "admin")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, "coupon": result})


@app.post("/v1/admin/coupons/{coupon_id}/action")
def use_partner_coupon(coupon_id: str, body: CouponActionBody, request: Request):
    _require_admin(request)
    _require_coupons()
    try:
        result = coupons.transition(rewards.get_store(), coupon_id, body.merchant_id, body.action, "admin")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, "coupon": result})


class CouponCodeBody(BaseModel):
    code: str = Field(min_length=16, max_length=16, pattern=r"^[A-Fa-f0-9]{16}$")


@app.post("/v1/rewards/coupons/{coupon_id}/code")
def coupon_customer_code(coupon_id: str, request: Request, uid: str = Query(...)):
    uid = _require_uid(request, uid)
    _require_coupons()
    try:
        result = coupons.create_code(rewards.get_store(), uid, coupon_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, **result})


@app.post("/v1/merchant/coupons/check")
@app.post("/v1/merchant/coupons/use")
def merchant_coupon_check(body: CouponCodeBody, request: Request):
    merchant = coupons.merchant_identity(request.headers.get("X-Merchant-Key", ""))
    if not merchant:
        raise HTTPException(401, "merchant authentication required")
    _require_coupons()
    try:
        result = coupons.check_code(rewards.get_store(), merchant, body.code,
                                    consume=request.url.path.endswith("/use"))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, "coupon": result})


@app.post("/v1/rewards/payouts")
def request_reward_payout(body: PayoutRequestBody, request: Request):
    uid = _require_uid(request, body.uid)
    if not payouts.status()["enabled"]:
        raise HTTPException(503, "bank_payouts_unavailable")
    if not body.consent:
        raise HTTPException(400, "payout_consent_required")
    try:
        result = payouts.request(rewards.get_store(), uid=uid, receipt_id=body.receipt_id,
            request_id=body.request_id, bank=body.bank, account=body.account, holder=body.holder)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, "payout": result})


@app.get("/v1/admin/payouts")
def admin_payouts(request: Request):
    _require_admin(request)
    store = rewards.get_store() if (rewards.data_dir() / "rewards.sqlite3").exists() else None
    rows = payouts.listing(store) if store else []
    return _admin_json({"payouts": rows, "config": payouts.status(),
                        "reconciliation": payouts.reconciliation(store) if store else None})


@app.post("/v1/rewards/beta/payout")
def request_beta_payout(body: BetaPayoutBody, request: Request):
    uid = _require_uid(request,body.uid)
    if not payouts.status()['enabled']:
        raise HTTPException(503,'bank_payouts_unavailable')
    if not body.consent:
        raise HTTPException(400,'payout_consent_required')
    try:
        result = beta_campaign.request_bonus(rewards.get_store(),uid,body.request_id,body.bank,body.account,body.holder)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    return _admin_json({'ok':True,'payout':result})


@app.get("/v1/admin/rewards/beta")
def beta_roster(request: Request):
    _require_admin(request)
    return _admin_json(beta_campaign.roster(rewards.get_store()))


@app.post("/v1/admin/payouts/{ident}/recipient")
def admin_payout_recipient(ident: str, request: Request):
    _require_admin(request)
    actor = hashlib.sha256((request.headers.get("x-admin-token") or "").encode()).hexdigest()[:12]
    try:
        result = payouts.recipient(rewards.get_store(), ident, actor)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json(result)


@app.post("/v1/admin/payouts/{ident}/decision")
def admin_payout_decision(ident: str, body: PayoutDecisionBody, request: Request):
    _require_admin(request)
    actor = hashlib.sha256((request.headers.get("x-admin-token") or "").encode()).hexdigest()[:12]
    try:
        result = payouts.decide(rewards.get_store(), ident, body.action, body.reference, body.reason, body.no_transfer, actor)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return _admin_json({"ok": True, "payout": result})


@app.get("/v1/admin/rewards")
def admin_rewards(
    request: Request,
    token: str | None = Query(None),
    status: str = Query("pending"),
):
    _require_admin(request, token)
    current = rewards.status()
    if not (rewards.data_dir() / "rewards.sqlite3").exists() and not current["enabled"]:
        return _admin_json({"ok": True, "rewards": current, "summary": {}, "receipts": []})
    store = rewards.get_store()
    return _admin_json(
        {
            "ok": True,
            "rewards": current,
            "summary": store.summary(),
            "receipts": store.admin_receipts(status=status),
        }
    )


@app.get("/v1/admin/rewards/backup")
def admin_reward_backup(request: Request):
    _require_admin(request)
    if not (rewards.data_dir() / "rewards.sqlite3").exists():
        raise HTTPException(404, "reward database not found")
    temporary = tempfile.TemporaryDirectory(prefix="reward-backup-")
    try:
        archive = rewards.get_store().backup_archive(Path(temporary.name))
    except Exception as exc:
        temporary.cleanup()
        raise HTTPException(503, "Reward backup failed; check storage and receipt files") from exc
    return FileResponse(
        archive,
        media_type="application/zip",
        filename="rewards-backup.zip",
        headers=_ADMIN_NO_STORE,
        background=BackgroundTask(temporary.cleanup),
    )


@app.get("/v1/admin/rewards/{receipt_id}/image")
def admin_reward_image(
    receipt_id: str,
    request: Request,
    token: str | None = Query(None),
):
    _require_admin(request, token)
    _require_rewards()
    try:
        path, content_type = rewards.get_store().image_path(receipt_id)
    except (KeyError, ValueError):
        raise HTTPException(404, "receipt not found") from None
    if not path.exists():
        raise HTTPException(404, "receipt image missing")
    return FileResponse(path, media_type=content_type, headers=_ADMIN_NO_STORE)


@app.post("/v1/admin/rewards/{receipt_id}/decision")
def admin_reward_decision(
    receipt_id: str,
    body: RewardDecisionBody,
    request: Request,
    token: str | None = Query(None),
):
    raw = request.headers.get("x-admin-token") or ""
    _require_admin(request, raw)
    _require_rewards()
    admin_id = f"admin_{hashlib.sha256(raw.encode()).hexdigest()[:12]}"
    try:
        row = rewards.get_store().decide(
            receipt_id,
            approve=body.approve,
            reason=body.reason,
            admin_id=admin_id,
        )
    except KeyError:
        raise HTTPException(404, "receipt not found") from None
    except ValueError as exc:
        raise HTTPException(409 if str(exc) == 'receipt_already_final' else 400, str(exc)) from exc
    return _admin_json({"ok": True, "receipt": row})


class AdjustBody(BaseModel):
    session_id: str
    option: Literal["cheaper", "different", "closer", "again", "deal"]
    pack_id: str | None = None
    meal_context: Literal["meal", "late_night", "anju"] | None = None
    action_id: str | None = None
    epoch: int | None = None


class UndoBody(BaseModel):
    session_id: str
    pack_id: str | None = None
    meal_context: Literal["meal", "late_night", "anju"] | None = None
    action_id: str | None = None
    epoch: int | None = None
    uid: str | None = None


@app.post("/v1/adjust")
def adjust(body: AdjustBody):
    with engine.lock_session(body.session_id):
        _reject_preview(body.session_id)
        s = engine.get_session(body.session_id)
        if not s:
            raise HTTPException(404, "session not found")
        replay = engine.peek_action(s, body.action_id)
        if replay and replay.get("kind") == "adjust":
            return _replay_or_stale(s, replay)
        if not engine.accept_action(
            s, pack_id=body.pack_id, meal_context=body.meal_context, epoch=body.epoch
        ):
            return _stale_response(s)
        if body.option == "closer" and s.intent != "visit":
            raise HTTPException(400, "closer is visit-only")
        if body.option == "deal" and not deals.public_ready(hub_id=s.hub_id, intent=s.intent):
            raise HTTPException(400, "deals not public yet")
        engine.apply_adjust(s, body.option)
        cards, radius, gold = engine.present_feed(s)
        payload = _feed_payload(s, cards, radius, gold)
        payload["adjusted"] = body.option
        engine.store_action(
            s,
            body.action_id,
            {"kind": "adjust", "action_id": engine.normalize_action_id(body.action_id), "option": body.option},
        )
        return payload


@app.post("/v1/undo")
def undo(body: UndoBody, request: Request):
    with engine.lock_session(body.session_id):
        _reject_preview(body.session_id)
        s = engine.get_session(body.session_id)
        if not s:
            raise HTTPException(404, "session not found")
        replay = engine.peek_action(s, body.action_id)
        if replay and replay.get("kind") == "undo":
            return _replay_or_stale(s, replay)
        if not engine.accept_action(
            s, pack_id=body.pack_id, meal_context=body.meal_context, epoch=body.epoch
        ):
            return _stale_response(s)
        if not engine.apply_undo(s):
            raise HTTPException(400, "nothing to undo")
        cards, radius, gold = engine.present_feed(s)
        payload = _feed_payload(s, cards, radius, gold)
        engine.store_action(
            s,
            body.action_id,
            {"kind": "undo", "action_id": engine.normalize_action_id(body.action_id)},
        )
        return payload


if WEB_DIR.is_dir():

    @app.get("/manifest.webmanifest")
    def web_manifest():
        path = WEB_DIR / "manifest.webmanifest"
        return FileResponse(path, media_type="application/manifest+json")

    @app.get("/sw.js")
    def service_worker():
        path = WEB_DIR / "sw.js"
        return FileResponse(
            path,
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/privacy")
    def privacy_page():
        path = WEB_DIR / "privacy.html"
        if not path.exists():
            raise HTTPException(404, "privacy page missing")
        return FileResponse(path)

    @app.get("/kakao-scenario")
    def kakao_scenario_page():
        path = WEB_DIR / "kakao-scenario.html"
        if not path.exists():
            raise HTTPException(404, "scenario page missing")
        return FileResponse(path)

    @app.get("/analytics")
    def analytics_page():
        path = WEB_DIR / "analytics.html"
        if not path.exists():
            raise HTTPException(404, "analytics page missing")
        return FileResponse(path)

    @app.get("/account/delete")
    def account_delete_page():
        return FileResponse(WEB_DIR / "account-delete.html", headers={"Cache-Control":"no-store"})

    @app.get("/my")
    @app.get("/rewards")
    def rewards_page():
        path = WEB_DIR / "rewards.html"
        if not path.exists():
            raise HTTPException(404, "rewards page missing")
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @app.get("/review-demo")
    def review_demo_page():
        # Same customer UI; memory-only demo adapter cannot authorize production APIs.
        html = (WEB_DIR / "rewards.html").read_text(encoding="utf-8")
        html = html.replace('<head>', '<head><script src="/static/review-demo.js"></script>', 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-store",
            "Content-Security-Policy": "connect-src 'none'; form-action 'none'; object-src 'none'; base-uri 'self'"})

    @app.get("/admin/rewards")
    def rewards_admin_page():
        path = WEB_DIR / "admin-rewards.html"
        if not path.exists():
            raise HTTPException(404, "rewards admin page missing")
        return FileResponse(path, headers=_ADMIN_NO_STORE)

    @app.get("/review-songdo")
    def review_songdo_page():
        path = WEB_DIR / "review-songdo.html"
        if not path.exists():
            raise HTTPException(404, "review page missing")
        return FileResponse(path)

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/")
def index(request: Request):
    state = request.query_params.get('state','')
    if state.startswith('native_'):
        try:
            result = native_auth.callback(state, request.query_params.get('code',''),
                                         request.query_params.get('error',''),users.exchange_kakao_auth_code)
            from urllib.parse import urlencode
            url = 'justthis://auth-complete?' + urlencode(result)
            # Only server-generated base64url identifiers enter this fixed URL.
            body = f'<h1>카카오 확인을 마쳤어요</h1><p>아래 버튼으로 원래 앱에 돌아가 연결을 마쳐 주세요.</p><a href="{url.replace("&", "&amp;")}">그냥여기 앱으로 돌아가기</a>'
        except ValueError:
            body = '<h1>연결을 완료하지 못했어요</h1><p>취소됐거나 연결 시간이 지났어요. 원래 앱으로 돌아가 다시 시도해 주세요.</p>'
        return HTMLResponse('<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>그냥여기 계정 연결</title><style>body{font-family:sans-serif;margin:40px 24px;color:#222}h1{font-size:26px}p{line-height:1.7}a{display:block;padding:20px;background:#ff5a1f;border-radius:16px;color:white;text-align:center;text-decoration:none}</style>'+body+'</html>',headers={
            'Cache-Control':'no-store','Referrer-Policy':'no-referrer',
            'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
            'X-Content-Type-Options':'nosniff'})
    index_path = WEB_DIR / "index.html"
    if not index_path.exists():
        return {"message": "web UI missing", "docs": "/docs"}
    return FileResponse(index_path)


class BetaEnrollmentBody(BaseModel):
    uid: str = Field(min_length=1, max_length=160)


class BetaSurveyBody(BetaEnrollmentBody):
    answer: str = Field(min_length=10, max_length=2000)


@app.post("/v1/rewards/beta/apply")
def beta_apply(body: BetaEnrollmentBody, request: Request):
    uid = _require_uid(request,body.uid)
    _require_rewards()
    try:
        return _admin_json(beta_campaign.apply(rewards.get_store(),uid))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None


@app.post("/v1/admin/rewards/beta/enroll")
def beta_enroll(body: BetaEnrollmentBody, request: Request):
    _require_admin(request)
    _require_rewards()
    if users.STORE.get(body.uid) is None:
        raise HTTPException(404, "account_not_found")
    try:
        return _admin_json(beta_campaign.enroll(rewards.get_store(),body.uid,"admin"))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None


@app.get("/v1/rewards/beta")
def beta_status(request: Request, uid: str = Query(...)):
    uid = _require_uid(request,uid)
    _require_rewards()
    return _admin_json(beta_campaign.progress(rewards.get_store(),uid))


@app.post("/v1/rewards/beta/survey")
def beta_survey(body: BetaSurveyBody, request: Request):
    uid = _require_uid(request,body.uid)
    _require_rewards()
    try:
        return _admin_json(beta_campaign.survey(rewards.get_store(),uid,body.answer))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
