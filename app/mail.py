"""寄信：Email 驗證、忘記密碼、報修結案通知。

用環境變數設定 SMTP（例如 Gmail 的「應用程式密碼」）：
    MAIL_SERVER=smtp.gmail.com  MAIL_PORT=587
    MAIL_USERNAME=你的帳號@gmail.com  MAIL_PASSWORD=16 碼應用程式密碼
    MAIL_FROM=CampusFix <你的帳號@gmail.com>（可省略，預設用 MAIL_USERNAME）

沒設定 SMTP 時是「Demo 模式」：信不會真的寄出，內容記在伺服器 log；
本機開發時（MAIL_SHOW_LINKS 開啟）會把信裡的連結直接顯示在畫面上，方便測試流程。
測試時信件放在 app.extensions["outbox"]，不會寄出。
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app

log = logging.getLogger(__name__)


def mail_configured():
    cfg = current_app.config
    return bool(cfg.get("MAIL_SERVER") and cfg.get("MAIL_USERNAME") and cfg.get("MAIL_PASSWORD"))


def send_email(to, subject, body):
    """寄出一封純文字信。真的寄出回傳 True；Demo 模式或寄送失敗回傳 False。"""
    app = current_app
    message = {"to": to, "subject": subject, "body": body}
    app.extensions.setdefault("outbox", []).append(message)
    if app.config.get("TESTING") or not mail_configured():
        log.warning("Email not sent (demo mode) to=%s subject=%s\n%s", to, subject, body)
        return False

    cfg = app.config
    msg = EmailMessage()
    msg["From"] = cfg.get("MAIL_FROM") or cfg["MAIL_USERNAME"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    port = int(cfg.get("MAIL_PORT") or 587)
    user = cfg["MAIL_USERNAME"].strip()
    # Gmail 顯示的應用程式密碼是「abcd efgh ijkl mnop」，複製時常常連空格一起貼上
    password = cfg["MAIL_PASSWORD"].replace(" ", "")
    app.extensions["mail_last_error"] = None
    try:
        if port == 465:
            with smtplib.SMTP_SSL(cfg["MAIL_SERVER"], port, timeout=10,
                                  context=ssl.create_default_context()) as smtp:
                smtp.login(user, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(cfg["MAIL_SERVER"], port, timeout=10) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(user, password)
                smtp.send_message(msg)
        return True
    except smtplib.SMTPAuthenticationError:
        app.extensions["mail_last_error"] = "auth"
        log.exception("SMTP login failed for %s", user)
        return False
    except (OSError, smtplib.SMTPException) as exc:
        app.extensions["mail_last_error"] = type(exc).__name__
        log.exception("Sending email to %s failed", to)
        return False


def last_error():
    """最近一次寄信失敗的原因："auth"（帳號或應用程式密碼錯）、其他錯誤名稱，或 None。"""
    return current_app.extensions.get("mail_last_error")


def show_links():
    """Demo 模式下，是否把信裡的連結直接顯示在畫面上（只建議本機開發用）。"""
    return not mail_configured() and bool(current_app.config.get("MAIL_SHOW_LINKS"))
