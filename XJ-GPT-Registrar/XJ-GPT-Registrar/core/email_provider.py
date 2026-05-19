# -*- coding: utf-8 -*-
"""
邮箱来源调度层。
"""
import logging

from config import EMAIL_SOURCE

logger = logging.getLogger(__name__)


def acquire_email() -> str:
    """从配置的邮箱池领取一个用于注册的邮箱地址。"""
    if EMAIL_SOURCE == "cloudflare":
        from core.cloudflare_mail_client import pick_mailbox

        return pick_mailbox().email

    if EMAIL_SOURCE == "outlook":
        from core.outlook_client import pick_account

        account = pick_account()
        return account.email

    raise ValueError(f"不支持的 EMAIL_SOURCE: {EMAIL_SOURCE}")


def wait_for_otp(email: str, after_ts: float) -> str:
    """
    等待并返回该邮箱最新的 ChatGPT OTP（6 位数字字符串）。

    Args:
        email: 目标邮箱
        after_ts: UTC 时间戳，只看比这更新的邮件，避免取到旧 OTP
    """
    if EMAIL_SOURCE == "cloudflare":
        from core.cloudflare_mail_client import fetch_latest_otp

        return fetch_latest_otp(email, after_ts=after_ts)

    if EMAIL_SOURCE == "outlook":
        from core.outlook_client import fetch_latest_otp

        return fetch_latest_otp(email, after_ts=after_ts)

    raise ValueError(f"不支持的 EMAIL_SOURCE: {EMAIL_SOURCE}")


def release_email(email: str, status: str = "available", note: str | None = None) -> None:
    """按注册结果释放或废弃邮箱。"""
    if EMAIL_SOURCE == "cloudflare":
        from core.cloudflare_mail_client import release_mailbox

        release_mailbox(email, status=status, note=note)
        return

    if EMAIL_SOURCE == "outlook":
        from core.outlook_client import release_account

        release_account(email, status=status, note=note)
        return

    raise ValueError(f"不支持的 EMAIL_SOURCE: {EMAIL_SOURCE}")
