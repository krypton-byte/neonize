import asyncio
import logging
import os
import signal
import sys

from neonize.aioze.client import NewAClient
from neonize.aioze.events import (
    CallOfferEv,
    CallOfferNoticeEv,
    CallRejectEv,
    ConnectedEv,
    event,
)
from neonize.utils import Jid2String, log

sys.path.insert(0, os.getcwd())

log.setLevel(logging.INFO)
client = NewAClient("db.sqlite3")


@client.event(ConnectedEv)
async def on_connected(_client: NewAClient, _event: ConnectedEv) -> None:
    print("Connected — waiting for incoming calls...", flush=True)


@client.event(CallOfferEv)
async def on_call_offer(client: NewAClient, ev: CallOfferEv) -> None:
    meta = ev.basicCallMeta
    creator = meta.callCreator
    call_id = meta.callID
    print(
        f"[CallOffer] creator={Jid2String(creator)} "
        f"alt={Jid2String(meta.callCreatorAlt)} call_id={call_id}",
        flush=True,
    )
    try:
        # Must pass meta.callCreator exactly as delivered (PN or @lid).
        await client.reject_call(creator, call_id)
        print(f"[CallOffer] rejected call_id={call_id}", flush=True)
    except Exception as exc:
        print(f"[CallOffer] failed to reject call_id={call_id}: {exc}", flush=True)


@client.event(CallOfferNoticeEv)
async def on_call_offer_notice(_client: NewAClient, ev: CallOfferNoticeEv) -> None:
    meta = ev.basicCallMeta
    print(
        f"[CallOfferNotice] creator={Jid2String(meta.callCreator)} "
        f"call_id={meta.callID} media={ev.media} type={ev.type}",
        flush=True,
    )


@client.event(CallRejectEv)
async def on_call_reject(_client: NewAClient, ev: CallRejectEv) -> None:
    meta = ev.CallMeta
    print(
        f"[CallReject] creator={Jid2String(meta.callCreator)} call_id={meta.callID}",
        flush=True,
    )


async def main() -> None:
    loop = asyncio.get_running_loop()
    for signame in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(signame_val := getattr(signal, signame), event.set)
        except NotImplementedError:
            signal.signal(signame_val, lambda *_: event.set())

    await client.connect()
    await event.wait()
    await client.stop()


if __name__ == "__main__":
    asyncio.run(main())
