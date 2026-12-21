"""Sends the website a push message, signed as GitHub would do it. For trying out the bot here.

    python tools/send_push.py owner/name <commit>

The secret comes from WORKFLOW_FIXER_WEBHOOK_SECRET, the same variable as for the website.
"""

import hashlib
import hmac
import json
import os
import sys
import urllib.error
import urllib.request

# Always this computer: so nobody sends a signed message to a stranger by mistake.
ADDRESS = "http://127.0.0.1:{port}/github"


def main() -> None:
    project, commit = sys.argv[1:3]
    secret = os.environ["WORKFLOW_FIXER_WEBHOOK_SECRET"]
    message = {
        "ref": "refs/heads/main",
        "after": commit,
        "deleted": False,
        "repository": {"full_name": project, "default_branch": "main"},
    }
    body = json.dumps(message).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    request = urllib.request.Request(
        ADDRESS.format(port=os.environ.get("PORT", "8000")),
        body,
        {
            "Content-Type": "application/json",
            "X-GitHub-Event": "push",
            "X-Hub-Signature-256": f"sha256={signature}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            print(answer.status, answer.read().decode())
    except urllib.error.HTTPError as error:
        print(error.code, error.read().decode())


if __name__ == "__main__":
    main()
