import ctypes
import ctypes.util
import logging
import os
import weakref
from dataclasses import dataclass
from pathlib import Path
from platform import machine, system
from typing import Any

from .download import __GONEONIZE_VERSION__, download
from .utils.log import log_whatsmeow
from .utils.platform import detect_linux_libc, generated_name

_log = logging.getLogger(__name__)

func_string = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)  # qr
func = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_bool)  # blocking
func_bytes = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)  # status
func_callback_bytes = ctypes.CFUNCTYPE(
    None, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int
)  # callback_bytes

func_callback_bytes2 = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int)  # callback_bytes

# ponytail: thunks handed to Go are never freed -- Go goroutines may still call
# them after Neonize() returns or the client is GC'd (#202). Each thunk holds
# only a weak ref to its target, so the client itself is still collected; the
# leak is one small thunk per connect.
_LIVE_CALLBACKS: list[Any] = []


def persistent_callback(cfunctype: Any, method: Any) -> Any:
    """Wrap a bound method in a ctypes thunk that outlives its owner."""
    ref = weakref.WeakMethod(method)

    def call(*args):
        target = ref()
        if target is not None:
            target(*args)

    thunk = cfunctype(call)
    _LIVE_CALLBACKS.append(thunk)
    return thunk


# Module-level, so Go's stored logger callback can never dangle (#202).
LOG_CALLBACK = func_callback_bytes2(log_whatsmeow)


def _ensure_supported_linux_libc() -> None:
    if system() == "Linux" and detect_linux_libc() == "musl":
        raise OSError(
            f"Unsupported Linux libc 'musl' (os={system()}, arch={machine()}): "
            "musl libc does not support dlopen() on Go -buildmode=c-shared libraries "
            "(STATIC_TLS). Use a glibc-based Linux distribution or container image "
            "(e.g. python:3.12-slim-bookworm or ubuntu)."
        )


def load_goneonize():
    _ensure_supported_linux_libc()
    last_error: Exception | None = None
    binary_name = generated_name()
    binary_path = Path(__file__).parent / binary_name
    for attempt in range(1, 4):
        try:
            gocode = ctypes.CDLL(str(binary_path))
            gocode.GetVersion.restype = ctypes.c_char_p
            loaded_version = gocode.GetVersion().decode()
            if loaded_version != __GONEONIZE_VERSION__:
                raise RuntimeError(
                    f"goneonize version mismatch: found {loaded_version}, "
                    f"expected {__GONEONIZE_VERSION__}. "
                    f"Delete {binary_path} and re-run to re-download."
                )
            _log.debug("loaded goneonize %s (attempt %d)", loaded_version, attempt)
            return gocode
        except OSError as exc:
            is_linux = system() == "Linux"
            libc_name = detect_linux_libc() if is_linux else ""
            libc_info = f", libc={libc_name}" if is_linux else ""
            _log.warning(
                "attempt %d/3: failed to load %s (os=%s, arch=%s%s): %s",
                attempt,
                binary_name,
                system(),
                machine(),
                libc_info,
                exc,
            )
            hint = (
                "musl libc does not support dlopen() on Go -buildmode=c-shared libraries "
                "(STATIC_TLS); use a glibc-based Linux image (e.g. debian-slim or ubuntu)."
                if libc_name == "musl"
                else "If this is a libc compatibility issue, build from source with "
                "'CGO_ENABLED=1 uv run task build goneonize'."
            )
            raise OSError(
                f"Failed to load native library '{binary_name}' "
                f"(os={system()}, arch={machine()}{libc_info}): {exc}. {hint}"
            ) from exc
        except Exception as exc:
            last_error = exc
            _log.info(
                "attempt %d/3: version mismatch or missing binary, downloading...",
                attempt,
            )
            try:
                download()
            except Exception as dl_exc:
                _log.warning("download attempt %d failed: %s", attempt, dl_exc)
    raise RuntimeError(
        f"failed to load goneonize after 3 attempts; last error: {last_error}. "
        f"Ensure that the platform '{binary_name}' is supported and that "
        f"no firewall is blocking downloads from GitHub."
    )


class Bytes(ctypes.Structure):
    # Go returns raw binary buffers that may contain NUL bytes. Do not use
    # c_char_p here because ctypes treats it as a NUL-terminated C string and
    # can truncate/corrupt media bytes such as JPEG/PNG downloads.
    _fields_ = [("ptr", ctypes.c_void_p), ("size", ctypes.c_size_t)]

    def get_bytes(self):
        return ctypes.string_at(self.ptr, self.size)


class _CProxySettings(ctypes.Structure):
    """Internal ctypes struct that mirrors C.struct_ProxySettings in cstruct.h.
    Do not use directly — use :class:`ProxySettings` dataclass instead.
    """

    _fields_ = [
        ("proxyAddress", ctypes.c_char_p),
        ("noWebsocket", ctypes.c_bool),
        ("onlyLogin", ctypes.c_bool),
        ("noMedia", ctypes.c_bool),
    ]


@dataclass
class ProxySettings:
    """Proxy configuration for the WhatsApp client.

    Example::

        # Connect with a SOCKS5 proxy
        proxy = ProxySettings(proxy_address="socks5://127.0.0.1:1080")
        client.connect(proxy)

        # Proxy only during login, skip media traffic
        proxy = ProxySettings(
            proxy_address="http://proxy.example.com:8080",
            only_login=True,
            no_media=True,
        )
        client.connect(proxy)
    """

    proxy_address: str
    """Proxy URL, e.g. ``socks5://host:port`` or ``http://host:port``."""

    no_websocket: bool = False
    """If True, don't route WebSocket traffic through the proxy."""

    only_login: bool = False
    """If True, only use the proxy during the login/pairing phase."""

    no_media: bool = False
    """If True, don't route media uploads/downloads through the proxy."""

    def _to_c_struct(self) -> "_CProxySettings":
        """Convert this dataclass into the internal ctypes struct for CGO."""
        return _CProxySettings(
            proxyAddress=self.proxy_address.encode(),
            noWebsocket=self.no_websocket,
            onlyLogin=self.only_login,
            noMedia=self.no_media,
        )


if not os.environ.get("SPHINX"):
    _ensure_supported_linux_libc()
    if not (Path(__file__).parent / generated_name()).exists():
        download()
    file_ext = "dll" if system() == "Windows" else "so"
    root_dir = os.path.abspath(os.path.dirname(__file__))
    gocode = load_goneonize()

    gocode.Neonize.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        func_string,
        func_string,
        func_callback_bytes,
        func_callback_bytes2,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.POINTER(_CProxySettings),
    ]
    gocode.Neonize.restype = ctypes.c_void_p
    gocode.GetLIDFromPN.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetLIDFromPN.restype = ctypes.POINTER(Bytes)
    gocode.GetPNFromLID.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetPNFromLID.restype = ctypes.POINTER(Bytes)
    gocode.PinMessage.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.PinMessage.restype = ctypes.POINTER(Bytes)
    gocode.Upload.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gocode.TestStruct.argtypes = []
    gocode.TestStruct.restype = ctypes.POINTER(Bytes)
    gocode.Upload.restype = ctypes.POINTER(Bytes)
    gocode.UploadNewsletter.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gocode.UploadNewsletter.restype = ctypes.POINTER(Bytes)
    gocode.DownloadAny.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.DownloadAny.restype = ctypes.POINTER(Bytes)
    gocode.DownloadAnyToFile.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.DownloadAnyToFile.restype = ctypes.c_void_p
    gocode.DownloadMediaWithPath.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.DownloadMediaWithPath.restype = ctypes.POINTER(Bytes)
    gocode.GetGroupInfo.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetGroupInfo.restype = ctypes.POINTER(Bytes)
    gocode.SetGroupPhoto.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SetGroupPhoto.restype = ctypes.POINTER(Bytes)
    gocode.SetProfilePhoto.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SetProfilePhoto.restype = ctypes.POINTER(Bytes)
    gocode.LeaveGroup.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.LeaveGroup.restype = ctypes.c_void_p
    gocode.SetGroupName.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.SetGroupName.restype = ctypes.c_void_p
    gocode.RejectCall.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.RejectCall.restype = ctypes.c_void_p
    gocode.GetGroupInviteLink.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.GetGroupInviteLink.restype = ctypes.POINTER(Bytes)
    gocode.JoinGroupWithLink.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.JoinGroupWithLink.restype = ctypes.POINTER(Bytes)
    gocode.SendMessage.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SendMessage.restype = ctypes.POINTER(Bytes)
    gocode.SendSPRMessage.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.SendSPRMessage.restype = ctypes.POINTER(Bytes)
    gocode.SendChatPresence.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gocode.SendChatPresence.restype = ctypes.c_void_p
    gocode.BuildRevoke.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.BuildRevoke.restype = ctypes.POINTER(Bytes)
    gocode.SendPeerMessage.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SendPeerMessage.restype = ctypes.POINTER(Bytes)
    gocode.RequestHistorySync.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_longlong,
        ctypes.c_int,
    ]
    gocode.RequestHistorySync.restype = ctypes.POINTER(Bytes)
    gocode.CreateGroup.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.CreateGroup.restype = ctypes.POINTER(Bytes)
    gocode.GenerateMessageID.argtypes = [ctypes.c_char_p]
    gocode.GenerateMessageID.restype = ctypes.c_void_p
    gocode.IsOnWhatsApp.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.IsOnWhatsApp.restype = ctypes.POINTER(Bytes)
    gocode.IsConnected.argtypes = [ctypes.c_char_p]
    gocode.IsConnected.restype = ctypes.c_bool
    gocode.IsLoggedIn.argtypes = [ctypes.c_char_p]
    gocode.IsLoggedIn.restype = ctypes.c_bool
    gocode.GetUserInfo.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetUserInfo.restype = ctypes.POINTER(Bytes)
    gocode.GetMe.argtypes = [ctypes.c_char_p]
    gocode.GetMe.restype = ctypes.POINTER(Bytes)
    gocode.BuildPollVoteCreation.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gocode.BuildPollVoteCreation.restype = ctypes.POINTER(Bytes)
    gocode.BuildPollVote.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.BuildPollVote.restype = ctypes.POINTER(Bytes)
    gocode.BuildReaction.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.BuildReaction.restype = ctypes.POINTER(Bytes)
    gocode.CreateNewsletter.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.CreateNewsletter.restype = ctypes.POINTER(Bytes)
    gocode.FollowNewsletter.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.FollowNewsletter.restype = ctypes.c_void_p
    gocode.GetBlocklist.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.GetBlocklist.restype = ctypes.POINTER(Bytes)
    gocode.GetContactQRLink.argtypes = [ctypes.c_char_p, ctypes.c_bool]
    gocode.GetContactQRLink.restype = ctypes.POINTER(Bytes)
    gocode.GetGroupInfoFromInvite.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.GetGroupInfoFromInvite.restype = ctypes.POINTER(Bytes)
    gocode.GetGroupInfoFromLink.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.GetGroupInfoFromLink.restype = ctypes.POINTER(Bytes)
    gocode.GetGroupRequestParticipants.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.GetGroupRequestParticipants.restype = ctypes.POINTER(Bytes)
    gocode.GetJoinedGroups.argtypes = [ctypes.c_char_p]
    gocode.GetJoinedGroups.restype = ctypes.POINTER(Bytes)
    gocode.GetLinkedGroupsParticipants.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.GetLinkedGroupsParticipants.restype = ctypes.POINTER(Bytes)
    gocode.GetNewsletterInfo.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetNewsletterInfo.restype = ctypes.POINTER(Bytes)
    gocode.GetNewsletterInfoWithInvite.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.GetNewsletterInfoWithInvite.restype = ctypes.POINTER(Bytes)
    gocode.GetNewsletterMessageUpdate.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gocode.GetNewsletterMessageUpdate.restype = ctypes.POINTER(Bytes)
    gocode.GetNewsletterMessages.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
    ]
    gocode.GetNewsletterMessages.restype = ctypes.POINTER(Bytes)
    gocode.GetPrivacySettings.argtypes = [ctypes.c_char_p]
    gocode.GetPrivacySettings.restype = ctypes.POINTER(Bytes)
    gocode.GetProfilePicture.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.GetProfilePicture.restype = ctypes.POINTER(Bytes)
    gocode.GetBusinessProfile.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.GetBusinessProfile.restype = ctypes.POINTER(Bytes)
    gocode.GetStatusPrivacy.argtypes = [ctypes.c_char_p]
    gocode.GetStatusPrivacy.restype = ctypes.POINTER(Bytes)
    gocode.GetSubGroups.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetSubGroups.restype = ctypes.POINTER(Bytes)
    gocode.GetSubscribedNewsletters.argtypes = [ctypes.c_char_p]
    gocode.GetSubscribedNewsletters.restype = ctypes.POINTER(Bytes)
    gocode.GetUserDevices.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetUserDevices.restype = ctypes.POINTER(Bytes)
    gocode.JoinGroupWithInvite.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.JoinGroupWithInvite.restype = ctypes.c_void_p
    gocode.LinkGroup.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.LinkGroup.restype = ctypes.c_void_p
    gocode.Logout.argtypes = [ctypes.c_char_p]
    gocode.Logout.restype = ctypes.c_void_p
    gocode.MarkRead.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.MarkRead.restype = ctypes.c_void_p
    gocode.NewsletterMarkViewed.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.NewsletterMarkViewed.restype = ctypes.c_void_p
    gocode.NewsletterSendReaction.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.NewsletterSendReaction.restype = ctypes.c_void_p
    gocode.NewsletterSubscribeLiveUpdates.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.NewsletterSubscribeLiveUpdates.restype = ctypes.POINTER(Bytes)
    gocode.NewsletterToggleMute.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.NewsletterToggleMute.restype = ctypes.c_void_p
    gocode.Disconnect.argtypes = [ctypes.c_char_p]
    gocode.Disconnect.restype = None
    gocode.ResolveContactQRLink.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.ResolveContactQRLink.restype = ctypes.POINTER(Bytes)
    gocode.ResolveBusinessMessageLink.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.ResolveBusinessMessageLink.restype = ctypes.POINTER(Bytes)
    gocode.PairPhone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.PairPhone.restype = ctypes.POINTER(Bytes)
    gocode.SendAppState.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.SendAppState.restype = ctypes.c_void_p
    gocode.FetchAppState.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.FetchAppState.restype = ctypes.c_void_p
    gocode.RequestAppStateRecovery.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.RequestAppStateRecovery.restype = ctypes.c_void_p
    gocode.SetDefaultDisappearingTimer.argtypes = [ctypes.c_char_p, ctypes.c_int64]
    gocode.SetDefaultDisappearingTimer.restype = ctypes.c_void_p
    gocode.SetDisappearingTimer.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_int64,
        ctypes.c_int64,
    ]
    gocode.SetDisappearingTimer.restype = ctypes.c_void_p
    gocode.SetForceActiveDeliveryReceipts.argtypes = [ctypes.c_char_p, ctypes.c_bool]
    gocode.SetForceActiveDeliveryReceipts.restype = None
    gocode.SetGroupAnnounce.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.SetGroupAnnounce.restype = ctypes.c_void_p
    gocode.SetGroupLocked.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.SetGroupLocked.restype = ctypes.c_void_p
    gocode.SetGroupJoinApprovalMode.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.SetGroupJoinApprovalMode.restype = ctypes.c_void_p
    gocode.SetGroupMemberAddMode.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.SetGroupMemberAddMode.restype = ctypes.c_void_p
    gocode.UpdateGroupRequestParticipants.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.UpdateGroupRequestParticipants.restype = ctypes.POINTER(Bytes)
    gocode.SetGroupTopic.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.SetGroupTopic.restype = ctypes.c_void_p
    gocode.SetPrivacySetting.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.SetPrivacySetting.restype = ctypes.POINTER(Bytes)
    gocode.SetPassive.argtypes = [ctypes.c_char_p, ctypes.c_bool]
    gocode.SetPassive.restype = ctypes.c_void_p
    gocode.SetStatusMessage.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SetStatusMessage.restype = ctypes.c_void_p
    gocode.SubscribePresence.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.SubscribePresence.restype = ctypes.c_void_p
    gocode.UnfollowNewsletter.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.UnfollowNewsletter.restype = ctypes.c_void_p
    gocode.UnlinkGroup.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.UnlinkGroup.restype = ctypes.c_void_p
    gocode.UpdateBlocklist.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.UpdateBlocklist.restype = ctypes.POINTER(Bytes)
    gocode.UpdateGroupParticipants.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.UpdateGroupParticipants.restype = ctypes.POINTER(Bytes)
    gocode.GetMessageForRetry.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.GetMessageForRetry.restype = ctypes.POINTER(Bytes)
    gocode.PutPushName.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.PutPushName.restype = ctypes.POINTER(Bytes)
    gocode.PutContactName.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    gocode.PutContactName.restype = ctypes.c_void_p
    gocode.PutAllContactNames.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.PutAllContactNames.restype = ctypes.c_void_p
    gocode.GetContact.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetContact.restype = ctypes.POINTER(Bytes)
    gocode.GetAllContacts.argtypes = [ctypes.c_char_p]
    gocode.GetAllContacts.restype = ctypes.POINTER(Bytes)
    gocode.PutMutedUntil.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_float,
    ]
    gocode.PutMutedUntil.restype = ctypes.c_void_p
    gocode.PutPinned.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.PutPinned.restype = ctypes.c_void_p
    gocode.PutArchived.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_bool,
    ]
    gocode.PutArchived.restype = ctypes.c_void_p
    gocode.GetChatSettings.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetChatSettings.restype = ctypes.POINTER(Bytes)
    gocode.GetAllDevices.argtypes = [ctypes.c_char_p, func_callback_bytes2]
    gocode.GetAllDevices.restype = ctypes.c_void_p
    gocode.SendFBMessage.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SendFBMessage.restype = ctypes.POINTER(Bytes)
    gocode.SendPresence.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.SendPresence.restype = ctypes.c_void_p
    gocode.DecryptPollVote.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.DecryptPollVote.restype = ctypes.POINTER(Bytes)
    gocode.Stop.argtypes = [ctypes.c_char_p]
    gocode.Stop.restype = None
    gocode.StopAll.argtypes = []
    gocode.StopAll.restype = None
    gocode.FreeBytesStruct.argtypes = [ctypes.POINTER(Bytes)]
    gocode.FreeBytesStruct.restype = None

    gocode.FreeString.argtypes = [ctypes.c_void_p]
    gocode.FreeString.restype = None

    gocode.DeleteMedia.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.DeleteMedia.restype = ctypes.c_void_p
    gocode.FetchStickerPack.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.FetchStickerPack.restype = ctypes.POINTER(Bytes)
    gocode.GetBotListV2.argtypes = [ctypes.c_char_p]
    gocode.GetBotListV2.restype = ctypes.POINTER(Bytes)
    gocode.GetBotProfiles.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.GetBotProfiles.restype = ctypes.POINTER(Bytes)
    gocode.GetOrderDetails.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
    gocode.GetOrderDetails.restype = ctypes.POINTER(Bytes)
    gocode.DecryptComment.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.DecryptComment.restype = ctypes.POINTER(Bytes)
    gocode.DecryptReaction.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
    gocode.DecryptReaction.restype = ctypes.POINTER(Bytes)
    gocode.EncryptComment.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.EncryptComment.restype = ctypes.POINTER(Bytes)
    gocode.EncryptReaction.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.EncryptReaction.restype = ctypes.POINTER(Bytes)
    gocode.EncryptPollVote.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.EncryptPollVote.restype = ctypes.POINTER(Bytes)
    gocode.StoreLIDPNMapping.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.StoreLIDPNMapping.restype = ctypes.c_void_p
    gocode.TryFetchPrivacySettings.argtypes = [ctypes.c_char_p, ctypes.c_bool]
    gocode.TryFetchPrivacySettings.restype = ctypes.POINTER(Bytes)
    gocode.MarkNotDirty.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_longlong]
    gocode.MarkNotDirty.restype = ctypes.c_void_p
    gocode.SendMediaRetryReceipt.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.SendMediaRetryReceipt.restype = ctypes.c_void_p
    gocode.BuildUnavailableMessageRequest.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
    ]
    gocode.BuildUnavailableMessageRequest.restype = ctypes.POINTER(Bytes)
    gocode.BuildEdit.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    gocode.BuildEdit.restype = ctypes.POINTER(Bytes)

    def consume_cstring(result, func, arguments):
        """ctypes errcheck for FFI functions returning a Go-allocated ``*C.char``.

        Copies the string into ``bytes`` -- exactly what a ``c_char_p`` restype
        used to yield, so callers are unaffected -- then frees the C allocation
        via ``FreeString``. Without this the Go ``C.CString`` is leaked on every
        call: a ``c_char_p`` restype copies the bytes and discards the pointer,
        leaving the allocation unreachable.
        """
        if not result:
            return b""
        try:
            return ctypes.string_at(result)
        finally:
            gocode.FreeString(result)

    def consume_bytes_struct(result, func, arguments):
        """ctypes errcheck for FFI functions returning a Go-allocated
        ``*C.struct_BytesReturn``.

        Copies the binary payload into a Python ``bytes`` object, then
        **unconditionally** frees both the inner ``data`` buffer and the struct
        itself via ``FreeBytesStruct`` inside a ``finally`` block.  This
        guarantees zero C-heap leaks even when:

        * An exception is raised during protobuf deserialization,
        * An ``asyncio`` task is cancelled while awaiting ``to_thread``,
        * Any other unexpected error interrupts the caller.
        """
        if not result:
            return b""
        try:
            contents = result.contents
            if not contents.ptr or contents.size == 0:
                return b""
            return ctypes.string_at(contents.ptr, contents.size)
        finally:
            gocode.FreeBytesStruct(result)

    gocode.SetPushName.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    gocode.SetPushName.restype = ctypes.c_void_p
    gocode.SetProxyAddress.argtypes = [ctypes.c_char_p, ctypes.POINTER(_CProxySettings)]
    gocode.SetProxyAddress.restype = ctypes.c_void_p
    gocode.SetProxyAddress.errcheck = consume_cstring

    # FFI functions that return a Go-allocated C string. Each is declared
    # ``restype = ctypes.c_void_p`` above so the raw pointer survives the call;
    # ``consume_cstring`` then reads and frees it. Keep this list in sync with
    # those declarations. (GetVersion is intentionally excluded: it is called
    # once during bootstrap, so its one-off leak is negligible and freeing it
    # is kept out of the binary-loading path.)
    for _string_returning_func in (
        "Neonize",
        "LeaveGroup",
        "SetGroupName",
        "RejectCall",
        "SendChatPresence",
        "GenerateMessageID",
        "FollowNewsletter",
        "JoinGroupWithInvite",
        "LinkGroup",
        "Logout",
        "MarkRead",
        "NewsletterMarkViewed",
        "NewsletterSendReaction",
        "NewsletterToggleMute",
        "SendAppState",
        "FetchAppState",
        "RequestAppStateRecovery",
        "SetDefaultDisappearingTimer",
        "SetDisappearingTimer",
        "SetGroupAnnounce",
        "SetGroupLocked",
        "SetGroupJoinApprovalMode",
        "SetGroupMemberAddMode",
        "SetGroupTopic",
        "SetPassive",
        "SetStatusMessage",
        "SubscribePresence",
        "UnfollowNewsletter",
        "UnlinkGroup",
        "PutContactName",
        "PutAllContactNames",
        "PutMutedUntil",
        "PutPinned",
        "PutArchived",
        "GetAllDevices",
        "SendPresence",
        "SetPushName",
        "DeleteMedia",
        "StoreLIDPNMapping",
        "MarkNotDirty",
        "SendMediaRetryReceipt",
        "DownloadAnyToFile",
    ):
        getattr(gocode, _string_returning_func).errcheck = consume_cstring

    # Attach consume_bytes_struct errcheck to every FFI function returning POINTER(Bytes).
    # After this, callers receive a plain ``bytes`` object and the C-heap struct is freed automatically.
    for _bytes_returning_func in (
        "DecryptPollVote",
        "SendFBMessage",
        "GetLIDFromPN",
        "GetPNFromLID",
        "PinMessage",
        "TestStruct",
        "Upload",
        "UploadNewsletter",
        "DownloadAny",
        "DownloadMediaWithPath",
        "GetGroupInfo",
        "SetGroupPhoto",
        "SetProfilePhoto",
        "GetGroupInviteLink",
        "JoinGroupWithLink",
        "SendMessage",
        "SendSPRMessage",
        "BuildRevoke",
        "SendPeerMessage",
        "RequestHistorySync",
        "CreateGroup",
        "IsOnWhatsApp",
        "GetUserInfo",
        "GetMe",
        "BuildPollVoteCreation",
        "BuildPollVote",
        "BuildReaction",
        "CreateNewsletter",
        "GetBlocklist",
        "GetContactQRLink",
        "GetGroupInfoFromInvite",
        "GetGroupInfoFromLink",
        "GetGroupRequestParticipants",
        "GetJoinedGroups",
        "GetLinkedGroupsParticipants",
        "GetNewsletterInfo",
        "GetNewsletterInfoWithInvite",
        "GetNewsletterMessageUpdate",
        "GetNewsletterMessages",
        "GetPrivacySettings",
        "GetProfilePicture",
        "GetStatusPrivacy",
        "GetSubGroups",
        "GetSubscribedNewsletters",
        "GetUserDevices",
        "NewsletterSubscribeLiveUpdates",
        "ResolveContactQRLink",
        "ResolveBusinessMessageLink",
        "PairPhone",
        "SetPrivacySetting",
        "UpdateBlocklist",
        "UpdateGroupParticipants",
        "UpdateGroupRequestParticipants",
        "GetMessageForRetry",
        "PutPushName",
        "GetContact",
        "GetAllContacts",
        "GetChatSettings",
        "Download",
        "GetBusinessProfile",
        "GetStatus",
        "NewsletterCreate",
        "NewsletterGetMetadata",
        "FetchStickerPack",
        "GetBotListV2",
        "GetBotProfiles",
        "GetOrderDetails",
        "DecryptComment",
        "DecryptReaction",
        "EncryptComment",
        "EncryptReaction",
        "EncryptPollVote",
        "TryFetchPrivacySettings",
        "BuildUnavailableMessageRequest",
        "BuildEdit",
    ):
        try:
            getattr(gocode, _bytes_returning_func).errcheck = consume_bytes_struct
        except AttributeError:
            pass

else:
    gocode: Any = object()

    def consume_cstring(result, func, arguments):  # noqa: E303
        return b""

    def consume_bytes_struct(result, func, arguments):
        return b""


def free_bytes(bytes_ptr):
    """Free a Go-allocated ``BytesReturn`` struct pointer.

    After the ``consume_bytes_struct`` errcheck hook is active, FFI calls
    return plain ``bytes`` and this function becomes a safe no-op.  It is
    kept for backward compatibility with any code that still calls it
    explicitly.
    """
    if bytes_ptr is None or isinstance(bytes_ptr, (bytes, bytearray)):
        return
    try:
        gocode.FreeBytesStruct(bytes_ptr)
    except Exception:
        pass
