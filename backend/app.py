import os
import json
import time
import logging

import pika
from flask import Flask, request, jsonify
from flask_cors import CORS
from kazoo.client import KazooClient
from kazoo.exceptions import NoNodeError, KazooException

# ──────────────────────────────────────────────────────────────────────────────
# Setup
# ──────────────────────────────────────────────────────────────────────────────
app = Flask(__name__)
CORS(app)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
)
logger = logging.getLogger("backend")

INSTANCE_ID    = os.environ.get("HOSTNAME", "backend-1")
ZOOKEEPER_HOST = os.environ.get("ZOOKEEPER_HOST", "zoo:2181")

DEFAULT_CONFIG = {
    "rabbitmq_host":     os.environ.get("RABBITMQ_HOST", "rabbitmq"),
    "rabbitmq_port":     "5672",
    "rabbitmq_user":     "guest",
    "rabbitmq_password": "guest",
    "rabbitmq_queue":    "email_queue",
    "smtp_host":         "mailhog",
    "smtp_port":         "1025",
}

_config_cache      = None
_config_cache_time = 0.0
CACHE_TTL          = 60  # seconds


# ──────────────────────────────────────────────────────────────────────────────
# ZooKeeper helpers
# ──────────────────────────────────────────────────────────────────────────────
def _zk_client() -> KazooClient:
    zk = KazooClient(hosts=ZOOKEEPER_HOST, timeout=5)
    zk.start(timeout=5)
    return zk


def ensure_zookeeper_config():
    """Write default config into ZooKeeper if nodes don't exist yet."""
    try:
        zk = _zk_client()
        base = "/email-system/config"
        zk.ensure_path(base)
        for key, value in DEFAULT_CONFIG.items():
            path = f"{base}/{key}"
            if not zk.exists(path):
                zk.create(path, value.encode())
                logger.info("ZooKeeper created %s = %s", path, value)
        zk.stop()
        logger.info("ZooKeeper config ready.")
    except Exception as exc:
        logger.warning("Could not init ZooKeeper config: %s", exc)


def get_config() -> dict:
    global _config_cache, _config_cache_time
    now = time.time()
    if _config_cache and (now - _config_cache_time) < CACHE_TTL:
        return _config_cache

    try:
        zk   = _zk_client()
        base = "/email-system/config"
        cfg  = {}
        for key in DEFAULT_CONFIG:
            try:
                data, _ = zk.get(f"{base}/{key}")
                cfg[key] = data.decode()
            except NoNodeError:
                cfg[key] = DEFAULT_CONFIG[key]
        zk.stop()
        _config_cache      = cfg
        _config_cache_time = now
        logger.debug("Config loaded from ZooKeeper.")
        return cfg
    except Exception as exc:
        logger.warning("ZooKeeper unavailable (%s) – using defaults.", exc)
        return DEFAULT_CONFIG.copy()


# ──────────────────────────────────────────────────────────────────────────────
# RabbitMQ helpers
# ──────────────────────────────────────────────────────────────────────────────
def _rabbitmq_connection(cfg: dict) -> pika.BlockingConnection:
    creds  = pika.PlainCredentials(cfg["rabbitmq_user"], cfg["rabbitmq_password"])
    params = pika.ConnectionParameters(
        host=cfg["rabbitmq_host"],
        port=int(cfg["rabbitmq_port"]),
        credentials=creds,
        heartbeat=600,
        blocked_connection_timeout=300,
        connection_attempts=3,
        retry_delay=2,
    )
    return pika.BlockingConnection(params)


def publish(message: dict, retries: int = 3) -> bool:
    cfg = get_config()
    for attempt in range(retries):
        try:
            conn = _rabbitmq_connection(cfg)
            ch   = conn.channel()
            ch.queue_declare(queue=cfg["rabbitmq_queue"], durable=True)
            ch.basic_publish(
                exchange="",
                routing_key=cfg["rabbitmq_queue"],
                body=json.dumps(message, ensure_ascii=False),
                properties=pika.BasicProperties(
                    delivery_mode=pika.DeliveryMode.Persistent,
                    content_type="application/json",
                ),
            )
            conn.close()
            logger.info("Published email for <%s>", message.get("to"))
            return True
        except Exception as exc:
            wait = 2 ** attempt
            logger.error("Publish attempt %d/%d failed: %s. Retry in %ds.", attempt + 1, retries, exc, wait)
            if attempt < retries - 1:
                time.sleep(wait)
    return False


# ──────────────────────────────────────────────────────────────────────────────
# Routes
# ──────────────────────────────────────────────────────────────────────────────
@app.route("/health")
def health():
    return jsonify({"status": "healthy", "service": "backend", "instance": INSTANCE_ID})


@app.route("/status")
def status():
    cfg = get_config()

    # RabbitMQ probe
    rmq_status    = "error"
    queue_msgs    = None
    try:
        conn   = _rabbitmq_connection(cfg)
        ch     = conn.channel()
        result = ch.queue_declare(queue=cfg["rabbitmq_queue"], durable=True, passive=True)
        queue_msgs = result.method.message_count
        conn.close()
        rmq_status = "connected"
    except Exception as exc:
        rmq_status = str(exc)

    # ZooKeeper probe
    zk_status = "error"
    try:
        zk = _zk_client()
        zk.stop()
        zk_status = "connected"
    except Exception as exc:
        zk_status = str(exc)

    return jsonify({
        "instance":       INSTANCE_ID,
        "rabbitmq":       rmq_status,
        "zookeeper":      zk_status,
        "queue_messages": queue_msgs,
    })


@app.route("/send-email", methods=["POST"])
def send_email():
    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "JSON body required."}), 400

    for field in ("to", "subject", "body"):
        if not str(data.get(field, "")).strip():
            return jsonify({"error": f'Field "{field}" is required.'}), 400

    msg = {
        "to":        data["to"].strip(),
        "from":      data.get("from", "noreply@emailsystem.com").strip(),
        "subject":   data["subject"].strip(),
        "body":      data["body"],
        "timestamp": time.time(),
    }

    if publish(msg):
        return jsonify({"status": "queued", "message": f'Email para {msg["to"]} enfileirado com sucesso.'})
    return jsonify({"error": "Falha ao publicar mensagem na fila. Tente novamente."}), 503


# ──────────────────────────────────────────────────────────────────────────────
# Entry-point
# ──────────────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    logger.info("Backend [%s] initializing…", INSTANCE_ID)
    time.sleep(5)
    ensure_zookeeper_config()
    app.run(host="0.0.0.0", port=5000, debug=False)
