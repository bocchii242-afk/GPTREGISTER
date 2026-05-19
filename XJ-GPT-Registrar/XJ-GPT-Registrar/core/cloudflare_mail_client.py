# -*- coding: utf-8 -*-
"""
Cloudflare Mail 取信客户端。

Cloudflare Email Routing 只负责把邮件转发给 Worker / 目标地址，本身不提供
IMAP 或收件箱读取 API。本客户端面向已经把入站邮件落库并暴露 HTTP API 的
Cloudflare Worker / 邮件面板。
"""
import json
import logging
import random
import string
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from curl_cffi.requests import Session as CurlSession

from config import (
    CLOUDFLARE_ACCOUNTS_FILE,
    CLOUDFLARE_EMAIL_DOMAIN,
    CLOUDFLARE_EMAIL_PREFIX,
    CLOUDFLARE_MAIL_API_BASE,
    CLOUDFLARE_MAIL_API_KEY,
    OTP_MAX_WAIT,
    OTP_POLL_INTERVAL,
    OTP_SETTLE_SECONDS,
    USER_AGENT,
    pick_proxy,
)
from core.otp_utils import extract_otp, looks_like_openai_email
from core.outlook_client import _parse_email_ts, _is_after

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class CloudflareMailbox:
    email: str


class CloudflareMailError(RuntimeError):
    """Cloudflare Mail 取信相关异常。"""


def _http_session() -> CurlSession:
    s = CurlSession(impersonate="chrome142")
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
    })
    if CLOUDFLARE_MAIL_API_KEY:
        s.headers.update({"X-API-Key": CLOUDFLARE_MAIL_API_KEY})
    s.timeout = 30
    proxy = pick_proxy()
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    return s


def _parse_mailboxes_file(path: Path) -> list[CloudflareMailbox]:
    if not path.exists():
        return []
    mailboxes: list[CloudflareMailbox] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        email = line.split("----", 1)[0].strip()
        if "@" not in email:
            logger.warning(f"[CloudflareMail] {path.name} 第 {lineno} 行不是邮箱地址，已跳过")
            continue
        mailboxes.append(CloudflareMailbox(email=email))
    return mailboxes


def import_cloudflare_from_file(path: str | Path | None = None) -> tuple[int, int]:
    """导入 Cloudflare 邮箱池，复用现有邮箱池状态文件。"""
    from core.db import import_outlook_accounts

    p = Path(path or CLOUDFLARE_ACCOUNTS_FILE)
    if not p.is_absolute():
        p = _PROJECT_ROOT / p
    records = [{"email": mailbox.email} for mailbox in _parse_mailboxes_file(p)]
    return import_outlook_accounts(records)


def _api_base() -> str:
    base = CLOUDFLARE_MAIL_API_BASE.rstrip("/")
    if not base or "your-cloudflare-mail-worker" in base:
        raise CloudflareMailError("请先在 config/email.py 配置 CLOUDFLARE_MAIL_API_BASE")
    if not CLOUDFLARE_MAIL_API_KEY:
        raise CloudflareMailError("请先在 config/email.py 配置 CLOUDFLARE_MAIL_API_KEY")
    return base


def _read_email_from_response(data: object) -> str | None:
    if isinstance(data, str):
        return data.strip() if "@" in data else None
    if not isinstance(data, dict):
        return None
    for key in ("email", "address", "mail", "data", "result"):
        value = data.get(key)
        if isinstance(value, str) and "@" in value:
            return value.strip()
        if isinstance(value, dict):
            nested = _read_email_from_response(value)
            if nested:
                return nested
    return None


def _random_prefix(length: int = 10) -> str:
    first = random.choice(string.ascii_lowercase)
    rest = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(length - 1))
    return first + rest


def _generate_email(session: CurlSession) -> str:
    base = _api_base()
    url = f"{base}/api/generate-email"
    prefix = CLOUDFLARE_EMAIL_PREFIX or _random_prefix()
    payload = {"prefix": prefix}
    if CLOUDFLARE_EMAIL_DOMAIN:
        payload["domain"] = CLOUDFLARE_EMAIL_DOMAIN
    try:
        resp = session.post(
            url,
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload),
        )
    except Exception as exc:
        raise CloudflareMailError(f"生成临时邮箱请求失败: {type(exc).__name__}: {exc}") from exc

    if resp.status_code != 200:
        raise CloudflareMailError(f"生成临时邮箱 HTTP {resp.status_code}: {resp.text[:200]}")

    try:
        data = resp.json()
    except Exception:
        data = resp.text

    email = _read_email_from_response(data)
    if not email:
        raise CloudflareMailError(f"生成临时邮箱响应缺少 email: {str(data)[:200]}")
    if CLOUDFLARE_EMAIL_DOMAIN and not email.lower().endswith("@" + CLOUDFLARE_EMAIL_DOMAIN.lower()):
        logger.warning(
            f"[CloudflareMail] API 返回邮箱 {email}，未使用期望后缀 @{CLOUDFLARE_EMAIL_DOMAIN}；"
            f"请确认接口参数是否为 domain"
        )
    return email


def pick_mailbox() -> CloudflareMailbox:
    """调用 Cloudflare Mail API 生成一个临时邮箱。"""
    session = _http_session()
    email = _generate_email(session)
    logger.info(f"[CloudflareMail] 已生成临时邮箱: {email}")
    return CloudflareMailbox(email=email)


def release_mailbox(email: str, status: str = "available", note: str | None = None) -> None:
    # API 生成的临时邮箱不依赖本地池状态；这里保留接口以兼容主流程失败处理。
    logger.debug(f"[CloudflareMail] release ignored for generated mailbox {email}: {status}, {note}")

    return None


def _extract_messages(data) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if not isinstance(data, dict):
        return []
    for key in ("emails", "messages", "items", "data", "result"):
        value = data.get(key)
        if isinstance(value, list):
            return [x for x in value if isinstance(x, dict)]
        if isinstance(value, dict):
            nested = _extract_messages(value)
            if nested or any(k in value for k in ("emails", "messages", "items")):
                return nested
    return [data]


def _message_id(item: dict) -> str | None:
    for key in ("id", "message_id", "messageId", "uid"):
        value = item.get(key)
        if value is not None:
            return str(value)
    return None


def _fetch_message_detail(session: CurlSession, message_id: str) -> dict | None:
    url = f"{_api_base()}/api/email/{message_id}"
    try:
        resp = session.get(url)
    except Exception as exc:
        logger.debug(f"[CloudflareMail] GET {url} 异常: {type(exc).__name__}: {exc}")
        return None
    if resp.status_code != 200:
        logger.debug(f"[CloudflareMail] GET {url} HTTP {resp.status_code}: {resp.text[:200]}")
        return None
    try:
        data = resp.json()
    except Exception as exc:
        logger.debug(f"[CloudflareMail] 邮件详情响应不是 JSON: {exc}, body={resp.text[:200]}")
        return None
    messages = _extract_messages(data)
    if messages:
        return messages[0]
    if isinstance(data, dict):
        value = data.get("data") or data.get("result") or data.get("email")
        if isinstance(value, dict):
            return value
    return None


def _fetch_messages(session: CurlSession, email: str) -> list[dict]:
    url = f"{_api_base()}/api/emails?{urlencode({'email': email})}"
    try:
        resp = session.get(url)
    except Exception as exc:
        logger.warning(f"[CloudflareMail] 查询收件箱异常: {type(exc).__name__}: {exc}")
        return []

    if resp.status_code != 200:
        logger.warning(f"[CloudflareMail] 查询收件箱 HTTP {resp.status_code}: {resp.text[:200]}")
        return []

    try:
        data = resp.json()
    except Exception as exc:
        logger.warning(f"[CloudflareMail] 收件箱响应不是 JSON: {exc}, body={resp.text[:200]}")
        return []

    if isinstance(data, dict) and data.get("success") is False:
        logger.debug(f"[CloudflareMail] success=False: {data.get('error') or data.get('message')}")
        return []

    messages = _extract_messages(data)
    enriched: list[dict] = []
    for item in messages:
        detail = None
        mid = _message_id(item)
        if mid:
            detail = _fetch_message_detail(session, mid)
        if detail:
            merged = {**item, **detail}
            enriched.append(merged)
        else:
            enriched.append(item)

    logger.info(f"[CloudflareMail] {email} 收件箱拿到 {len(enriched)} 封邮件")
    return enriched


def _cloudflare_email_ts(item: dict) -> float:
    ts = _parse_email_ts(item)
    if ts is not None:
        return ts
    raw = item.get("timestamp")
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw)
        except ValueError:
            return 0.0
    raw_created = item.get("created_at")
    if isinstance(raw_created, str) and raw_created:
        try:
            import calendar
            return float(calendar.timegm(time.strptime(raw_created[:19], "%Y-%m-%dT%H:%M:%S")))
        except Exception:
            return 0.0
    return 0.0


def fetch_latest_otp(
    email: str,
    after_ts: float | None = None,
    max_wait: int | None = None,
    poll_interval: int | None = None,
    subject_includes: list[str] | None = None,
    subject_excludes: list[str] | None = None,
    settle_seconds: int | None = None,
) -> str:
    deadline = time.time() + (max_wait or OTP_MAX_WAIT)
    interval = poll_interval or OTP_POLL_INTERVAL
    settle = settle_seconds if settle_seconds is not None else OTP_SETTLE_SECONDS
    session = _http_session()

    logger.info(
        f"[CloudflareMail] 开始轮询 {email}，最长 {max_wait or OTP_MAX_WAIT}s, settle={settle}s..."
    )

    best_otp: str | None = None
    best_ts: float = 0.0
    best_message_id: str | None = None
    best_subject = ""
    settle_until: float | None = None

    while time.time() < deadline:
        messages = _fetch_messages(session, email)
        messages.sort(key=_cloudflare_email_ts, reverse=True)

        for item in messages:
            if not looks_like_openai_email(item):
                logger.info(
                    "[CloudflareMail] 跳过非 OpenAI 邮件: "
                    f"from={item.get('from_address') or item.get('from') or item.get('fromEmail') or '-'}, "
                    f"subject={item.get('subject') or '-'}"
                )
                continue

            subject = item.get("subject") or ""
            subject_lower = subject.lower()
            if subject_includes and not any(s.lower() in subject_lower for s in subject_includes):
                continue
            if subject_excludes and any(s.lower() in subject_lower for s in subject_excludes):
                continue
            if after_ts is not None and not _is_after(item, after_ts):
                continue

            otp = extract_otp(item)
            if not otp:
                continue

            ts = _cloudflare_email_ts(item)
            message_id = _message_id(item)
            is_same_message = bool(message_id and best_message_id and message_id == best_message_id)
            if best_otp is None or (ts > best_ts and not is_same_message):
                best_otp = otp
                best_ts = ts
                best_message_id = message_id
                best_subject = subject
                settle_until = time.time() + settle
                logger.info(f"[CloudflareMail] 锁定 OTP={otp}, subject={subject!r}, 等 {settle}s 看是否有更晚邮件...")
            break

        now = time.time()
        if best_otp and settle_until is not None and now >= settle_until:
            logger.info(f"[CloudflareMail] settle 完成，返回 OTP={best_otp}, subject={best_subject!r}")
            return best_otp

        remaining = int(deadline - now)
        if best_otp:
            logger.info(f"[CloudflareMail] 已锁定候选 OTP={best_otp}，settle 剩余 ~{int(settle_until - now)}s")
        else:
            logger.info(f"[CloudflareMail] 暂未收到符合条件的 OpenAI 邮件，{interval}s 后重试（剩余 {remaining}s）...")
        time.sleep(interval)

    if best_otp:
        logger.warning(f"[CloudflareMail] 总超时但已有候选，返回 OTP={best_otp}")
        return best_otp

    raise CloudflareMailError(f"等待 {email} 的 OTP 超时（>{max_wait or OTP_MAX_WAIT}s）。")
