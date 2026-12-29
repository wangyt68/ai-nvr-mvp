"""审计链外部锚定 + 导出审批/水印/留痕 + 审计筛选。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tests.api.conftest import setup_admin


def test_anchor_create_verify_and_tamper_detection(client, env, monkeypatch, tmp_path):
    headers, _, _ = setup_admin(client)
    anchor_dir = tmp_path / "anchors"
    monkeypatch.setenv("NVR_AUDIT_ANCHOR_DIR", str(anchor_dir))
    monkeypatch.delenv("NVR_AUDIT_ANCHOR_URL", raising=False)

    before = client.get("/api/audit/anchors", headers=headers).json()["data"]
    assert before["anchor_count"] == 0 and before["chain_valid"] is True

    r = client.post("/api/audit/anchor", headers=headers, json={"note": "日报锚点"})
    assert r.status_code == 200, r.text
    rec = r.json()["data"]
    assert rec["anchor_id"].startswith("anc_") and rec["audit_count"] > 0
    assert len(rec["anchor_hash"]) == 64
    assert rec["external"] == {"configured": False, "ok": False, "detail": "not_configured"}
    assert (anchor_dir / "anchors.jsonl").exists()

    v = client.get("/api/audit/anchors", headers=headers).json()["data"]
    assert v["valid"] is True and v["chain_valid"] is True
    assert v["anchor_count"] == 1 and v["latest"]["ok"] is True
    assert v["latest"]["anchor_id"] == rec["anchor_id"]
    assert v["items"][0]["note"] == "日报锚点"

    # 锚定自身也进入审计
    logs = client.get("/api/audit-logs?action=audit.anchor", headers=headers).json()["data"]
    assert logs["total"] == 1
    assert logs["items"][0]["params"]["anchor_hash"] == rec["anchor_hash"]

    # 篡改锚点文件中的链尾哈希 → 锚点校验失败，但原始哈希链本身仍有效
    p = anchor_dir / "anchors.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["last_hash"] = "0" * 64
    lines[0] = json.dumps(tampered, ensure_ascii=False)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    v2 = client.get("/api/audit/anchors", headers=headers).json()["data"]
    assert v2["valid"] is False and v2["chain_valid"] is True
    assert v2["latest"]["hash_ok"] is False and v2["latest"]["chain_match"] is False


def test_anchor_external_push_failure_does_not_block_local(client, env, monkeypatch, tmp_path):
    headers, _, _ = setup_admin(client)
    monkeypatch.setenv("NVR_AUDIT_ANCHOR_DIR", str(tmp_path / "anchors2"))
    monkeypatch.setenv("NVR_AUDIT_ANCHOR_URL", "http://127.0.0.1:9/anchor")
    r = client.post("/api/audit/anchor", headers=headers, json={})
    assert r.status_code == 200, r.text
    rec = r.json()["data"]
    assert rec["external"]["configured"] is True and rec["external"]["ok"] is False
    assert rec["anchor_id"] and rec["audit_count"] > 0


def test_audit_export_requires_confirm_and_watermarks(client, env, monkeypatch, tmp_path):
    headers, _, _ = setup_admin(client)
    monkeypatch.setenv("NVR_AUDIT_ANCHOR_DIR", str(tmp_path / "anchors3"))
    client.post("/api/audit/anchor", headers=headers, json={"note": "export-test"})

    bad = client.post("/api/audit/export", headers=headers,
                      json={"confirm_text": "随便", "reason": "合规检查"})
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_PARAM"

    r = client.post("/api/audit/export", headers=headers,
                    json={"confirm_text": "导出", "reason": "合规检查", "risk_level": "low"})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["rows"] > 0 and data["truncated"] is False
    assert data["filename"].startswith("ai-nvr-audit-") and data["filename"].endswith(".csv")
    assert data["anchor_id"].startswith("anc_")
    csv_text = data["csv"]
    assert csv_text.startswith("\ufeff")
    header = csv_text.lstrip("\ufeff").splitlines()[0]
    for col in ("导出人", "导出时间", "锚点ID", "哈希链节点"):
        assert col in header
    assert data["sha256"] == hashlib.sha256(csv_text.encode("utf-8")).hexdigest()
    assert data["anchor_id"] in csv_text
    # 仅导出 low 风险行
    body_rows = csv_text.lstrip("\ufeff").splitlines()[1:]
    assert body_rows and all("low" in line for line in body_rows)

    # 导出动作本身进入审计（含 sha256 与原因）
    logs = client.get("/api/audit-logs?action=audit.export", headers=headers).json()["data"]
    assert logs["total"] == 1
    params = logs["items"][0]["params"]
    assert params["sha256"] == data["sha256"] and params["reason"] == "合规检查"
    assert params["rows"] == data["rows"]
    assert params["latest_anchor"] == data["anchor_id"]

    # 筛选参数生效：risk_level / result
    high = client.get("/api/audit-logs?risk_level=high", headers=headers).json()["data"]
    low = client.get("/api/audit-logs?risk_level=low", headers=headers).json()["data"]
    assert low["total"] > 0 and all(it["risk_level"] == "low" for it in low["items"])
    assert all(it["risk_level"] == "high" for it in high["items"])
    okrows = client.get("/api/audit-logs?result=success", headers=headers).json()["data"]
    assert okrows["total"] > 0
    assert all(it["result"] == "success" for it in okrows["items"])


def test_anchor_endpoints_require_admin(client, env, monkeypatch, tmp_path):
    from tests.api.conftest import auth_headers, create_user_with_grants, login

    headers, _, _ = setup_admin(client)
    monkeypatch.setenv("NVR_AUDIT_ANCHOR_DIR", str(tmp_path / "anchors4"))
    create_user_with_grants(env, username="op_anchor", role="operator", grants={})
    tok = login(client, username="op_anchor", password="User@1234")
    oh = auth_headers(tok["access_token"])
    assert client.post("/api/audit/anchor", headers=oh, json={}).status_code == 403
    assert client.get("/api/audit/anchors", headers=oh).status_code == 403
