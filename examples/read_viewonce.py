import asyncio
import logging
import os
import signal
import sys

from neonize.aioze.client import NewAClient
from neonize.aioze.events import ConnectedEv, MessageEv, UndecryptableMessageEv, event
from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import Message as WAMessage
from neonize.utils import Jid2String, extract_text, log, unwrap_message

sys.path.insert(0, os.getcwd())

log.setLevel(logging.DEBUG)
client = NewAClient("db.sqlite3")


def is_view_once_message(msg: WAMessage) -> bool:
    """Return True if a raw or quoted message is wrapped as View Once or has viewOnce=True."""
    if any(
        msg.HasField(f)
        for f in ("viewOnceMessage", "viewOnceMessageV2", "viewOnceMessageV2Extension")
    ):
        return True
    inner = unwrap_message(msg)
    return bool(
        (inner.HasField("imageMessage") and inner.imageMessage.viewOnce)
        or (inner.HasField("videoMessage") and inner.videoMessage.viewOnce)
        or (inner.HasField("audioMessage") and inner.audioMessage.viewOnce)
    )


async def resend_without_viewonce(
    cli: NewAClient, chat, source_msg: WAMessage, quoted_ev: MessageEv | None = None
) -> None:
    """Download a View Once media message and resend it as normal (non-view-once) media."""
    inner = unwrap_message(source_msg)
    data = await cli.download_any(source_msg)
    if not data:
        print("[rvo] downloaded bytes are empty", flush=True)
        return

    quoted = quoted_ev
    if inner.HasField("imageMessage"):
        await cli.send_image(
            chat,
            data,
            caption=inner.imageMessage.caption or None,
            quoted=quoted,
            viewonce=False,
        )
        print("[rvo] resent image without view-once", flush=True)
    elif inner.HasField("videoMessage"):
        await cli.send_video(
            chat,
            data,
            caption=inner.videoMessage.caption or None,
            quoted=quoted,
            viewonce=False,
        )
        print("[rvo] resent video without view-once", flush=True)
    elif inner.HasField("audioMessage"):
        await cli.send_audio(
            chat,
            data,
            ptt=bool(inner.audioMessage.PTT),
            quoted=quoted,
        )
        print(f"[rvo] resent audio (ptt={bool(inner.audioMessage.PTT)})", flush=True)
    elif inner.HasField("documentMessage"):
        doc = inner.documentMessage
        await cli.send_document(
            chat,
            data,
            filename=doc.fileName or None,
            caption=doc.caption or None,
            quoted=quoted,
        )
        print("[rvo] resent document", flush=True)
    else:
        print("[rvo] unsupported media type inside view-once message", flush=True)


@client.event(ConnectedEv)
async def on_connected(_client: NewAClient, _event: ConnectedEv) -> None:
    print("Connected — waiting for View Once messages or .rvo replies...", flush=True)


@client.event(UndecryptableMessageEv)
async def on_undecryptable(_client: NewAClient, ev: UndecryptableMessageEv) -> None:
    info = ev.Info
    src = info.MessageSource
    print(
        f"[trace][Undecryptable] id={info.ID} chat={Jid2String(src.Chat)} "
        f"sender={Jid2String(src.Sender)} is_unavailable={ev.IsUnavailable} "
        f"fail_mode={ev.DecryptFailMode}",
        flush=True,
    )


@client.event(MessageEv)
async def on_message(cli: NewAClient, ev: MessageEv) -> None:
    chat = ev.Info.MessageSource.Chat
    text = extract_text(ev.Message).strip().lower()
    raw_fields = [f.name for f, _ in ev.Raw.ListFields()] if ev.HasField("Raw") else []
    msg_fields = [f.name for f, _ in ev.Message.ListFields()]
    print(
        f"[trace][Message] id={ev.Info.ID} chat={Jid2String(chat)} "
        f"vo={ev.IsViewOnce} vo2={ev.IsViewOnceV2} vo2ext={ev.IsViewOnceV2Extension} "
        f"raw={raw_fields} msg={msg_fields}",
        flush=True,
    )

    # Case 1: User replies to a View Once message with ".rvo" or "!rvo"
    if text in (".rvo", "!rvo"):
        ctx = ev.Message.extendedTextMessage.contextInfo
        if not ctx.HasField("quotedMessage"):
            return
        quoted = ctx.quotedMessage
        quoted_fields = [f.name for f, _ in quoted.ListFields()]
        unwrapped_fields = [f.name for f, _ in unwrap_message(quoted).ListFields()]
        print(
            f"[trace][rvo] quoted={quoted_fields} unwrapped={unwrapped_fields}",
            flush=True,
        )
        if not is_view_once_message(quoted):
            await cli.reply_message("Reply ke pesan View Once untuk memakai .rvo", ev)
            return
        try:
            await resend_without_viewonce(cli, chat, quoted, quoted_ev=ev)
        except Exception as exc:
            print(f"[rvo] failed to download/resend quoted view-once: {exc}", flush=True)
            await cli.reply_message(f"Gagal mengunduh media view-once: {exc}", ev)
        return

    # Case 2: Incoming View Once message directly (auto-resend without view-once)
    if ev.Info.MessageSource.IsFromMe:
        return
    if ev.IsViewOnce or ev.IsViewOnceV2 or ev.IsViewOnceV2Extension or is_view_once_message(ev.Raw):
        try:
            target = ev.Raw if ev.HasField("Raw") else ev.Message
            await resend_without_viewonce(cli, chat, target, quoted_ev=ev)
        except Exception as exc:
            print(f"[rvo] failed to download/resend direct view-once: {exc}", flush=True)


async def main() -> None:
    loop = asyncio.get_running_loop()
    for signame in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, signame)
        try:
            loop.add_signal_handler(sig, event.set)
        except NotImplementedError:
            signal.signal(sig, lambda *_: event.set())

    await client.connect()
    await event.wait()
    await client.stop()


if __name__ == "__main__":
    asyncio.run(main())
