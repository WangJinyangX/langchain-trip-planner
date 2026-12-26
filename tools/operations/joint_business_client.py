"""Synthetic user actions inside the isolated joint-validation Agent."""
import base64
from datetime import date, timedelta
import hashlib
import json
import os
import re
import secrets
import time
from uuid import uuid4

import httpx


def wait(fetch, done, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = fetch()
        if done(value):
            return value
        time.sleep(.5)
    raise TimeoutError("Synthetic action did not reach its required state")


def register():
    client = httpx.Client(base_url="http://backend:9000", trust_env=False, timeout=30)
    account = {"username": "joint_" + uuid4().hex[:12], "password": secrets.token_hex(12) + "Aa1"}
    response = client.post("/api/auth/register", json=account).raise_for_status().json()
    client.headers["Authorization"] = "Bearer " + response["access_token"]
    return client, client.get("/api/auth/me").raise_for_status().json()["id"]


def trip(client, owner, offset):
    start = date.today() + timedelta(days=offset)
    request = {"city": "北京", "start_date": str(start), "end_date": str(start + timedelta(days=2)),
               "travel_days": 3, "transportation": "公共交通", "accommodation": "经济型酒店",
               "preferences": ["历史文化"],
               "planning_input": {"timezone": "Asia/Shanghai", "day_start": "09:00", "day_end": "19:00"}}
    queued = client.post("/api/trip/tasks", json=request, headers={"Idempotency-Key": str(uuid4())})
    task = queued.raise_for_status().json()["data"]["id"]
    result = wait(lambda: client.get(f"/api/trip/tasks/{task}").raise_for_status().json()["data"],
                  lambda row: row["status"] in {"succeeded", "needs_attention", "failed", "cancelled"})
    if result["status"] != "succeeded":
        raise RuntimeError("Expected a completed non-draft trip")
    identity = result["result"]["id"]
    stored = client.get(f"/api/history/{identity}").raise_for_status().json()["data"]
    if (stored["quality"].get("outcome") == "draft" or len(stored["plan"]["days"]) != 3
            or not all(day["attractions"] for day in stored["plan"]["days"])):
        raise ValueError("Synthetic trip not persisted")
    return {"record_id": identity, "user_id": owner, "version": stored["version"], "start": str(start)}


def publish(submitter, reviewer):
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jV1kAAAAASUVORK5CYII=")
    uploaded = submitter.post("/api/knowledge/submissions", data={"city": "北京", "title": "联合恢复验证"},
                              files={"file": ("review.png", png, "image/png")}).raise_for_status().json()["data"]
    path = "/api/knowledge/admin/submissions/" + str(uploaded["id"])
    if uploaded["status"] != "pending":
        raise ValueError("Expected pending document")
    if reviewer.get(path + "/original").raise_for_status().content != png:
        raise ValueError("Original upload changed")
    reviewer.post(path + "/approve", json={"source_tier": "reviewed", "note": "隔离合成资料"}).raise_for_status()

    def preview():
        state = reviewer.get(path + "/preview").raise_for_status().json()["data"]
        if state["status"] in {"failed", "rejected"}:
            raise RuntimeError("Synthetic publication stopped")
        return state

    parsed = wait(preview, lambda row: row["status"] == "awaiting_review")
    edited = reviewer.put(path + "/extraction", json={"version": parsed["version"],
                          "pages": ["## 联合恢复验证\n- 出发前请核对景区官方公告。"]}).raise_for_status().json()["data"]
    reviewer.post(path + "/publish", json={"version": edited["version"]}).raise_for_status()
    published = wait(preview, lambda row: row["status"] == "published")
    return {"document_id": uploaded["id"], "version": published["version"],
            "upload_sha256": hashlib.sha256(png).hexdigest()}


def main():
    if (os.getenv("APP_ENV") != "validation" or os.getenv("VALIDATION_JOINT_PG") != "yes"
            or not re.fullmatch("synthetic-trip-joint-[a-f0-9]{12}", os.getenv("DATASET_ID", ""))):
        raise RuntimeError("Expected isolated synthetic validation")
    reviewer, reviewer_id = register()
    if reviewer.get("/api/knowledge/admin/submissions").status_code != 403:
        raise RuntimeError("Expected ordinary reviewer before fixture enrollment")
    print(json.dumps({"reviewer": reviewer_id}), flush=True)
    if input() != "enrolled":
        raise RuntimeError("No isolated reviewer enrollment")
    owner, uid = register()
    other, other_id = register()
    retained = trip(owner, uid, 3)
    second = trip(other, other_id, 9)
    dead = trip(owner, uid, 15)
    if other.get("/api/history/" + str(retained["record_id"])).status_code not in {403, 404}:
        raise RuntimeError("Wrong owner could read retained trip")
    print(json.dumps({"before_delete": [retained, second, dead]}), flush=True)
    if input() != "indexed":
        raise RuntimeError("Delete requires observed source index")
    owner.delete("/api/history/" + str(dead["record_id"])).raise_for_status()
    print(json.dumps({"document": publish(owner, reviewer)}), flush=True)


if __name__ == "__main__":
    main()
