import os
import time
import hmac
import hashlib
import threading
import requests
from flask import Flask, request, jsonify
from openai import OpenAI

app = Flask(__name__)

# ----------------------------
# Environment variables (Render)
# ----------------------------
SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]              # xoxb-...
SLACK_SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]    # from Slack app "Basic Information"
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]                # sk-...

ASSISTANT_ID = "asst_33yjhuq3iwF8bQnS6WuOCruw"

client = OpenAI(api_key=OPENAI_API_KEY)

# Slack thread_ts -> OpenAI thread_id mapping (in-memory; fine for minimal internal use)
thread_map = {}

# Dedupe Slack event deliveries (prevents multiple replies)
seen_event_ids = set()


# ----------------------------
# Slack signature verification
# ----------------------------
def verify_slack_request(req) -> bool:
    timestamp = req.headers.get("X-Slack-Request-Timestamp")
    if not timestamp:
        return False

    # reject if older than 5 minutes
    if abs(time.time() - int(timestamp)) > 60 * 5:
        return False

    slack_signature = req.headers.get("X-Slack-Signature", "")
    body = req.get_data(as_text=True)

    sig_basestring = f"v0:{timestamp}:{body}"
    my_signature = "v0=" + hmac.new(
        SLACK_SIGNING_SECRET.encode("utf-8"),
        sig_basestring.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

    return hmac.compare_digest(my_signature, slack_signature)


# ----------------------------
# Slack reply helper
# ----------------------------
def slack_post_message(channel: str, text: str, thread_ts: str | None = None) -> None:
    payload = {"channel": channel, "text": text}
    if thread_ts:
        payload["thread_ts"] = thread_ts

    requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={
            "Authorization": f"Bearer {SLACK_BOT_TOKEN}",
            "Content-Type": "application/json; charset=utf-8",
        },
        json=payload,
        timeout=15,
    )


# ----------------------------
# OpenAI Assistants handling
# ----------------------------
def handle_app_mention(event: dict) -> None:
    try:
        user_text = event.get("text", "")
        channel = event.get("channel")
        slack_thread_ts = event.get("thread_ts") or event.get("ts")

        # Remove bot mention prefix: "<@U12345> rest of message"
        if ">" in user_text:
            user_text = user_text.split(">", 1)[-1].strip()
        else:
            user_text = user_text.strip()

        if not user_text:
            return

        # Get or create OpenAI thread for this Slack thread
        if slack_thread_ts not in thread_map:
            thread = client.beta.threads.create()
            thread_map[slack_thread_ts] = thread.id
        openai_thread_id = thread_map[slack_thread_ts]

        # Add user message to OpenAI thread
        client.beta.threads.messages.create(
            thread_id=openai_thread_id,
            role="user",
            content=user_text
        )

        # Run the assistant
        run = client.beta.threads.runs.create(
            thread_id=openai_thread_id,
            assistant_id=ASSISTANT_ID
        )

        # Poll until completion
        while True:
            run_status = client.beta.threads.runs.retrieve(
                thread_id=openai_thread_id,
                run_id=run.id
            )

            if run_status.status == "completed":
                break

            if run_status.status in ("failed", "cancelled", "expired"):
                slack_post_message(
                    channel,
                    "Sorry—something went wrong running the assistant.",
                    thread_ts=slack_thread_ts
                )
                return

            time.sleep(0.8)

        # Fetch latest assistant message
        messages = client.beta.threads.messages.list(thread_id=openai_thread_id)

        reply_text = ""
        for msg in messages.data:
            if msg.role == "assistant" and msg.content:
                # Most common case: text response
                part = msg.content[0]
                if hasattr(part, "text") and part.text and hasattr(part.text, "value"):
                    reply_text = part.text.value
                break

        if not reply_text:
            reply_text = "(No response text returned.)"

        # Reply in Slack thread
        slack_post_message(channel, reply_text, thread_ts=slack_thread_ts)

    except Exception as e:
        # Avoid crashing the worker thread; optionally log to Render logs
        print("Error handling mention:", repr(e))


# ----------------------------
# Slack Events Endpoint
# ----------------------------
@app.route("/slack/events", methods=["POST"])
def slack_events():
    data = request.get_json(force=True, silent=True) or {}

    # 1) Slack URL verification (must respond with challenge)
    if data.get("type") == "url_verification":
        return jsonify({"challenge": data.get("challenge")})

    # 2) Verify Slack signature
    if not verify_slack_request(request):
        return "Unauthorized", 403

    # 3) Dedupe (prevents multiple replies on Slack retries)
    event_id = data.get("event_id")
    if event_id:
        if event_id in seen_event_ids:
            return "", 200
        seen_event_ids.add(event_id)

    # 4) Handle events
    event = data.get("event", {})
    if event.get("type") == "app_mention":
        # ACK immediately, process in background thread (prevents Slack retry spam)
        threading.Thread(target=handle_app_mention, args=(event,), daemon=True).start()
        return "", 200

    return "", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
