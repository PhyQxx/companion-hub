"""MAIL-01 邮件客户端：SMTP 发送 + IMAP 收件箱拉取/搜索。

smtplib/imaplib 是同步标准库客户端，全部经 asyncio.to_thread 调用，
不阻塞事件循环。授权码只在连接时使用，不进入日志与结果载荷。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import smtplib
import time
from dataclasses import dataclass
from datetime import datetime
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
from imaplib import IMAP4, IMAP4_SSL
from typing import Any

from app.config import ConfigStore, DatabaseConfigStore
from app.config.models import MailConfig

logger = logging.getLogger("app.mail.client")

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SNIPPET_CHARS = 200


class MailError(Exception):
    """邮箱不可用或配置缺失；reason 用 snake_code 透传给工具结果。"""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class MailAccount:
    address: str
    secret: str
    config: MailConfig


@dataclass(frozen=True, slots=True)
class MailSummary:
    uid: int
    sender: str
    subject: str
    sent_at: datetime | None
    snippet: str
    unread: bool = False


def resolve_mail_account(config: MailConfig) -> MailAccount | None:
    """从配置解析账号；未启用或授权码缺失返回 None。"""
    if not config.enabled or config.address is None:
        return None
    secret = config.secret_value
    if secret is None and config.secret_ref is not None:
        import os

        secret = os.environ.get(config.secret_ref.removeprefix("env:"), None)
        if secret is None:
            logger.warning("mail secret env unavailable: %s", config.secret_ref)
            return None
    if secret is None:
        return None
    return MailAccount(address=config.address, secret=secret, config=config)


def valid_address(value: str) -> bool:
    return bool(_EMAIL_PATTERN.match(value))


def _decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


@dataclass(frozen=True, slots=True)
class MailAttachment:
    """已上传待发送的附件（内容在确认发送时才读取并进入 MIME）。"""

    filename: str
    mime_type: str
    payload: bytes


def _build_message(
    account: MailAccount,
    *,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None,
    attachments: list[MailAttachment] | None = None,
) -> EmailMessage:
    message = EmailMessage()
    sender_name = account.config.display_name
    message["From"] = (
        formataddr((sender_name, account.address)) if sender_name else account.address
    )
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=account.address.split("@")[-1])
    message.set_content(body)
    for attachment in attachments or []:
        message.add_attachment(
            attachment.payload,
            maintype=attachment.mime_type.split("/")[0] or "application",
            subtype=attachment.mime_type.split("/", 1)[-1] or "octet-stream",
            filename=attachment.filename,
        )
    return message


class MailClient:
    """每次操作独立连接：邮件频率低，避免维护长连接与 IMAP 状态。"""

    def __init__(self, config_store: ConfigStore | DatabaseConfigStore) -> None:
        self._config_store = config_store

    def _account(self) -> MailAccount:
        account = resolve_mail_account(self._config_store.current.config.integrations.mail)
        if account is None:
            raise MailError("mail_not_configured")
        return account

    def is_configured(self) -> bool:
        """配置就绪探测（工具挂载 available 用）；不发网络请求。"""
        try:
            self._account()
        except MailError:
            return False
        return True

    async def send(
        self,
        *,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        attachments: list[MailAttachment] | None = None,
    ) -> dict[str, object]:
        account = self._account()
        message = _build_message(
            account, to=to, subject=subject, body=body, cc=cc, attachments=attachments
        )
        try:
            message_id = await asyncio.to_thread(self._send_sync, account, message)
        except smtplib.SMTPAuthenticationError:
            logger.warning("mail smtp auth failed for %s", account.address)
            raise MailError("mail_auth_failed") from None
        except (smtplib.SMTPException, OSError):
            logger.warning("mail smtp send failed", exc_info=True)
            raise MailError("mail_send_failed") from None
        return {"message_id": message_id, "recipients": [*to, *(cc or [])]}

    def _send_sync(self, account: MailAccount, message: EmailMessage) -> str:
        config = account.config
        if config.smtp_use_ssl:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                config.smtp_host, config.smtp_port, timeout=config.timeout_seconds
            )
        else:
            server = smtplib.SMTP(
                config.smtp_host, config.smtp_port, timeout=config.timeout_seconds
            )
        try:
            if not config.smtp_use_ssl:
                server.starttls()
            server.login(account.address, account.secret)
            server.send_message(message)
            message_id = str(message["Message-ID"])
            return message_id.strip("<>")
        finally:
            with contextlib.suppress(Exception):
                server.quit()

    async def fetch_inbox(
        self,
        *,
        query: str | None = None,
        limit: int | None = None,
        unread_only: bool = False,
        folder: str = "INBOX",
    ) -> list[MailSummary]:
        account = self._account()
        max_count = limit or account.config.fetch_limit
        try:
            summaries = await asyncio.to_thread(
                self._fetch_sync, account, query, max_count, unread_only, folder
            )
        except MailError:
            raise
        except IMAP4.error:
            logger.warning("mail imap auth failed for %s", account.address)
            raise MailError("mail_auth_failed") from None
        except (IMAP4.abort, OSError):
            logger.warning("mail imap fetch failed", exc_info=True)
            raise MailError("mail_fetch_failed") from None
        return summaries

    def _fetch_sync(
        self,
        account: MailAccount,
        query: str | None,
        limit: int,
        unread_only: bool = False,
        folder: str = "INBOX",
    ) -> list[MailSummary]:
        """UID SEARCH + UID FETCH：UID 跨会话稳定，未读标记按 \\Seen 判定。

        BODY.PEEK 不改动旗标；readonly select 保证读取路径绝不产生副作用。
        """
        import email
        from email import policy

        config = account.config
        client = IMAP4_SSL(config.imap_host, config.imap_port, timeout=config.timeout_seconds)
        try:
            client.login(account.address, account.secret)
            client.select(folder, readonly=True)
            criteria = ["UNSEEN"] if unread_only else ["ALL"]
            if query:
                criteria = ["TEXT", _imap_quote(query), *criteria]
            status, data = client.uid("SEARCH", *criteria)
            if status != "OK" or not data or not data[0]:
                return []
            uids = data[0].split()[-limit:]
            summaries: list[MailSummary] = []
            for uid in reversed(uids):
                status, fetched = client.uid("FETCH", uid, "(BODY.PEEK[] FLAGS)")
                if status != "OK" or not fetched or not fetched[0]:
                    continue
                raw = fetched[0][1]
                if isinstance(raw, bytearray | bytes):
                    raw = bytes(raw)
                else:
                    continue
                flags = _flags_of(fetched)
                parsed = email.message_from_bytes(raw, policy=policy.default)
                summaries.append(_to_summary(int(uid), parsed, unread="\\Seen" not in flags))
            return summaries
        finally:
            with contextlib.suppress(Exception):
                client.logout()

    async def mark_read(self, uid: int, *, read: bool, folder: str = "INBOX") -> bool:
        """按稳定 UID 增删 \\Seen 旗标；返回是否成功。"""
        account = self._account()
        try:
            return await asyncio.to_thread(self._mark_sync, account, uid, read, folder)
        except MailError:
            raise
        except IMAP4.error:
            logger.warning("mail imap auth failed for %s", account.address)
            raise MailError("mail_auth_failed") from None
        except (IMAP4.abort, OSError):
            logger.warning("mail imap mark failed", exc_info=True)
            raise MailError("mail_fetch_failed") from None

    def _mark_sync(
        self, account: MailAccount, uid: int, read: bool, folder: str
    ) -> bool:
        config = account.config
        client = IMAP4_SSL(config.imap_host, config.imap_port, timeout=config.timeout_seconds)
        try:
            client.login(account.address, account.secret)
            client.select(folder)
            status, data = client.uid(
                "STORE", str(uid), "+FLAGS" if read else "-FLAGS", "(\\Seen)"
            )
            return status == "OK" and bool(data)
        finally:
            with contextlib.suppress(Exception):
                client.logout()

    async def list_folders(self) -> list[str]:
        """IMAP LIST：返回可用文件夹（含层级分隔符的原始名字）。"""
        account = self._account()
        try:
            return await asyncio.to_thread(self._list_folders_sync, account)
        except MailError:
            raise
        except IMAP4.error:
            logger.warning("mail imap auth failed for %s", account.address)
            raise MailError("mail_auth_failed") from None
        except (IMAP4.abort, OSError):
            logger.warning("mail imap list failed", exc_info=True)
            raise MailError("mail_fetch_failed") from None

    def _list_folders_sync(self, account: MailAccount) -> list[str]:
        config = account.config
        client = IMAP4_SSL(config.imap_host, config.imap_port, timeout=config.timeout_seconds)
        try:
            client.login(account.address, account.secret)
            status, data = client.list()
            if status != "OK" or not data:
                return []
            names: list[str] = []
            for row in data:
                if isinstance(row, bytes):
                    text = row.decode("ascii", "ignore")
                    # 形如 '(\\HasNoChildren) "/" "INBOX"'——取最后一段引号内容
                    parts = text.rsplit('"', 2)
                    if len(parts) >= 2 and parts[-2]:
                        names.append(parts[-2])
            return names
        finally:
            with contextlib.suppress(Exception):
                client.logout()

    async def move_message(self, uid: int, *, to_folder: str, folder: str = "INBOX") -> bool:
        """UID MOVE（RFC 6851）把邮件移入目标文件夹；返回是否成功。"""
        account = self._account()
        try:
            return await asyncio.to_thread(
                self._move_sync, account, uid, to_folder, folder
            )
        except MailError:
            raise
        except IMAP4.error:
            logger.warning("mail imap auth failed for %s", account.address)
            raise MailError("mail_auth_failed") from None
        except (IMAP4.abort, OSError):
            logger.warning("mail imap move failed", exc_info=True)
            raise MailError("mail_fetch_failed") from None

    def _move_sync(
        self, account: MailAccount, uid: int, to_folder: str, folder: str
    ) -> bool:
        config = account.config
        client = IMAP4_SSL(config.imap_host, config.imap_port, timeout=config.timeout_seconds)
        try:
            client.login(account.address, account.secret)
            client.select(folder)
            status, data = client.uid("MOVE", str(uid), _imap_quote(to_folder))
            if status != "OK":
                return False
            return bool(data)
        except IMAP4.error:
            return False
        finally:
            with contextlib.suppress(Exception):
                client.logout()


def _imap_quote(query: str) -> str:
    cleaned = query.replace("\\", " ").replace('"', " ").strip()
    return f'"{cleaned}"' if cleaned else '""'


@dataclass(frozen=True, slots=True)
class MailProbeStep:
    """admin 邮件连接测试的单步结果；不含授权码等敏感值。"""

    name: str
    ok: bool
    latency_ms: float
    message: str
    error_type: str | None = None


class MailProbeAuthRejected(Exception):
    """登录阶段被服务器主动断开连接。

    QQ 邮箱对错误授权码、未开启 SMTP 服务或登录频率受限不返回 535，
    而是直接关闭 SMTPS 连接（smtplib 抛 SMTPServerDisconnected）。若不
    单独区分，admin 测试结果会误报成"连接失败"，把排查方向引到网络上。
    """


def _probe_secret(config: MailConfig) -> str | None:
    if config.secret_value:
        return config.secret_value
    if config.secret_ref:
        import os

        return os.environ.get(config.secret_ref.removeprefix("env:"))
    return None


def _smtp_probe_sync(config: MailConfig, address: str, secret: str) -> float:
    started = time.perf_counter()
    if config.smtp_use_ssl:
        server: smtplib.SMTP = smtplib.SMTP_SSL(
            config.smtp_host, config.smtp_port, timeout=config.timeout_seconds
        )
    else:
        server = smtplib.SMTP(
            config.smtp_host, config.smtp_port, timeout=config.timeout_seconds
        )
    try:
        if not config.smtp_use_ssl:
            server.starttls()
        try:
            server.login(address, secret)
        except smtplib.SMTPServerDisconnected as error:
            raise MailProbeAuthRejected(str(error)) from error
    finally:
        with contextlib.suppress(Exception):
            server.quit()
    return (time.perf_counter() - started) * 1000


def _imap_probe_sync(config: MailConfig, address: str, secret: str) -> float:
    started = time.perf_counter()
    client = IMAP4_SSL(config.imap_host, config.imap_port, timeout=config.timeout_seconds)
    try:
        client.login(address, secret)
    finally:
        with contextlib.suppress(Exception):
            client.logout()
    return (time.perf_counter() - started) * 1000


def probe_mail_connection(config: MailConfig) -> list[MailProbeStep]:
    """SMTP/IMAP 登录探测：只验证连接与授权码，不发送、不读取邮件。

    面向 admin「测试连接」按钮：接受未保存的草稿配置，任何异常都折算成
    失败步骤而不是抛出，授权码不进入 message。
    """
    steps: list[MailProbeStep] = []
    address = config.address or ""
    if not valid_address(address):
        return [
            MailProbeStep(
                name="address",
                ok=False,
                latency_ms=0.0,
                message="邮箱地址无效，请先填写正确地址",
                error_type="address_invalid",
            )
        ]
    started = time.perf_counter()
    secret = _probe_secret(config)
    if not secret:
        return [
            MailProbeStep(
                name="secret",
                ok=False,
                latency_ms=(time.perf_counter() - started) * 1000,
                message="授权码不可用（未填写或环境变量缺失）",
                error_type="secret_unavailable",
            )
        ]
    steps.append(
        MailProbeStep(
            name="secret",
            ok=True,
            latency_ms=(time.perf_counter() - started) * 1000,
            message="授权码已解析",
        )
    )
    smtp_started = time.perf_counter()
    try:
        latency = _smtp_probe_sync(config, address, secret)
        steps.append(
            MailProbeStep(
                name="smtp_login",
                ok=True,
                latency_ms=latency,
                message=f"SMTP {config.smtp_host}:{config.smtp_port} 登录成功",
            )
        )
    except smtplib.SMTPAuthenticationError:
        steps.append(
            MailProbeStep(
                name="smtp_login",
                ok=False,
                latency_ms=(time.perf_counter() - smtp_started) * 1000,
                message="SMTP 认证被拒：授权码错误、SMTP 服务未开启或登录频率受限",
                error_type="smtp_auth_failed",
            )
        )
    except MailProbeAuthRejected:
        steps.append(
            MailProbeStep(
                name="smtp_login",
                ok=False,
                latency_ms=(time.perf_counter() - smtp_started) * 1000,
                message="SMTP 认证被拒：服务器在登录阶段断开（授权码错误、服务未开启或频率受限）",
                error_type="smtp_auth_rejected",
            )
        )
    except (smtplib.SMTPException, OSError) as error:
        steps.append(
            MailProbeStep(
                name="smtp_login",
                ok=False,
                latency_ms=(time.perf_counter() - smtp_started) * 1000,
                message=f"SMTP 连接失败：{type(error).__name__}",
                error_type="smtp_connect_failed",
            )
        )
    imap_started = time.perf_counter()
    try:
        latency = _imap_probe_sync(config, address, secret)
        steps.append(
            MailProbeStep(
                name="imap_login",
                ok=True,
                latency_ms=latency,
                message=f"IMAP {config.imap_host}:{config.imap_port} 登录成功",
            )
        )
    except IMAP4.error:
        steps.append(
            MailProbeStep(
                name="imap_login",
                ok=False,
                latency_ms=(time.perf_counter() - imap_started) * 1000,
                message="IMAP 认证被拒：授权码错误、IMAP 服务未开启、账号异常或登录频率受限",
                error_type="imap_auth_failed",
            )
        )
    except (IMAP4.abort, OSError) as error:
        steps.append(
            MailProbeStep(
                name="imap_login",
                ok=False,
                latency_ms=(time.perf_counter() - imap_started) * 1000,
                message=f"IMAP 连接失败：{type(error).__name__}",
                error_type="imap_connect_failed",
            )
        )
    return steps


def _flags_of(fetched: list[Any]) -> str:
    """从 FETCH 应答里提取 FLAGS 文本（形如 b'1 (FLAGS (\\\\Seen) UID 7)'）。"""
    for item in fetched:
        if isinstance(item, tuple):
            head = item[0]
            if isinstance(head, bytes | bytearray):
                text = bytes(head).decode("ascii", "ignore")
            else:
                text = str(head)
            if "FLAGS" in text:
                return text
        elif isinstance(item, bytes | bytearray):
            text = bytes(item).decode("ascii", "ignore")
            if "FLAGS" in text:
                return text
    return ""


def _to_summary(uid: int, parsed: Any, *, unread: bool = False) -> MailSummary:
    sender_header = parsed.get("From", "")
    sender = _decode_header_value(str(sender_header))
    name, addr = parseaddr(sender)
    subject = _decode_header_value(parsed.get("Subject", None))
    sent_at: datetime | None = None
    try:
        from email.utils import parsedate_to_datetime

        sent_at = parsedate_to_datetime(parsed.get("Date", ""))
    except Exception:
        sent_at = None
    return MailSummary(
        uid=uid,
        sender=name or addr or sender,
        subject=subject,
        sent_at=sent_at,
        snippet=_snippet(parsed),
        unread=unread,
    )


def _snippet(parsed: Any, *, max_chars: int = _SNIPPET_CHARS) -> str:
    body = ""
    try:
        if parsed.is_multipart():
            for part in parsed.walk():
                if part.get_content_type() == "text/plain" and not part.get_filename():
                    body = part.get_content()
                    break
        else:
            body = parsed.get_content()
    except Exception:
        body = ""
    if not isinstance(body, str):
        return ""
    cleaned = " ".join(body.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[:max_chars] + "…"
