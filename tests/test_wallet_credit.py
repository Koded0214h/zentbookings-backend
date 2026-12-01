"""Manual admin allocation to an agent wallet."""

from __future__ import annotations


async def test_admin_can_credit_an_active_agent_only(client, admin_auth, agent_auth):
    url = f"/api/admin/wallets/{agent_auth['id']}/credit"
    body = {"amount": 500000, "note": "Milestone release"}

    assert (await client.post(url, json=body, headers=agent_auth["headers"])).status_code == 403
    for bad in ({**body, "amount": 0}, {**body, "amount": 10_000_001}, {**body, "note": ""}):
        assert (await client.post(url, json=bad, headers=admin_auth)).status_code == 422

    res = await client.post(url, json=body, headers=admin_auth)
    assert res.status_code == 200, res.text
    assert res.json()["balance"] == 500000
    wallet = (await client.get("/api/staff/wallet", headers=agent_auth["headers"])).json()
    assert wallet["transactions"][0]["note"] == "Admin allocation: Milestone release"
    audit = (await client.get("/api/admin/audit", headers=admin_auth)).text
    assert "wallet.credit" in audit

    await client.patch(
        f"/api/admin/users/{agent_auth['id']}/status",
        json={"isActive": False},
        headers=admin_auth,
    )
    assert (await client.post(url, json=body, headers=admin_auth)).status_code == 409
