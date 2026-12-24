from neonize.proto.waE2E.WAWebProtobufsE2E_pb2 import (
    DocumentMessage,
    FutureProofMessage,
    ImageMessage,
    Message,
    VideoMessage,
)
from neonize.utils.message import extract_text, get_message_type, unwrap_message


def test_unwrap_view_once_v2_image():
    inner = Message(imageMessage=ImageMessage(caption="secret photo", viewOnce=True))
    wrapped = Message(viewOnceMessageV2=FutureProofMessage(message=inner))

    unwrapped = unwrap_message(wrapped)
    assert unwrapped.HasField("imageMessage")
    assert isinstance(get_message_type(wrapped), ImageMessage)
    assert extract_text(wrapped) == "secret photo"


def test_unwrap_nested_ephemeral_and_view_once_extension():
    inner = Message(videoMessage=VideoMessage(caption="ephemeral vo video", viewOnce=True))
    vo = Message(viewOnceMessageV2Extension=FutureProofMessage(message=inner))
    wrapped = Message(ephemeralMessage=FutureProofMessage(message=vo))

    unwrapped = unwrap_message(wrapped)
    assert unwrapped.HasField("videoMessage")
    assert isinstance(get_message_type(wrapped), VideoMessage)
    assert extract_text(wrapped) == "ephemeral vo video"


def test_unwrap_document_with_caption():
    inner = Message(documentMessage=DocumentMessage(caption="doc cap", fileName="a.pdf"))
    wrapped = Message(documentWithCaptionMessage=FutureProofMessage(message=inner))

    assert isinstance(get_message_type(wrapped), DocumentMessage)
    assert extract_text(wrapped) == "doc cap"


def test_unwrap_additional_whatsmeow_wrappers():
    for wrapper_field in (
        "spoilerMessage",
        "botForwardedMessage",
        "groupMentionedMessage",
        "audioStickerMessage",
    ):
        inner = Message(imageMessage=ImageMessage(caption=f"via {wrapper_field}"))
        wrapped = Message(**{wrapper_field: FutureProofMessage(message=inner)})

        assert isinstance(get_message_type(wrapped), ImageMessage)
        assert extract_text(wrapped) == f"via {wrapper_field}"
