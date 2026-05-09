import os
import requests
from flask import Flask, render_template, request, jsonify

app = Flask(__name__)

BACKEND_URL = os.environ.get("BACKEND_URL", "http://backend:5000")
INSTANCE_ID = os.environ.get("HOSTNAME", "frontend-1")


@app.route("/")
def index():
    return render_template("index.html", instance_id=INSTANCE_ID)


@app.route("/health")
def health():
    return jsonify({"status": "healthy", "service": "frontend", "instance": INSTANCE_ID})


@app.route("/api/send-email", methods=["POST"])
def proxy_send():
    try:
        resp = requests.post(
            f"{BACKEND_URL}/send-email",
            json=request.get_json(silent=True),
            timeout=10,
        )
        return jsonify(resp.json()), resp.status_code
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Backend indisponível."}), 503
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/status")
def proxy_status():
    try:
        resp = requests.get(f"{BACKEND_URL}/status", timeout=5)
        return jsonify(resp.json()), resp.status_code
    except requests.exceptions.ConnectionError:
        return jsonify({"error": "Backend indisponível."}), 503
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080, debug=False)
