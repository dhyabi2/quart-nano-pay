# quart-nano-pay

A [Quart](https://quart.palletsprojects.com) extension that charges routes in **Nano (XNO)**. Payments go straight to your own account, and **your own node** checks them. There is no processor and no key on the server, and each payment is accepted once.

A request without payment gets a **402** with x402-style requirements: `network: "nano:mainnet"`, `scheme: "exact"`, `payTo`, and `maxAmountRequired` in raw (1 XNO = 10^30 raw).

```python
from quart import Quart, g
from quart_nano_pay import NanoPay, SQLiteClaimStore, Verifier

app = Quart(__name__)
pay = NanoPay(
    app,
    pay_to="nano_1yourshop...",
    verifier=Verifier("http://127.0.0.1:7076"),     # https, or http to loopback/private
    claims=SQLiteClaimStore("nano-claims.db"),
)

@app.get("/report")
@pay.charge("0.001")                                # XNO, or a callable returning one
async def report():
    return {"paid_by": g.nano_payment.payer}        # block_hash, payer, amount_raw, order_id
```

```
pip install git+https://github.com/dhyabi2/quart-nano-pay
```

## Paying

1. Make a random order id: `new_order_id()`.
2. Send **exactly** `maxAmountRequired` raw to `payTo`. On that send block, set the representative to `commitment_account(order_id, payTo, maxAmountRequired)`.
3. Once the block is confirmed, repeat the request with `X-PAYMENT: encode_payment(order_id, block_hash)`.

Only the hash of the order id is on the ledger, so someone who sees the block cannot present it first. The binding (`xno-binding/v1/rep`) and its test vectors are shared with [aiohttp-nano-pay](https://github.com/dhyabi2/aiohttp-nano-pay), [starlette-nano-pay](https://github.com/dhyabi2/starlette-nano-pay), [echo-nano-pay](https://github.com/dhyabi2/echo-nano-pay), [fiber-nano-pay](https://github.com/dhyabi2/fiber-nano-pay) and [hono-nano-pay](https://github.com/dhyabi2/hono-nano-pay).

The extension calls only `block_info` and checks that the block is:

- a confirmed `send` state block;
- to `pay_to`;
- for exactly the price;
- carrying the commitment for that order id;
- seen within `Verifier(max_age=900)` seconds.

The block and order id are then claimed before your view runs. The response carries `X-PAYMENT-RESPONSE: <block hash>`.

| Outcome | Status |
|---|---|
| No payment, or a refused payment | 402 with the requirements and the reason |
| Payment already used | 402 |
| Node unreachable | 503. Nothing is consumed, so retry with the same payment |

`Verifier(url, headers={...})` adds headers, such as an API key, to node requests.

## Claim stores

- `SQLiteClaimStore(path)`: UNIQUE constraints make a claim atomic across the worker processes of one host, and claims survive restarts. Calls run in a thread.
- `MemoryClaimStore()`: for tests.
- For several hosts, implement `claim(block_hash, order_id) -> bool` and `claimed(block_hash) -> bool` on a shared atomic store.

## Limits

- The payment is consumed before your view runs. If the view fails, the payer has paid.
- Paying changes the sender's representative until its next block, so pay from a dedicated spending account.
- Refunds are manual.

## Tests

Tested with Quart 0.23 on Python 3.14.

```
pip install -e ".[test]"
pytest
NANO_LIVE_RPC=https://your-node pytest tests/test_live.py
```

The tests use Quart's test client and cover:

- address and commitment vectors;
- the 402 body;
- single use across routes, with both claim stores;
- every refusal, with nothing consumed;
- node failure;
- SQLite persistence;
- configuration checks.

The live test checks a real mainnet send block.

## License

MIT
