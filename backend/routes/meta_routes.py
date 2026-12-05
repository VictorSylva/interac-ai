"""
InteracAI Meta Integration Routes.
Exposes unified Meta Webhook endpoints (Messenger, Instagram, Comments) and configuration APIs.
"""

from fastapi import APIRouter, Request, HTTPException, BackgroundTasks, Body
from fastapi.responses import PlainTextResponse
import os
import logging
from pydantic import BaseModel
from typing import Optional

from services.channel_adapters.messenger_adapter import messenger_adapter
from services.channel_adapters.instagram_adapter import instagram_adapter
from services.channel_adapters.comment_adapter import comment_adapter
from services.omnichannel_engine import omnichannel_engine
from services.db_service import (
    get_meta_config,
    update_meta_config,
    resolve_business_id,
    verify_meta_webhook_token,
)
import httpx

logger = logging.getLogger(__name__)
router = APIRouter()

DEFAULT_META_VERIFY_TOKEN = "interac_meta_verify_secret"
LEGACY_VERIFY_TOKEN = "interact_secret_token"


def _get_valid_global_verify_tokens() -> set:
    """Returns all valid non-DB fallback verify tokens (env overrides + UI defaults)."""
    tokens = {DEFAULT_META_VERIFY_TOKEN, LEGACY_VERIFY_TOKEN}
    for env_key in ("META_VERIFY_TOKEN", "WHATSAPP_VERIFY_TOKEN"):
        val = os.getenv(env_key)
        if val:
            tokens.add(val.strip())
    return tokens


class MetaConfigRequest(BaseModel):
    business_id: str
    facebook_page_id: Optional[str] = None
    page_id: Optional[str] = None
    facebook_page_name: Optional[str] = None
    page_name: Optional[str] = None
    facebook_page_access_token: Optional[str] = None
    page_access_token: Optional[str] = None
    instagram_account_id: Optional[str] = None
    instagram_business_id: Optional[str] = None
    instagram_id: Optional[str] = None
    instagram_username: Optional[str] = None
    app_id: Optional[str] = None
    app_secret: Optional[str] = None
    verify_token: Optional[str] = None
    messenger_active: Optional[bool] = None
    messenger_enabled: Optional[bool] = None
    instagram_dm_active: Optional[bool] = None
    instagram_enabled: Optional[bool] = None
    facebook_comments_active: Optional[bool] = None
    facebook_comments_enabled: Optional[bool] = None
    instagram_comments_active: Optional[bool] = None
    instagram_comments_enabled: Optional[bool] = None
    is_active: Optional[bool] = None
    comment_to_dm_enabled: Optional[bool] = None
    human_mode_policy: Optional[str] = None
    auto_escalate_critical: Optional[bool] = None


class MetaTestConnectionRequest(BaseModel):
    business_id: Optional[str] = None
    page_id: Optional[str] = None
    page_access_token: Optional[str] = None
    instagram_business_id: Optional[str] = None


@router.get("/meta/webhook")
async def verify_meta_webhook(request: Request):
    """
    Unified Meta Webhook verification handshake for Facebook Page, Messenger, and Instagram.
    Accepts env/default verify tokens as well as any per-business verify_token saved in DB.
    """
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode and token:
        is_valid_token = (
            token in _get_valid_global_verify_tokens()
            or await verify_meta_webhook_token(token)
        )
        if mode == "subscribe" and is_valid_token:
            logger.info("[Meta Webhook] Webhook handshake verified successfully.")
            if challenge is None:
                return PlainTextResponse(content="")
            try:
                return int(challenge)
            except (TypeError, ValueError):
                return PlainTextResponse(content=str(challenge))
        else:
            logger.warning(f"[Meta Webhook] Verification failed. Token: {token}")
            raise HTTPException(status_code=403, detail="Verification failed")

    return {"status": "error", "message": "Missing parameters"}


@router.post("/meta/webhook")
async def receive_meta_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Inbound Meta Webhook endpoint for Facebook Messenger, Instagram DMs, and Comments.
    Returns HTTP 200 immediately to satisfy Meta's 3-second SLA, then processes in background.
    """
    try:
        raw_body = await request.body()
        data = await request.json()
        obj_type = data.get("object")

        logger.info(f"[Meta Webhook] Inbound event received for object: {obj_type}")

        # Parse events using appropriate adapter
        events = []
        if obj_type == "page":
            # Can be Messenger or Page Feed Comments
            # First check Messenger
            msg_events = await messenger_adapter.parse_inbound_payload(data)
            events.extend(msg_events)
            
            # Also check for Page Feed comments
            comment_events = await comment_adapter.parse_inbound_payload(data)
            events.extend(comment_events)

        elif obj_type == "instagram":
            # Can be Instagram DM or Instagram Media Comments
            ig_dm_events = await instagram_adapter.parse_inbound_payload(data)
            events.extend(ig_dm_events)

            ig_comment_events = await comment_adapter.parse_inbound_payload(data)
            events.extend(ig_comment_events)

        # Dispatch each parsed CanonicalEvent to omnichannel_engine in background
        for event in events:
            background_tasks.add_task(omnichannel_engine.process_event, event)

        return {"status": "accepted_for_processing", "events_count": len(events)}
    except Exception as e:
        logger.error(f"[Meta Webhook] Error accepting webhook: {e}")
        return {"status": "error"}


# -------------------------------------------------------------
# META CONFIGURATION & MANAGEMENT ENDPOINTS
# -------------------------------------------------------------

MASKED_SECRET = "••••••••••••••••"


@router.get("/api/integrations/meta/config")
async def get_meta_config_endpoint(business_id: str):
    """Fetches business-specific Meta settings (tokens masked)."""
    bid = await resolve_business_id(business_id)
    config = await get_meta_config(bid)
    if not config:
        return {"status": "not_configured", "config": None}

    # Mask tokens for frontend security
    safe_config = dict(config)
    if safe_config.get("facebook_page_access_token"):
        safe_config["facebook_page_access_token"] = MASKED_SECRET
    if safe_config.get("app_secret"):
        safe_config["app_secret"] = MASKED_SECRET

    # Include frontend-friendly aliases alongside canonical keys
    safe_config.setdefault("page_id", safe_config.get("facebook_page_id"))
    safe_config.setdefault("page_name", safe_config.get("facebook_page_name"))
    safe_config.setdefault("page_access_token", safe_config.get("facebook_page_access_token"))
    safe_config.setdefault("instagram_business_id", safe_config.get("instagram_account_id"))
    safe_config.setdefault("messenger_enabled", safe_config.get("messenger_active"))
    safe_config.setdefault("instagram_enabled", safe_config.get("instagram_dm_active"))
    safe_config.setdefault("facebook_comments_enabled", safe_config.get("facebook_comments_active"))
    safe_config.setdefault("instagram_comments_enabled", safe_config.get("instagram_comments_active"))

    return {"status": "success", "config": safe_config}


@router.post("/api/integrations/meta/config")
async def update_meta_config_endpoint(req: MetaConfigRequest):
    """Updates business-specific Meta settings and encrypts sensitive tokens."""
    bid = await resolve_business_id(req.business_id)
    data = req.dict(exclude_unset=True)
    data.pop("business_id", None)

    # Don't overwrite existing secrets with masked placeholders
    for secret_field in ("facebook_page_access_token", "page_access_token", "app_secret"):
        if data.get(secret_field) == MASKED_SECRET:
            data.pop(secret_field, None)

    if "verify_token" in data and data["verify_token"] is not None:
        data["verify_token"] = data["verify_token"].strip() or DEFAULT_META_VERIFY_TOKEN

    success = await update_meta_config(bid, data)
    return {"status": "success" if success else "failed", "success": success}


@router.post("/api/integrations/meta/test-connection")
async def test_meta_connection(
    business_id: Optional[str] = None,
    body: Optional[MetaTestConnectionRequest] = Body(default=None),
):
    """
    Performs a live validation against Meta Graph API to verify Page Access Token
    and fetch Page name and connected Instagram account ID.
    """
    effective_business_id = business_id or (body.business_id if body else None)
    if not effective_business_id:
        raise HTTPException(status_code=400, detail="business_id is required.")

    bid = await resolve_business_id(effective_business_id)
    config = await get_meta_config(bid)

    body_token = body.page_access_token if body and body.page_access_token and body.page_access_token != MASKED_SECRET else None
    page_token = body_token or (config.get("facebook_page_access_token") if config else None)
    page_id = (body.page_id if body and body.page_id else None) or (config.get("facebook_page_id") if config else None)
    configured_ig_id = (body.instagram_business_id if body and body.instagram_business_id else None) or (
        config.get("instagram_account_id") if config else None
    )

    if not page_token:
        raise HTTPException(status_code=400, detail="Meta configuration or Page Access Token is missing.")

    candidate_urls = [
        ("full", f"https://graph.facebook.com/v19.0/me?fields=id,name,instagram_business_account&access_token={page_token}"),
        ("basic", f"https://graph.facebook.com/v19.0/me?fields=id,name&access_token={page_token}"),
        ("minimal", f"https://graph.facebook.com/v19.0/me?fields=id&access_token={page_token}"),
    ]

    try:
        async with httpx.AsyncClient() as client:
            last_err_text = ""
            res = None
            matched_level = None

            for level, url in candidate_urls:
                res = await client.get(url, timeout=10.0)
                if res.status_code == 200:
                    matched_level = level
                    break
                last_err_text = res.text

            if res is not None and res.status_code == 200:
                data = res.json()
                detected_page_id = data.get("id")
                detected_page_name = data.get("name")
                ig_info = data.get("instagram_business_account") or {}
                detected_ig_id = ig_info.get("id") or configured_ig_id

                if page_id and detected_page_id and str(detected_page_id) != str(page_id):
                    mismatch_msg = (
                        f"Token belongs to Meta ID {detected_page_id}, which does not match Facebook Page ID {page_id}. "
                        "Make sure you are using a Page Access Token for this Page (not a User Access Token)."
                    )
                    await update_meta_config(bid, {"connection_error": mismatch_msg})
                    raise HTTPException(status_code=400, detail=mismatch_msg)

                update_payload = {
                    "webhook_verified": True,
                    "facebook_page_id": detected_page_id or page_id,
                    "facebook_page_name": detected_page_name,
                    "connection_error": None,
                }
                if detected_ig_id:
                    update_payload["instagram_account_id"] = detected_ig_id

                await update_meta_config(bid, update_payload)

                msg = "Connection verified with Meta Graph API!"
                if matched_level != "full":
                    msg = (
                        "Page token verified! Note: Grant 'pages_read_engagement' (and 'instagram_basic' for IG) "
                        "to auto-read Page name and linked Instagram Business ID."
                    )

                return {
                    "status": "success",
                    "page_id": detected_page_id or page_id,
                    "page_name": detected_page_name,
                    "instagram_account_id": detected_ig_id,
                    "message": msg,
                }
            else:
                await update_meta_config(bid, {"connection_error": last_err_text})
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Meta verification failed: {last_err_text}. "
                        "Ensure you generated a Page Access Token with 'pages_messaging', 'pages_read_engagement', "
                        "and 'pages_manage_metadata' permissions."
                    ),
                )
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"[Meta Test] Network error validating Meta credentials: {e}")
        raise HTTPException(status_code=400, detail=str(e))
