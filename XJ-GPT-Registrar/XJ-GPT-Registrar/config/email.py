# -*- coding: utf-8 -*-
"""
邮箱账号池配置。

注册邮箱与 OTP 默认走 Cloudflare Mail API：
    1. Cloudflare 模式会自动调用 /api/generate-email 生成邮箱
    2. 也保留从 `用于注册的邮箱.txt` 导入的兼容逻辑；Outlook 模式仍支持
       email----password----clientId----refreshToken
"""

# True: REGISTER_EMAIL 留空时从邮箱池自动获取邮箱，OTP 自动收取
# False: 走人工输入邮箱 + 人工填 OTP 的流程
USE_EMAIL_SERVICE = True

# 可选：cloudflare / outlook
EMAIL_SOURCE = "cloudflare"


# ============================================================
# Cloudflare Mail 模式
# ============================================================

# 邮箱池文件。Cloudflare 模式通常不需要手动维护；每行也支持：
#   user@example.com
#   user@example.com----备注字段（后续字段会忽略）
CLOUDFLARE_ACCOUNTS_FILE = "用于注册的邮箱.txt"

# Cloudflare Mail API 根 URL。
#   GET    /api/generate-email
#   POST   /api/generate-email {"prefix": "...", "domain": "..."}
#   GET    /api/emails?email=<email>
#   GET    /api/email/{id}
CLOUDFLARE_MAIL_API_BASE = "https://mail.chatgpt.org.uk"

# API 使用 X-API-Key 头。不要放到前端页面明文显示。
CLOUDFLARE_MAIL_API_KEY = "sk-9qe0RnJ513q6"

# 可选：指定生成邮箱前缀。留空则每次本地随机生成前缀。
CLOUDFLARE_EMAIL_PREFIX = ""

# 指定生成邮箱后缀/域名。留空则由 API 随机分配。
CLOUDFLARE_EMAIL_DOMAIN = "yorushika.one"


# ============================================================
# Outlook 模式（外购账号池 + 取信服务，保留兼容）
# ============================================================

OUTLOOK_ACCOUNTS_FILE = "用于注册的邮箱.txt"

# 取邮件 API 的根 URL（双协议 graph + imap，自动回退）
OUTLOOK_API_BASE = "https://mail.chatai.codes"


# ============================================================
# OTP 轮询参数
# ============================================================

OTP_POLL_INTERVAL = 3
OTP_MAX_WAIT = 90

# Outlook 双协议取件：抓到一封 OTP 后再多等多少秒看是否有更晚到达的邮件。
OTP_SETTLE_SECONDS = 5
