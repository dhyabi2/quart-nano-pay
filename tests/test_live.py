import asyncio
import os

import pytest

from quart_nano_pay import PaymentRefused, Verifier, new_order_id

pytestmark = pytest.mark.skipif(not os.environ.get("NANO_LIVE_RPC"), reason="NANO_LIVE_RPC not set")

BLOCK = "DA6472068CBF8FB6D2621EF5E87B3B97C07AB844870415F381D17CF15B133CED"
PAY_TO = "nano_1natrium1o3z5519ifou7xii8crpxpk8y65qmkih8e8bpsjri651oza8imdd"
AMOUNT = 420000000000000000000000000


def test_real_send_block_reaches_the_binding_check():
    v = Verifier(os.environ["NANO_LIVE_RPC"], max_age=0, timeout=15)
    with pytest.raises(PaymentRefused, match="representative"):
        asyncio.run(v.check(new_order_id(), BLOCK, PAY_TO, AMOUNT))
    with pytest.raises(PaymentRefused, match="exact price"):
        asyncio.run(v.check(new_order_id(), BLOCK, PAY_TO, AMOUNT + 1))
