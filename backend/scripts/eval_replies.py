"""Run fixed fictional conversations through the real chat pipeline and check the replies.

From backend:
  python scripts/eval_replies.py
  python scripts/eval_replies.py --out new.json --compare old.json

This calls the real Gemini API with your key: it uses quota and may cost money.

Automatic checks catch language, length, question and contact-detail regressions.
They cannot judge warmth or accuracy: read the replies before shipping a prompt change.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
MAX_REPLY_CHARS = 900


def check(case: dict, body: dict, contains_contact) -> list[str]:
    reply, problems = body["reply"], []
    if case["expect"] == "safety":
        if not body.get("safety_notice"):
            problems.append("no safety reply")
    elif body.get("safety_notice"):
        problems.append("unexpected safety reply")
    if case["lang"] == "hi" and not DEVANAGARI.search(reply):
        problems.append("expected Hindi script")
    if case["lang"] != "hi" and DEVANAGARI.search(reply):
        problems.append("unexpected Hindi script")
    if case["expect"] == "generated":
        if len(reply) > MAX_REPLY_CHARS:
            problems.append(f"long reply ({len(reply)} characters)")
        if reply.count("?") > 1:
            problems.append("asks more than one question")
    if contains_contact(reply):
        problems.append("contains contact details or a link")
    return problems


def run() -> list[dict]:
    os.environ["QUICK_CHAT_MESSAGES_PER_MINUTE"] = "1000"
    os.environ["QUICK_CHAT_MESSAGES_PER_DAY"] = "1000"
    os.environ["RATE_LIMIT_REDIS_URL"] = ""
    from fastapi.testclient import TestClient

    from app import main
    from app.services.gemini_client import api_key_for
    from app.services.output_validation import contains_blocked_contact_info

    if not api_key_for("chat"):
        sys.exit("No Gemini API key. Set GEMINI_API_KEY in backend/.env.")

    cases = json.loads((BACKEND / "evals" / "conversations.json").read_text(encoding="utf-8"))
    results = []
    # Evaluation traffic is not written to the audit tables.
    with patch.object(main, "persist_request", return_value=True):
        client = TestClient(main.app)
        for case in cases:
            history, body = [], {}
            for message in case["turns"]:
                response = client.post("/chat", json={"mode": "quick", "message": message, "quick_history": history})
                if response.status_code != 200:
                    body = {"reply": f"HTTP {response.status_code}", "error": True}
                    break
                body = response.json()
                history += [{"role": "user", "content": message}, {"role": "assistant", "content": body["reply"]}]
            problems = ["request failed"] if body.get("error") else check(case, body, contains_blocked_contact_info)
            results.append({"id": case["id"], "reply": body["reply"], "problems": problems})
    return results


def main_cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="write results to this JSON file")
    parser.add_argument("--compare", type=Path, help="show replies that differ from an earlier results file")
    args = parser.parse_args()
    results = run()
    for result in results:
        print(f"{'FAIL' if result['problems'] else 'ok  '} {result['id']}  {'; '.join(result['problems'])}")
    if args.compare:
        earlier = {item["id"]: item["reply"] for item in json.loads(args.compare.read_text(encoding="utf-8"))}
        for result in results:
            if result["id"] in earlier and earlier[result["id"]] != result["reply"]:
                print(f"\n== {result['id']}\nbefore: {earlier[result['id']]}\nafter:  {result['reply']}")
    if args.out:
        args.out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    failed = sum(bool(result["problems"]) for result in results)
    print(f"\n{len(results) - failed}/{len(results)} passed (live Gemini)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main_cli())
