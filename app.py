import os
import hmac
import hashlib
import time
from flask import Flask, request, jsonify
import requests
from openai import OpenAI

app = Flask(__name__)

SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]
OPENAI_API_KEY = os.environ["OPENAI_API_KEY"]

client = OpenAI(api_key=OPENAI_API_KEY)

def verify_slack_request(req):
    timestamp = req.headers.get("X-Slack-Request-Timestamp")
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

@app.route("/slack/events", methods=["POST"])
def slack_events():
    if not verify_slack_request(request):
        return "Unauthorized", 403

    data = request.json

    # Slack URL verification challenge
    if "challenge" in data:
        return jsonify({"challenge": data["challenge"]})

    if "event" in data:
        event = data["event"]

        if event.get("type") == "app_mention":
            user_text = event.get("text")
            channel = event.get("channel")

            response = client.responses.create(
                model="gpt-4.1-mini",
                input=user_text
            )

            reply_text = response.output[0].content[0].text

            requests.post(
                "https://slack.com/api/chat.postMessage",
                headers={
                    "Authorization": f"Bearer {SLACK_BOT_TOKEN}"
                },
                json={
                    "channel": channel,
                    "text": reply_text
                }
            )

    return "", 200

if __name__ == "__main__":
    app.run()