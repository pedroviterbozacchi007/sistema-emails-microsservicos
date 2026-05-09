import os
import re
import json
import time
import logging
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import pika
from kazoo.client import KazooClient
from kazoo.exceptions import NoNodeError

# ──────────────────────────────────────────────────────────────────────────────
# Setup
# ──────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
)
logger = logging.getLogger("consumer")

INSTANCE_ID    = os.environ.get("HOSTNAME", "consumer-1")
ZOOKEEPER_HOST = os.environ.get("ZOOKEEPER_HOST", "zoo:2181")

DEFAULT_CONFIG = {
    "rabbitmq_host":     "rabbitmq",
    "rabbitmq_port":     "5672",
    "rabbitmq_user":     "guest",
    "rabbitmq_password": "guest",
    "rabbitmq_queue":    "email_queue",
    "smtp_host":         "mailhog",
    "smtp_port":         "1025",
}


# ──────────────────────────────────────────────────────────────────────────────
# Config via ZooKeeper (with fallback)
# ──────────────────────────────────────────────────────────────────────────────
def get_config() -> dict:
    try:
        zk   = KazooClient(hosts=ZOOKEEPER_HOST, timeout=5)
        zk.start(timeout=5)
        base = "/email-system/config"
        cfg  = {}
        for key in DEFAULT_CONFIG:
            try:
                data, _ = zk.get(f"{base}/{key}")
                cfg[key] = data.decode()
            except NoNodeError:
                cfg[key] = DEFAULT_CONFIG[key]
        zk.stop()
        return cfg
    except Exception as exc:
        logger.warning("ZooKeeper unavailable (%s) – using defaults.", exc)
        return DEFAULT_CONFIG.copy()


# ──────────────────────────────────────────────────────────────────────────────
# Email sending via smtplib (obrigatório conforme enunciado)
# ──────────────────────────────────────────────────────────────────────────────
_STRIP_TAGS = re.compile(r"<[^>]+>")


def _build_html(body: str, subject: str) -> str:
    """Wrap plain text in a styled HTML shell, or return existing HTML as-is."""
    if body.strip().lower().startswith("<!doctype") or body.strip().startswith("<html"):
        return body

    # If body already has some HTML tags, keep them; just wrap in a shell.
    inner = body if body.strip().startswith("<") else body.replace("\n", "<br>")
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <style>
    body  {{ font-family: Arial, sans-serif; background:#f4f6f9; margin:0; padding:0; }}
    .wrap {{ max-width:620px; margin:40px auto; }}
    .hdr  {{ background:#2563eb; padding:24px 28px; border-radius:8px 8px 0 0; }}
    .hdr h2 {{ color:#fff; margin:0; font-size:18px; }}
    .body {{ background:#fff; padding:28px; border:1px solid #e5e7eb; }}
    .ftr  {{ background:#f9fafb; padding:12px 28px; border:1px solid #e5e7eb;
             border-top:none; border-radius:0 0 8px 8px;
             font-size:12px; color:#6b7280; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="hdr"><h2>📧 {subject}</h2></div>
    <div class="body">{inner}</div>
    <div class="ftr">Enviado via Sistema de Email Distribuído &mdash; MailHog SMTP Test</div>
  </div>
</body>
</html>"""


def send_email(msg_data: dict, cfg: dict) -> bool:
    """Send an HTML email using the native smtplib library (required by spec)."""
    try:
        mime = MIMEMultipart("alternative")
        mime["Subject"] = msg_data["subject"]
        mime["From"]    = msg_data.get("from", "noreply@emailsystem.com")
        mime["To"]      = msg_data["to"]

        html_body  = _build_html(msg_data["body"], msg_data["subject"])
        plain_body = _STRIP_TAGS.sub("", html_body).strip()

        mime.attach(MIMEText(plain_body, "plain", "utf-8"))
        mime.attach(MIMEText(html_body,  "html",  "utf-8"))

        with smtplib.SMTP(cfg["smtp_host"], int(cfg["smtp_port"])) as server:
            server.ehlo()
            server.sendmail(mime["From"], [mime["To"]], mime.as_string())

        logger.info(
            "[%s] ✔ Sent: '%s' → %s",
            INSTANCE_ID, msg_data["subject"], msg_data["to"],
        )
        return True

    except smtplib.SMTPException as exc:
        logger.error("[%s] SMTP error: %s", INSTANCE_ID, exc)
        return False
    except Exception as exc:
        logger.error("[%s] Unexpected error sending email: %s", INSTANCE_ID, exc)
        return False


# ──────────────────────────────────────────────────────────────────────────────
# RabbitMQ callback
# ──────────────────────────────────────────────────────────────────────────────
def on_message(ch, method, _properties, body):
    try:
        msg_data = json.loads(body.decode("utf-8"))
        logger.info("[%s] Processing message for: %s", INSTANCE_ID, msg_data.get("to"))
        cfg     = get_config()
        success = send_email(msg_data, cfg)
        if success:
            ch.basic_ack(delivery_tag=method.delivery_tag)
        else:
            logger.warning("[%s] Send failed – requeuing message.", INSTANCE_ID)
            ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    except json.JSONDecodeError as exc:
        logger.error("[%s] Invalid JSON payload: %s", INSTANCE_ID, exc)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=False)
    except Exception as exc:
        logger.error("[%s] Error in callback: %s", INSTANCE_ID, exc)
        ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)


# ──────────────────────────────────────────────────────────────────────────────
# Connection with exponential back-off
# ──────────────────────────────────────────────────────────────────────────────
def connect_rabbitmq(cfg: dict, max_attempts: int = 20) -> pika.BlockingConnection:
    for attempt in range(1, max_attempts + 1):
        try:
            creds  = pika.PlainCredentials(cfg["rabbitmq_user"], cfg["rabbitmq_password"])
            params = pika.ConnectionParameters(
                host=cfg["rabbitmq_host"],
                port=int(cfg["rabbitmq_port"]),
                credentials=creds,
                heartbeat=600,
                blocked_connection_timeout=300,
            )
            conn = pika.BlockingConnection(params)
            logger.info("[%s] Connected to RabbitMQ (attempt %d).", INSTANCE_ID, attempt)
            return conn
        except Exception as exc:
            wait = min(2 ** (attempt - 1), 30)
            logger.warning(
                "[%s] RabbitMQ attempt %d/%d failed: %s. Retry in %ds.",
                INSTANCE_ID, attempt, max_attempts, exc, wait,
            )
            time.sleep(wait)
    raise RuntimeError("Could not connect to RabbitMQ after maximum attempts.")


# ──────────────────────────────────────────────────────────────────────────────
# Main loop with automatic reconnection
# ──────────────────────────────────────────────────────────────────────────────
def main():
    logger.info("Consumer [%s] starting – waiting for services…", INSTANCE_ID)
    time.sleep(10)

    while True:
        try:
            cfg  = get_config()
            conn = connect_rabbitmq(cfg)
            ch   = conn.channel()
            ch.queue_declare(queue=cfg["rabbitmq_queue"], durable=True)
            ch.basic_qos(prefetch_count=1)
            ch.basic_consume(queue=cfg["rabbitmq_queue"], on_message_callback=on_message)
            logger.info(
                "[%s] Ready. Listening on queue '%s'…",
                INSTANCE_ID, cfg["rabbitmq_queue"],
            )
            ch.start_consuming()
        except KeyboardInterrupt:
            logger.info("[%s] Shutting down.", INSTANCE_ID)
            break
        except Exception as exc:
            logger.error("[%s] Consumer crashed: %s. Reconnecting in 5s…", INSTANCE_ID, exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
