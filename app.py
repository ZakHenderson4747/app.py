import os
import time
import hmac
import hashlib
import requests
from flask import Flask, request, jsonify
from openai import OpenAI

app = Flask(__name__)

# ENV VARS (set in Render)
SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]

ASSISTANT_ID = "asst_33yjhuq3iwF8bQnS6WuOCruw"

client = OpenAI(api_key=OPENAI_API_KEY)

# Store Slack thread_ts → OpenAI thread_id mapping in memory
# (For minimal internal use this is fine)
thread_map = {}


# ----------------------------
# Slack signature verification
# ----------------------------
def verify_slack_request(req):
    timestamp = req.headers.get("X-Slack-Request-Timestamp")
    if not timestamp:
        return False

    if abs(time.time() - int(timestamp)) > 60 * 5:
        return False

    sig_basestring = f"v0:{timestamp}:{req.get_data(as_text=True)}"
    my_signature = "v0=" + hmac.new(
        SLACK_SIGNING_SECRET.encode(),
        sig_basestring.encode(),
        hashlib.sha256
    ).hexdigest()

    slack_signature = req.headers.get("X-Slack-Signature")
    return hmac.compare_digest(my_signature, slack_signature)


# ----------------------------
# Slack Events Endpoint
# ----------------------------
@app.route("/slack/events", methods=["POST"])
def slack_events():

    data = request.get_json(force=True, silent=True) or {}

    # 1️⃣ Slack URL verification
    if data.get("type") == "url_verification":
        return jsonify({"challenge": data.get("challenge")})

    # 2️⃣ Verify Slack request
    if not verify_slack_request(request):
        return "Unauthorized", 403

    # 3️⃣ Handle events
    if "event" in data:
        event = data["event"]

        # Only respond to app mentions
        if event.get("type") == "app_mention":

            user_text = event.get("text", "")
            channel = event.get("channel")
            slack_thread_ts = event.get("thread_ts") or event.get("ts")

            # Remove bot mention text (<@UXXXX>)
            user_text = user_text.split(">", 1)[-1].strip()

            # Get or create OpenAI thread
            if slack_thread_ts not in thread_map:
                thread = client.beta.threads.create()
                thread_map[slack_thread_ts] = thread.id

            openai_thread_id = thread_map[slack_thread_ts]

            # Add user message
            client.beta.threads.messages.create(
                thread_id=openai_thread_id,
                role="user",
                content=user_text
            )

            # Run assistant
            run = client.beta.threads.runs.create(
                thread_id=openai_thread_id,
                assistant_id=ASSISTANT_ID
            )

            # Wait for completion
            while True:
                run_status = client.beta.threads.runs.retrieve(
                    thread_id=openai_thread_id,
                    run_id=run.id
                )

                if run_status.status == "completed":
                    break

                if run_status.status in ["failed", "cancelled", "expired"]:
                    return "", 200

                time.sleep(1)

            # Get assistant reply
            messages = client.beta.threads.messages.list(
                thread_id=openai_thread_id
            )

            reply_text = ""
            for msg in messages.data:
                if msg.role == "assistant":
                    reply_text = msg.content[0].text.value
                    break

            # Post reply in Slack thread
            requests.post(
                "https://slack.com/api/chat.postMessage",
                headers={"Authorization": f"Bearer {SLACK_BOT_TOKEN}"},
                json={
                    "channel": channel,
                    "text": reply_text,
                    "thread_ts": slack_thread_ts
                }
            )

    return "", 200


if __name__ == "__main__":
    app.run()
