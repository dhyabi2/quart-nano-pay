import base64
import json
import time

import httpx
import pytest
from quart import Quart, g

from quart_nano_pay import (
    MemoryClaimStore, NanoPay, SQLiteClaimStore, Verifier, canonical_account, commitment, commitment_account,
    current_payment, decode_account, encode_account, encode_payment, new_order_id, raw_from_xno,
)

BURN = "nano_1111111111111111111111111111111111111111111111111111hifc8npp"
GENESIS = "nano_3t6k35gi95xu6tergt6p69ck76ogmitsa8mnijtpxm9fkcm736xtoncuohr3"
HASH_A = "A1B2C3D4E5F60718293A4B5C6D7E8F90A1B2C3D4E5F60718293A4B5C6D7E8F90"
HASH_B = "0F1E2D3C4B5A69788796A5B4C3D2E1F00F1E2D3C4B5A69788796A5B4C3D2E1F0"
PAY_TO = encode_account(bytes([0x22]) * 32)
PAYER = encode_account(bytes([0x11]) * 32)
PRICE = raw_from_xno("0.001")


def test_account_vectors():
    assert encode_account(bytes(32)) == BURN
    assert decode_account(GENESIS).hex().upper() == "E89208DD038FBB269987689621D52292AE9C35941A7484756ECCED92A65093BA"
    assert canonical_account("xrb_" + GENESIS[5:]) == GENESIS
    for bad in [GENESIS[:-1] + "4", "nano_4" + BURN[6:], "nano_" + "1" * 59, GENESIS.upper(), "", None]:
        assert decode_account(bad) is None


def test_amounts_and_commitment_vectors():
    assert raw_from_xno("0.001") == 10**27
    assert raw_from_xno("0.000000000000000000000000000001") == 1
    for bad in ["", ".", "0", "-1", "1e3", "NaN", "0.0000000000000000000000000000001"]:
        with pytest.raises(ValueError):
            raw_from_xno(bad)
    price = "50000000000000000000000000000"
    assert commitment("order-0001", BURN, price).hex() == "86e75a339b908cc926a478c1a0e5eb5dd6fc612c1d3251eb661faa78135c36cf"
    assert commitment_account("order-0001", BURN, price) == "nano_33q9dassq66es6mcay83n5kypqgpzjikr9bkc9ope9xch1borfphgehj4ozj"


class Node:
    def __init__(self):
        self.blocks = {}
        self.up = True
        self.keys = set()

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.keys.add(req.headers.get("x-api-key"))
        if not self.up:
            return httpx.Response(502, text="down")
        body = json.loads(req.content)
        block = self.blocks.get(body.get("hash"))
        if body.get("action") != "block_info" or block is None:
            return httpx.Response(200, json={"error": "Block not found"})
        return httpx.Response(200, json=block)

    def send(self, block_hash, order_id, **over):
        block = {
            "block_account": PAYER, "amount": str(PRICE), "confirmed": "true", "subtype": "send",
            "local_timestamp": str(int(time.time()) - 60),
            "contents": {"type": "state", "representative": commitment_account(order_id, PAY_TO, PRICE),
                         "link_as_account": PAY_TO},
        }
        contents = over.pop("contents", {})
        block.update(over)
        block["contents"].update(contents)
        self.blocks[block_hash] = block


@pytest.fixture(params=["memory", "sqlite"])
def env(request, tmp_path):
    node = Node()
    claims = MemoryClaimStore() if request.param == "memory" else SQLiteClaimStore(str(tmp_path / "claims.db"))
    app = Quart(__name__)
    pay = NanoPay(app, pay_to=PAY_TO, claims=claims, verifier=Verifier(
        "https://node.example/rpc", headers={"X-Api-Key": "k"}, transport=httpx.MockTransport(node.handler)))
    served = []

    @app.get("/report/<name>")
    @pay.charge("0.001")
    async def report(name):
        served.append(current_payment())
        return {"payer": g.nano_payment.payer, "name": name}

    @app.get("/free")
    async def free():
        return {"free": True}

    assert app.extensions["nano_pay"] is pay
    return app.test_client(), node, claims, served


async def pay_req(client, path, order_id, block_hash):
    return await client.get(path, headers={"X-PAYMENT": encode_payment(order_id, block_hash)})


async def test_unpaid_request_gets_nano_requirements(env):
    client, *_ = env
    resp = await client.get("/report/a")
    assert resp.status_code == 402
    req = (await resp.get_json())["accepts"][0]
    assert req == {
        "scheme": "exact", "network": "nano:mainnet", "maxAmountRequired": "1000000000000000000000000000",
        "resource": "/report/a", "description": "", "mimeType": "application/json", "payTo": PAY_TO,
        "asset": "XNO", "maxTimeoutSeconds": 60, "extra": {"binding": "xno-binding/v1/rep"},
    }
    assert (await client.get("/free")).status_code == 200


async def test_bound_exact_payment_serves_once_on_any_path(env):
    client, node, claims, served = env
    order = new_order_id()
    node.send(HASH_A, order)
    resp = await pay_req(client, "/report/a", order, HASH_A.lower())
    assert resp.status_code == 200 and await resp.get_json() == {"payer": PAYER, "name": "a"}
    assert resp.headers["X-PAYMENT-RESPONSE"] == HASH_A
    assert (await pay_req(client, "/report/a", order, HASH_A)).status_code == 402
    assert (await pay_req(client, "/report/b", order, HASH_A)).status_code == 402
    assert len(served) == 1 and claims.claimed(HASH_A) and node.keys == {"k"}


@pytest.mark.parametrize("over,presented", [
    ({"amount": str(PRICE + 1)}, "order"),
    ({"amount": str(PRICE - 1)}, "order"),
    ({"contents": {"link_as_account": PAYER}}, "order"),
    ({"contents": {"representative": PAYER}}, "order"),
    ({}, "other"),
    ({"confirmed": "false"}, "order"),
    ({"subtype": "receive"}, "order"),
    ({"local_timestamp": "1700000000"}, "order"),
])
async def test_refusals_consume_nothing(env, over, presented):
    client, node, claims, served = env
    order, other = new_order_id(), new_order_id()
    node.send(HASH_A, order, **over)
    assert (await pay_req(client, "/report/x", order if presented == "order" else other, HASH_A)).status_code == 402
    assert not claims.claimed(HASH_A) and not served
    node.send(HASH_A, order)
    assert (await pay_req(client, "/report/x", order, HASH_A)).status_code == 200


async def test_malformed_headers_are_refused(env):
    client, node, claims, _ = env
    order = new_order_id()
    node.send(HASH_A, order)
    bad = [encode_payment(order, HASH_B), encode_payment("short", HASH_A), encode_payment(order, "xyz"), "%%%",
           base64.b64encode(b'{"scheme":"exact","network":"base","payload":{}}').decode()]
    for header in bad:
        assert (await client.get("/report/x", headers={"X-PAYMENT": header})).status_code == 402, header
    assert not claims.claimed(HASH_A)


async def test_node_down_is_503_and_retry_succeeds(env):
    client, node, claims, _ = env
    order = new_order_id()
    node.send(HASH_A, order)
    node.up = False
    assert (await pay_req(client, "/report/x", order, HASH_A)).status_code == 503
    assert not claims.claimed(HASH_A)
    node.up = True
    assert (await pay_req(client, "/report/x", order, HASH_A)).status_code == 200


def test_sqlite_claims_survive_reopen_and_refuse_reuse(tmp_path):
    path = str(tmp_path / "c.db")
    a, b = new_order_id(), new_order_id()
    assert SQLiteClaimStore(path).claim(HASH_A.lower(), a)
    again = SQLiteClaimStore(path)
    assert again.claimed(HASH_A)
    assert not again.claim(HASH_A, b)
    assert not again.claim(HASH_B, a)
    assert again.claim(HASH_B, b)


def test_configuration_is_checked():
    v = Verifier("https://node.example/rpc")
    with pytest.raises(ValueError):
        NanoPay(pay_to=GENESIS[:-1] + "4", verifier=v, claims=MemoryClaimStore())
    with pytest.raises(ValueError):
        NanoPay(pay_to=GENESIS, verifier=v, claims=MemoryClaimStore()).charge("1e3")
    for url in ["http://node.example/rpc", "https://u:p@node.example/rpc", "ftp://node.example", "nohost"]:
        with pytest.raises(ValueError):
            Verifier(url)
    for url in ["http://127.0.0.1:7076", "http://localhost:7076", "http://192.168.1.5:7076", "http://[::1]:7076"]:
        Verifier(url)
