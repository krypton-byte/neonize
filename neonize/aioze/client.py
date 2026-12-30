from __future__ import annotations

import asyncio
import base64
import ctypes
import logging
import re
import struct
import time
import traceback
import weakref
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from io import BytesIO
from os import urandom
from typing import (
    Any,
    ParamSpec,
    TypeVar,
    overload,
)
from uuid import uuid4

import magic
from google.protobuf.internal.containers import RepeatedCompositeFieldContainer
from linkpreview import link_preview as fallback_link_preview
from linkpreview.exceptions import MaximumContentSizeError
from PIL import Image, ImageFilter
from requests.exceptions import HTTPError

from .._binder import (
    LOG_CALLBACK,
    ProxySettings,
    func_callback_bytes,
    func_string,
    gocode,
    persistent_callback,
)
from ..builder import build_edit, build_revoke
from ..exc import (
    BuildEditError,
    BuildPollVoteCreationError,
    BuildPollVoteError,
    BuildUnavailableMessageRequestError,
    ContactStoreError,
    ConvertStickerError,
    CreateGroupError,
    CreateNewsletterError,
    DecryptCommentError,
    DecryptPollVoteError,
    DecryptReactionError,
    DeleteMediaError,
    DownloadError,
    EncryptCommentError,
    EncryptPollVoteError,
    EncryptReactionError,
    FetchStickerPackError,
    FollowNewsletterError,
    GetBlocklistError,
    GetBotListV2Error,
    GetBotProfilesError,
    GetBusinessProfileError,
    GetChatSettingsError,
    GetContactQrLinkError,
    GetGroupInfoError,
    GetGroupInviteLinkError,
    GetGroupRequestParticipantsError,
    GetJIDFromStoreError,
    GetJoinedGroupsError,
    GetLinkedGroupParticipantsError,
    GetNewsletterInfoError,
    GetNewsletterInfoWithInviteError,
    GetNewsletterMessagesError,
    GetNewsletterMessageUpdateError,
    GetOrderDetailsError,
    GetProfilePictureError,
    GetStatusPrivacyError,
    GetSubGroupsError,
    GetSubscribedNewslettersError,
    GetUserDevicesError,
    GetUserInfoError,
    InviteLinkError,
    IsOnWhatsAppError,
    JoinGroupWithInviteError,
    LinkGroupError,
    LogoutError,
    MarkNotDirtyError,
    MarkReadError,
    NeonizeError,
    NewsletterMarkViewedError,
    NewsletterSendReactionError,
    NewsletterSubscribeLiveUpdatesError,
    NewsletterToggleMuteError,
    PairPhoneError,
    PutArchivedError,
    PutMutedUntilError,
    PutPinnedError,
    ResolveContactQRLinkError,
    SendAppStateError,
    SendMediaRetryReceiptError,
    SendMessageError,
    SendPresenceError,
    SetDefaultDisappearingTimerError,
    SetDisappearingTimerError,
    SetGroupAnnounceError,
    SetGroupJoinApprovalModeError,
    SetGroupLockedError,
    SetGroupMemberAddModeError,
    SetGroupPhotoError,
    SetGroupTopicError,
    SetPassiveError,
    SetPrivacySettingError,
    SetProxyAddressError,
    SetStatusMessageError,
    StoreLIDPNMappingError,
    SubscribePresenceError,
    TryFetchPrivacySettingsError,
    UnfollowNewsletterError,
    UnlinkGroupError,
    UpdateBlocklistError,
    UpdateGroupParticipantsError,
    UpdateGroupRequestParticipantsError,
    UploadError,
)
from ..ext.interactive_message.base import CustomInteractiveMessage
from ..proto import Neonize_pb2 as neonize_proto
from ..proto.Neonize_pb2 import (
    JID,
    Blocklist,
    BotListInfo,
    BotProfileInfo,
    BuildMessageReturnFunction,
    Contact,
    ContactEntry,
    ContactEntryArray,
    ContactInfo,
    ContactsGetAllContactsReturnFunction,
    ContactsGetContactReturnFunction,
    ContactsPutPushNameReturnFunction,
    Device,
    DownloadReturnFunction,
    GetGroupInfoReturnFunction,
    GetGroupInviteLinkReturnFunction,
    GetJIDFromStoreReturnFunction,
    GetUserInfoReturnFunction,
    GetUserInfoSingleReturnFunction,
    GroupInfo,
    GroupLinkedParent,
    GroupLinkTarget,
    GroupParent,
    GroupParticipant,
    GroupParticipantRequest,
    IsOnWhatsAppResponse,
    IsOnWhatsAppReturnFunction,
    JIDArray,
    JoinGroupWithLinkReturnFunction,
    LocalChatSettings,
    MessageInfo,
    NewsletterMessage,
    NewsletterMetadata,
    OrderDetails,
    PrivacySettings,
    ProfilePictureInfo,
    ReqCreateGroup,
    ReturnFunctionWithError,
    SendMessageReturnFunction,
    SendRequestExtra,
    SendResponse,
    SetGroupPhotoReturnFunction,
    StatusPrivacy,
    StickerPack,
    UploadResponse,
    UploadReturnFunction,
)
from ..proto.waCommon.WACommon_pb2 import MessageKey
from ..proto.waCompanionReg.WAWebProtobufsCompanionReg_pb2 import DeviceProps
from ..proto.waConsumerApplication.WAConsumerApplication_pb2 import ConsumerApplication
from ..proto.waE2E.WAWebProtobufsE2E_pb2 import (
    AlbumMessage,
    AudioMessage,
    ContactMessage,
    ContextInfo,
    DocumentMessage,
    EncReactionMessage,
    ExtendedTextMessage,
    GroupMention,
    ImageMessage,
    Message,
    MessageAssociation,
    PollUpdateMessage,
    PollVoteMessage,
    ReactionMessage,
    StickerMessage,
    StickerPackMessage,
    VideoMessage,
)
from ..proto.waMsgApplication.WAMsgApplication_pb2 import MessageApplication
from ..types import MessageServerID, MessageWithContextInfo
from ..utils import add_exif, gen_vcard, get_message_type, validate_link
from ..utils.calc import (
    AspectRatioMethod,
    auto_sticker,
    get_sidecar_from_upload,
    original_sticker,
)
from ..utils.enum import (
    BlocklistAction,
    ChatPresence,
    ChatPresenceMedia,
    ClientName,
    ClientType,
    GroupMemberAddMode,
    LogLevel,
    MediaType,
    MediaTypeToMMS,
    ParticipantChange,
    ParticipantRequestChange,
    Presence,
    PrivacySetting,
    PrivacySettingType,
    ReceiptType,
    VoteType,
)
from ..utils.ffmpeg import AFFmpeg, is_ogg_opus, safe_duration_seconds
from ..utils.iofile import (
    get_bytes_from_name_or_url,
    get_bytes_from_name_or_url_async,
    prepare_zip_file_content,
)
from ..utils.jid import Jid2String, JIDToNonAD, build_jid, jid_is_lid
from ..utils.log import log
from ..utils.sticker import aio_add_exif_to_sticker, aio_convert_to_sticker, aio_convert_to_webp
from . import events as _events_module
from .events import Event, EventsManager
from .preview.compose import link_preview

_log_ = logging.getLogger(__name__)

SyncFunctionParams = ParamSpec("SyncFunctionParams")
ReturnType = TypeVar("ReturnType")


_FAST_FFI_FUNCS = frozenset(
    {
        "IsConnected",
        "IsLoggedIn",
        "GenerateMessageID",
        "GetMe",
        "BuildEdit",
        "BuildReaction",
        "BuildRevoke",
        "BuildUnavailableMessageRequest",
        "StoreLIDPNMapping",
        "SetForceActiveDeliveryReceipts",
    }
)
_YOUTUBE_URL_RE = re.compile(
    r"(?:https?:)?//(?:www\.)?(?:youtube\.com/(?:[^/\n\s]+"
    r"/\S+/|(?:v|e(?:mbed)?)/|\S*?[?&]v=)|youtu\.be/)([a-zA-Z0-9_-]{11})",
    re.IGNORECASE,
)
_HTTP_LINK_RE = re.compile(r"https?://\S+")
_MENTION_RE = re.compile(r"@([0-9]{5,16}|0)")
_GROUP_MENTION_RE = re.compile(r"@([0-9-]{11,26}|0)@g\.us")


class GoCode:
    @staticmethod
    def execute_sync_function(
        func: Callable[SyncFunctionParams, ReturnType],
    ) -> Callable[SyncFunctionParams, Awaitable[ReturnType]]:
        """Wraps a synchronous FFI function so every call runs in a worker thread.

        The wrapped function is executed via :func:`asyncio.to_thread`, keeping
        the event loop responsive while the blocking foreign call completes.

        :param func: Synchronous function to adapt.
        :type func: Callable[..., ReturnType]
        :return: An async wrapper with the same signature returning the same result type.
        :rtype: Callable[..., Awaitable[ReturnType]]
        """

        def call(
            *args: SyncFunctionParams.args, **kwargs: SyncFunctionParams.kwargs
        ) -> Awaitable[ReturnType]:
            return asyncio.to_thread(func, *args, **kwargs)

        return call

    def __getattr__(self, name: str, /) -> Any:
        """Resolves and caches unknown attributes into async FFI calls.

        Fast in-memory FFI functions execute directly without thread-pool
        dispatch overhead; blocking/network FFI calls are offloaded via
        ``asyncio.to_thread``.

        :param name: Name of the underlying goneonize FFI function.
        :type name: str
        :return: An async callable forwarding its arguments to the FFI function.
        :rtype: Callable[..., Awaitable[Any]]
        """
        func = getattr(gocode, name, None)
        if func is None:

            def call(*args, **kwargs):
                return asyncio.to_thread(getattr(gocode, name), *args, **kwargs)

            return call

        if name in _FAST_FFI_FUNCS:

            async def fast_call(*args, **kwargs):
                return func(*args, **kwargs)

            setattr(self, name, fast_call)
            return fast_call

        def cached_call(*args, **kwargs):
            return asyncio.to_thread(func, *args, **kwargs)

        setattr(self, name, cached_call)
        return cached_call


async_gocode = GoCode()


class ContactStore:
    def __init__(self, uuid: bytes) -> None:
        """Initializes the contact store bound to a specific client session.

        :param uuid: Unique identifier of the client session that owns this store.
        :type uuid: bytes
        """
        self.uuid = uuid
        self.__client = async_gocode

    async def put_pushname(self, user: JID, pushname: str) -> ContactsPutPushNameReturnFunction:
        """
        Updates the pushname of a specific user.

        :param user: The JID (Jabber ID) of the user whose pushname needs to be updated.
        :type user: JID
        :param pushname: The new pushname for the user.
        :type pushname: str
        :raises ContactStoreError: If there is any error updating the pushname.
        :return: The updated contact model after the pushname has been updated.
        :rtype: ContactsPutPushNameReturnFunction
        """
        user_bytes = user.SerializeToString()
        protobytes = await self.__client.PutPushName(
            self.uuid, user_bytes, len(user_bytes), pushname.encode()
        )
        model = ContactsPutPushNameReturnFunction.FromString(protobytes)
        if model.Error:
            raise ContactStoreError(model.Error)
        return model

    async def put_contact_name(self, user: JID, fullname: str, firstname: str):
        """Update the locally-stored display name for a contact.

        This writes to the **local** contact store only; it does not notify the
        remote user.

        :param user: JID of the contact to rename.
        :type user: JID
        :param fullname: Full display name.
        :type fullname: str
        :param firstname: Short / first name.
        :type firstname: str
        :raises ContactStoreError: If the Go core reports an error.
        """
        user_bytes = user.SerializeToString()
        err = (
            await self.__client.PutContactName(
                self.uuid,
                user_bytes,
                len(user_bytes),
                fullname.encode(),
                firstname.encode(),
            )
        ).decode()
        if err:
            raise ContactStoreError(err)

    async def put_all_contact_name(self, contact_entry: list[ContactEntry]):
        """
        This method serializes a list of ContactEntry objects and sends them to a
        remote service using the client's PutAllContactNames method. If the service
        returns an error, it raises a ContactStoreError with the error message.

        :param contact_entry: List of ContactEntry objects to be serialized and sent
        :type contact_entry: List[ContactEntry]
        :raises ContactStoreError: If the remote service returns an error message
        """
        entry = ContactEntryArray(ContactEntry=contact_entry).SerializeToString()
        err = (await self.__client.PutAllContactNames(self.uuid, entry, len(entry))).decode()
        if err:
            raise ContactStoreError(err)

    async def get_contact(self, user: JID) -> ContactInfo:
        """
        This method retrieves a user's contact information based on their JID (Jabber Identifier).

        :param user: The Jabber Identifier of the user whose contact information is to be retrieved.
        :type user: JID
        :raises ContactStoreError: If there is an error while retrieving the contact information.
        :return: The contact information of the user.
        :rtype: ContactInfo
        """
        jid = user.SerializeToString()
        protobytes = await self.__client.GetContact(self.uuid, jid, len(jid))
        model = ContactsGetContactReturnFunction.FromString(protobytes)
        if model.Error:
            raise ContactStoreError(model.Error)
        return model.ContactInfo

    async def get_all_contacts(self) -> RepeatedCompositeFieldContainer[Contact]:
        """
        This function retrieves all contacts from the client. It deserializes the response
        from the client, checks for any errors, and if there are no errors, returns the contacts.

        :raises ContactStoreError: If there is an error in the response from the client.
        :return: A list of all contacts.
        :rtype: RepeatedCompositeFieldContainer[Contact]
        """
        protobytes = await self.__client.GetAllContacts(self.uuid)
        model = ContactsGetAllContactsReturnFunction.FromString(protobytes)
        if model.Error:
            raise ContactStoreError(model.Error)
        return model.Contact


class ChatSettingsStore:
    def __init__(self, uuid: bytes) -> None:
        """
        Initialize the ChatSettingsStore with a unique identifier.

        :param uuid: Unique identifier for the chat settings store.
        :type uuid: bytes
        """
        self.uuid = uuid
        self.__client = async_gocode

    async def put_muted_until(self, user: JID, until: timedelta):
        """
        Mute a user until a specified time.

        :param user: The user to be muted.
        :type user: JID
        :param until: The duration until when the user will be muted.
        :type until: timedelta
        :raises PutMutedUntilError: If there is an error while muting the user.
        """
        user_buf = user.SerializeToString()
        return_ = await self.__client.PutMutedUntil(
            self.uuid, user_buf, len(user_buf), until.total_seconds()
        )
        if return_:
            raise PutMutedUntilError(return_.decode())

    async def put_pinned(self, user: JID, pinned: bool):
        """
        Pin or unpin a user.

        :param user: The user to be pinned or unpinned.
        :type user: JID
        :param pinned: True if the user should be pinned, False otherwise.
        :type pinned: bool
        :raises PutPinnedError: If there is an error while pinning the user.
        """
        user_buf = user.SerializeToString()
        return_ = await self.__client.PutPinned(self.uuid, user_buf, len(user_buf), pinned)
        if return_:
            raise PutPinnedError(return_.decode())

    async def put_archived(self, user: JID, archived: bool):
        """
        Archive or unarchive a user.

        :param user: The user to be archived or unarchived.
        :type user: JID
        :param archived: True if the user should be archived, False otherwise.
        :type archived: bool
        :raises PutArchivedError: If there is an error while archiving the user.
        """
        user_buf = user.SerializeToString()
        return_ = await self.__client.PutArchived(self.uuid, user_buf, len(user_buf), archived)
        if return_:
            raise PutArchivedError(return_.decode())

    async def get_chat_settings(self, user: JID) -> LocalChatSettings:
        """
        Retrieve the chat settings for a user.

        :param user: The user whose chat settings are to be retrieved.
        :type user: JID
        :raises GetChatSettingsError: If there is an error while retrieving the chat settings.
        :return: The chat settings for the specified user.
        :rtype: LocalChatSettings
        """
        user_buf = user.SerializeToString()
        protobytes = await self.__client.GetChatSettings(self.uuid, user_buf, len(user_buf))
        return_ = ReturnFunctionWithError.FromString(protobytes)
        if return_.Error:
            raise GetChatSettingsError(return_.Error)
        return return_.LocalChatSettings


def _ensure_jid(value: JID | str, server: str = "s.whatsapp.net") -> JID:
    """Coerce a phone-number string into a :class:`JID`.

    If *value* is already a ``JID`` instance it is returned unchanged.
    If it is a ``str`` of digits it is treated as a phone number and
    wrapped with :func:`build_jid`.  Strings containing ``@`` are
    assumed to be full JID strings.

    :param value: A JID object **or** a phone number string.
    :param server: WhatsApp server suffix, default ``s.whatsapp.net``.
    :return: A ``JID`` protobuf ready for the Go core.
    :rtype: JID
    """
    if isinstance(value, JID):
        return value
    if "@" in value:
        user, srv = value.rsplit("@", 1)
        return JID(User=user, Server=srv, Device=0, RawAgent=0, Integrator=0, IsEmpty=False)
    return build_jid(value, server)


class NewAClient:
    def __init__(
        self,
        name: str,
        jid: JID | None = None,
        props: DeviceProps | None = None,
        uuid: str | None = None,
        new_device: bool = False,
    ):
        """Initializes a new async client instance.

        :param name: The name or identifier for the new client, also used as the
            default database file name when *uuid* is not supplied.
        :type name: str
        :param jid: Optional JID to resume a specific existing session.
        :type jid: JID | None
        :param props: Optional device properties forwarded to the Go core.
        :type props: DeviceProps | None
        :param uuid: Optional unique identifier for the client session.
        :type uuid: str | None
        :param new_device: Pair a brand-new account (fresh QR) even if the
            database already stores other sessions.
        :type new_device: bool

        .. note::

           To handle QR codes, register a callback via
           ``client.event.qr(my_qr_handler)`` **before** calling
           ``await client.connect()``.
        """
        self.name = name
        self.device_props = props
        self.new_device = new_device
        self.jid = jid
        self.uuid = (
            jid.User if jid else (uuid or name)
        ).encode()  # ((jid.User if jid else None) or uuid or name).encode()
        self.__client = async_gocode
        self.event = Event(self)
        self.paircode = self.event.paircode
        self.qr = self.event.qr
        self.contact = ContactStore(self.uuid)
        self.chat_settings = ChatSettingsStore(self.uuid)
        self.connect_task = None
        self.connected = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.me = None
        self._stop_finalizer = weakref.finalize(self, NewAClient._release_ffi, self.uuid, gocode)
        _log_.debug("🔨 Creating a NewClient instance")

    @staticmethod
    def _release_ffi(uuid: bytes, gocode_ref):
        """Release Go-side resources when the Python client is GC'd.

        Called by weakref.finalize — must NOT reference ``self``.
        """
        try:
            gocode_ref.Stop(uuid)
        except Exception:
            pass  # Best-effort; the library may already be unloaded.

    def __onLoginStatus(self, uuid: int, status: int):
        pass

    def __onQr(self, uuid: int, qr_protoaddr: int):
        """
        This method triggers an event when a QR code is detected.

        :param qr_protoaddr: The address of the QR code in memory.
        :type qr_protoaddr: int
        """
        loop = _events_module.event_global_loop
        assert loop is not None, "Event loop not initialized. Call connect() first."
        asyncio.run_coroutine_threadsafe(
            self.event._qr(self, ctypes.string_at(qr_protoaddr)),
            loop,
        )

    def _parse_mention(self, text: str | None = None, are_lids: bool = False) -> list[str]:
        """
        This function parses a given text and returns a list of 'mentions' in the format of 'mention@s.whatsapp.net'.
        A 'mention' is defined as a sequence of numbers (5 to 16 digits long) that is prefixed by '@' in the text.

        :param text: The text to be parsed for mentions, defaults to None
        :type text: Optional[str], optional
        :param are_lids: whether the mentions are lids, defaults to False
        :type are_lids: bool, optional
        :return: A list of mentions in the format of 'mention@s.whatsapp.net'
        :rtype: list[str]
        """
        if not text or "@" not in text:
            return []
        server = "@s.whatsapp.net" if not are_lids else "@lid"
        return [jid.group(1) + server for jid in _MENTION_RE.finditer(text)]

    async def _parse_group_mention(self, text: str | None = None) -> list[GroupMention]:
        """
        This function parses a given text and returns a list of 'mentions' in the format of 'GroupMention(…'
        A 'mention' is defined as a sequence of numbers (11 to 26 digits long) (might also include an hypen) that is prefixed by '@' and suffixed byg.us in the text.

        :param text: The text to be parsed for mentions, defaults to None
        :type text: Optional[str], optional
        :return: A list of mentions in the format of 'GroupMention(groupJID="group_id@g.us", groupSubject="group_name")'
        :rtype: list[GroupMention]
        """
        if not text or "@g.us" not in text:
            return []

        gc_mentions = []
        for jid in _GROUP_MENTION_RE.finditer(text):
            try:
                group = await self.get_group_info(build_jid(jid.group(1), "g.us"))
            except GetGroupInfoError:
                continue
            except Exception:
                _log_.error(traceback.format_exc())
                continue
            gc_mentions.append(
                GroupMention(groupJID=Jid2String(group.JID), groupSubject=group.GroupName.Name)
            )

        return gc_mentions

    async def _generate_link_preview(self, text: str) -> ExtendedTextMessage | None:
        links = _HTTP_LINK_RE.findall(text)
        valid_links = list(filter(validate_link, links))
        if valid_links:
            preview = await link_preview(valid_links[0])
            if preview is False:
                return None
            if not preview:
                try:
                    preview = await asyncio.to_thread(fallback_link_preview, valid_links[0])
                except (HTTPError, MaximumContentSizeError):
                    _log_.debug(f"Getting link preview failed for link: {valid_links[0]}")
                    return None
            preview_type = (
                ExtendedTextMessage.PreviewType.VIDEO
                if _YOUTUBE_URL_RE.match(valid_links[0])
                else ExtendedTextMessage.PreviewType.NONE
            )
            msg = ExtendedTextMessage(
                title=str(preview.title),
                description=str(preview.description),
                matchedText=valid_links[0],
                previewType=preview_type,
            )
            if preview.absolute_image:
                thumbnail = await get_bytes_from_name_or_url_async(str(preview.absolute_image))
                mimetype = magic.from_buffer(thumbnail[:4096], mime=True)
                if "jpeg" in mimetype or "png" in mimetype:
                    image = await asyncio.to_thread(Image.open, BytesIO(thumbnail))
                    upload = await self.upload(thumbnail, MediaType.MediaLinkThumbnail)
                    msg.MergeFrom(
                        ExtendedTextMessage(
                            JPEGThumbnail=thumbnail,
                            thumbnailDirectPath=upload.DirectPath,
                            thumbnailSHA256=upload.FileSHA256,
                            thumbnailEncSHA256=upload.FileEncSHA256,
                            mediaKey=upload.MediaKey,
                            mediaKeyTimestamp=int(time.time()),
                            thumbnailWidth=image.size[0],
                            thumbnailHeight=image.size[1],
                        )
                    )
            return msg
        return None

    def _make_quoted_message(
        self, message: neonize_proto.Message, reply_privately: bool = False
    ) -> ContextInfo:
        if not isinstance((msg := get_message_type(message.Message)), str):
            try:
                msg.contextInfo.Clear()
            except Exception:
                _log_.warning("@_make_quoted_message; Couldn't clear the contextInfo of:")
                _log_.warning(msg)
        sender = message.Info.MessageSource.Sender
        if jid_is_lid(sender):
            senderalt = message.Info.MessageSource.SenderAlt
            sender = senderalt if senderalt.ListFields() and not senderalt.IsEmpty else sender
        return ContextInfo(
            stanzaID=message.Info.ID,
            participant=Jid2String(JIDToNonAD(sender)),
            quotedMessage=message.Message,
            remoteJID=(
                Jid2String(JIDToNonAD(message.Info.MessageSource.Chat)) if reply_privately else None
            ),
        )

    async def send_interactive_message(
        self,
        to: JID,
        interactive_message: CustomInteractiveMessage,
        link_preview: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Send a custom interactive message to the specified JID.

        :param to: The JID to send the message to.
        :type to: JID
        :param interactive_message: An instance of a class that implements the CustomInteractiveMessage protocol.
        :type interactive_message: CustomInteractiveMessage
        :param link_preview: Whether to send a link preview, defaults to False
        :type link_preview: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param mentions_are_lids: whether mentions contained in message or ghost_mentions are lids, defaults to False.
        :type mentions_are_lids: bool, optional
        :param add_msg_secret: Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :raises SendMessageError: If there was an error sending the message.
        :return: The response from the server.
        :rtype: SendResponse
        """
        msg = await interactive_message.prepare_asend(self)
        return await self.send_message(
            to,
            msg,
            link_preview=link_preview,
            ghost_mentions=ghost_mentions,
            mentions_are_lids=mentions_are_lids,
            add_msg_secret=add_msg_secret,
        )

    async def send_message(
        self,
        to: JID | str,
        message: Message | str,
        link_preview: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Send a message to the specified JID.

        :param to: The recipient.  A :class:`JID` **or** a phone-number
            string (e.g. ``"6281234567890"``) -- strings are
            auto-wrapped via :func:`build_jid`.
        :type to: JID | str
        :param message: The message to send.
        :type message: typing.Union[Message, str]
        :param link_preview: Whether to send a link preview, defaults to False
        :type link_preview: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param mentions_are_lids: whether mentions contained in message or ghost_mentions are lids, defaults to False.
        :type mentions_are_lids: bool, optional
        :param add_msg_secret: Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :raises SendMessageError: If there was an error sending the message.
        :return: The response from the server.
        :rtype: SendResponse
        """
        to = _ensure_jid(to)
        to_bytes = to.SerializeToString()
        if isinstance(message, str):
            mentioned_groups = await self._parse_group_mention(message)
            mentioned_jid = self._parse_mention((ghost_mentions or message), mentions_are_lids)
            partial_msg = ExtendedTextMessage(
                text=message,
                contextInfo=ContextInfo(mentionedJID=mentioned_jid, groupMentions=mentioned_groups),
            )
            if link_preview:
                preview = await self._generate_link_preview(message)
                if preview:
                    partial_msg.MergeFrom(preview)
            if partial_msg.previewType is None and not (mentioned_groups or mentioned_jid):
                msg = Message(conversation=message)
            else:
                msg = Message(extendedTextMessage=partial_msg)
        else:
            msg = message
        if add_msg_secret:
            # optionally patch message with messageSecret to allow reactions and replies to messages sent to community announcements
            # see:
            # https://github.com/tulir/whatsmeow/issues/509#issuecomment-1842732773
            msg.messageContextInfo.messageSecret = urandom(32)
        message_bytes = msg.SerializeToString()
        protobytes = await self.__client.SendMessage(
            self.uuid, to_bytes, len(to_bytes), message_bytes, len(message_bytes)
        )
        model = SendMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise SendMessageError(model.Error)
        model.SendResponse.MergeFrom(model.SendResponse.__class__(Message=msg))
        return model.SendResponse

    async def send_spr_group(
        self,
        group: JID | str,
        targets: Sequence[JID | str],
        target_message: str,
        decoy_message: str,
    ) -> SendResponse:
        """Send an experimental SPR group message with a decoy retry body.

        Selected group members receive ``target_message``. Other members may
        receive ``decoy_message`` if WhatsApp asks the sender to retry the
        message. This method never falls back to a normal group or DM send.
        """
        if isinstance(targets, (str, bytes)) or not 1 <= len(targets) <= 25:
            raise ValueError("SPR requires between 1 and 25 selected targets")
        if not isinstance(target_message, str) or not target_message.strip():
            raise ValueError("SPR target message must not be empty")
        if not isinstance(decoy_message, str) or not decoy_message.strip():
            raise ValueError("SPR decoy message must not be empty")
        if "\x00" in target_message or "\x00" in decoy_message:
            raise ValueError("SPR messages must not contain NUL characters")

        group_jid = _ensure_jid(group, server="g.us")
        target_jids = [JIDToNonAD(_ensure_jid(target)) for target in targets]
        group_bytes = group_jid.SerializeToString()
        targets_bytes = JIDArray(JIDS=target_jids).SerializeToString()
        protobytes = await self.__client.SendSPRMessage(
            self.uuid,
            group_bytes,
            len(group_bytes),
            targets_bytes,
            len(targets_bytes),
            target_message.encode(),
            decoy_message.encode(),
        )
        model = SendMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise SendMessageError(model.Error)
        sent_message = Message(conversation=target_message)
        model.SendResponse.MergeFrom(model.SendResponse.__class__(Message=sent_message))
        return model.SendResponse

    async def build_reply_message(
        self,
        message: str | MessageWithContextInfo,
        quoted: neonize_proto.Message,
        link_preview: bool = False,
        reply_privately: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
    ) -> Message:
        """Send a reply message to a specified JID.

        :param message: The message to be sent. Can be a string or a MessageWithContextInfo object.
        :type message: typing.Union[str, MessageWithContextInfo]
        :param quoted: The message to be quoted in the message being sent.
        :type quoted: neonize_proto.Message
        :param link_preview: If set to True, enables link previews in the message being sent. Defaults to False.
        :type link_preview: bool, optional
        :param reply_privately: If set to True, the message is sent as a private reply. Defaults to False.
        :type reply_privately: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param mentions_are_lids: whether mentions contained in message or ghost_mentions are lids, defaults to False.
        :type mentions_are_lids: bool, optional
        :return: Response of the send operation.
        :rtype: SendResponse
        """
        build_message = Message()
        if isinstance(message, str):
            partial_message = ExtendedTextMessage(
                text=message,
                contextInfo=ContextInfo(
                    mentionedJID=self._parse_mention(
                        (ghost_mentions or message), mentions_are_lids
                    ),
                    groupMentions=(await self._parse_group_mention(message)),
                ),
            )
            if link_preview:
                preview = await self._generate_link_preview(message)
                if preview is not None:
                    partial_message.MergeFrom(preview)
        else:
            partial_message = message
        field_name = (
            partial_message.__class__.__name__[0].lower() + partial_message.__class__.__name__[1:]
        )  # type: ignore
        partial_message.contextInfo.MergeFrom(self._make_quoted_message(quoted, reply_privately))
        getattr(build_message, field_name).MergeFrom(partial_message)
        return build_message

    async def reply_message(
        self,
        message: str | MessageWithContextInfo,
        quoted: neonize_proto.Message,
        to: JID | None = None,
        link_preview: bool = False,
        reply_privately: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Send a reply message to a specified JID.

        :param message: The message to be sent. Can be a string or a MessageWithContextInfo object.
        :type message: typing.Union[str, MessageWithContextInfo]
        :param quoted: The message to be quoted in the message being sent.
        :type quoted: neonize_proto.Message
        :param to: The recipient of the message. If not specified, the message is sent to the default recipient.
        :type to: Optional[JID], optional
        :param link_preview: If set to True, enables link previews in the message being sent. Defaults to False.
        :type link_preview: bool, optional
        :param reply_privately: If set to True, the message is sent as a private reply. Defaults to False.
        :type reply_privately: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param mentions_are_lids: whether mentions contained in message or ghost_mentions are lids, defaults to False.
        :type mentions_are_lids: bool, optional
        :param add_msg_secret: If set to True generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: Response of the send operation.
        :rtype: SendResponse
        """
        if to is None:
            if reply_privately:
                sender = quoted.Info.MessageSource.Sender
                if jid_is_lid(sender):
                    sender = quoted.Info.MessageSource.SenderAlt or sender
                to = JIDToNonAD(sender)
            else:
                to = quoted.Info.MessageSource.Chat
        return await self.send_message(
            to,
            await self.build_reply_message(
                message=message,
                quoted=quoted,
                link_preview=link_preview,
                reply_privately=reply_privately,
                ghost_mentions=ghost_mentions,
                mentions_are_lids=mentions_are_lids,
            ),
            link_preview,
            add_msg_secret=add_msg_secret,
        )

    async def edit_message(self, chat: JID, message_id: str, new_message: Message) -> SendResponse:
        """Edit a message.

        :param chat: Chat ID
        :type chat: JID
        :param message_id: Message ID
        :type message_id: str
        :param new_message: New message
        :type new_message: Message
        :return: Response from server
        :rtype: SendResponse
        """
        return await self.send_message(chat, build_edit(chat, message_id, new_message))

    async def revoke_message(self, chat: JID, sender: JID, message_id: str) -> SendResponse:
        """Revoke a message.

        :param chat: Chat ID
        :type chat: JID
        :param sender: Sender ID
        :type sender: JID
        :param message_id: Message ID
        :type message_id: str
        :return: Response from server
        :rtype: SendResponse
        """
        return await self.send_message(chat, await self.build_revoke(chat, sender, message_id))

    async def reject_call(self, call_from: JID, call_id: str) -> None:
        """Reject (decline) an incoming call.

        Wraps whatsmeow's ``Client.RejectCall``: the call is terminated on the same
        connection that received the offer. ``call_from`` must be the caller's JID
        exactly as delivered in the CallOffer (a phone-number or a hosted ``@lid`` JID).

        :param call_from: JID of the caller (the CallOffer creator).
        :type call_from: JID
        :param call_id: The call id (CallOffer id).
        :type call_id: str
        :raises RejectCallError: If the server rejects the request.
        """
        from ..exc import RejectCallError

        jidbuf = call_from.SerializeToString()
        err = (
            await self.__client.RejectCall(
                self.uuid,
                jidbuf,
                len(jidbuf),
                ctypes.create_string_buffer(call_id.encode()),
            )
        ).decode()
        if err:
            raise RejectCallError(err)

    async def build_poll_vote_creation(
        self,
        name: str,
        options: list[str],
        selectable_count: VoteType,
        quoted: neonize_proto.Message | None = None,
    ) -> Message:
        """Build a poll vote creation message.

        :param name: The question / title of the poll.
        :type name: str
        :param options: The answer options for the poll (2--12 items).
        :type options: list[str]
        :param selectable_count: How many options a voter may choose.
        :type selectable_count: VoteType
        :param quoted: Optional message to quote (reply to).
        :type quoted: neonize_proto.Message | None
        :return: A ``Message`` protobuf ready for :meth:`send_message`.
        :rtype: Message
        :raises BuildPollVoteCreationError: If the Go core rejects the payload.
        """
        options_buf = neonize_proto.ArrayString(data=options).SerializeToString()
        protobytes = await self.__client.BuildPollVoteCreation(
            self.uuid,
            name.encode(),
            options_buf,
            len(options_buf),
            selectable_count.value,
        )
        model = BuildMessageReturnFunction.FromString(protobytes)
        if model.Error:
            # To be replaced with a custom exception
            raise BuildPollVoteCreationError(model.Error)
        message = model.Message
        # result = Message.FromString(protobytes)
        if quoted:
            message.pollCreationMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def build_poll_vote(self, poll_info: MessageInfo, option_names: list[str]) -> Message:
        """Builds a poll vote.

        :param poll_info: The information about the poll.
        :type poll_info: MessageInfo
        :param option_names: The names of the options to vote for.
        :type option_names: List[str]
        :return: The poll vote message.
        :rtype: Message
        :raises BuildPollVoteError: If there is an error building the poll vote.
        """
        option_names_proto = neonize_proto.ArrayString(data=option_names).SerializeToString()
        poll_info_proto = poll_info.SerializeToString()
        protobytes = await self.__client.BuildPollVote(
            self.uuid,
            poll_info_proto,
            len(poll_info_proto),
            option_names_proto,
            len(option_names_proto),
        )
        model = neonize_proto.BuildPollVoteReturnFunction.FromString(protobytes)
        if model.Error:
            raise BuildPollVoteError(model.Error)
        return model.PollVote

    async def build_reaction(
        self, chat: JID, sender: JID, message_id: str, reaction: str
    ) -> Message:
        """
        This function builds a reaction message in a chat. It takes the chat and sender IDs,
        the message ID to which the reaction is being made, and the reaction itself as input.
        It then serializes the chat and sender IDs to strings, and calls the BuildReaction
        function of the client with these serialized IDs, the message ID, and the reaction.
        It finally returns the reaction message.

        :param chat: The ID of the chat in which the reaction is being made
        :type chat: JID
        :param sender: The ID of the sender making the reaction
        :type sender: JID
        :param message_id: The ID of the message to which the reaction is being made
        :type message_id: str
        :param reaction: The reaction being made
        :type reaction: str
        :return: The reaction message
        :rtype: Message
        """
        sender_proto = sender.SerializeToString()
        chat_proto = chat.SerializeToString()
        protobytes = await self.__client.BuildReaction(
            self.uuid,
            chat_proto,
            len(chat_proto),
            sender_proto,
            len(sender_proto),
            message_id.encode(),
            reaction.encode(),
        )
        result = BuildMessageReturnFunction.FromString(protobytes)
        if result.Error:
            raise SendMessageError(result.Error)
        return result.Message

    async def build_revoke(
        self, chat: JID, sender: JID, message_id: str, with_go: bool = False
    ) -> Message:
        """Builds a message to revoke a previous message.

        :param chat: The JID (Jabber Identifier) of the chat where the message should be revoked.
        :type chat: JID
        :param sender: The JID of the sender of the message to be revoked.
        :type sender: JID
        :param message_id: The unique identifier of the message to be revoked.
        :type message_id: str
        :return: The constructed Message object for revoking the specified message.
        :rtype: Message
        """
        if with_go:
            chat_buf = chat.SerializeToString()
            sender_buf = sender.SerializeToString()
            protobytes = await self.__client.BuildRevoke(
                self.uuid,
                chat_buf,
                len(chat_buf),
                sender_buf,
                len(sender_buf),
                message_id.encode(),
            )
            return Message.FromString(protobytes)
        me = await self.get_me()
        return build_revoke(chat, sender, message_id, me.JID, me.LID)

    async def send_peer_message(self, message: Message) -> SendResponse:
        """Send an already-built protocol message to your own devices.

        Peer messages carry the ``PeerDataOperationRequest`` family — on-demand
        history, full history sync over a time window, placeholder resends,
        chunk retries. whatsmeow ships a builder for only one of them, so this
        takes a constructed message and lets the caller choose the operation.

        :param message: The protocol message to send.
        :type message: Message
        :raises SendMessageError: If the message could not be sent.
        :return: Send response for the outgoing peer message.
        :rtype: SendResponse
        """
        buf = message.SerializeToString()
        protobytes = await self.__client.SendPeerMessage(self.uuid, buf, len(buf))
        model = SendMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise SendMessageError(model.Error)
        return model.SendResponse

    async def request_history_sync(
        self,
        chat: JID,
        message_id: str,
        from_me: bool,
        timestamp: int,
        count: int = 50,
    ) -> SendResponse:
        """Ask the primary device (the phone) for older messages in a chat.

        WhatsApp keeps no server-side archive for a linked device, so history
        older than what this client already holds can only be obtained by
        asking the phone for it. The request is anchored on a message you
        already have: the phone answers with up to ``count`` messages
        immediately preceding it.

        The answer does **not** come back from this call. It arrives
        asynchronously as a :class:`HistorySyncEv` whose ``Data.syncType`` is
        ``ON_DEMAND``; page further back by re-anchoring on the oldest message
        you hold and calling this again.

        The phone must be online to answer.

        :param chat: The chat to fetch history for.
        :type chat: JID
        :param message_id: ID of the oldest message currently held (the anchor).
        :type message_id: str
        :param from_me: Whether that anchor message was sent by this account.
        :type from_me: bool
        :param timestamp: Unix timestamp (seconds) of the anchor message.
        :type timestamp: int
        :param count: How many messages to ask for, defaults to 50.
        :type count: int, optional
        :raises SendMessageError: If the request could not be sent.
        :return: Send response for the outgoing peer message.
        :rtype: SendResponse
        """
        chat_buf = chat.SerializeToString()
        protobytes = await self.__client.RequestHistorySync(
            self.uuid,
            chat_buf,
            len(chat_buf),
            message_id.encode(),
            1 if from_me else 0,
            int(timestamp),
            count,
        )
        model = SendMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise SendMessageError(model.Error)
        return model.SendResponse

    async def build_sticker_message(
        self,
        file: str | bytes,
        quoted: neonize_proto.Message | None = None,
        name: str = "",
        packname: str = "",
        crop: bool = False,
        enforce_not_broken: bool = False,
        animated_gif: bool = False,
        quality: int = 75,
        compression_level: int = 4,
        passthrough: bool = False,
    ) -> Message:
        """
        This function builds a sticker message from a given image or video file.
        The file is converted to a webp format and uploaded to a server.
        The resulting URL and other metadata are used to construct the sticker message.

        :param file: The path to the image or video file or the file data in bytes
        :type file: typing.Union[str, bytes]
        :param quoted: A message that the sticker message is a reply to, defaults to None
        :type quoted: Optional[neonize_proto.Message], optional
        :param name: The name of the sticker, defaults to ""
        :type name: str, optional
        :param packname: The name of the sticker pack, defaults to ""
        :type packname: str, optional
        :param crop: Crop-center the image, defaults to False
        :type crop: bool, optional
        :param enforce_not_broken: Enforce non-broken stickers by constraining sticker size to WA limits, defaults to False
        :type enforce_not_broken: bool, optional
        :param animated_gif: Ensure transparent media are properly processed, defaults to False
        :type animated_gif: bool, optional
        :param quality: Directly set sticker quality, ranges from 0-100, defaults to 75
        :type quality: int, optional
        :param compression_level: Directly set sticker processor compression_level, ranges from 1-6, defaults to 4
        :type compression_level: int, optional
        :param passthrough: Don't process sticker, send as is, defaults to False.
        :type passthrough: bool, optional
        :return: The constructed sticker message
        :rtype: Message
        """
        sticker = await get_bytes_from_name_or_url_async(file)

        def _inspect_sticker(data: bytes) -> tuple[bool, bool, bool, bool, bool]:
            _animated = _is_webm = _is_webp = _is_image = _anim_gif = False
            mime = magic.from_buffer(data[:4096], mime=True)
            if mime == "image/webp":
                _is_webp = True
                img = Image.open(BytesIO(data))
                if getattr(img, "n_frames", 1) < 2:
                    _is_image = True
            elif mime == "image/gif":
                img = Image.open(BytesIO(data))
                if getattr(img, "n_frames", 1) < 2:
                    _is_image = True
                else:
                    _anim_gif = True
            elif mime == "video/webm":
                _is_webm = True
            elif mime.split("/")[0] == "image":
                _is_image = True
            _animated = not _is_image
            return _animated, _is_webm, _is_webp, _is_image, _anim_gif

        animated, is_webm, is_webp, is_image, gif_anim = await asyncio.to_thread(
            _inspect_sticker, sticker
        )
        if gif_anim:
            animated_gif = True
        io_save = BytesIO(sticker)
        if not passthrough and not animated_gif and is_image:

            def _make_static_sticker() -> bytes:
                _io = BytesIO(sticker)
                _stk = auto_sticker(_io) if crop else original_sticker(_io)
                out = BytesIO()
                _stk.save(
                    out,
                    format="webp",
                    exif=add_exif(name, packname),
                    save_all=True,
                    loop=0,
                )
                return out.getvalue()

            io_save = BytesIO(await asyncio.to_thread(_make_static_sticker))
            saved_exif = True
        elif not passthrough:
            animated = True
            sticker, saved_exif = await aio_convert_to_sticker(
                sticker,
                name,
                packname,
                enforce_not_broken,
                animated_gif,
                is_webm,
                quality,
                compression_level,
            )
            if saved_exif:
                io_save = BytesIO(sticker)
            else:

                def _save_anim_sticker(raw: bytes) -> bytes:
                    _stk = Image.open(BytesIO(raw))
                    out = BytesIO()
                    _stk.save(
                        out,
                        format="webp",
                        exif=add_exif(name, packname),
                        save_all=True,
                        loop=0,
                    )
                    return out.getvalue()

                io_save = BytesIO(await asyncio.to_thread(_save_anim_sticker, sticker))
                saved_exif = True
        else:
            if not is_webp:
                raise ConvertStickerError("File is not a webp, which is required for passthrough.")
            if name or packname:
                b = await aio_add_exif_to_sticker(sticker, name, packname)
                io_save = BytesIO(b) if b else io_save

        raw_sticker = io_save.getvalue()
        upload = await self.upload(raw_sticker)
        message = Message(
            stickerMessage=StickerMessage(
                URL=upload.url,
                directPath=upload.DirectPath,
                fileEncSHA256=upload.FileEncSHA256,
                fileLength=upload.FileLength,
                fileSHA256=upload.FileSHA256,
                mediaKey=upload.MediaKey,
                mimetype=magic.from_buffer(raw_sticker[:4096], mime=True),
                isAnimated=animated,
            )
        )
        if quoted:
            message.stickerMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def send_sticker(
        self,
        to: JID,
        file: str | bytes,
        quoted: neonize_proto.Message | None = None,
        name: str = "",
        packname: str = "",
        crop: bool = False,
        enforce_not_broken: bool = False,
        animated_gif: bool = False,
        quality: int = 75,
        compression_level: int = 4,
        passthrough: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """
        Send a sticker to a specific JID.

        :param to: The JID to send the sticker to.
        :type to: JID
        :param file: The file path of the sticker or the sticker data in bytes.
        :type file: typing.Union[str, bytes]
        :param quoted: The quoted message, if any, defaults to None.
        :type quoted: Optional[neonize_proto.Message], optional
        :param name: The name of the sticker, defaults to "".
        :type name: str, optional
        :param packname: The name of the sticker pack, defaults to "".
        :type packname: str, optional
        :param crop: Whether to crop-center the image, defaults to False
        :type crop: bool, optional
        :param enforce_not_broken: Whether to enforce non-broken stickers by constraining sticker size to WA limits, defaults to False
        :type enforce_not_broken: bool, optional
        :param animated_gif: Ensure transparent media are properly processed, defaults to False
        :type animated_gif: bool, optional
        :param quality: Directly set sticker quality, ranges from 0-100, defaults to 75
        :type quality: int, optional
        :param compression_level: Directly set sticker processor compression_level, ranges from 1-6, defaults to 4
        :type compression_level: int, optional
        :param passthrough: Don't process sticker, send as is, defaults to False.
        :type passthrough: bool, optional
        :param add_msg_secret: Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: The response from the send message function.
        :rtype: SendResponse
        """
        return await self.send_message(
            to,
            await self.build_sticker_message(
                file,
                quoted,
                name,
                packname,
                crop,
                enforce_not_broken,
                animated_gif,
                quality,
                compression_level,
                passthrough,
            ),
            add_msg_secret=add_msg_secret,
        )

    async def _process_single_pack(
        self,
        stickers: list[list[bytes, bool]],
        pack_name: str,
        publisher: str = "",
        quoted: neonize_proto.Message | None = None,
    ) -> Message:
        """
        Helper function to process a single sticker pack chunk

        """
        zip_dict = {}
        # Upload all stickers concurrently
        funcs = [
            self._upload_sticker(sticker, animated, zip_dict) for sticker, animated in stickers
        ]
        sticker_metadata = await asyncio.gather(*funcs)

        # Generate unique pack ID
        sticker_id = f"{uuid4()}"

        tray_icon = f"{sticker_id}.png"

        def _make_cover(first_sticker: bytes) -> bytes:
            io_out = BytesIO()
            img = Image.open(BytesIO(first_sticker))
            img = img.resize((252, 252))
            img.save(io_out, format="png", save_all=False, loop=0)
            return io_out.getvalue()

        cover = await asyncio.to_thread(_make_cover, stickers[0][0])
        zip_dict.update({tray_icon: cover})
        file_size = 0
        for f in zip_dict.values():
            file_size += len(f)

        # Create zip archive
        sticker_pack = prepare_zip_file_content(zip_dict)
        thumbnail = await self.upload(cover)
        img_hash = base64.b64encode(thumbnail.FileSHA256).decode("utf-8").replace("/", "-")
        upload = await self.upload(sticker_pack, MediaType.MediaStickerPack)

        message = Message(
            stickerPackMessage=StickerPackMessage(
                stickerPackID=sticker_id,
                name=pack_name,
                publisher=publisher,
                stickers=sticker_metadata,
                # fileLength=upload.FileLength,
                fileLength=upload.FileLength,
                fileSHA256=upload.FileSHA256,
                fileEncSHA256=upload.FileEncSHA256,
                mediaKey=upload.MediaKey,
                directPath=upload.DirectPath,
                mediaKeyTimestamp=int(time.time()),
                trayIconFileName=tray_icon,
                thumbnailDirectPath=thumbnail.DirectPath,
                thumbnailSHA256=thumbnail.FileSHA256,
                thumbnailEncSHA256=thumbnail.FileEncSHA256,
                thumbnailHeight=252,
                thumbnailWidth=252,
                imageDataHash=img_hash,
                stickerPackSize=file_size,
                # stickerPackOrigin=StickerPackMessage.StickerPackOrigin.USER_CREATED,
                stickerPackOrigin=StickerPackMessage.StickerPackOrigin.THIRD_PARTY,
            )
        )
        if quoted:
            message.stickerPackMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def _upload_sticker(
        self, sticker: bytes, animated: bool, zip_dict: dict
    ) -> StickerPackMessage.Sticker:
        upload = await self.upload(sticker)
        b64 = base64.b64encode(upload.FileSHA256)
        file_name = b64.decode("ascii").replace("/", "-") + ".webp"
        # b64 = base64.urlsafe_b64encode(upload.FileSHA256)
        # file_name = b64.decode("ascii") + ".webp"
        zip_dict.update({file_name: sticker})
        mimetype = magic.from_buffer(sticker[:4096], mime=True)
        return StickerPackMessage.Sticker(
            fileName=file_name,
            isAnimated=animated,
            accessibilityLabel="",
            isLottie=False,
            mimetype=mimetype,
        )

    async def build_stickerpack_message(
        self,
        files: list,
        quoted: neonize_proto.Message | None = None,
        packname: str = "Sticker pack",
        publisher: str = "",
        crop: bool = False,
        animated_gif: bool = False,
        quality: int = 75,
        compression_level: int = 4,
        passthrough: bool = False,
    ) -> list[Message]:
        """Builds a list of sticker-pack messages from image or video files.

        Every file is converted to WebP and grouped into packs of at most 60
        stickers. Invalid stickers larger than 1 MB are dropped automatically to
        prevent broken packs. When more than one pack is produced, each pack name
        is suffixed with its index (e.g. ``"Sticker pack (2)"``).

        :param files: List of file paths, URLs or binary data of the stickers.
        :type files: list
        :param quoted: Optional message to quote (reply to). Defaults to None.
        :type quoted: Optional[Message], optional
        :param packname: Name of the sticker pack. Defaults to "Sticker pack".
        :type packname: str, optional
        :param publisher: Publisher name embedded in the pack metadata. Defaults to "".
        :type publisher: str, optional
        :param crop: Whether to crop media into a square 512x512 frame. Defaults to False.
        :type crop: bool, optional
        :param animated_gif: Whether to preserve transparency so animated stickers keep working. Defaults to False.
        :type animated_gif: bool, optional
        :param passthrough: Whether to convert media without resizing. Defaults to False.
        :type passthrough: bool, optional
        :return: One ready-to-send message per sticker-pack chunk.
        :rtype: List[Message]
        """
        funcs = [
            aio_convert_to_webp(
                file,
                packname,
                publisher,
                crop,
                passthrough,
                animated_gif,
                quality,
                compression_level,
            )
            for file in files
        ]

        def ensure_non_broken_packs(stickers):
            return [sticker for sticker in stickers if len(sticker[0]) < 1000000]

        stickers = await asyncio.gather(*funcs)
        stickers = ensure_non_broken_packs(
            stickers
        )  # prevents broken packs by removing invalid stickers
        CHUNK_SIZE = 60
        chunks = [stickers[i : i + CHUNK_SIZE] for i in range(0, len(stickers), CHUNK_SIZE)]
        tasks = []
        total = len(chunks)
        for idx, chunk in enumerate(chunks):
            pack_suffix = f" ({idx + 1})" if total > 1 else ""
            task = self._process_single_pack(
                stickers=chunk,
                pack_name=packname + pack_suffix,
                publisher=publisher,
                quoted=quoted,
            )
            tasks.append(task)

        return await asyncio.gather(*tasks)

    async def send_stickerpack(
        self,
        to: JID,
        files: list,
        quoted: neonize_proto.Message | None = None,
        packname: str = "Sticker pack",
        publisher: str = "",
        crop: bool = False,
        animated_gif: bool = False,
        quality: int = 75,
        compression_level: int = 4,
        passthrough: bool = False,
        add_msg_secret: bool = False,
    ) -> list[SendResponse]:
        """
        Send a sticker pack to a specific JID.

        :param to: The JID to send the sticker to.
        :type to: JID
        :param files:  A list of file paths of the stickers or a list of stickers data in bytes.
        :type file: List[typing.Union[str, bytes]]
        :param quoted: The quoted message, if any, defaults to None.
        :type quoted: Optional[neonize_proto.Message], optional
        :param packname: The name of the sticker pack, defaults to "Sticker pack".
        :type packname: str, optional
        :param publisher: The name of the publisher, defaults to "".
        :type publisher: str, optional
        :param crop: Whether to crop-center the image, defaults to False
        :type crop: bool, optional
        :param animated_gif: Ensure transparent media are properly processed, defaults to False
        :type animated_gif: bool, optional
        :param quality: Directly set sticker quality, ranges from 0-100, defaults to 75
        :type quality: int, optional
        :param compression_level: Directly set sticker processor compression_level, ranges from 1-6, defaults to 4
        :type compression_level: int, optional
        :param add_msg_secret: Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: A list of response(s) from the send message function.
        :rtype: List[SendResponse]
        """
        responses = []
        msgs = await self.build_stickerpack_message(
            files,
            quoted,
            packname,
            publisher,
            crop,
            animated_gif,
            quality,
            compression_level,
            passthrough,
        )
        for msg in msgs:
            response = await self.send_message(
                to,
                msg,
                add_msg_secret=add_msg_secret,
            )
            responses.append(response)
        return responses

    async def build_video_message(
        self,
        file: str | bytes,
        caption: str | None = None,
        quoted: neonize_proto.Message | None = None,
        viewonce: bool = False,
        gifplayback: bool = False,
        is_gif: bool = False,
        spoiler: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        skip_sidecar: bool = False,
    ) -> Message:
        """
        This function is used to build a video message. It uploads a video file, extracts necessary information,
        and constructs a message with the given parameters.

        :param file: The file path or bytes of the video file to be uploaded.
        :type file: str | bytes
        :param caption: The caption to be added to the video message, defaults to None
        :type caption: Optional[str], optional
        :param quoted: A message that the video message is in response to, defaults to None
        :type quoted: Optional[neonize_proto.Message], optional
        :param viewonce: A flag indicating if the video message can be viewed only once, defaults to False
        :type viewonce: bool, optional
        :param gifplayback: Optional. Whether the video should be sent as gif. Defaults to False.
        :type gifplayback: bool, optional
        :param is_gif: Optional. Whether the video to be sent is a gif. Defaults to False.
        :type is_gif: bool, optional
        :param spoiler: Optional. Whether the image's thumbnail should be blurred. Defaults to False.
        :type spoiler: bool, optional
        :return: A video message with the given parameters.
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param skip_sidecar: Optional. Whether to skip generation of sidecar, defaults to False
        :type skip_sidecar: bool, optional
        :rtype: Message
        """
        io = BytesIO(await get_bytes_from_name_or_url_async(file))
        io.seek(0)
        buff = io.read()
        if is_gif:
            async with AFFmpeg(file) as ffmpeg:
                buff = file = await ffmpeg.gif_to_mp4()
        is_avc = False
        async with AFFmpeg(file) as ffmpeg:
            info = await ffmpeg.extract_info()
            duration = int(info.format.duration)
            try:
                thumbnail = await ffmpeg.extract_thumbnail()
            except Exception:
                _log_.debug("thumbnail extraction failed, using placeholder", exc_info=True)
                thumbnail = await get_bytes_from_name_or_url_async(
                    "https://upload.wikimedia.org/wikipedia/commons/d/d1/Image_not_available.png"
                )
            try:
                is_avc = any(s.is_avc for s in info.streams)
            except Exception:
                _log_.debug("codec detection failed", exc_info=True)
            if is_avc:
                buff = await ffmpeg.to_mp4_copy()
        if spoiler:

            def _blur_thumb(raw_thumb: bytes) -> bytes:
                img = Image.open(BytesIO(raw_thumb))
                if img.mode != "RGB":
                    img = img.convert("RGB")
                img = img.filter(ImageFilter.GaussianBlur(radius=12))
                out = BytesIO()
                img.save(out, format="jpeg")
                return out.getvalue()

            thumbnail = await asyncio.to_thread(_blur_thumb, thumbnail)
        upload = await self.upload(buff)
        message = Message(
            videoMessage=VideoMessage(
                URL=upload.url,
                caption=caption,
                gifPlayback=gifplayback,
                seconds=duration,
                directPath=upload.DirectPath,
                fileEncSHA256=upload.FileEncSHA256,
                fileLength=upload.FileLength,
                fileSHA256=upload.FileSHA256,
                mediaKey=upload.MediaKey,
                mimetype=magic.from_buffer(buff[:4096], mime=True),
                JPEGThumbnail=thumbnail,
                thumbnailDirectPath=upload.DirectPath,
                thumbnailEncSHA256=upload.FileEncSHA256,
                thumbnailSHA256=upload.FileSHA256,
                viewOnce=viewonce,
                contextInfo=ContextInfo(
                    mentionedJID=self._parse_mention(
                        (ghost_mentions or caption), mentions_are_lids
                    ),
                    groupMentions=(await self._parse_group_mention(caption)),
                ),
            )
        )
        if is_avc and not skip_sidecar:
            message.videoMessage.streamingSidecar = (
                upload.StreamingSidecar
                if upload.StreamingSidecar
                else await asyncio.to_thread(get_sidecar_from_upload, buff, upload.MediaKey)
            )
        if quoted:
            message.videoMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def send_video(
        self,
        to: JID,
        file: str | bytes,
        caption: str | None = None,
        quoted: neonize_proto.Message | None = None,
        viewonce: bool = False,
        gifplayback: bool = False,
        is_gif: bool = False,
        spoiler: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        skip_sidecar: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Sends a video to the specified recipient.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param file: Either a file path (str), url (str) or binary data (bytes) representing the video.
        :type file: typing.Union[str | bytes]
        :param caption: Optional. The caption of the video. Defaults to None.
        :type caption: Optional[str], optional
        :param quoted: Optional. The message to which the video is a reply. Defaults to None.
        :type quoted: Optional[Message], optional
        :param viewonce: Optional. Whether the video should be viewonce. Defaults to False.
        :type viewonce: bool, optional
        :param gifplayback: Optional. Whether the video should be sent as gif. Defaults to False.
        :type gifplayback: bool, optional
        :param is_gif: Optional. Whether the video to be sent is a gif. Defaults to False.
        :type is_gif: bool, optional
        :param spoiler: Optional. Whether the image's thumbnail should be blurred. Defaults to False.
        :type spoiler: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param add_msg_secret: Optional. Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: A function for handling the result of the video sending process.
        :rtype: SendResponse
        """
        return await self.send_message(
            to,
            await self.build_video_message(
                file,
                caption,
                quoted,
                viewonce,
                gifplayback,
                is_gif,
                spoiler,
                ghost_mentions,
                mentions_are_lids,
                skip_sidecar,
            ),
            add_msg_secret=add_msg_secret,
        )

    async def build_image_message(
        self,
        file: str | bytes,
        caption: str | None = None,
        quoted: neonize_proto.Message | None = None,
        viewonce: bool = False,
        spoiler: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
    ) -> Message:
        """
        This function builds an image message. It takes a file (either a string or bytes),
        an optional caption, an optional quoted message, and a boolean indicating whether
        the message should be viewed once. It then uploads the image, generates a thumbnail,
        and constructs the message with the given parameters and the information from the
        uploaded image.

        :param file: The image file to be uploaded and sent, either as a string URL or bytes.
        :type file: str | bytes
        :param caption: The caption for the image message, defaults to None.
        :type caption: Optional[str], optional
        :param quoted: The message to be quoted in the image message, defaults to None.
        :type quoted: Optional[neonize_proto.Message], optional
        :param viewonce: Whether the image message should be viewable only once, defaults to False.
        :type viewonce: bool, optional
        :param spoiler: Optional. Whether the image's thumbnail should be blurred. Defaults to False.
        :type spoiler: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param mentions_are_lids: whether mentions contained in message or ghost_mentions are lids, defaults to False.
        :type mentions_are_lids: bool, optional
        :return: The constructed image message.
        :rtype: Message
        """
        n_file = await get_bytes_from_name_or_url_async(file)

        def _build_thumb_and_mime(raw: bytes) -> tuple[bytes, str]:
            img = Image.open(BytesIO(raw))
            img.thumbnail(AspectRatioMethod(*img.size, res=200))
            if spoiler:
                if img.mode != "RGB":
                    img = img.convert("RGB")
                img = img.filter(ImageFilter.GaussianBlur(radius=12))
            thumb_io = BytesIO()
            img_saveable = img if img.mode == "RGB" else img.convert("RGB")
            img_saveable.save(thumb_io, format="jpeg")
            return thumb_io.getvalue(), magic.from_buffer(raw[:4096], mime=True)

        thumb_bytes, mime_str = await asyncio.to_thread(_build_thumb_and_mime, n_file)
        upload = await self.upload(n_file)
        message = Message(
            imageMessage=ImageMessage(
                URL=upload.url,
                caption=caption,
                directPath=upload.DirectPath,
                fileEncSHA256=upload.FileEncSHA256,
                fileLength=upload.FileLength,
                fileSHA256=upload.FileSHA256,
                mediaKey=upload.MediaKey,
                mimetype=mime_str,
                JPEGThumbnail=thumb_bytes,
                thumbnailDirectPath=upload.DirectPath,
                thumbnailEncSHA256=upload.FileEncSHA256,
                thumbnailSHA256=upload.FileSHA256,
                viewOnce=viewonce,
                contextInfo=ContextInfo(
                    mentionedJID=self._parse_mention(
                        (ghost_mentions or caption), mentions_are_lids
                    ),
                    groupMentions=(await self._parse_group_mention(caption)),
                ),
            )
        )
        if quoted:
            message.imageMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def send_image(
        self,
        to: JID,
        file: str | bytes,
        caption: str | None = None,
        quoted: neonize_proto.Message | None = None,
        viewonce: bool = False,
        spoiler: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Sends an image to the specified recipient.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param file: Either a file path (str), url (str) or binary data (bytes) representing the image.
        :type file: typing.Union[str | bytes]
        :param caption: Optional. The caption of the image. Defaults to None.
        :type caption: Optional[str], optional
        :param quoted: Optional. The message to which the image is a reply. Defaults to None.
        :type quoted: Optional[Message], optional
        :param viewonce: Optional. Whether the image should be viewonce. Defaults to False.
        :type viewonce: bool, optional
        :param spoiler: Optional. Whether the image's thumbnail should be blurred. Defaults to False.
        :type spoiler: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param mentions_are_lids: whether mentions contained in message or ghost_mentions are lids, defaults to False.
        :type mentions_are_lids: bool, optional
        :param add_msg_secret: Optional. Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: A function for handling the result of the image sending process.
        :rtype: SendResponse
        """
        return await self.send_message(
            to,
            await self.build_image_message(
                file,
                caption,
                quoted,
                viewonce=viewonce,
                ghost_mentions=ghost_mentions,
                spoiler=spoiler,
                mentions_are_lids=mentions_are_lids,
            ),
            add_msg_secret=add_msg_secret,
        )

    async def build_album_content(
        self,
        file: str | bytes,
        media_type: str,
        msg_association: MessageAssociation,
        **kwargs,
    ) -> Message:
        """Builds a single album entry (image or video) linked to an album.

        This is a low-level helper used by :meth:`send_album`; most callers
        should use that method instead.

        :param file: File path, URL or binary data of the media.
        :type file: str | bytes
        :param media_type: Kind of media to build, either ``"image"`` or ``"video"``.
        :type media_type: str
        :param msg_association: Album association linking this message to its album.
        :type msg_association: MessageAssociation
        :keyword caption: Optional caption displayed under the media.
        :kwtype caption: Optional[str]
        :return: The built album-content message.
        :rtype: Message
        """
        build_message = (
            self.build_image_message if media_type == "image" else self.build_video_message
        )
        msg = await build_message(file, **kwargs)
        msg.messageContextInfo.MergeFrom(
            msg.messageContextInfo.__class__(messageAssociation=msg_association)
        )
        return msg

    async def send_album(
        self,
        to: JID,
        files: list,
        caption: str | None = None,
        quoted: neonize_proto.Message | None = None,
        spoiler: bool = False,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        add_msg_secret: bool = False,
    ) -> list[SendResponse, list[SendResponse]]:
        """Sends an album containing images, videos or both to the specified recipient.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param files: A list containing either a file path (str), url (str) or binary data (bytes) representing the image/video.
        :type file: List[typing.Union[str | bytes]]
        :param caption: Optional. The caption of the first media in the album. Defaults to None.
        :type caption: Optional[str], optional
        :param quoted: Optional. The message to which the album is a reply. Defaults to None.
        :type quoted: Optional[Message], optional
        :param spoiler: Optional. Whether the image's thumbnail should be blurred. Defaults to False.
        :type spoiler: bool, optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param add_msg_secret: Optional. Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: A function for handling the result of the album sending process.
        :rtype: List[SendResponse, List[SendResponse]]
        """
        image_count = video_count = 0
        medias = []
        fetched_files = await asyncio.gather(*(get_bytes_from_name_or_url_async(f) for f in files))
        for file in fetched_files:
            mime = magic.from_buffer(file[:4096], mime=True)
            media_type = mime.split("/")[0]
            if media_type == "image":
                image_count += 1
            elif media_type == "video":
                video_count += 1
            else:
                _log_.warning(
                    f"File with mime_type: {mime} was wrongly passed to send_album_message, ignoring…"
                )
                continue
            medias.append((file, media_type))
        if not (image_count or video_count):
            raise SendMessageError("No media found to send!")
        elif len(medias) < 2:
            raise SendMessageError("No enough media to send an album")
        message = Message(
            albumMessage=AlbumMessage(
                expectedImageCount=image_count,
                expectedVideoCount=video_count,
                contextInfo=ContextInfo(
                    mentionedJID=self._parse_mention(
                        (ghost_mentions or caption), mentions_are_lids
                    ),
                    groupMentions=(await self._parse_group_mention(caption)),
                ),
            )
        )
        if quoted:
            message.albumMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        response = await self.send_message(to, message, add_msg_secret=add_msg_secret)
        msg_association = MessageAssociation(
            associationType=MessageAssociation.AssociationType.MEDIA_ALBUM,
            parentMessageKey=MessageKey(
                remoteJID=Jid2String(to),
                fromMe=True,
                ID=response.ID,
            ),
        )
        funcs = [
            self.build_album_content(
                file,
                media_type,
                msg_association,
                caption=caption,
                quoted=quoted,
                spoiler=spoiler,
                ghost_mentions=ghost_mentions,
                mentions_are_lids=mentions_are_lids,
            )
            for file, media_type in medias[:1]
        ]
        funcs.extend(
            [
                self.build_album_content(
                    file, media_type, msg_association, quoted=quoted, spoiler=spoiler
                )
                for file, media_type in medias[1:]
            ]
        )
        messages = await asyncio.gather(*funcs)
        funcs = [
            self.send_message(to, message, add_msg_secret=add_msg_secret) for message in messages
        ]
        responses = await asyncio.gather(*funcs)
        return [response, responses]

    async def build_audio_message(
        self,
        file: str | bytes,
        ptt: bool = False,
        quoted: neonize_proto.Message | None = None,
    ) -> Message:
        """
        This method builds an audio message from a given file or bytes.

        :param file: The audio file in string or bytes format to be converted into an audio message
        :type file: str | bytes
        :param ptt: A boolean indicating if the audio message is a 'push to talk' message, defaults to False
        :type ptt: bool, optional
        :param quoted: A message that the audio message may be replying to, defaults to None
        :type quoted: Optional[neonize_proto.Message], optional
        :return: The audio message built from the given parameters
        :rtype: Message
        """
        buff = await get_bytes_from_name_or_url_async(file)
        waveform = b""
        async with AFFmpeg(buff) as ffmpeg:
            info = await ffmpeg.extract_info()
            duration = safe_duration_seconds(info)
            if ptt:
                if not is_ogg_opus(info):
                    buff = await ffmpeg.to_opus()
                try:
                    waveform = await ffmpeg.extract_waveform()
                except Exception:
                    _log_.debug("waveform extraction failed", exc_info=True)
                    waveform = b""
                mimetype = "audio/ogg; codecs=opus"
            else:
                mimetype = magic.from_buffer(buff[:4096], mime=True)
        upload = await self.upload(buff, MediaType.MediaAudio)
        message = Message(
            audioMessage=AudioMessage(
                URL=upload.url,
                seconds=duration,
                directPath=upload.DirectPath,
                fileEncSHA256=upload.FileEncSHA256,
                fileLength=upload.FileLength,
                fileSHA256=upload.FileSHA256,
                mediaKey=upload.MediaKey,
                mimetype=mimetype,
                PTT=ptt,
                **({"waveform": waveform} if waveform else {}),
            )
        )
        if quoted:
            message.audioMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def send_audio(
        self,
        to: JID,
        file: str | bytes,
        ptt: bool = False,
        quoted: neonize_proto.Message | None = None,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Sends an audio to the specified recipient.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param file: Either a file path (str), url (str) or binary data (bytes) representing the audio.
        :type file: typing.Union[str | bytes]
        :param ptt: Optional. Whether the audio should be ptt. Defaults to False.
        :type ptt: bool, optional
        :param quoted: Optional. The message to which the audio is a reply. Defaults to None.
        :type quoted: Optional[Message], optional
        :param add_msg_secret: Optional. Whether to  generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: A function for handling the result of the audio sending process.
        :rtype: SendResponse
        """

        return await self.send_message(
            to,
            await self.build_audio_message(file, ptt, quoted),
            add_msg_secret=add_msg_secret,
        )

    async def build_document_message(
        self,
        file: str | bytes,
        caption: str | None = None,
        title: str | None = None,
        filename: str | None = None,
        mimetype: str | None = None,
        quoted: neonize_proto.Message | None = None,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
    ):
        """Builds a document message that can be sent with :meth:`send_message`.

        The file is uploaded automatically; when *mimetype* is omitted it is
        detected from the file content.

        :param file: File path, URL or binary data of the document.
        :type file: str | bytes
        :param caption: Optional caption displayed under the document. Defaults to None.
        :type caption: Optional[str], optional
        :param title: Optional title of the document. Defaults to None.
        :type title: Optional[str], optional
        :param filename: Optional file name shown to recipients. Defaults to None.
        :type filename: Optional[str], optional
        :param mimetype: MIME type of the document; auto-detected when omitted. Defaults to None.
        :type mimetype: Optional[str], optional
        :param quoted: Optional message to quote (reply to). Defaults to None.
        :type quoted: Optional[Message], optional
        :param ghost_mentions: Optional text used to resolve @mentions instead of the caption. Defaults to None.
        :type ghost_mentions: Optional[str], optional
        :param mentions_are_lids: Whether resolved mentions are LID JIDs. Defaults to False.
        :type mentions_are_lids: bool, optional
        :return: The built document message.
        :rtype: Message
        """
        io = BytesIO(await get_bytes_from_name_or_url_async(file))
        io.seek(0)
        buff = io.read()
        upload = await self.upload(buff, MediaType.MediaDocument)
        message = Message(
            documentMessage=DocumentMessage(
                URL=upload.url,
                caption=caption,
                directPath=upload.DirectPath,
                fileEncSHA256=upload.FileEncSHA256,
                fileLength=upload.FileLength,
                fileSHA256=upload.FileSHA256,
                mediaKey=upload.MediaKey,
                mimetype=mimetype or magic.from_buffer(buff[:4096], mime=True),
                title=title,
                fileName=filename,
                contextInfo=ContextInfo(
                    mentionedJID=self._parse_mention(
                        (ghost_mentions or caption), mentions_are_lids
                    ),
                    groupMentions=(await self._parse_group_mention(caption)),
                ),
            )
        )
        if quoted:
            message.documentMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return message

    async def send_document(
        self,
        to: JID,
        file: str | bytes,
        caption: str | None = None,
        title: str | None = None,
        filename: str | None = None,
        mimetype: str | None = None,
        quoted: neonize_proto.Message | None = None,
        ghost_mentions: str | None = None,
        mentions_are_lids: bool = False,
        add_msg_secret: bool = False,
    ) -> SendResponse:
        """Sends a document to the specified recipient.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param file: Either a file path (str), url (str) or binary data (bytes) representing the document.
        :type file: typing.Union[str | bytes]
        :param caption: Optional. The caption of the document. Defaults to None.
        :type caption: Optional[str], optional
        :param title: Optional. The title of the document. Defaults to None.
        :type title: Optional[str], optional
        :param filename: Optional. The filename of the document. Defaults to None.
        :type filename: Optional[str], optional
        :param quoted: Optional. The message to which the document is a reply. Defaults to None.
        :type quoted: Optional[Message], optional
        :param ghost_mentions: List of users to tag silently (Takes precedence over auto detected mentions)
        :type ghost_mentions: str, optional
        :param add_msg_secret: Optional. Whether to generate 32 random bytes for messageSecret inside MessageContextInfo before sending, defaults to False
        :type add_msg_secret: bool, optional
        :return: A function for handling the result of the document sending process.
        :rtype: SendResponse
        """
        return await self.send_message(
            to,
            await self.build_document_message(
                file,
                caption,
                title,
                filename,
                mimetype,
                quoted,
                ghost_mentions,
                mentions_are_lids,
            ),
            add_msg_secret=add_msg_secret,
        )

    async def send_contact(
        self,
        to: JID,
        contact_name: str,
        contact_number: str,
        quoted: neonize_proto.Message | None = None,
    ) -> SendResponse:
        """Sends a contact to the specified recipient.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param contact_name: The name of the contact.
        :type contact_name: str
        :param contact_number: The number of the contact.
        :type contact_number: str
        :param quoted: Optional. The message to which the contact is a reply. Defaults to None.
        :type quoted: Optional[Message], optional
        :return: A function for handling the result of the contact sending process.
        :rtype: SendResponse
        """
        message = Message(
            contactMessage=ContactMessage(
                displayName=contact_name,
                vcard=gen_vcard(contact_name, contact_number),
            )
        )
        if quoted:
            message.contactMessage.contextInfo.MergeFrom(self._make_quoted_message(quoted))
        return await self.send_message(to, message)

    async def upload(self, binary: bytes, media_type: MediaType | None = None) -> UploadResponse:
        """Uploads media content.

        :param binary: The binary data to be uploaded.
        :type binary: bytes
        :param media_type: Optional. The media type of the binary data, defaults to None.
        :type media_type: Optional[MediaType], optional
        :raises UploadError: Raised if there is an issue with the upload.
        :return: An UploadResponse containing information about the upload.
        :rtype: UploadResponse
        """
        if not media_type:
            mime = MediaType.from_magic(binary)
        else:
            mime = media_type
        protobytes = await self.__client.Upload(self.uuid, binary, len(binary), mime.value)
        upload_model = UploadReturnFunction.FromString(protobytes)
        if upload_model.Error:
            raise UploadError(upload_model.Error)
        return upload_model.UploadResponse

    @overload
    async def download_any(self, message: Message) -> bytes:
        """Overload of :meth:`download_any` returning the content as bytes."""

    @overload
    async def download_any(self, message: Message, path: str) -> None:
        """Overload of :meth:`download_any` saving the content to *path*."""

    async def download_any(self, message: Message, path: str | None = None) -> None | bytes:
        """Downloads content from a message.

        :param message: The message containing the content to download.
        :type message: Message
        :param path: Optional. The local path to save the downloaded content, defaults to None.
        :type path: Optional[str], optional
        :raises DownloadException: Raised if there is an issue with the download.
        :return: The downloaded content as bytes, or None if the content is not available.
        :rtype: Union[None, bytes]
        """
        msg_protobuf = message.SerializeToString()
        if path:
            err = (
                await self.__client.DownloadAnyToFile(
                    self.uuid, msg_protobuf, len(msg_protobuf), path.encode()
                )
            ).decode()
            if err:
                raise DownloadError(err)
            return None
        protobytes = await self.__client.DownloadAny(self.uuid, msg_protobuf, len(msg_protobuf))
        media = DownloadReturnFunction.FromString(protobytes)
        if media.Error:
            raise DownloadError(media.Error)
        return media.Binary

    async def download_media_with_path(
        self,
        direct_path: str,
        enc_file_hash: bytes,
        file_hash: bytes,
        media_key: bytes,
        file_length: int,
        media_type: MediaType,
        mms_type: MediaTypeToMMS,
    ) -> bytes:
        """
        Downloads media with the given parameters and path. The media is downloaded from the path specified.

        :param direct_path: The direct path to the media to be downloaded.
        :type direct_path: str
        :param enc_file_hash: The encrypted hash of the file.
        :type enc_file_hash: bytes
        :param file_hash: The hash of the file.
        :type file_hash: bytes
        :param media_key: The key of the media to be downloaded.
        :type media_key: bytes
        :param file_length: The length of the file to be downloaded.
        :type file_length: int
        :param media_type: The type of the media to be downloaded.
        :type media_type: MediaType
        :param mms_type: The type of the MMS to be downloaded.
        :type mms_type: str
        :raises DownloadError: If there is an error in the download process.
        :return: The downloaded media in bytes.
        :rtype: bytes
        """
        protobytes = await self.__client.DownloadMediaWithPath(
            self.uuid,
            direct_path.encode(),
            enc_file_hash,
            len(enc_file_hash),
            file_hash,
            len(file_hash),
            media_key,
            len(media_key),
            file_length,
            media_type.value,
            mms_type.value.encode(),
        )
        model = neonize_proto.DownloadReturnFunction.FromString(protobytes)
        if model.Error:
            raise DownloadError(model.Error)
        return model.Binary

    async def generate_message_id(self) -> str:
        """Generates a unique identifier for a message.

        :return: A string representing the unique identifier for the message.
        :rtype: str
        """
        return (await self.__client.GenerateMessageID(self.uuid)).decode()

    async def send_chat_presence(
        self, jid: JID, state: ChatPresence, media: ChatPresenceMedia
    ) -> None:
        """Sends chat presence information (typing / recording indicators).

        :param jid: The JID (Jabber Identifier) of the chat.
        :type jid: JID
        :param state: The chat presence state.
        :type state: ChatPresence
        :param media: The chat presence media information.
        :type media: ChatPresenceMedia
        :raises SendPresenceError: If the server rejects the presence update.
        """
        from ..exc import SendPresenceError

        jidbyte = jid.SerializeToString()
        err = (
            await self.__client.SendChatPresence(
                self.uuid, jidbyte, len(jidbyte), state.value, media.value
            )
        ).decode()
        if err:
            raise SendPresenceError(err)

    async def is_on_whatsapp(self, *numbers: str) -> Sequence[IsOnWhatsAppResponse]:
        """
        This function checks if the provided phone numbers are registered with WhatsApp.

        :param numbers: A series of phone numbers to be checked.
        :type numbers: str
        :raises IsOnWhatsAppError: If an error occurs while verifying the phone numbers.
        :return: A list of responses, each indicating whether the corresponding number is registered with WhatsApp.
        :rtype: Sequence[IsOnWhatsAppResponse]
        """
        if numbers:
            numbers_buf = " ".join(numbers).encode()
            protobytes = await self.__client.IsOnWhatsApp(self.uuid, numbers_buf)
            model = IsOnWhatsAppReturnFunction.FromString(protobytes)
            if model.Error:
                raise IsOnWhatsAppError(model.Error)
            return model.IsOnWhatsAppResponse
        return []

    @property
    def is_connected(self) -> bool:
        """Check if the object is currently connected.

        :return: True if the object is connected, False otherwise.
        :rtype: bool
        """
        return self.__client.IsConnected(self.uuid)

    @property
    def is_logged_in(self) -> bool:
        """Check if the user is currently logged in.

        :return: True if the user is logged in, False otherwise.
        :rtype: bool
        """
        return self.__client.IsLoggedIn(self.uuid)

    async def get_user_info(
        self, *jid: JID
    ) -> RepeatedCompositeFieldContainer[GetUserInfoSingleReturnFunction]:
        """
        This function retrieves user information given a set of JID. It serializes the JID into a string,
        gets the user information from the client, deserializes the returned information, checks for any errors,
        and finally returns the user information.

        :param jid: JID of the users to retrieve information from
        :type jid: JID
        :raises GetUserInfoError: If there is an error in the model returned by the client
        :return: The user information for each JID
        :rtype: RepeatedCompositeFieldContainer[GetUserInfoSingleReturnFunction]
        """
        jidbuf = JIDArray(JIDS=jid).SerializeToString()
        protobytes = await self.__client.GetUserInfo(self.uuid, jidbuf, len(jidbuf))
        model = GetUserInfoReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetUserInfoError(model.Error)
        return model.UsersInfo

    async def get_group_info(self, jid: JID) -> GroupInfo:
        """Retrieves information about a group.

        :param jid: The JID (Jabber Identifier) of the group.
        :type jid: JID
        :raises GetGroupInfoError: Raised if there is an issue retrieving group information.
        :return: Information about the specified group.
        :rtype: GroupInfo
        """
        jidbuf = jid.SerializeToString()
        protobytes = await self.__client.GetGroupInfo(
            self.uuid,
            jidbuf,
            len(jidbuf),
        )
        model = GetGroupInfoReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetGroupInfoError(model.Error)
        return model.GroupInfo

    async def get_group_info_from_link(self, code: str) -> GroupInfo:
        """Retrieves group information from a given link.

        :param code: The link code.
        :type code: str
        :return: An object containing the group information.
        :rtype: GroupInfo
        :raises GetGroupInfoError: If there is an error retrieving the group information.
        """
        protobytes = await self.__client.GetGroupInfoFromLink(self.uuid, code.encode())
        model = GetGroupInfoReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetGroupInfoError(model.Error)
        return model.GroupInfo

    async def get_group_info_from_invite(
        self, jid: JID, inviter: JID, code: str, expiration: int
    ) -> GroupInfo:
        """Retrieves group information from an invite.

        :param jid: The JID (Jabber ID) of the group.
        :type jid: JID
        :param inviter: The JID of the user who sent the invite.
        :type inviter: JID
        :param code: The invite code.
        :type code: str
        :param expiration: The expiration time of the invite.
        :type expiration: int

        :return: The group information.
        :rtype: GroupInfo

        :raises GetGroupInfoError: If there is an error retrieving the group information.
        """
        jidbyte = jid.SerializeToString()
        inviterbyte = inviter.SerializeToString()
        protobytes = await self.__client.GetGroupInfoFromInvite(
            self.uuid,
            jidbyte,
            len(jidbyte),
            inviterbyte,
            len(inviterbyte),
            code.encode(),
            expiration,
        )
        model = GetGroupInfoReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetGroupInfoError(model.Error)
        return model.GroupInfo

    async def set_group_name(self, jid: JID, name: str) -> None:
        """Rename a group.

        :param jid: The JID (Jabber Identifier) of the group.
        :type jid: JID
        :param name: The new name for the group.
        :type name: str
        :raises SetGroupNameError: If renaming the group fails.
        """
        from ..exc import SetGroupNameError

        jidbuf = jid.SerializeToString()
        err = (
            await self.__client.SetGroupName(
                self.uuid,
                jidbuf,
                len(jidbuf),
                ctypes.create_string_buffer(name.encode()),
            )
        ).decode()
        if err:
            raise SetGroupNameError(err)

    async def set_group_photo(self, jid: JID, file_or_bytes: str | bytes) -> str:
        """Sets the photo of a group.

        :param jid: The JID (Jabber Identifier) of the group.
        :type jid: JID
        :param file_or_bytes: Either a file path (str) or binary data (bytes) representing the group photo.
        :type file_or_bytes: typing.Union[str, bytes]
        :raises SetGroupPhotoError: Raised if there is an issue setting the group photo.
        :return: A string indicating the result or an error status.
        :rtype: str
        """
        data = get_bytes_from_name_or_url(file_or_bytes)
        jid_buf = jid.SerializeToString()
        protobytes = await self.__client.SetGroupPhoto(
            self.uuid, jid_buf, len(jid_buf), data, len(data)
        )
        model = SetGroupPhotoReturnFunction.FromString(protobytes)
        if model.Error:
            raise SetGroupPhotoError(model.Error)
        return model.PictureID

    async def set_profile_photo(self, file_or_bytes: str | bytes) -> str:
        """Sets profile photo.

        :param file_or_bytes: Either a file path (str) or binary data (bytes) representing the group photo.
        :type file_or_bytes: typing.Union[str, bytes]
        :raises SetGroupPhotoError: Raised if there is an issue setting the profile photo.
        :return: A string indicating the result or an error status.
        :rtype: str
        """
        data = get_bytes_from_name_or_url(file_or_bytes)
        protobytes = await self.__client.SetProfilePhoto(self.uuid, data, len(data))
        model = SetGroupPhotoReturnFunction.FromString(protobytes)
        if model.Error:
            raise SetGroupPhotoError(model.Error)
        return model.PictureID

    async def set_profile_name(self, name: str) -> str:
        """
        Set pushname on client side ( #source : https://github.com/tulir/whatsmeow/issues/374 )
        :param name: Name
        :type name: str
        """
        err = (await self.__client.SetPushName(self.uuid, name.encode())).decode()

        if err:
            raise SendAppStateError(err)

    async def get_lid_from_pn(self, jid: JID) -> JID:
        """Retrieves the matching lid from the supplied jid.

        :param jid: The JID (Jabber Identifier) (pn) of the target user.
        :type jid: JID
        :raises GetJIDFromStoreError: Raised if there is an issue getting the lid from the given jid.
        :return: The lid (hidden user) matching the supplied jid.
        :rtype: JID
        """
        jid_buf = jid.SerializeToString()
        protobytes = await self.__client.GetLIDFromPN(self.uuid, jid_buf, len(jid_buf))
        model = GetJIDFromStoreReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetJIDFromStoreError(model.Error)
        return model.Jid

    async def get_pn_from_lid(self, jid: JID) -> JID:
        """Retrieves the matching jid from the supplied lid.

        :param jid: The JID (Jabber Identifier) (lid) of the target user.
        :type jid: JID
        :raises GetJIDFromStoreError: Raised if there is an issue getting the jid from the given lid.
        :return: The jid (phone number) matching the supplied lid.
        :rtype: JID
        """
        jid_buf = jid.SerializeToString()
        protobytes = await self.__client.GetPNFromLID(self.uuid, jid_buf, len(jid_buf))
        model = GetJIDFromStoreReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetJIDFromStoreError(model.Error)
        return model.Jid

    async def pin_message(self, chat_jid: JID, sender_jid: JID, message_id: str, seconds: int):
        """
        Currently Non-functional
        """
        chat_buf = chat_jid.SerializeToString()
        sender_buf = sender_jid.SerializeToString()
        protobytes = await self.__client.PinMessage(
            self.uuid,
            chat_buf,
            len(chat_buf),
            sender_buf,
            len(sender_buf),
            message_id.encode(),
            seconds,
        )
        model = SendMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise SendMessageError(model.Error)
        return model.SendResponse

    async def leave_group(self, jid: JID) -> None:
        """Leave a group.

        :param jid: The JID (Jabber Identifier) of the target group.
        :type jid: JID
        :raises LeaveGroupError: If leaving the group fails.
        """
        from ..exc import LeaveGroupError

        jid_buf = jid.SerializeToString()
        err = (await self.__client.LeaveGroup(self.uuid, jid_buf, len(jid_buf))).decode()
        if err:
            raise LeaveGroupError(err)

    async def get_group_invite_link(self, jid: JID, revoke: bool = False) -> str:
        """Gets or revokes the invite link for a group.

        :param jid: The JID (Jabber Identifier) of the group.
        :type jid: JID
        :param revoke: Optional. If True, revokes the existing invite link; if False, gets the invite link. Defaults to False.
        :type revoke: bool, optional
        :raises GetGroupInviteLinkError: Raised if there is an issue getting or revoking the invite link.
        :return: The group invite link or an error status.
        :rtype: str
        """
        jid_buf = jid.SerializeToString()
        protobytes = await self.__client.GetGroupInviteLink(
            self.uuid, jid_buf, len(jid_buf), revoke
        )
        model = GetGroupInviteLinkReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetGroupInviteLinkError(model.Error)
        return model.InviteLink

    async def join_group_with_link(self, code: str) -> JID:
        """Join a group using an invite link.

        :param code: The invite code or link for joining the group.
        :type code: str
        :raises InviteLinkError: Raised if the group membership is pending approval or if the link is invalid.
        :return: The JID (Jabber Identifier) of the joined group.
        :rtype: JID
        """
        protobytes = await self.__client.JoinGroupWithLink(self.uuid, code.encode())
        model = JoinGroupWithLinkReturnFunction.FromString(protobytes)
        if model.Error:
            raise InviteLinkError(model.Error)
        return model.Jid

    async def join_group_with_invite(self, jid: JID, inviter: JID, code: str, expiration: int):
        """
        This function allows a user to join a group in a chat application using an invite.
        It uses the JID (Jabber ID) of the group, the JID of the inviter, an invitation code, and an expiration time for the code.

        :param jid: The JID of the group to join.
        :type jid: JID
        :param inviter: The JID of the person who sent the invite.
        :type inviter: JID
        :param code: The invitation code.
        :type code: str
        :param expiration: The expiration time of the invitation code in seconds.
        :type expiration: int
        :raises JoinGroupWithInviteError: If there is an error in joining the group, such as an invalid code or expired invitation.
        """
        jidbytes = jid.SerializeToString()
        inviterbytes = inviter.SerializeToString()
        err = (
            await self.__client.JoinGroupWithInvite(
                self.uuid,
                jidbytes,
                len(jidbytes),
                inviterbytes,
                len(inviterbytes),
                code.encode(),
                expiration,
            )
        ).decode()
        if err:
            raise JoinGroupWithInviteError(err)

    async def link_group(self, parent: JID, child: JID):
        """
        Links a child group to a parent group.

        :param parent: The JID of the parent group
        :type parent: JID
        :param child: The JID of the child group
        :type child: JID
        :raises LinkGroupError: If there is an error while linking the groups
        """
        parent_bytes = parent.SerializeToString()
        child_bytes = child.SerializeToString()
        err = (
            await self.__client.LinkGroup(
                self.uuid,
                parent_bytes,
                len(parent_bytes),
                child_bytes,
                len(child_bytes),
            )
        ).decode()
        if err:
            raise LinkGroupError(err)

    async def logout(self):
        """Logs the connected account out and invalidates its session credentials.

        After a successful logout the stored session can no longer be reused;
        a new pairing (QR or pair code) is required on next connect.

        :raises LogoutError: If the logout request fails.
        """
        err = (await self.__client.Logout(self.uuid)).decode()
        if err:
            raise LogoutError(err)

    async def mark_read(
        self,
        *message_ids: str,
        chat: JID,
        sender: JID,
        receipt: ReceiptType,
        timestamp: int | None = None,
    ):
        """Marks the specified messages as read.

        :param message_ids: Identifiers of the messages to mark as read.
        :type message_ids: str
        :param chat: The JID of the chat.
        :type chat: JID
        :param sender: The JID of the sender.
        :type sender: JID
        :param receipt: The type of receipt indicating the message status.
        :type receipt: ReceiptType
        :param timestamp: The timestamp of the read action, defaults to None.
        :type timestamp: Optional[int], optional
        :raises MarkReadError: If there is an error marking messages as read.
        """
        chat_proto = chat.SerializeToString()
        sender_proto = sender.SerializeToString()
        timestamp_args = int(time.time()) if timestamp is None else timestamp
        err = await self.__client.MarkRead(
            self.uuid,
            " ".join(message_ids).encode(),
            timestamp_args,
            chat_proto,
            len(chat_proto),
            sender_proto,
            len(sender_proto),
            receipt.value,
        )
        if err:
            raise MarkReadError(err.decode())

    async def newsletter_mark_viewed(self, jid: JID, message_server_ids: list[MessageServerID]):
        """
        Marks the specified newsletters as viewed by the user with the given JID.

        :param jid: The JID (Jabber ID) of the user who has viewed the newsletters.
        :type jid: JID
        :param message_server_ids: List of server IDs of the newsletters that have been viewed.
        :type message_server_ids: List[MessageServerID]
        :raises NewsletterMarkViewedError: If an error occurs while marking the newsletters as viewed.
        """
        servers = struct.pack(f"{len(message_server_ids)}b", *message_server_ids)
        jid_proto = jid.SerializeToString()
        err = await self.__client.NewsletterMarkViewed(
            self.uuid, jid_proto, len(jid_proto), servers, len(servers)
        )
        if err:
            raise NewsletterMarkViewedError(err)

    async def newsletter_send_reaction(
        self,
        jid: JID,
        message_server_id: MessageServerID,
        reaction: str,
        message_id: str,
    ):
        """
        Sends a reaction to a newsletter.

        :param jid: The unique identifier for the recipient of the newsletter.
        :type jid: JID
        :param message_server_id: The unique identifier for the server where the message is stored.
        :type message_server_id: MessageServerID
        :param reaction: The reaction to be sent.
        :type reaction: str
        :param message_id: The unique identifier for the message to which the reaction is being sent.
        :type message_id: str
        :raises NewsletterSendReactionError: If an error occurs while sending the reaction.
        """
        jid_proto = jid.SerializeToString()
        err = await self.__client.NewsletterSendReaction(
            self.uuid,
            jid_proto,
            len(jid_proto),
            message_server_id,
            reaction.encode(),
            message_id.encode(),
        )
        if err:
            raise NewsletterSendReactionError(err)

    async def newsletter_subscribe_live_updates(self, jid: JID) -> int:
        """Subscribes a user to live updates of a newsletter.

        :param jid: The unique identifier of the user subscribing to the newsletter.
        :type jid: JID
        :raises NewsletterSubscribeLiveUpdatesError: If there is an error during the subscription process.
        :return: The duration for which the subscription is valid.
        :rtype: int
        """
        jid_proto = jid.SerializeToString()
        protobytes = await self.__client.NewsletterSubscribeLiveUpdates(
            self.uuid, jid_proto, len(jid_proto)
        )
        model = neonize_proto.NewsletterSubscribeLiveUpdatesReturnFunction.FromString(protobytes)
        if model.Error:
            raise NewsletterSubscribeLiveUpdatesError(model.Error)
        return model.Duration

    async def newsletter_toggle_mute(self, jid: JID, mute: bool):
        """Toggle the mute status of a given JID.

        :param jid: The JID (Jabber Identifier) of the user.
        :type jid: JID
        :param mute: The desired mute status. If True, the user will be muted. If False, the user will be unmuted.

        :type mute: bool
        :raises NewsletterToggleMuteError: If there is an error while toggling the mute status.
        """
        jid_proto = jid.SerializeToString()
        err = (
            await self.__client.NewsletterToggleMute(self.uuid, jid_proto, len(jid_proto), mute)
        ).decode()
        if err:
            raise NewsletterToggleMuteError(err)

    async def resolve_business_message_link(
        self, code: str
    ) -> neonize_proto.BusinessMessageLinkTarget:
        """Resolves the target of a business message link.

        :param code: The code of the business message link to be resolved.
        :type code: str
        :raises ResolveContactQRLinkError: If an error occurs while resolving the link.
        :return: The target of the business message link.
        :rtype: neonize_proto.BusinessMessageLinkTarget
        """
        protobytes = await self.__client.ResolveBusinessMessageLink(self.uuid, code.encode())
        model = neonize_proto.ResolveBusinessMessageLinkReturnFunction.FromString(protobytes)
        if model.Error:
            raise ResolveContactQRLinkError(model.Error)
        return model.MessageLinkTarget

    async def resolve_contact_qr_link(self, code: str) -> neonize_proto.ContactQRLinkTarget:
        """Resolves a QR link for a specific contact.

        :param code: The QR code to be resolved.
        :type code: str
        :raises ResolveContactQRLinkError: If an error occurs while resolving the QR link.
        :return: The target contact of the QR link.
        :rtype: neonize_proto.ContactQRLinkTarget
        """
        protobytes = await self.__client.ResolveContactQRLink(self.uuid, code.encode())
        model = neonize_proto.ResolveContactQRLinkReturnFunction.FromString(protobytes)
        if model.Error:
            raise ResolveContactQRLinkError(model.Error)
        return model.ContactQrLink

    async def send_app_state(self, patch_info: neonize_proto.PatchInfo):
        """
        This function serializes the application state and sends it to the client. If there's an error during this process,
        it raises a SendAppStateError exception.

        :param patch_info: Contains the information about the application state that needs to be patched.
        :type patch_info: neonize_proto.PatchInfo
        :raises SendAppStateError: If there's an error while sending the application state, this exception is raised.
        """
        patch = patch_info.SerializeToString()
        err = (await self.__client.SendAppState(self.uuid, patch, len(patch))).decode()
        if err:
            raise SendAppStateError(err)

    async def fetch_app_state(self, name: str, full_sync: bool = False):
        """Fetches an app state collection (``regular_high``, ``regular_low``,
        ``regular``, ``critical_block`` or ``critical_unblock_low``) from the
        server, applying the pending patches. With ``full_sync`` the local copy
        is discarded and downloaded again.

        :param name: Name of the collection.
        :type name: str
        :param full_sync: Download the whole collection again, defaults to False.
        :type full_sync: bool, optional
        :raises SendAppStateError: If the sync fails, for example with
            ``mismatching LTHash``.
        """
        err = (
            await self.__client.FetchAppState(self.uuid, name.encode(), 1 if full_sync else 0)
        ).decode()
        if err:
            raise SendAppStateError(err)

    async def request_app_state_recovery(self, name: str):
        """Asks the primary device for a recovery snapshot of an app state
        collection that keeps failing with ``mismatching LTHash`` even after a
        full sync (see tulir/whatsmeow#858). The answer arrives later as a peer
        message and replaces the local copy; the phone may only answer while
        WhatsApp is open.

        :param name: Name of the collection.
        :type name: str
        :raises SendAppStateError: If the request cannot be sent.
        """
        err = (await self.__client.RequestAppStateRecovery(self.uuid, name.encode())).decode()
        if err:
            raise SendAppStateError(err)

    async def set_default_disappearing_timer(self, timer: timedelta | int):
        """
        Sets a default disappearing timer for messages. The timer can be specified as a timedelta or an integer.
        If a timedelta is provided, it is converted to nanoseconds. If an integer is provided, it is used directly as the timer.

        :param timer: The duration for messages to exist before disappearing. Can be a timedelta or an integer.
        :type timer: typing.Union[timedelta, int]
        :raises SetDefaultDisappearingTimerError: If an error occurs while setting the disappearing timer.
        """
        timestamp = 0
        if isinstance(timer, timedelta):
            timestamp = int(timer.total_seconds() * 1000**3)
        else:
            timestamp = timer
        err = (await self.__client.SetDefaultDisappearingTimer(self.uuid, timestamp)).decode()
        if err:
            raise SetDefaultDisappearingTimerError(err)

    async def set_disappearing_timer(
        self,
        jid: JID,
        timer: timedelta | int,
        setting_ts: timedelta | None = None,
    ):
        """
        Set a disappearing timer for a specific JID. The timer can be set as either a timedelta object or an integer.
        If a timedelta object is provided, it's converted into nanoseconds. If an integer is provided, it's interpreted as nanoseconds.

        :param jid: The JID for which the disappearing timer is to be set
        :type jid: JID
        :param timer: The duration for the disappearing timer. Can be a timedelta object or an integer representing nanoseconds.
        :type timer: typing.Union[timedelta, int]
        :raises SetDisappearingTimerError: If there is an error in setting the disappearing timer
        """
        timestamp = 0
        jid_proto = jid.SerializeToString()
        if isinstance(timer, timedelta):
            timestamp = int(timer.total_seconds() * 1000)
        else:
            timestamp = timer
        setting_ts_ms = 0
        if setting_ts:
            setting_ts_ms = int(time.time() + setting_ts.total_seconds() * 1000)
        err = (
            await self.__client.SetDisappearingTimer(
                self.uuid, jid_proto, len(jid_proto), timestamp, setting_ts_ms
            )
        ).decode()
        if err:
            raise SetDisappearingTimerError(err)

    async def set_force_activate_delivery_receipts(self, active: bool):
        """
        This method is used to forcibly activate or deactivate the delivery receipts for a client.

        :param active: This parameter determines whether the delivery receipts should be forcibly activated or deactivated. If it's True, the delivery receipts will be forcibly activated, otherwise, they will be deactivated.
        :type active: bool
        """
        await self.__client.SetForceActiveDeliveryReceipts(self.uuid, active)

    async def set_group_announce(self, jid: JID, announce: bool):
        """
        Sets the announcement status of a group.

        :param jid: The unique identifier of the group
        :type jid: JID
        :param announce: The announcement status to be set. If True, announcements are enabled. If False, they are disabled.
        :type announce: bool
        :raises SetGroupAnnounceError: If there is an error while setting the announcement status
        """
        jid_proto = jid.SerializeToString()
        err = (
            await self.__client.SetGroupAnnounce(self.uuid, jid_proto, len(jid_proto), announce)
        ).decode()
        if err:
            raise SetGroupAnnounceError(err)

    async def set_group_locked(self, jid: JID, locked: bool):
        """
        Sets the locked status of a group identified by the given JID.

        :param jid: The JID (Jabber ID) of the group to be locked/unlocked.
        :type jid: JID
        :param locked: The new locked status of the group. True to lock the group, False to unlock.
        :type locked: bool
        :raises SetGroupLockedError: If the operation fails, an error with the reason for the failure is raised.
        """
        jid_proto = jid.SerializeToString()
        err = (
            await self.__client.SetGroupLocked(self.uuid, jid_proto, len(jid_proto), locked)
        ).decode()
        if err:
            raise SetGroupLockedError(err)

    async def set_group_join_approval_mode(self, jid: JID, mode: bool) -> None:
        """Set whether admins must approve new members before they can join the group.

        :param jid: The JID (Jabber ID) of the group to update.
        :type jid: JID
        :param mode: True to require admin approval, False to allow anyone with an invite to join.
        :type mode: bool
        :raises SetGroupJoinApprovalModeError: If the operation fails, an error with the reason is raised.
        """
        jid_proto = jid.SerializeToString()
        err = (
            await self.__client.SetGroupJoinApprovalMode(self.uuid, jid_proto, len(jid_proto), mode)
        ).decode()
        if err:
            raise SetGroupJoinApprovalModeError(err)

    async def set_group_member_add_mode(self, jid: JID, mode: GroupMemberAddMode | str) -> None:
        """Set who can add members to the group.

        :param jid: The JID (Jabber ID) of the group to update.
        :type jid: JID
        :param mode: GroupMemberAddMode.ADMIN_ADD or GroupMemberAddMode.ALL_MEMBER_ADD.
        :type mode: GroupMemberAddMode | str
        :raises SetGroupMemberAddModeError: If the operation fails.
        """
        jid_proto = jid.SerializeToString()
        mode_val = mode.value if isinstance(mode, GroupMemberAddMode) else str(mode)
        err = (
            await self.__client.SetGroupMemberAddMode(
                self.uuid, jid_proto, len(jid_proto), mode_val.encode()
            )
        ).decode()
        if err:
            raise SetGroupMemberAddModeError(err)

    async def update_group_request_participants(
        self,
        jid: JID,
        participants: list[JID],
        action: ParticipantRequestChange | str,
    ) -> RepeatedCompositeFieldContainer[GroupParticipant]:
        """Update pending participant join requests for a group (approve or reject).

        :param jid: The JID of the group to update.
        :type jid: JID
        :param participants: List of participant JIDs to approve or reject.
        :type participants: list[JID]
        :param action: ParticipantRequestChange.APPROVE or ParticipantRequestChange.REJECT.
        :type action: ParticipantRequestChange | str
        :return: Updated group participants.
        :rtype: RepeatedCompositeFieldContainer[GroupParticipant]
        :raises UpdateGroupRequestParticipantsError: If the operation fails.
        """
        jid_proto = jid.SerializeToString()
        jids_proto = neonize_proto.JIDArray(JIDS=participants).SerializeToString()
        act_val = action.value if isinstance(action, ParticipantRequestChange) else str(action)
        protobytes = await self.__client.UpdateGroupRequestParticipants(
            self.uuid,
            jid_proto,
            len(jid_proto),
            jids_proto,
            len(jids_proto),
            act_val.encode(),
        )
        model = neonize_proto.UpdateGroupParticipantsReturnFunction.FromString(protobytes)
        if model.Error:
            raise UpdateGroupRequestParticipantsError(model.Error)
        return model.participants

    async def set_group_topic(self, jid: JID, previous_id: str, new_id: str, topic: str):
        """
        Set the topic of a group in a chat application.

        :param jid: The unique identifier of the group
        :type jid: JID
        :param previous_id: The previous identifier of the topic
        :type previous_id: str
        :param new_id: The new identifier for the topic
        :type new_id: str
        :param topic: The new topic to be set
        :type topic: str
        :raises SetGroupTopicError: If there is an error setting the group topic
        """
        jid_proto = jid.SerializeToString()
        err = (
            await self.__client.SetGroupTopic(
                self.uuid,
                jid_proto,
                len(jid_proto),
                previous_id.encode(),
                new_id.encode(),
                topic.encode(),
            )
        ).decode()
        if err:
            raise SetGroupTopicError(err)

    async def set_privacy_setting(self, name: PrivacySettingType, value: PrivacySetting):
        """
        This method is used to set the privacy settings of a user.

        :param name: The name of the privacy setting to be changed.
        :type name: PrivacySettingType
        :param value: The new value for the privacy setting.
        :type value: PrivacySetting
        :raises SetPrivacySettingError: If there is an error while setting the privacy setting.
        """
        err = (
            await self.__client.SetPrivacySetting(
                self.uuid, name.value.encode(), value.value.encode()
            )
        ).decode()
        if err:
            raise SetPrivacySettingError(err)

    async def set_passive(self, passive: bool):
        """
        Sets the passive mode of the client.

        :param passive: If True, sets the client to passive mode. If False, sets the client to active mode.
        :type passive: bool
        :raises SetPassiveError: If an error occurs while setting the client to passive mode.
        """
        err = await self.__client.SetPassive(self.uuid, passive)
        if err:
            raise SetPassiveError(err)

    async def set_status_message(self, msg: str, emoji: str = "", seconds: int = 0):
        """
        Sets a status message for a client using the client's UUID.

        :param msg: The status message to be set.
        :type msg: str
        :param emoji: Optional status emoji, defaults to none.
        :type emoji: str
        :param seconds: Optional duration in seconds after which the status expires, defaults to 0 (no expiry).
        :type seconds: int
        :raises SetStatusMessageError: If there is an error while setting the status message.
        """
        err = (
            await self.__client.SetStatusMessage(self.uuid, msg.encode(), emoji.encode(), seconds)
        ).decode()
        if err:
            raise SetStatusMessageError(err)

    async def subscribe_presence(self, jid: JID):
        """
        This method is used to subscribe to the presence of a certain JID (Jabber ID).

        :param jid: The Jabber ID (JID) that we want to subscribe to.
        :type jid: JID
        :raises SubscribePresenceError: If there is an error while subscribing to the presence of the JID.
        """
        jid_proto = jid.SerializeToString()
        err = (await self.__client.SubscribePresence(self.uuid, jid_proto, len(jid_proto))).decode()
        if err:
            raise SubscribePresenceError(err)

    async def unfollow_newsletter(self, jid: JID):
        """
        Unfollows a newsletter by providing the JID (Jabber ID) of the newsletter.

        :param jid: The Jabber ID of the newsletter to unfollow.
        :type jid: JID
        :raises UnfollowNewsletterError: If there is an error while attempting to unfollow the newsletter.
        """
        jid_proto = jid.SerializeToString()
        err = (
            await self.__client.UnfollowNewsletter(self.uuid, jid_proto, len(jid_proto))
        ).decode()
        if err:
            raise UnfollowNewsletterError(err)

    async def unlink_group(self, parent: JID, child: JID):
        """
        This method is used to unlink a child group from a parent group.

        :param parent: The JID of the parent group from which the child group is to be unlinked.
        :type parent: JID
        :param child: The JID of the child group which is to be unlinked from the parent group.
        :type child: JID
        :raises UnlinkGroupError: If there is an error while unlinking the child group from the parent group.
        """
        parent_proto = parent.SerializeToString()
        child_proto = child.SerializeToString()
        err = (
            await self.__client.UnlinkGroup(
                self.uuid,
                parent_proto,
                len(parent_proto),
                child_proto,
                len(child_proto),
            )
        ).decode()
        if err:
            raise UnlinkGroupError(err)

    async def update_blocklist(
        self, jid: JID, action: BlocklistAction, dhash: str = ""
    ) -> Blocklist:
        """
        Function to update the blocklist with a given action on a specific JID.

        :param jid: The Jabber ID (JID) of the user to be blocked or unblocked.
        :type jid: JID
        :param action: The action to be performed (block or unblock) on the JID.
        :type action: BlocklistAction
        :param dhash: Optional dhash from a previous blocklist response.
        :type dhash: str
        :raises UpdateBlocklistError: If there is an error while updating the blocklist.
        :return: The updated blocklist.
        :rtype: Blocklist
        """
        jid_proto = jid.SerializeToString()
        protobytes = await self.__client.UpdateBlocklist(
            self.uuid, jid_proto, len(jid_proto), action.value.encode(), dhash.encode()
        )
        model = neonize_proto.GetBlocklistReturnFunction.FromString(protobytes)
        if model.Error:
            raise UpdateBlocklistError(model.Error)
        return model.Blocklist

    async def update_group_participants(
        self, jid: JID, participants_changes: list[JID], action: ParticipantChange
    ) -> RepeatedCompositeFieldContainer[GroupParticipant]:
        """
        This method is used to update the list of participants in a group.
        It takes in the group's JID, a list of participant changes, and an action to perform.

        :param jid: The JID (Jabber ID) of the group to update.
        :type jid: JID
        :param participants_changes: A list of JIDs representing the participants to be added or removed.
        :type participants_changes: List[JID]
        :param action: The action to perform (add, remove, promote or demote participants).
        :type action: ParticipantChange
        :raises UpdateGroupParticipantsError: This error is raised if there is a problem updating the group participants.
        :return: A list of the updated group participants.
        :rtype: RepeatedCompositeFieldContainer[GroupParticipant]
        """
        jid_proto = jid.SerializeToString()
        jids_proto = neonize_proto.JIDArray(JIDS=participants_changes).SerializeToString()
        protobytes = await self.__client.UpdateGroupParticipants(
            self.uuid,
            jid_proto,
            len(jid_proto),
            jids_proto,
            len(jids_proto),
            action.value.encode(),
        )
        model = neonize_proto.UpdateGroupParticipantsReturnFunction.FromString(protobytes)
        if model.Error:
            raise UpdateGroupParticipantsError(model.Error)
        return model.participants

    async def upload_newsletter(self, data: bytes, media_type: MediaType) -> UploadResponse:
        """Uploads the newsletter to the server.

        :param data: The newsletter content in bytes.
        :type data: bytes
        :param media_type: The type of media being uploaded.
        :type media_type: MediaType
        :raises UploadError: If there is an error during the upload process.
        :return: The response from the server after the upload.
        :rtype: UploadResponse
        """
        protobytes = await self.__client.UploadNewsletter(
            self.uuid, data, len(data), media_type.value
        )
        model = UploadReturnFunction.FromString(protobytes)
        if model.Error:
            raise UploadError(model.Error)
        return model.UploadResponse

    async def create_group(
        self,
        name: str,
        participants: list[JID] = [],
        linked_parent: GroupLinkedParent | None = None,
        group_parent: GroupParent | None = None,
        member_share_group_history_mode: str | None = None,
    ) -> GroupInfo:
        """Create a new group.

        :param name: The name of the new group.
        :type name: str
        :param participants: Optional. A list of participant JIDs (Jabber Identifiers) to be included in the group. Defaults to an empty list.
        :type participants: List[JID], optional
        :param linked_parent: Optional. Information about a linked parent group, if applicable. Defaults to None.
        :type linked_parent: Optional[GroupLinkedParent], optional
        :param group_parent: Optional. Information about a parent group, if applicable. Defaults to None.
        :type group_parent: Optional[GroupParent], optional
        :param member_share_group_history_mode: Optional. Group history sharing mode (``"admin_share"`` or ``"all_member_share"``). Defaults to None.
        :type member_share_group_history_mode: Optional[str], optional
        :return: Information about the newly created group.
        :rtype: GroupInfo
        """
        group_info = ReqCreateGroup(
            name=name,
            Participants=participants,
            CreateKey=await self.generate_message_id(),
        )
        if linked_parent:
            group_info.GroupLinkedParent.MergeFrom(linked_parent)
        if group_parent:
            group_info.GroupParent.MergeFrom(group_parent)
        if member_share_group_history_mode is not None:
            group_info.MemberShareGroupHistoryMode = member_share_group_history_mode
        group_info_buf = group_info.SerializeToString()
        protobytes = await self.__client.CreateGroup(self.uuid, group_info_buf, len(group_info_buf))
        model = GetGroupInfoReturnFunction.FromString(protobytes)
        if model.Error:
            raise CreateGroupError(model.Error)
        return model.GroupInfo

    async def get_group_request_participants(
        self, jid: JID
    ) -> RepeatedCompositeFieldContainer[GroupParticipantRequest]:
        """Get the participants of a group request.

        :param jid: The JID of the group request.
        :type jid: JID
        :return: A list of JIDs representing the participants of the group request.
        :rtype: RepeatedCompositeFieldContainer[JID]
        """
        jidbyte = jid.SerializeToString()
        protobytes = await self.__client.GetGroupRequestParticipants(
            self.uuid, jidbyte, len(jidbyte)
        )
        model = neonize_proto.GetGroupRequestParticipantsReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetGroupRequestParticipantsError(model.Error)
        return model.Participants

    async def get_joined_groups(self) -> RepeatedCompositeFieldContainer[GroupInfo]:
        """Get the joined groups for the current user.

        :return: A list of :class:`GroupInfo` objects representing the joined groups.
        :rtype: RepeatedCompositeFieldContainer[GroupInfo]

        :raises GetJoinedGroupsError: If there was an error retrieving the joined groups.
        """
        protobytes = await self.__client.GetJoinedGroups(self.uuid)
        model = neonize_proto.GetJoinedGroupsReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetJoinedGroupsError(model.Error)
        return model.Group

    async def create_newsletter(
        self, name: str, description: str, picture: str | bytes
    ) -> NewsletterMetadata:
        """Create a newsletter with the given name, description, and picture.

        :param name: The name of the newsletter.
        :type name: str
        :param description: The description of the newsletter.
        :type description: str
        :param picture: The picture of the newsletter. It can be either a URL or bytes.
        :type picture: Union[str, bytes]
        :return: The metadata of the created newsletter.
        :rtype: NewsletterMetadata
        :raises CreateNewsletterError: If there is an error creating the newsletter.
        """
        protobuf = neonize_proto.CreateNewsletterParams(
            Name=name,
            Description=description,
            Picture=get_bytes_from_name_or_url(picture),
        ).SerializeToString()
        protobytes = await self.__client.CreateNewsletter(self.uuid, protobuf, len(protobuf))
        model = neonize_proto.CreateNewsLetterReturnFunction.FromString(protobytes)
        if model.Error:
            raise CreateNewsletterError(model.Error)
        return model.NewsletterMetadata

    async def follow_newsletter(self, jid: JID):
        """Follows a newsletter with the given JID.

        :param jid: The JID of the newsletter to follow.
        :type jid: JID
        :return: None
        :rtype: None
        :raises FollowNewsletterError: If there is an error following the newsletter.
        """

        jidbyte = jid.SerializeToString()
        err = (await self.__client.FollowNewsletter(self.uuid, jidbyte, len(jidbyte))).decode()
        if err:
            raise FollowNewsletterError(err)

    async def get_newsletter_info_with_invite(self, key: str) -> NewsletterMetadata:
        """Retrieves the newsletter information with an invite using the provided key.

        :param key: The key used to identify the newsletter.
        :type key: str
        :return: The newsletter metadata.
        :rtype: NewsletterMetadata
        :raises GetNewsletterInfoWithInviteError: If there is an error retrieving the newsletter information.
        """
        protobytes = await self.__client.GetNewsletterInfoWithInvite(self.uuid, key.encode())
        model = neonize_proto.CreateNewsLetterReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetNewsletterInfoWithInviteError(model.Error)
        return model.NewsletterMetadata

    async def get_newsletter_message_update(
        self, jid: JID, count: int, since: int, after: int
    ) -> RepeatedCompositeFieldContainer[NewsletterMessage]:
        """Retrieves a list of newsletter messages that have been updated since a given timestamp.

        :param jid: The JID (Jabber ID) of the user.
        :type jid: JID
        :param count: The maximum number of messages to retrieve.
        :type count: int
        :param since: The timestamp (in milliseconds) to retrieve messages from.
        :type since: int
        :param after: The timestamp (in milliseconds) to retrieve messages after.
        :type after: int

        :return: A list of updated newsletter messages.
        :rtype: RepeatedCompositeFieldContainer[NewsletterMessage]

        :raises GetNewsletterMessageUpdateError: If there was an error retrieving the newsletter messages.
        """
        jidbyte = jid.SerializeToString()
        protobytes = await self.__client.GetNewsletterMessageUpdate(
            self.uuid, jidbyte, len(jidbyte), count, since, after
        )
        model = neonize_proto.GetNewsletterMessageUpdateReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetNewsletterMessageUpdateError(model.Error)
        return model.NewsletterMessage

    async def get_newsletter_messages(
        self, jid: JID, count: int, before: MessageServerID
    ) -> RepeatedCompositeFieldContainer[NewsletterMessage]:
        """Retrieves a list of newsletter messages for a given JID.

        :param jid: The JID (Jabber Identifier) of the user.
        :type jid: JID
        :param count: The maximum number of messages to retrieve.
        :type count: int
        :param before: The ID of the message before which to retrieve messages.
        :type before: MessageServerID
        :return: A list of newsletter messages.
        :rtype: RepeatedCompositeFieldContaine[NewsletterMessage]
        """
        jidbyte = jid.SerializeToString()
        protobytes = await self.__client.GetNewsletterMessages(
            self.uuid, jidbyte, len(jidbyte), count, before
        )
        model = neonize_proto.GetNewsletterMessageUpdateReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetNewsletterMessagesError(model.Error)
        return model.NewsletterMessage

    async def get_privacy_settings(self) -> PrivacySettings:
        """
        This function retrieves the my privacy settings.

        :return: privacy settings
        :rtype: PrivacySettings
        """
        protobytes = await self.__client.GetPrivacySettings(self.uuid)
        result = neonize_proto.PrivacySettings.FromString(protobytes)
        return result

    async def get_profile_picture(
        self,
        jid: JID,
        extra: neonize_proto.GetProfilePictureParams = neonize_proto.GetProfilePictureParams(),
    ) -> ProfilePictureInfo:
        """
        This function is used to get the profile picture of a user.

        :param jid: The unique identifier of the user whose profile picture we want to retrieve.
        :type jid: JID
        :param extra: Additional parameters, defaults to neonize_proto.GetProfilePictureParams()
        :type extra: neonize_proto.GetProfilePictureParams, optional
        :raises GetProfilePictureError: If there is an error while trying to get the profile picture.
        :return: The information about the profile picture.
        :rtype: ProfilePictureInfo
        """
        jid_bytes = jid.SerializeToString()
        extra_bytes = extra.SerializeToString()
        protobytes = await self.__client.GetProfilePicture(
            self.uuid,
            jid_bytes,
            len(jid_bytes),
            extra_bytes,
            len(extra_bytes),
        )
        model = neonize_proto.GetProfilePictureReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetProfilePictureError(model)
        return model.Picture

    async def get_business_profile(self, jid: JID) -> neonize_proto.BusinessProfile:
        """Get the business profile of a WhatsApp Business account.

        Returns the public business information the account chose to publish:
        address, email, categories, business hours and timezone.

        :param jid: The JID of the business account.
        :type jid: JID
        :raises GetBusinessProfileError: If the profile cannot be retrieved.
        :return: The business profile.
        :rtype: neonize_proto.BusinessProfile
        """
        jid_bytes = jid.SerializeToString()
        protobytes = await self.__client.GetBusinessProfile(
            self.uuid,
            jid_bytes,
            len(jid_bytes),
        )
        model = neonize_proto.GetBusinessProfileReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetBusinessProfileError(model.Error)
        return model.Profile

    async def get_status_privacy(
        self,
    ) -> RepeatedCompositeFieldContainer[StatusPrivacy]:
        """Returns the status privacy settings of the user.

        :raises GetStatusPrivacyError: If there is an error in getting the status privacy.
        :return: The status privacy settings of the user.
        :rtype: RepeatedCompositeFieldContainer[StatusPrivacy]
        """
        protobytes = await self.__client.GetStatusPrivacy(self.uuid)
        model = neonize_proto.GetStatusPrivacyReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetStatusPrivacyError(model.Error)
        return model.StatusPrivacy

    async def get_sub_groups(
        self, community: JID
    ) -> RepeatedCompositeFieldContainer[GroupLinkTarget]:
        """
        Get the subgroups of a given community.

        :param community: The community for which to get the subgroups.
        :type community: JID
        :raises GetSubGroupsError: If there is an error while getting the subgroups.
        :return: The subgroups of the given community.
        :rtype: RepeatedCompositeFieldContainer[GroupLinkTarget]
        """
        jid = community.SerializeToString()
        protobytes = await self.__client.GetSubGroups(self.uuid, jid, len(jid))
        model = neonize_proto.GetSubGroupsReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetSubGroupsError(model.Error)
        return model.GroupLinkTarget

    async def get_subscribed_newletters(
        self,
    ) -> RepeatedCompositeFieldContainer[NewsletterMetadata]:
        """
        This function retrieves the newsletters the user has subscribed to.

        :raises GetSubscribedNewslettersError: If there is an error while fetching the subscribed newsletters
        :return: A container with the metadata of each subscribed newsletter
        :rtype: RepeatedCompositeFieldContainer[NewsletterMetadata]
        """
        protobytes = await self.__client.GetSubscribedNewsletters(self.uuid)
        model = neonize_proto.GetSubscribedNewslettersReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetSubscribedNewslettersError(model.Error)
        return model.Newsletter

    async def get_user_devices(self, *jids: JID) -> RepeatedCompositeFieldContainer[JID]:
        """
        Retrieve devices associated with specified user JIDs.

        :param jids: Variable number of JIDs (Jabber Identifiers) of users.
        :type jids: JID
        :raises GetUserDevicesError: If there is an error retrieving user devices.
        :return: Devices associated with the specified user JIDs.
        :rtype: RepeatedCompositeFieldContainer[JID]
        """
        jids_ = neonize_proto.JIDArray(JIDS=jids).SerializeToString()
        protobytes = await self.__client.GetUserDevices(self.uuid, jids_, len(jids_))
        model = neonize_proto.GetUserDevicesreturnFunction.FromString(protobytes)
        if model.Error:
            raise GetUserDevicesError(model.Error)
        return model.JID

    async def get_blocklist(self, dhash: str = "") -> Blocklist:
        """Retrieves the blocklist from the client.

        :param dhash: Optional dhash from a previous blocklist response.
        :type dhash: str
        :return: Blocklist: The retrieved blocklist.
        :raises GetBlocklistError: If there was an error retrieving the blocklist.
        """
        protobytes = await self.__client.GetBlocklist(self.uuid, dhash.encode())
        model = neonize_proto.GetBlocklistReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetBlocklistError(model.Error)
        return model.Blocklist

    async def delete_media(
        self,
        media_type: MediaType,
        direct_path: str,
        enc_file_hash: bytes,
        enc_handle: str = "",
    ) -> None:
        """Delete media at the given direct path from WhatsApp servers.

        :param media_type: The media type.
        :type media_type: MediaType
        :param direct_path: The direct path returned by upload.
        :type direct_path: str
        :param enc_file_hash: The encrypted file hash.
        :type enc_file_hash: bytes
        :param enc_handle: Optional encrypted handle.
        :type enc_handle: str
        :raises DeleteMediaError: If deleting the media fails.
        """
        err = (
            await self.__client.DeleteMedia(
                self.uuid,
                media_type.value.encode(),
                direct_path.encode(),
                enc_file_hash,
                len(enc_file_hash),
                enc_handle.encode(),
            )
        ).decode()
        if err:
            raise DeleteMediaError(err)

    async def fetch_sticker_pack(self, pack_id: str) -> StickerPack:
        """Fetch a sticker pack by its ID.

        :param pack_id: The sticker pack identifier.
        :type pack_id: str
        :return: The fetched sticker pack.
        :rtype: StickerPack
        :raises FetchStickerPackError: If fetching the sticker pack fails.
        """
        protobytes = await self.__client.FetchStickerPack(self.uuid, pack_id.encode())
        model = neonize_proto.FetchStickerPackReturnFunction.FromString(protobytes)
        if model.Error:
            raise FetchStickerPackError(model.Error)
        return model.StickerPack

    async def get_bot_list_v2(self) -> RepeatedCompositeFieldContainer[BotListInfo]:
        """Retrieve the list of available WhatsApp bots.

        :return: List of bot entries.
        :rtype: RepeatedCompositeFieldContainer[BotListInfo]
        :raises GetBotListV2Error: If retrieving the bot list fails.
        """
        protobytes = await self.__client.GetBotListV2(self.uuid)
        model = neonize_proto.GetBotListV2ReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetBotListV2Error(model.Error)
        return model.Bots

    async def get_bot_profiles(
        self, bot_info: list[BotListInfo]
    ) -> RepeatedCompositeFieldContainer[BotProfileInfo]:
        """Retrieve detailed profiles for the given bots.

        :param bot_info: List of BotListInfo entries.
        :type bot_info: list[BotListInfo]
        :return: List of bot profile information.
        :rtype: RepeatedCompositeFieldContainer[BotProfileInfo]
        :raises GetBotProfilesError: If retrieving bot profiles fails.
        """
        arr_proto = neonize_proto.BotListInfoArray(Bots=bot_info).SerializeToString()
        protobytes = await self.__client.GetBotProfiles(self.uuid, arr_proto, len(arr_proto))
        model = neonize_proto.GetBotProfilesReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetBotProfilesError(model.Error)
        return model.Profiles

    async def get_order_details(self, order_id: str, token_base64: str) -> OrderDetails:
        """Fetch details of a WhatsApp Business order.

        :param order_id: Order ID from OrderMessage.
        :type order_id: str
        :param token_base64: Base64 token from OrderMessage.
        :type token_base64: str
        :return: Order details.
        :rtype: OrderDetails
        :raises GetOrderDetailsError: If fetching order details fails.
        """
        protobytes = await self.__client.GetOrderDetails(
            self.uuid, order_id.encode(), token_base64.encode()
        )
        model = neonize_proto.GetOrderDetailsReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetOrderDetailsError(model.Error)
        return model.OrderDetails

    async def decrypt_comment(self, message: neonize_proto.Message) -> Message:
        """Decrypt a comment message in a community announcement group.

        :param message: The incoming Message event protobuf.
        :type message: neonize_proto.Message
        :return: The decrypted E2E Message.
        :rtype: Message
        :raises DecryptCommentError: If decryption fails.
        """
        msg_proto = message.SerializeToString()
        protobytes = await self.__client.DecryptComment(self.uuid, msg_proto, len(msg_proto))
        model = BuildMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise DecryptCommentError(model.Error)
        return model.Message

    async def decrypt_reaction(self, message: neonize_proto.Message) -> ReactionMessage:
        """Decrypt a reaction message in a community announcement group.

        :param message: The incoming Message event protobuf.
        :type message: neonize_proto.Message
        :return: The decrypted ReactionMessage.
        :rtype: ReactionMessage
        :raises DecryptReactionError: If decryption fails.
        """
        msg_proto = message.SerializeToString()
        protobytes = await self.__client.DecryptReaction(self.uuid, msg_proto, len(msg_proto))
        model = neonize_proto.DecryptReactionReturnFunction.FromString(protobytes)
        if model.Error:
            raise DecryptReactionError(model.Error)
        return model.Reaction

    async def encrypt_comment(self, root_msg_info: MessageInfo, comment: Message) -> Message:
        """Encrypt a comment message for a community announcement group.

        :param root_msg_info: MessageInfo of the root message.
        :type root_msg_info: MessageInfo
        :param comment: The comment E2E Message to encrypt.
        :type comment: Message
        :return: The encrypted E2E Message.
        :rtype: Message
        :raises EncryptCommentError: If encryption fails.
        """
        info_proto = root_msg_info.SerializeToString()
        comment_proto = comment.SerializeToString()
        protobytes = await self.__client.EncryptComment(
            self.uuid, info_proto, len(info_proto), comment_proto, len(comment_proto)
        )
        model = BuildMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise EncryptCommentError(model.Error)
        return model.Message

    async def encrypt_reaction(
        self, root_msg_info: MessageInfo, reaction: ReactionMessage
    ) -> EncReactionMessage:
        """Encrypt a reaction message for a community announcement group.

        :param root_msg_info: MessageInfo of the root message.
        :type root_msg_info: MessageInfo
        :param reaction: The ReactionMessage to encrypt.
        :type reaction: ReactionMessage
        :return: The encrypted EncReactionMessage.
        :rtype: EncReactionMessage
        :raises EncryptReactionError: If encryption fails.
        """
        info_proto = root_msg_info.SerializeToString()
        reaction_proto = reaction.SerializeToString()
        protobytes = await self.__client.EncryptReaction(
            self.uuid, info_proto, len(info_proto), reaction_proto, len(reaction_proto)
        )
        model = neonize_proto.EncryptReactionReturnFunction.FromString(protobytes)
        if model.Error:
            raise EncryptReactionError(model.Error)
        return model.EncReaction

    async def encrypt_poll_vote(
        self, poll_info: MessageInfo, vote: PollVoteMessage
    ) -> PollUpdateMessage:
        """Encrypt a poll vote message.

        :param poll_info: MessageInfo of the poll creation message.
        :type poll_info: MessageInfo
        :param vote: The PollVoteMessage to encrypt.
        :type vote: PollVoteMessage
        :return: The encrypted PollUpdateMessage.
        :rtype: PollUpdateMessage
        :raises EncryptPollVoteError: If encryption fails.
        """
        info_proto = poll_info.SerializeToString()
        vote_proto = vote.SerializeToString()
        protobytes = await self.__client.EncryptPollVote(
            self.uuid, info_proto, len(info_proto), vote_proto, len(vote_proto)
        )
        model = neonize_proto.EncryptPollVoteReturnFunction.FromString(protobytes)
        if model.Error:
            raise EncryptPollVoteError(model.Error)
        return model.PollUpdate

    async def store_lid_pn_mapping(self, first: JID, second: JID) -> None:
        """Store a LID-PN JID mapping in the client store.

        :param first: First JID (LID or PN).
        :type first: JID
        :param second: Second JID (PN or LID).
        :type second: JID
        :raises StoreLIDPNMappingError: If storing the mapping fails.
        """
        first_proto = first.SerializeToString()
        second_proto = second.SerializeToString()
        err = (
            await self.__client.StoreLIDPNMapping(
                self.uuid, first_proto, len(first_proto), second_proto, len(second_proto)
            )
        ).decode()
        if err:
            raise StoreLIDPNMappingError(err)

    async def try_fetch_privacy_settings(self, ignore_cache: bool = False) -> PrivacySettings:
        """Fetch the user's privacy settings from cache or server.

        :param ignore_cache: If True, force fetching from server.
        :type ignore_cache: bool
        :return: The user's privacy settings.
        :rtype: PrivacySettings
        :raises TryFetchPrivacySettingsError: If fetching fails.
        """
        protobytes = await self.__client.TryFetchPrivacySettings(self.uuid, ignore_cache)
        model = neonize_proto.TryFetchPrivacySettingsReturnFunction.FromString(protobytes)
        if model.Error:
            raise TryFetchPrivacySettingsError(model.Error)
        return model.Settings

    async def mark_not_dirty(self, clean_type: str, timestamp: int) -> None:
        """Mark a dirty sync state type as clean.

        :param clean_type: Dirty type name (e.g. "account_sync", "groups").
        :type clean_type: str
        :param timestamp: Unix timestamp in seconds.
        :type timestamp: int
        :raises MarkNotDirtyError: If the operation fails.
        """
        err = (await self.__client.MarkNotDirty(self.uuid, clean_type.encode(), timestamp)).decode()
        if err:
            raise MarkNotDirtyError(err)

    async def send_media_retry_receipt(self, message_info: MessageInfo, media_key: bytes) -> None:
        """Request the primary device to re-upload media for a message.

        :param message_info: MessageInfo of the message with expired media.
        :type message_info: MessageInfo
        :param media_key: The media key bytes from the media message.
        :type media_key: bytes
        :raises SendMediaRetryReceiptError: If sending the receipt fails.
        """
        info_proto = message_info.SerializeToString()
        err = (
            await self.__client.SendMediaRetryReceipt(
                self.uuid, info_proto, len(info_proto), media_key, len(media_key)
            )
        ).decode()
        if err:
            raise SendMediaRetryReceiptError(err)

    async def build_unavailable_message_request(
        self, chat: JID, sender: JID, message_id: str
    ) -> Message:
        """Build a peer message requesting a copy of an undecryptable message.

        :param chat: Chat JID.
        :type chat: JID
        :param sender: Sender JID.
        :type sender: JID
        :param message_id: ID of the unavailable message.
        :type message_id: str
        :return: Built E2E Message ready for send_peer_message.
        :rtype: Message
        :raises BuildUnavailableMessageRequestError: If building fails.
        """
        chat_proto = chat.SerializeToString()
        sender_proto = sender.SerializeToString()
        protobytes = await self.__client.BuildUnavailableMessageRequest(
            self.uuid,
            chat_proto,
            len(chat_proto),
            sender_proto,
            len(sender_proto),
            message_id.encode(),
        )
        model = BuildMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise BuildUnavailableMessageRequestError(model.Error)
        return model.Message

    async def build_edit(self, chat: JID, message_id: str, new_content: Message) -> Message:
        """Build an edited message wrapper.

        :param chat: Chat JID.
        :type chat: JID
        :param message_id: ID of the message to edit.
        :type message_id: str
        :param new_content: New E2E message content.
        :type new_content: Message
        :return: Built E2E Message ready for send_message.
        :rtype: Message
        :raises BuildEditError: If building fails.
        """
        chat_proto = chat.SerializeToString()
        content_proto = new_content.SerializeToString()
        protobytes = await self.__client.BuildEdit(
            self.uuid,
            chat_proto,
            len(chat_proto),
            message_id.encode(),
            content_proto,
            len(content_proto),
        )
        model = BuildMessageReturnFunction.FromString(protobytes)
        if model.Error:
            raise BuildEditError(model.Error)
        return model.Message

    async def get_me(self) -> Device:
        """
        This method is used to get the device information associated with a given UUID.

        :return: It returns a Device object created from the byte string response from the client's GetMe method.
        :rtype: Device
        """
        protobytes = await self.__client.GetMe(self.uuid)
        result = Device.FromString(protobytes)
        return result

    async def get_contact_qr_link(self, revoke: bool = False) -> str:
        """
        This function returns a QR link for a specific contact. If the 'revoke' parameter is set to True,
        it revokes the existing QR link and generates a new one.

        :param revoke: If set to True, revokes the existing QR link and generates a new one. Defaults to False.
        :type revoke: bool, optional
        :raises GetContactQrLinkError: If there is an error in getting the QR link.
        :return: The QR link for the contact.
        :rtype: str
        """
        protobytes = await self.__client.GetContactQRLink(self.uuid, revoke)
        model = neonize_proto.GetContactQRLinkReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetContactQrLinkError(model.Error)
        return model.Link

    async def get_linked_group_participants(self, community: JID) -> neonize_proto.JIDArray:
        """Fetches the participants of a linked group in a community.

        :param community: The community in which the linked group belongs.
        :type community: JID
        :raises GetLinkedGroupParticipantsError: If there is an error while fetching the participants.
        :return: A list of participants in the linked group.
        :rtype: RepeatedCompositeFieldContainer[JID]
        """
        jidbyte = community.SerializeToString()
        protobytes = await self.__client.GetLinkedGroupsParticipants(
            self.uuid, jidbyte, len(jidbyte)
        )
        model = neonize_proto.ReturnFunctionWithError.FromString(protobytes)
        if model.Error:
            raise GetLinkedGroupParticipantsError(model.Error)
        return model.GetLinkedGroupsParticipants

    async def get_newsletter_info(self, jid: JID) -> neonize_proto.NewsletterMetadata:
        """
        Fetches the metadata of a specific newsletter using its JID.

        :param jid: The unique identifier of the newsletter
        :type jid: JID
        :raises GetNewsletterInfoError: If there is an error while fetching the newsletter information
        :return: The metadata of the requested newsletter
        :rtype: neonize_proto.NewsletterMetadata
        """
        jidbyte = jid.SerializeToString()
        protobytes = await self.__client.GetNewsletterInfo(self.uuid, jidbyte, len(jidbyte))
        model = neonize_proto.CreateNewsLetterReturnFunction.FromString(protobytes)
        if model.Error:
            raise GetNewsletterInfoError(model.Error)
        return model.NewsletterMetadata

    async def PairPhone(
        self,
        phone: str,
        show_push_notification: bool,
        client_name: ClientName = ClientName.LINUX,
        client_type: ClientType | None = None,
    ) -> str:
        """Pair a phone with the client and return the pairing code.

        :param phone: The phone number to be paired.
        :type phone: str
        :param show_push_notification: If true, a push notification will be shown on the paired phone.
        :type show_push_notification: bool
        :param client_name: The name of the client, defaults to LINUX.
        :type client_name: ClientName, optional
        :param client_type: The type of the client, defaults to None. If None, it will be set to FIREFOX or determined by the device properties.
        :type client_type: Optional[ClientType], optional
        :raises PairPhoneError: If an error occurs while pairing.
        :return: The pairing code to enter in WhatsApp mobile app.
        :rtype: str
        """

        if client_type is None:
            if self.device_props is None:
                client_type = ClientType.FIREFOX
            else:
                try:
                    client_type = ClientType(self.device_props.platformType)
                except ValueError:
                    client_type = ClientType.FIREFOX

        pl = neonize_proto.PairPhoneParams(
            phone=phone,
            clientDisplayName="%s (%s)" % (client_type.name, client_name.name),
            clientType=client_type.value,
            showPushNotification=show_push_notification,
        )
        payload = pl.SerializeToString()

        protobytes = await self.__client.PairPhone(self.uuid, payload, len(payload))
        model = neonize_proto.PairPhoneReturnFunction.FromString(protobytes)
        if model.Error:
            raise PairPhoneError(model.Error)
        return model.Code

    async def idle(self):
        """
        Idles the client
        """
        await self.connect_task

    async def stop(self):
        """
        Stops the client and disconnects from the WhatsApp servers.
        """
        await self.__client.Stop(self.uuid)

    async def get_message_for_retry(
        self, requester: JID, to: JID, message_id: str
    ) -> None | Message:
        """
        This function retrieves a specific message for retrying transmission.
        It communicates with a client to get the message using provided requester, recipient, and message ID.

        :param requester: The JID of the entity requesting the message.
        :type requester: JID
        :param to: The JID of the intended recipient of the message.
        :type to: JID
        :param message_id: The unique identifier of the message to be retrieved.
        :type message_id: str
        :return: The message to be retried if found, None otherwise.
        :rtype: Union[None, Message]
        """
        requester_buf = requester.SerializeToString()
        to_buf = to.SerializeToString()
        protobytes = await self.__client.GetMessageForRetry(
            self.uuid,
            requester_buf,
            len(requester_buf),
            to_buf,
            len(to_buf),
            message_id.encode(),
        )
        model = neonize_proto.GetMessageForRetryReturnFunction.FromString(protobytes)
        if model.Error:
            raise Exception(model.Error)
        if not model.isEmpty:
            return model.Message

    async def send_fb_message(
        self,
        to: JID,
        message: ConsumerApplication,
        metadata: MessageApplication.Metadata,
        extra: SendRequestExtra,
    ):
        """Sends a native consumer-application message with custom metadata.

        This is a low-level API intended for advanced use cases such as
        interactive business messages; most bots should prefer
        :meth:`send_message` instead.

        :param to: The JID (Jabber Identifier) of the recipient.
        :type to: JID
        :param message: The consumer-application protobuf message to send.
        :type message: ConsumerApplication
        :param metadata: Application metadata describing how the message is handled.
        :type metadata: MessageApplication.Metadata
        :param extra: Extra send-request options such as peer-message flag or timeout.
        :type extra: SendRequestExtra
        :raises SendMessageError: If the message could not be delivered.
        """
        to_buff = to.SerializeToString()
        message_buff = message.SerializeToString()
        metadata_buff = metadata.SerializeToString()
        extra_buff = extra.SerializeToString()
        protobytes = await self.__client.SendFBMessage(
            self.uuid,
            to_buff,
            len(to_buff),
            message_buff,
            len(message_buff),
            metadata_buff,
            len(metadata_buff),
            extra_buff,
            len(extra_buff),
        )
        result = SendMessageReturnFunction.FromString(protobytes)
        if result.Error:
            raise SendMessageError(result.Error)
        return result.SendResponse

    async def send_presence(self, presence: Presence):
        """Broadcasts the presence status of the connected account.

        :param presence: Presence to broadcast, e.g. ``Presence.AVAILABLE``.
        :type presence: Presence
        :raises SendPresenceError: If the presence update fails.
        """
        response = await self.__client.SendPresence(self.uuid, presence.value)
        if response:
            raise SendPresenceError(response)

    async def set_proxy_address(
        self,
        proxy_address: str | None,
        no_websocket: bool = False,
        only_login: bool = False,
        no_media: bool = False,
    ) -> None:
        """Configure proxy settings on an already-connected client.

        :param proxy_address: Proxy URL (e.g. ``socks5://host:port``), or None to clear.
        :type proxy_address: str | None
        :param no_websocket: If True, don't proxy WebSocket traffic.
        :type no_websocket: bool
        :param only_login: If True, only use proxy during login.
        :type only_login: bool
        :param no_media: If True, don't proxy media downloads/uploads.
        :type no_media: bool
        :raises SetProxyAddressError: If the proxy configuration fails.
        """
        c_settings = ProxySettings(
            proxy_address=proxy_address or "",
            no_websocket=no_websocket,
            only_login=only_login,
            no_media=no_media,
        )._to_c_struct()
        response = await self.__client.SetProxyAddress(
            self.uuid,
            ctypes.byref(c_settings),
        )
        if response:
            raise SetProxyAddressError(response.decode())

    async def decrypt_poll_vote(self, message: neonize_proto.Message) -> PollVoteMessage:
        """Decrypt PollMessage"""
        msg_buff = message.SerializeToString()
        protobytes = await self.__client.DecryptPollVote(self.uuid, msg_buff, len(msg_buff))
        model = ReturnFunctionWithError.FromString(protobytes)
        if model.Error:
            raise DecryptPollVoteError(model.Error)
        return model.PollVoteMessage

    async def connect(self, proxy_settings: ProxySettings | None = None):
        """Establishes a connection to the WhatsApp servers.

        :param proxy_settings: Optional proxy configuration. Pass ``None`` to connect without a proxy.
        :type proxy_settings: ProxySettings | None
        :raises NeonizeError: If connection setup fails.
        """
        return await self.connect_with_proxy(proxy_settings)

    async def connect_with_proxy(self, proxy_settings: ProxySettings | None = None):
        """Establishes a connection to the WhatsApp servers.

        :param proxy_settings: Optional proxy configuration. Pass ``None`` to connect without a proxy.
        :type proxy_settings: ProxySettings | None
        :raises NeonizeError: If connection setup fails.
        """
        from ..utils.ffmpeg import check_ffmpeg_available

        check_ffmpeg_available()
        self.loop = asyncio.get_running_loop()
        _events_module.set_event_loop(self.loop)
        # Convert the list of functions to a bytearray
        d = bytearray(list(self.event.list_func))
        _log_.debug("🔒 Attempting to connect to the WhatsApp servers.")
        # Set device properties
        deviceprops = (
            DeviceProps(os="Neonize", platformType=DeviceProps.SAFARI)
            if self.device_props is None
            else self.device_props
        ).SerializeToString()

        jidbuf_size = 0
        jidbuf = b""
        if self.jid:
            jidbuf = self.jid.SerializeToString()
            jidbuf_size = len(jidbuf)

        # Convert dataclass → ctypes struct; None stays None (→ NULL in C)
        proxy_ref = None
        c_settings = None
        if proxy_settings is not None:
            c_settings = proxy_settings._to_c_struct()
            proxy_ref = ctypes.byref(c_settings)

        subscriber_buf = (ctypes.c_char * len(self.event.list_func)).from_buffer(d)
        qr_cb = persistent_callback(func_string, self.__onQr)
        login_cb = persistent_callback(func_string, self.__onLoginStatus)
        event_cb = persistent_callback(func_callback_bytes, self.event.execute)
        log_cb = LOG_CALLBACK

        self._connect_refs = (
            qr_cb,
            login_cb,
            event_cb,
            log_cb,
            subscriber_buf,
            d,
            c_settings,
        )

        # Initiate connection to the server
        async def _connect_and_check():
            try:
                err = await self.__client.Neonize(
                    self.name.encode(),
                    self.uuid,
                    jidbuf,
                    jidbuf_size,
                    int(self.new_device),
                    LogLevel.from_logging(log.level).level,
                    qr_cb,
                    login_cb,
                    event_cb,
                    log_cb,
                    subscriber_buf,
                    len(d),
                    deviceprops,
                    len(deviceprops),
                    b"",
                    0,
                    proxy_ref,
                )
            except asyncio.CancelledError:
                # Neonize() is a blocking Go call dispatched to a non-daemon
                # ThreadPoolExecutor thread via asyncio.to_thread; it only
                # returns once the Go-side context is cancelled. Cancelling
                # this task -- which is what asyncio.run() does on a
                # KeyboardInterrupt -- unblocks this coroutine but cannot stop
                # the worker thread. Without signalling Go, that thread runs
                # forever and interpreter shutdown hangs joining it. Tell Go to
                # stop so Neonize() returns and the worker thread can exit.
                gocode.Stop(self.uuid)
                raise
            if err:
                raise NeonizeError(err.decode())

        self.connect_task = self.loop.create_task(_connect_and_check())
        return self.connect_task

    async def disconnect(self) -> None:
        """
        Disconnect the client
        """
        await self.__client.Disconnect(self.uuid)


class ClientFactory:
    def __init__(self, database_name: str = "neonize.db") -> None:
        """
        This class is used to create new instances of the client.
        """
        self.database_name = database_name
        self.clients: list[NewAClient] = []
        self.event = EventsManager(self)
        self.loop: asyncio.AbstractEventLoop | None = None

    @staticmethod
    def get_all_devices_from_db(db: str) -> list[Device]:
        """
        Retrieves all devices associated with the current account.
        :param db: The name of the database to retrieve the devices from.
        :return: A list of Device-like objects representing all associated devices.
        :rtype: List[neonize_proto.Device]
        """
        cb_ref = LOG_CALLBACK
        c_string = gocode.GetAllDevices(db.encode(), cb_ref).decode()
        if not c_string:
            return []

        devices: list[Device] = []

        for device_str in c_string.split("|\u0001|"):
            id, push_name, bussniess_name, initialized = device_str.split(",")
            id, server = id.split("@")
            jid = build_jid(id, server)

            device = Device(
                JID=jid,
                PushName=push_name,
                BussinessName=bussniess_name,
                Initialized=initialized == "true",
            )
            devices.append(device)

        return devices

    def get_all_devices(self) -> list[Device]:
        """Retrieves all devices associated with the current account from the database."""
        return self.get_all_devices_from_db(self.database_name)

    @staticmethod
    async def stop():
        """
        Stops all clients and disconnects from the WhatsApp servers.
        """
        await async_gocode.StopAll()

    def new_client(
        self,
        jid: JID | None = None,
        uuid: str | None = None,
        props: DeviceProps | None = None,
        new_device: bool = False,
    ) -> NewAClient:
        """
        This function creates a new instance of the client. If the jid parameter is not provided, a new client will be created.
        :param name: The name of the client.
        :type name: str
        :param uuid: The unique identifier of the client.
        :type uuid: str
        :param jid: The JID of the client.
        :type jid: JID
        :param props: The device properties of the client.
        :type props: Optional[DeviceProps]
        """

        if jid is None and uuid is None:
            # you must at least provide a uuid to make sure the client is
            # unique
            raise Exception("JID and UUID cannot be none")

        client = NewAClient(self.database_name, jid, props, uuid, new_device)
        client.event.list_func = self.event.list_func
        self.clients.append(client)
        return client

    async def run(self):
        """Connects every client managed by this factory concurrently.

        The running event loop is captured and shared with the events module so
        callbacks are dispatched on it. Use :meth:`idle_all` afterwards to keep
        receiving events.

        :return: Results of every client's ``connect()`` coroutine, in registration order.
        :rtype: List[Any]
        """
        self.loop = asyncio.get_running_loop()
        _events_module.set_event_loop(self.loop)
        return await asyncio.gather(*[client.connect() for client in self.clients])
