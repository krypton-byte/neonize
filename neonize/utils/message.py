from ..proto import Neonize_pb2 as neonize_proto
from ..proto.waE2E.WAWebProtobufsE2E_pb2 import (
    DocumentMessage,
    ExtendedTextMessage,
    ImageMessage,
    Message,
    PollUpdateMessage,
    VideoMessage,
)
from ..types import MediaMessageType, MessageWithContextInfo, TextMessageType

_WRAPPER_FIELDS = (
    "deviceSentMessage",
    "botInvokeMessage",
    "ephemeralMessage",
    "viewOnceMessage",
    "viewOnceMessageV2",
    "viewOnceMessageV2Extension",
    "spoilerMessage",
    "botForwardedMessage",
    "groupMentionedMessage",
    "audioStickerMessage",
    "documentWithCaptionMessage",
    "editedMessage",
    "lottieStickerMessage",
    "groupStatusMessage",
    "groupStatusMessageV2",
)


def unwrap_message(message: Message) -> Message:
    """Unwrap nested FutureProof/ViewOnce/Ephemeral wrapper messages into the inner Message."""
    current = message
    for _ in range(16):
        unwrapped = None
        for field_name in _WRAPPER_FIELDS:
            if current.HasField(field_name):
                wrapper = getattr(current, field_name)
                if wrapper.HasField("message"):
                    unwrapped = wrapper.message
                    break
        if unwrapped is None:
            break
        current = unwrapped
    return current


def get_message_type(message: Message) -> MediaMessageType | TextMessageType:
    """
    Determines the type of message.

    :param message: The message object.
    :type message: Message
    :raises IndexError: If the message type cannot be determined.
    :return: The type of the message.
    :rtype: MediaMessageType | TextMessageType
    """
    message = unwrap_message(message)
    fallback = None
    for field_name, v in message.ListFields():
        if field_name.name.endswith(("Message", "MessageV2", "MessageV3")):
            # e.g. senderKeyDistributionMessage has no contextInfo and can
            # come before the field that carries the actual content
            if not hasattr(v, "contextInfo"):
                fallback = v
                continue
            return v
        elif field_name.name == "conversation":
            return v
    if fallback:
        return fallback
    raise IndexError()


def extract_text(message: Message) -> str:
    """Extract the human-readable text from a message of any type.

    This is a convenience helper that inspects the message oneof fields and
    returns the relevant text payload.  It covers plain conversation, extended
    text (with mentions / links), and the caption fields of image, video, and
    document messages.

    .. code-block:: python

       from neonize.utils import extract_text

       @client.event(MessageEv)
       def on_message(client: NewClient, msg: MessageEv):
           text = extract_text(msg.Message)
           if text == "ping":
               client.reply_message("pong", msg)

    :param message: The ``Message`` protobuf to extract text from.
    :type message: Message
    :return: The extracted text, or an empty string if no text field is present.
    :rtype: str
    """
    message = unwrap_message(message)
    if message.imageMessage.ListFields():
        imageMessage: ImageMessage = message.imageMessage
        return imageMessage.caption
    elif message.extendedTextMessage.ListFields():
        extendedTextMessage: ExtendedTextMessage = message.extendedTextMessage
        return extendedTextMessage.text
    elif message.videoMessage.ListFields():
        videoMessage: VideoMessage = message.videoMessage
        return videoMessage.caption
    elif message.documentMessage.ListFields():
        documentMessage: DocumentMessage = message.documentMessage
        return documentMessage.caption
    elif message.conversation:
        return message.conversation
    return ""


def get_poll_update_message(message: neonize_proto.Message) -> PollUpdateMessage | None:
    """
    Extracts pollUpdateMessage from event Message
    :param message: The message object.
    :type message: neonize_proto.Message
    :return: The extracted poll update message.
    :rtype: PollUpdateMessage
    """
    msg = message.Message
    if msg.pollUpdateMessage.ListFields():
        pollUpdateMessage: PollUpdateMessage = msg.pollUpdateMessage
        return pollUpdateMessage


def message_has_contextinfo(message: Message) -> bool:
    for field_name, msg in message.ListFields():
        if field_name.name.endswith("Message"):
            break
    else:
        return False
    return type(msg) in MessageWithContextInfo.__constraints__
