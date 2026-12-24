package main

/*

   #include <stdlib.h>
   #include <stdbool.h>
   #include <stdint.h>
   #include <string.h>
   #include "header/cstruct.h"
   #include "python/pythonptr.h"
*/
import "C"

import (
	"context"
	cryptorand "crypto/rand"
	"sync"
	// "crypto/sha256"
	// "encoding/hex"
	"fmt"
	"os"
	"strings"
	"time"
	"unsafe"

	"github.com/krypton-byte/neonize/defproto"
	"github.com/krypton-byte/neonize/utils"
	_ "github.com/mattn/go-sqlite3"
	"go.mau.fi/util/jsontime"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/appstate"
	waBinary "go.mau.fi/whatsmeow/binary"
	"go.mau.fi/whatsmeow/proto/waCompanionReg"
	"go.mau.fi/whatsmeow/proto/waConsumerApplication"
	waE2E "go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/proto/waMsgApplication"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"

	_ "github.com/lib/pq"

	// waLog "go.mau.fi/whatsmeow/util/log"
	"google.golang.org/protobuf/proto"
)

var clients = make(map[string]*whatsmeow.Client)

type MessageEvent struct {
	eventType int
	message   proto.Message
}

var (
	eventChannel map[string]chan MessageEvent    = make(map[string]chan MessageEvent)
	StopSignal   map[string]context.CancelFunc = make(map[string]context.CancelFunc)
)

// Defaults to sqlite otherwise use postgres database url
func getDB(db *C.char, dbLog utils.Logger) (*sqlstore.Container, error) {
	dbStr := C.GoString(db)
	if strings.HasPrefix(dbStr, "postgres") {
		return sqlstore.New(context.TODO(), "postgres", dbStr, dbLog)
	}
	return sqlstore.New(context.TODO(), "sqlite3", fmt.Sprintf("file:%s?_foreign_keys=on", dbStr), dbLog)
}

// getByteByAddr returns a zero-copy read-only Go slice view over C/Python memory.
// Callers MUST NOT retain this slice beyond the duration of the CGO call.
func getByteByAddr(addr *C.uchar, size C.int) []byte {
	if addr == nil || size <= 0 {
		return nil
	}
	return unsafe.Slice((*byte)(unsafe.Pointer(addr)), int(size))
}

// applyProxySettings configures the proxy on the whatsmeow client.
// It uses C.struct_ProxySettings (defined in header/cstruct.h) directly,
// so the memory layout is guaranteed by the C compiler — no manual
// Go-struct-to-C alignment required.
//
// When settings is nil (Python passes None), the proxy step is skipped.
func applyProxySettings(client *whatsmeow.Client, settings *C.struct_ProxySettings) error {
	if settings == nil {
		return nil
	}
	proxyAddress := ""
	if settings.proxyAddress != nil {
		proxyAddress = C.GoString(settings.proxyAddress)
	}
	return client.SetProxyAddress(proxyAddress, whatsmeow.SetProxyOptions{
		NoWebsocket: bool(settings.noWebsocket),
		OnlyLogin:   bool(settings.onlyLogin),
		NoMedia:     bool(settings.noMedia),
	})
}

func pairClientTypeFromInt(clientType int32) whatsmeow.PairClientType {
	switch clientType {
	case 0:
		return whatsmeow.PairClientUnknown
	case 1:
		return whatsmeow.PairClientChrome
	case 2:
		return whatsmeow.PairClientEdge
	case 3:
		return whatsmeow.PairClientFirefox
	case 4:
		return whatsmeow.PairClientIE
	case 5:
		return whatsmeow.PairClientOpera
	case 6:
		return whatsmeow.PairClientSafari
	case 7:
		return whatsmeow.PairClientElectron
	case 8:
		return whatsmeow.PairClientUWP
	case 9:
		return whatsmeow.PairClientOtherWebClient
	default:
		return whatsmeow.PairClientUnknown
	}
}

// Get button type
func getButtonTypeFromMessage(msg *waE2E.Message) string {
	switch {
	case msg.ViewOnceMessage != nil:
		return getButtonTypeFromMessage(msg.ViewOnceMessage.Message)
	case msg.ViewOnceMessageV2 != nil:
		return getButtonTypeFromMessage(msg.ViewOnceMessageV2.Message)
	case msg.EphemeralMessage != nil:
		return getButtonTypeFromMessage(msg.EphemeralMessage.Message)
	case msg.ButtonsMessage != nil:
		return "buttons"
	case msg.ListMessage != nil:
		return "list"
	case msg.InteractiveMessage != nil:
		return "interactive"
	default:
		return ""
	}
}

// shouldAddBotNode reports whether the <bot biz_bot="1"/> node should be
// appended for the given chat. WhatsApp renders that node as an "AI" badge on
// the message and counts the sender's traffic as automated, so it is a claim
// about the account and not only about one message. A library cannot know
// whether its caller wants that claim made, and the caller that does want it
// can say so; the caller that does not should not have to know the node exists.
// So it is opt-in, through the NEONIZE_BOT_TAG env var:
//
//	"on"            - append the bot node in 1:1 chats (upstream behavior)
//	unset (default) - never append it
//
// The variable is read by the Go runtime from the environment the process
// started with, so a host that wants the node sets it before launch; setting it
// from inside a running process does not reach here.
var botTagEnabled = func() bool {
	switch strings.ToLower(strings.TrimSpace(os.Getenv("NEONIZE_BOT_TAG"))) {
	case "on", "true", "1", "yes":
		return true
	default:
		return false
	}
}()

func shouldAddBotNode(isPrivate bool) bool {
	return botTagEnabled && isPrivate
}

// GenerateWABinary for create button
func GenerateWABinary(ctx context.Context, to types.JID, msg *waE2E.Message) *[]waBinary.Node {
	isPrivate := to.Server == types.DefaultUserServer
	nodes := make([]waBinary.Node, 0)

	switch getButtonTypeFromMessage(msg) {
	case "interactive":
		im := msg.InteractiveMessage
		if im != nil {
			if nfWrap, ok := im.InteractiveMessage.(*waE2E.InteractiveMessage_NativeFlowMessage_); ok {
				nf := nfWrap.NativeFlowMessage
				if nf != nil && len(nf.Buttons) > 0 {
					for _, b := range nf.Buttons {
						if b == nil || b.Name == nil {
							continue
						}

						name := *b.Name

						switch name {
						case "review_and_pay", "payment_info":
							nativeFlowName := "order_details"
							if name == "payment_info" {
								nativeFlowName = "payment_info"
							}

							bizNode := waBinary.Node{
								Tag: "biz",
								Attrs: waBinary.Attrs{
									"native_flow_name": nativeFlowName,
								},
							}
							nodes = append(nodes, bizNode)

						case "mpm",
							"cta_catalog",
							"send_location",
							"call_permission_request",
							"wa_payment_transaction_details",
							"automated_greeting_message_view_catalog":
							bizNode := waBinary.Node{
								Tag:   "biz",
								Attrs: waBinary.Attrs{},
								Content: []waBinary.Node{
									{
										Tag:   "interactive",
										Attrs: waBinary.Attrs{"type": "native_flow", "v": "1"},
										Content: []waBinary.Node{
											{
												Tag:   "native_flow",
												Attrs: waBinary.Attrs{"v": "2", "name": name},
											},
										},
									},
								},
							}
							nodes = append(nodes, bizNode)

						default:
							bizNode := waBinary.Node{
								Tag:   "biz",
								Attrs: waBinary.Attrs{},
								Content: []waBinary.Node{
									{
										Tag:   "interactive",
										Attrs: waBinary.Attrs{"type": "native_flow", "v": "1"},
										Content: []waBinary.Node{
											{
												Tag:   "native_flow",
												Attrs: waBinary.Attrs{"v": "9", "name": "mixed"},
											},
										},
									},
								},
							}
							nodes = append(nodes, bizNode)
						}

						break
					}
				}
			}
		}

		if shouldAddBotNode(isPrivate) {
			botNode := waBinary.Node{
				Tag:   "bot",
				Attrs: waBinary.Attrs{"biz_bot": "1"},
			}
			nodes = append(nodes, botNode)
		}

	case "list":
		bizNode := waBinary.Node{
			Tag:   "biz",
			Attrs: waBinary.Attrs{},
			Content: []waBinary.Node{
				{
					Tag:   "list",
					Attrs: waBinary.Attrs{"v": "2", "type": "product_list"},
				},
			},
		}
		nodes = append(nodes, bizNode)

	case "buttons":
		bizNode := waBinary.Node{
			Tag:   "biz",
			Attrs: waBinary.Attrs{},
			Content: []waBinary.Node{
				{
					Tag:   "interactive",
					Attrs: waBinary.Attrs{"type": "native_flow", "v": "1"},
					Content: []waBinary.Node{
						{
							Tag:   "native_flow",
							Attrs: waBinary.Attrs{"v": "9", "name": "mixed"},
						},
					},
				},
			},
		}
		nodes = append(nodes, bizNode)

		if shouldAddBotNode(isPrivate) {
			botNode := waBinary.Node{
				Tag:   "bot",
				Attrs: waBinary.Attrs{"biz_bot": "1"},
			}
			nodes = append(nodes, botNode)
		}

	default:
		if shouldAddBotNode(isPrivate) {
			botNode := waBinary.Node{
				Tag:   "bot",
				Attrs: waBinary.Attrs{"biz_bot": "1"},
			}
			nodes = append(nodes, botNode)
		}
	}

	if len(nodes) == 0 {
		return nil
	}
	return &nodes
}

//export SetPushName
func SetPushName(id *C.char, name *C.char) *C.char {
	client, exists := lookupClient(C.GoString(id))
	if !exists {
		return C.CString("client not found")
	}
	err := client.SendAppState(context.Background(), appstate.BuildSettingPushName(C.GoString(name)))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export GetPNFromLID
func GetPNFromLID(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetJIDFromStoreReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var neoJIDProto defproto.JID
	return_ := defproto.GetJIDFromStoreReturnFunction{}
	jidbyte := getByteByAddr(JIDByte, JIDSize)
	err := proto.Unmarshal(jidbyte, &neoJIDProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	lid := utils.DecodeJidProto(&neoJIDProto)
	cli := client.Store
	pn, err := cli.LIDs.GetPNForLID(context.Background(), lid)
	return_.Jid = utils.EncodeJidProto(pn)
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return ProtoReturnV3(&return_)
}

const sprSupported = false

//export SendSPRMessage
func SendSPRMessage(id *C.char, groupByte *C.uchar, groupSize C.int, targetsByte *C.uchar, targetsSize C.int, targetText *C.char, decoyText *C.char) *C.struct_BytesReturn {
	return_ := defproto.SendMessageReturnFunction{}
	clientID := C.GoString(id)
	client := clientFor(clientID)
	if client == nil {
		return_.Error = proto.String("client is nil")
		return ProtoReturnV3(&return_)
	}
	// SPR needs SendRequestExtra.GroupParticipants and RotateGroupSenderKey,
	// which whatsmeow does not have yet.
	if !sprSupported {
		return_.Error = proto.String("SPR group send is not supported by this whatsmeow version")
		return ProtoReturnV3(&return_)
	}

	var groupProto defproto.JID
	if err := proto.Unmarshal(getByteByAddr(groupByte, groupSize), &groupProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	group := utils.DecodeJidProto(&groupProto)
	if group.Server != types.GroupServer || group.User == "" {
		return_.Error = proto.String("SPR destination must be a WhatsApp group")
		return ProtoReturnV3(&return_)
	}

	var targetsProto defproto.JIDArray
	if err := proto.Unmarshal(getByteByAddr(targetsByte, targetsSize), &targetsProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if len(targetsProto.JIDS) == 0 || len(targetsProto.JIDS) > 25 {
		return_.Error = proto.String("SPR requires between 1 and 25 selected targets")
		return ProtoReturnV3(&return_)
	}
	targetTextValue := strings.TrimSpace(C.GoString(targetText))
	decoyTextValue := strings.TrimSpace(C.GoString(decoyText))
	if targetTextValue == "" || decoyTextValue == "" {
		return_.Error = proto.String("SPR target and decoy messages must not be empty")
		return ProtoReturnV3(&return_)
	}

	ctx := context.Background()
	groupInfo, err := client.GetGroupInfo(ctx, group)
	if err != nil {
		return_.Error = proto.String(fmt.Sprintf("failed to verify SPR group members: %v", err))
		return ProtoReturnV3(&return_)
	}
	participants := make([]types.JID, 0, len(targetsProto.JIDS))
	targetKeys := make([]string, 0, len(targetsProto.JIDS))
	seenTargets := make(map[string]bool)
	for _, targetProto := range targetsProto.JIDS {
		target := utils.DecodeJidProto(targetProto).ToNonAD()
		if target.User == "" || (target.Server != types.DefaultUserServer && target.Server != types.HiddenUserServer) {
			return_.Error = proto.String("SPR targets must be individual WhatsApp accounts")
			return ProtoReturnV3(&return_)
		}
		if seenTargets[target.String()] {
			continue
		}
		isMember := false
		targetAliases := []types.JID{target}
		for _, member := range groupInfo.Participants {
			for _, memberJID := range []types.JID{member.JID, member.PhoneNumber, member.LID} {
				if !memberJID.IsEmpty() && memberJID.ToNonAD() == target {
					isMember = true
					targetAliases = append(targetAliases, member.JID, member.PhoneNumber, member.LID)
					break
				}
			}
			if isMember {
				break
			}
		}
		if !isMember {
			return_.Error = proto.String(fmt.Sprintf("SPR target %s is not a member of group %s", target, group))
			return ProtoReturnV3(&return_)
		}
		participants = append(participants, target)
		for _, alias := range targetAliases {
			if alias.IsEmpty() {
				continue
			}
			key := alias.ToNonAD().String()
			if !seenTargets[key] {
				seenTargets[key] = true
				targetKeys = append(targetKeys, key)
			}
		}
	}
	if len(participants) == 0 {
		return_.Error = proto.String("SPR requires at least one unique target")
		return ProtoReturnV3(&return_)
	}

	secret := make([]byte, 32)
	if _, err := cryptorand.Read(secret); err != nil {
		return_.Error = proto.String(fmt.Sprintf("failed to generate SPR message secret: %v", err))
		return ProtoReturnV3(&return_)
	}
	storeValue, ok := sprRetryStores.Load(clientID)
	if !ok {
		return_.Error = proto.String("SPR retry store is unavailable")
		return ProtoReturnV3(&return_)
	}
	sprStore := storeValue.(*sprRetryStore)
	messageID := client.GenerateMessageID()
	if err := sprStore.put(sprRetryMessage{
		Group:         group.String(),
		MessageID:     string(messageID),
		Targets:       targetKeys,
		TargetMessage: targetTextValue,
		DecoyMessage:  decoyTextValue,
	}); err != nil {
		return_.Error = proto.String(fmt.Sprintf("failed to save SPR retry data: %v", err))
		return ProtoReturnV3(&return_)
	}

	message := waE2E.Message{
		Conversation: proto.String(targetTextValue),
		MessageContextInfo: &waE2E.MessageContextInfo{
			MessageSecret: secret,
		},
	}
	extra := whatsmeow.SendRequestExtra{
		ID: messageID,
	}
	response, err := client.SendMessage(ctx, group, &message, extra)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.SendResponse = utils.EncodeSendResponse(response)
	return ProtoReturnV3(&return_)
}

//export GetLIDFromPN
func GetLIDFromPN(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetJIDFromStoreReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var neoJIDProto defproto.JID
	return_ := defproto.GetJIDFromStoreReturnFunction{}
	jidbyte := getByteByAddr(JIDByte, JIDSize)
	err := proto.Unmarshal(jidbyte, &neoJIDProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	pn := utils.DecodeJidProto(&neoJIDProto)
	cli := client.Store
	lid, err := cli.LIDs.GetLIDForPN(context.Background(), pn)
	return_.Jid = utils.EncodeJidProto(lid)
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return ProtoReturnV3(&return_)
}

func ProtoReturnV3(data proto.Message) *C.struct_BytesReturn {
	// Marshal into a pooled buffer, then copy into a single contiguous C-heap
	// allocation (header + payload) to cut malloc/free overhead in half.
	bufPtr := getBuf()
	data_buf, err := proto.MarshalOptions{}.MarshalAppend((*bufPtr)[:0], data)
	if err != nil {
		putBuf(bufPtr)
		return (*C.struct_BytesReturn)(C.calloc(1, C.size_t(unsafe.Sizeof(C.struct_BytesReturn{}))))
	}
	const hdrSize = unsafe.Sizeof(C.struct_BytesReturn{})
	raw := C.malloc(C.size_t(hdrSize + uintptr(len(data_buf))))
	result := (*C.struct_BytesReturn)(raw)
	result.size = C.size_t(len(data_buf))
	if len(data_buf) > 0 {
		dataPtr := unsafe.Add(raw, hdrSize)
		C.memcpy(dataPtr, unsafe.Pointer(&data_buf[0]), result.size)
		result.data = (*C.char)(dataPtr)
	} else {
		result.data = nil
	}
	*bufPtr = data_buf // keep the grown capacity for the next caller
	putBuf(bufPtr)
	return result
}

func getBytesAndSize(data []byte) (*C.char, C.size_t) {
	if len(data) == 0 {
		return nil, 0
	}
	messageSourceCDATA := (*C.char)(unsafe.Pointer(&data[0]))
	messageSourceCSize := C.size_t(len(data))
	return messageSourceCDATA, messageSourceCSize
}

//export Upload
func Upload(id *C.char, mediabuff *C.uchar, mediaSize C.int, mediatype C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.UploadReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	data := getByteByAddr(mediabuff, mediaSize)
	response, err_upload := client.Upload(context.Background(), data, utils.MediaType[int(mediatype)])
	return_ := defproto.UploadReturnFunction{}
	if err_upload != nil {
		return_.Error = proto.String(err_upload.Error())
	}
	return_.UploadResponse = utils.EncodeUploadResponse(response)
	return ProtoReturnV3(&return_)
}

//export UploadNewsletter
func UploadNewsletter(id *C.char, data *C.uchar, dataSize C.int, appInfo C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.UploadReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.UploadReturnFunction{}
	upload, err := client.UploadNewsletter(context.Background(), getByteByAddr(data, dataSize), utils.MediaType[int(appInfo)])
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return_.UploadResponse = utils.EncodeUploadResponse(upload)
	return ProtoReturnV3(&return_)
}

//export GenerateMessageID
func GenerateMessageID(id *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return nil
	}
	return C.CString(client.GenerateMessageID())
}

//export AcceptTOSNotice
func AcceptTOSNotice(id *C.char, noticeID *C.char, stage *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.AcceptTOSNotice(context.Background(), C.GoString(noticeID), C.GoString(stage))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export TestStruct
func TestStruct() *C.struct_BytesReturn {
	data := defproto.SendRequestExtra{
		ID: proto.String("test-id"),
		InlineBotJID: &defproto.JID{
			User:       proto.String("test-user"),
			Server:     proto.String("test-server"),
			RawAgent:   proto.Uint32(0),
			Device:     proto.Uint32(0),
			Integrator: proto.Uint32(0),
			IsEmpty:    proto.Bool(false),
		},
		Peer:        proto.Bool(true),
		Timeout:     proto.Int64(99999999),
		MediaHandle: proto.String("test-media-handle"),
	}
	return ProtoReturnV3(&data)
}

//export SendMessage
func SendMessage(id *C.char, JIDByte *C.uchar, JIDSize C.int, messageByte *C.uchar, messageSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.SendMessageReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	// fmt.Println("SendMessage: Getting JID byte array")
	jid := getByteByAddr(JIDByte, JIDSize)
	// fmt.Println("SendMessage: Creating neonize_jid variable")
	var neonize_jid defproto.JID
	// fmt.Println("SendMessage: Creating return object")
	return_ := defproto.SendMessageReturnFunction{}
	// fmt.Println("SendMessage: Unmarshaling JID")
	err := proto.Unmarshal(jid, &neonize_jid)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	// fmt.Println("SendMessage: Getting message byte array")
	message_bytes := getByteByAddr(messageByte, messageSize)
	// fmt.Println("SendMessage: Creating message variable")
	var message waE2E.Message
	// fmt.Println("SendMessage: Unmarshaling message")
	err_message := proto.Unmarshal(message_bytes, &message)
	if err_message != nil {
		return_.Error = proto.String(err_message.Error())
		return ProtoReturnV3(&return_)
	}
	// extra params
	extra := whatsmeow.SendRequestExtra{}
	extra.AdditionalNodes = GenerateWABinary(context.Background(), utils.DecodeJidProto(&neonize_jid), &message)
	// fmt.Println("SendMessage: Sending message to WhatsApp")
	sendresponse, err := client.SendMessage(context.Background(), utils.DecodeJidProto(&neonize_jid), &message, extra)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	// fmt.Println("SendMessage: Encoding send response")
	return_.SendResponse = utils.EncodeSendResponse(sendresponse)
	// buff, err := proto.Marshal(&return_)
	// if err != nil {
	// 	panic(err)
	// }
	// hashx := sha256.Sum256(buff)
	// hashl := hex.EncodeToString(hashx[:]) // This is just to ensure the data is not empty
	// fmt.Printf("Marshaled data (%d bytes): %x\thash: %s\n", len(buff), buff, hashl)
	// fmt.Println("SendMessage: Returning proto response")
	// result := ProtoReturnV3(&return_)
	// fmt.Println("size of result:", int(result.size))
	return ProtoReturnV3(&return_)
}

//export PinMessage
func PinMessage(id *C.char, ChatJIDByte *C.uchar, ChatJIDSize C.int, SenderJIDByte *C.uchar, SenderJIDSize C.int, messageID *C.char, seconds C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.SendMessageReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	_chat_jid := getByteByAddr(ChatJIDByte, ChatJIDSize)
	_sender_jid := getByteByAddr(SenderJIDByte, SenderJIDSize)
	var chat_jid defproto.JID
	var sender_jid defproto.JID
	return_ := defproto.SendMessageReturnFunction{}
	err := proto.Unmarshal(_chat_jid, &chat_jid)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	err_message := proto.Unmarshal(_sender_jid, &sender_jid)
	if err_message != nil {
		return_.Error = proto.String(err_message.Error())
		return ProtoReturnV3(&return_)
	}
	chat := utils.DecodeJidProto(&chat_jid)
	sender := utils.DecodeJidProto(&sender_jid)
	messageId := C.GoString(messageID)
	messageKey := client.BuildMessageKey(chat, sender, messageId)
	messageKey.Participant = proto.String(sender.ToNonAD().String())
	pinInChatMessage := &waE2E.PinInChatMessage{
		Key:               messageKey,
		Type:              waE2E.PinInChatMessage_PIN_FOR_ALL.Enum(),
		SenderTimestampMS: proto.Int64(time.Now().UnixMilli()),
	}
	message := waE2E.Message{
		MessageContextInfo: &waE2E.MessageContextInfo{
			MessageAddOnExpiryType:     waE2E.MessageContextInfo_STATIC.Enum(),
			MessageAddOnDurationInSecs: proto.Uint32(uint32(seconds)),
		},
		PinInChatMessage: pinInChatMessage,
	}
	sendresponse, err := client.SendMessage(context.Background(), chat, &message)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.SendResponse = utils.EncodeSendResponse(sendresponse)
	return ProtoReturnV3(&return_)
}

//export StopAll
func StopAll() {
	keys := clientIDs()
	for _, key := range keys {
		cKey := C.CString(key)
		Stop(cKey)
		C.free(unsafe.Pointer(cKey))
	}
}

//export Stop
func Stop(id *C.char) {
	utils.Noop.Infof("Stopping client with ID: %s", C.GoString(id))
	sprRetryStores.Delete(C.GoString(id)) // utils.Logger
	if client, exists := lookupClient(C.GoString(id)); exists {
		client.Disconnect()
		deleteClient(C.GoString(id))
	}
	if cancelFunc, exists := lookupStopSignal(C.GoString(id)); exists {
		cancelFunc()
		deleteStopSignal(C.GoString(id))
	}
	// Drop the event channel reference without closing it. Closing it raced
	// with CallbackFunction's select loop: once the channel is closed, its
	// `case message := <-channel` branch fires immediately with a nil
	// *MessageEvent, which then nil-dereferences in proto.Marshal and panics
	// the process. CallbackFunction already returns cleanly via <-ctx.Done()
	// (cancelled just above); once it does, the channel is unreferenced and
	// garbage-collected.
	deleteEventChannel(C.GoString(id))
}

//export Neonize
func Neonize(db *C.char, id *C.char, JIDByte *C.uchar, JIDSize C.int, newDevice C.int, logLevel *C.char, qrCb C.ptr_to_python_function_string, logStatus C.ptr_to_python_function_string, event C.ptr_to_python_function_bytes, logCb C.ptr_to_python_function_callback_bytes2, subscribes *C.uchar, lenSubscriber C.int, devicePropsBuf *C.uchar, devicePropsSize C.int, pairphone *C.uchar, pairphoneSize C.int, proxySettingsRaw *C.struct_ProxySettings) *C.char {
	var subscribers [128]bool
	var deviceProps waCompanionReg.DeviceProps
	loginStateChan := make(chan bool)
	err_proto := proto.Unmarshal(getByteByAddr(devicePropsBuf, devicePropsSize), &deviceProps)
	ctx, cancel := context.WithCancel(context.Background())
	setStopSignal(C.GoString(id), cancel)
	if err_proto != nil {
		return C.CString(err_proto.Error())
	}
	for _, s := range getByteByAddr(subscribes, lenSubscriber) {
		if int(s) < len(subscribers) {
			subscribers[int(s)] = true
		}
	}
	dbLog := utils.NewLogger("Database", C.GoString(logLevel), utils.Callback(logCb))
	// Make sure you add appropriate DB connector imports, e.g. github.com/mattn/go-sqlite3 for SQLite
	container, err := getDB(db, dbLog)
	uuid := C.GoString(id)
	eventChan := make(chan MessageEvent, 100)
	setEventChannel(uuid, eventChan)
	if err != nil {
		return C.CString(err.Error())
	}
	// If you want multiple sessions, remember their JIDs and use .GetDevice(jid) or .GetAllDevices() instead.
	// Pass newDevice != 0 to pair an ADDITIONAL account: it forces a brand-new
	// blank device (fresh QR) even when the store already holds other sessions,
	// where GetFirstDevice would silently resume the first stored one.
	var deviceStore *store.Device
	var err_device error
	var JID defproto.JID
	if int(JIDSize) > 0 {
		jidbyte_err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
		if jidbyte_err != nil {
			return C.CString(jidbyte_err.Error())
		}
		deviceStore, err_device = container.GetDevice(context.TODO(), utils.DecodeJidProto(&JID))
	} else if int(newDevice) != 0 {
		deviceStore = container.NewDevice()
	} else {
		deviceStore, err_device = container.GetFirstDevice(context.TODO())
	}
	if err_device != nil {
		return C.CString(err_device.Error())
	}
	proto.Merge(store.DeviceProps, &deviceProps)
	clientLog := utils.NewLogger("Client", C.GoString(logLevel), utils.Callback(logCb))
	client := whatsmeow.NewClient(deviceStore, clientLog)
	setClient(uuid, client)
	if sprSupported {
		sprStore := newSPRRetryStore(C.GoString(db))
		sprRetryStores.Store(uuid, sprStore)
		installSPRRetryHooks(client, sprStore)
	}
	if err := applyProxySettings(client, proxySettingsRaw); err != nil {
		return C.CString(err.Error())
	}
	eventHandler := func(evt interface{}) {
		switch v := evt.(type) {
		case *events.QR:
			if subscribers[1] {
				qr := defproto.QR{
					Codes: v.Codes,
				}
				messageEvent := MessageEvent{
					eventType: 1,
					message:   &qr,
				}
				eventChan <- messageEvent
			}
		case *events.PairError:
			if subscribers[2] {
				pair := utils.EncodePairError(v)
				messageEvent := MessageEvent{
					eventType: 2,
					message:   pair,
				}
				eventChan <- messageEvent
			}
		case *events.PairSuccess:
			if subscribers[2] {
				pair := utils.EncodePairSuccess(v)
				messageEvent := MessageEvent{
					eventType: 2,
					message:   pair,
				}
				eventChan <- messageEvent
			}
		case *events.Connected:
			if int(pairphoneSize) > 0 {
				loginStateChan <- true
			}
			if subscribers[3] {
				connected := defproto.Connected{Status: proto.Bool(true)}
				messageEvent := MessageEvent{
					eventType: 3,
					message:   &connected,
				}
				eventChan <- messageEvent
			}
		case *events.KeepAliveTimeout:
			if subscribers[4] {
				timeout := defproto.KeepAliveTimeout{
					ErrorCount:  proto.Int64(int64(v.ErrorCount)),
					LastSuccess: proto.Int64(v.LastSuccess.Unix()),
				}
				messageEvent := MessageEvent{
					eventType: 4,
					message:   &timeout,
				}
				eventChan <- messageEvent
			}
		case *events.KeepAliveRestored:
			if subscribers[5] {
				restored := defproto.KeepAliveRestored{}
				messageEvent := MessageEvent{
					eventType: 5,
					message:   &restored,
				}
				eventChan <- messageEvent
			}
		case *events.LoggedOut:
			if subscribers[6] {
				logout := utils.EncodeLoggedOut(v)
				messageEvent := MessageEvent{
					eventType: 6,
					message:   logout,
				}
				eventChan <- messageEvent
			}
		case *events.StreamReplaced:
			if subscribers[7] {
				stream := defproto.StreamReplaced{}
				messageEvent := MessageEvent{
					eventType: 7,
					message:   &stream,
				}
				eventChan <- messageEvent
			}
		case *events.TemporaryBan:
			if subscribers[8] {
				ban := utils.EncodeTemporaryBan(v)
				messageEvent := MessageEvent{
					eventType: 8,
					message:   ban,
				}
				eventChan <- messageEvent
			}
		case *events.ConnectFailure:
			if subscribers[9] {
				failure := utils.EncodeConnectFailure(v)
				messageEvent := MessageEvent{
					eventType: 9,
					message:   failure,
				}
				eventChan <- messageEvent
			}
		case *events.ClientOutdated:
			if subscribers[10] {
				outdated := defproto.ClientOutdated{}
				messageEvent := MessageEvent{
					eventType: 10,
					message:   &outdated,
				}
				eventChan <- messageEvent
			}
		case *events.StreamError:
			if subscribers[11] {
				stream_error := defproto.StreamError{
					Code: &v.Code,
					Raw:  utils.EncodeNode(v.Raw),
				}
				messageEvent := MessageEvent{
					eventType: 11,
					message:   &stream_error,
				}
				eventChan <- messageEvent
			}
		case *events.Disconnected:
			if subscribers[12] {
				disconnect := defproto.Disconnected{
					Status: proto.Bool(true),
				}
				messageEvent := MessageEvent{
					eventType: 12,
					message:   &disconnect,
				}
				eventChan <- messageEvent
			}
		case *events.HistorySync:
			if subscribers[13] {
				data := defproto.HistorySync{
					Data: v.Data,
				}
				messageEvent := MessageEvent{
					eventType: 13,
					message:   &data,
				}
				eventChan <- messageEvent
			}
		case *events.Message:
			if subscribers[17] {
				if encMessage := v.Message.GetSecretEncryptedMessage(); encMessage != nil && encMessage.GetSecretEncType() == waE2E.SecretEncryptedMessage_MESSAGE_EDIT {
					decrypted, err := client.DecryptSecretEncryptedMessage(ctx, v)
					if err != nil {
						clientLog.Warnf("failed to decrypt secret encrypted message edit %s: %v", v.Info.ID, err)
					} else {
						if decrypted.GetProtocolMessage().GetType() != waE2E.ProtocolMessage_MESSAGE_EDIT {
							decrypted = &waE2E.Message{
								ProtocolMessage: &waE2E.ProtocolMessage{
									Key:           encMessage.GetTargetMessageKey(),
									Type:          waE2E.ProtocolMessage_MESSAGE_EDIT.Enum(),
									EditedMessage: decrypted,
									TimestampMS:   proto.Int64(v.Info.Timestamp.UnixMilli()),
								},
							}
						}
						v.Message = decrypted
						v.IsEdit = true
					}
				}
				messageSource := utils.EncodeEventTypesMessage(v)
				messageEvent := MessageEvent{
					eventType: 17,
					message:   messageSource,
				}
				eventChan <- messageEvent
			}
		case *events.Receipt:
			if subscribers[18] {
				receipt := utils.EncodeReceipts(v)
				messageEvent := MessageEvent{
					eventType: 18,
					message:   &receipt,
				}
				eventChan <- messageEvent
			}
		case *events.ChatPresence:
			if subscribers[19] {
				presence := utils.EncodeChatPresence(v)
				messageEvent := MessageEvent{
					eventType: 19,
					message:   &presence,
				}
				eventChan <- messageEvent
			}
		case *events.Presence:
			if subscribers[20] {
				presence := utils.EncodePresence(v)
				messageEvent := MessageEvent{
					eventType: 20,
					message:   &presence,
				}
				eventChan <- messageEvent
			}
		case *events.JoinedGroup:
			if subscribers[21] {
				joined := utils.EncodeJoinedGroup(v)
				messageEvent := MessageEvent{
					eventType: 21,
					message:   joined,
				}
				eventChan <- messageEvent
			}
		case *events.GroupInfo:
			if subscribers[22] {
				groupinfo := utils.EncodeGroupInfoEvent(v)
				messageEvent := MessageEvent{
					eventType: 22,
					message:   groupinfo,
				}
				eventChan <- messageEvent
			}
		case *events.Picture:
			if subscribers[23] {
				picture := defproto.Picture{
					JID:       utils.EncodeJidProto(v.JID),
					Author:    utils.EncodeJidProto(v.Author),
					Timestamp: proto.Int64(v.Timestamp.Unix()),
					Remove:    &v.Remove,
				}
				messageEvent := MessageEvent{
					eventType: 23,
					message:   &picture,
				}
				eventChan <- messageEvent
			}
		case *events.IdentityChange:
			if subscribers[24] {
				identity := defproto.IdentityChange{
					JID:       utils.EncodeJidProto(v.JID),
					Timestamp: proto.Int64(v.Timestamp.Unix()),
					Implicit:  &v.Implicit,
				}
				messageEvent := MessageEvent{
					eventType: 24,
					message:   &identity,
				}
				eventChan <- messageEvent
			}
		case *events.PrivacySettings:
			if subscribers[25] {
				privacy_event := defproto.PrivacySettingsEvent{
					NewSettings:         utils.EncodePrivacySettings(v.NewSettings),
					GroupAddChanged:     &v.GroupAddChanged,
					LastSeenChanged:     &v.LastSeenChanged,
					StatusChanged:       &v.StatusChanged,
					ProfileChanged:      &v.ProfileChanged,
					ReadReceiptsChanged: &v.ReadReceiptsChanged,
					OnlineChanged:       &v.OnlineChanged,
					CallAddChanged:      &v.CallAddChanged,
				}
				messageEvent := MessageEvent{
					eventType: 25,
					message:   &privacy_event,
				}
				eventChan <- messageEvent
			}
		case *events.OfflineSyncPreview:
			if subscribers[26] {
				sync := defproto.OfflineSyncPreview{
					Total:          proto.Int32(int32(v.Total)),
					AppDataChanges: proto.Int32(int32(v.AppDataChanges)),
					Message:        proto.Int32(int32(v.Messages)),
					Notifications:  proto.Int32(int32(v.Notifications)),
					Receipts:       proto.Int32(int32(v.Receipts)),
				}
				messageEvent := MessageEvent{
					eventType: 26,
					message:   &sync,
				}
				eventChan <- messageEvent
			}
		case *events.OfflineSyncCompleted:
			if subscribers[27] {
				sync := defproto.OfflineSyncCompleted{
					Count: proto.Int32(int32(v.Count)),
				}
				messageEvent := MessageEvent{
					eventType: 27,
					message:   &sync,
				}
				eventChan <- messageEvent
			}
		case *events.Blocklist:
			if subscribers[30] {
				blocklist := utils.EncodeBlocklistEvent(v)
				messageEvent := MessageEvent{
					eventType: 30,
					message:   &blocklist,
				}
				eventChan <- messageEvent
			}
		case *events.BlocklistChange:
			if subscribers[31] {
				block := utils.EncodeBlocklistChange(v)
				messageEvent := MessageEvent{
					eventType: 31,
					message:   block,
				}
				eventChan <- messageEvent
			}
		case *events.NewsletterJoin:
			if subscribers[32] {
				newsletter := defproto.NewsletterJoin{
					NewsletterMetadata: utils.EncodeNewsLetterMessageMetadata(v.NewsletterMetadata),
				}
				messageEvent := MessageEvent{
					eventType: 32,
					message:   &newsletter,
				}
				eventChan <- messageEvent
			}
		case *events.NewsletterLeave:
			if subscribers[33] {
				leave := utils.EncodeNewsletterLeave(v)
				messageEvent := MessageEvent{
					eventType: 33,
					message:   &leave,
				}
				eventChan <- messageEvent
			}
		case *events.NewsletterMuteChange:
			if subscribers[34] {
				mute := utils.EncodeNewsletterMuteChange(v)
				messageEvent := MessageEvent{
					eventType: 34,
					message:   &mute,
				}
				eventChan <- messageEvent
			}
		case *events.NewsletterLiveUpdate:
			if subscribers[35] {
				update := utils.EncodeNewsletterLiveUpdate(v)
				messageEvent := MessageEvent{
					eventType: 35,
					message:   &update,
				}
				eventChan <- messageEvent
			}
		case *events.CallOffer:
			if subscribers[36] {
				callOffer := defproto.CallOffer{
					BasicCallMeta:  utils.EncodeBasicCallMeta(v.BasicCallMeta),
					CallRemoteMeta: utils.EncodeCallRemoteMeta(v.CallRemoteMeta),
					Data:           utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 36,
					message:   &callOffer,
				}
				eventChan <- messageEvent
			}
		case *events.CallAccept:
			if subscribers[37] {
				callAccept := defproto.CallAccept{
					BasicCallMeta:  utils.EncodeBasicCallMeta(v.BasicCallMeta),
					CallRemoteMeta: utils.EncodeCallRemoteMeta(v.CallRemoteMeta),
					Data:           utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 37,
					message:   &callAccept,
				}
				eventChan <- messageEvent
			}
		case *events.CallPreAccept:
			if subscribers[38] {
				callPreAccept := defproto.CallPreAccept{
					BasicCallMeta:  utils.EncodeBasicCallMeta(v.BasicCallMeta),
					CallRemoteMeta: utils.EncodeCallRemoteMeta(v.CallRemoteMeta),
					Data:           utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 38,
					message:   &callPreAccept,
				}
				eventChan <- messageEvent
			}
		case *events.CallTransport:
			if subscribers[39] {
				callTransport := defproto.CallTransport{
					BasicCallMeta:  utils.EncodeBasicCallMeta(v.BasicCallMeta),
					CallRemoteMeta: utils.EncodeCallRemoteMeta(v.CallRemoteMeta),
					Data:           utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 39,
					message:   &callTransport,
				}
				eventChan <- messageEvent
			}
		case *events.CallOfferNotice:
			if subscribers[40] {
				callOfferNotice := defproto.CallOfferNotice{
					BasicCallMeta: utils.EncodeBasicCallMeta(v.BasicCallMeta),
					Media:         proto.String(v.Media),
					Type:          proto.String(v.Type),
					Data:          utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 40,
					message:   &callOfferNotice,
				}
				eventChan <- messageEvent
			}
		case *events.CallRelayLatency:
			if subscribers[41] {
				callRelayLatency := defproto.CallRelayLatency{
					BasicCallMeta: utils.EncodeBasicCallMeta(v.BasicCallMeta),
					Data:          utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 41,
					message:   &callRelayLatency,
				}
				eventChan <- messageEvent
			}
		case *events.CallTerminate:
			if subscribers[42] {
				callTerminate := defproto.CallTerminate{
					BasicCallMeta: utils.EncodeBasicCallMeta(v.BasicCallMeta),
					Reason:        proto.String(v.Reason),
					Data:          utils.EncodeNode(v.Data),
				}
				messageEvent := MessageEvent{
					eventType: 42,
					message:   &callTerminate,
				}
				eventChan <- messageEvent
			}
		case *events.UnknownCallEvent:
			if subscribers[43] {
				unknownCall := defproto.UnknownCallEvent{
					Node: utils.EncodeNode(v.Node),
				}
				messageEvent := MessageEvent{
					eventType: 43,
					message:   &unknownCall,
				}
				eventChan <- messageEvent
			}
		case *events.UndecryptableMessage:
			if subscribers[44] {
				undecryptableMessage := utils.EncodeUndecryptableMessageEvent(*v)
				messageEvent := MessageEvent{
					eventType: 44,
					message:   undecryptableMessage,
				}
				eventChan <- messageEvent
			}
		case *events.Archive:
			if subscribers[46] {
				chatState := defproto.ChatArchive{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				messageEvent := MessageEvent{
					eventType: 46,
					message:   &chatState,
				}
				eventChan <- messageEvent
			}
		case *events.Pin:
			if subscribers[47] {
				chatState := defproto.ChatPin{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				messageEvent := MessageEvent{
					eventType: 47,
					message:   &chatState,
				}
				eventChan <- messageEvent
			}
		case *events.Mute:
			if subscribers[48] {
				chatState := defproto.ChatMute{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				messageEvent := MessageEvent{
					eventType: 48,
					message:   &chatState,
				}
				eventChan <- messageEvent
			}
		case *events.MarkChatAsRead:
			if subscribers[49] {
				chatState := defproto.ChatMarkAsRead{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				messageEvent := MessageEvent{
					eventType: 49,
					message:   &chatState,
				}
				eventChan <- messageEvent
			}
		case *events.DeleteChat:
			if subscribers[51] {
				chatState := defproto.ChatDelete{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
					DeleteMedia:  proto.Bool(v.DeleteMedia),
				}
				messageEvent := MessageEvent{
					eventType: 51,
					message:   &chatState,
				}
				eventChan <- messageEvent
			}
		case *events.ClearChat:
			if subscribers[54] {
				chatState := defproto.ChatClear{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
					DeleteMedia:  proto.Bool(v.DeleteMedia),
				}
				messageEvent := MessageEvent{
					eventType: 54,
					message:   &chatState,
				}
				eventChan <- messageEvent
			}
		case *events.DeleteForMe:
			if subscribers[52] {
				deleted := defproto.MessageDeleteForMe{
					ChatJID:      utils.EncodeJidProto(v.ChatJID),
					SenderJID:    utils.EncodeJidProto(v.SenderJID),
					IsFromMe:     proto.Bool(v.IsFromMe),
					MessageID:    proto.String(v.MessageID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				messageEvent := MessageEvent{
					eventType: 52,
					message:   &deleted,
				}
				eventChan <- messageEvent
			}
		case *events.Star:
			if subscribers[53] {
				starred := defproto.MessageStar{
					ChatJID:      utils.EncodeJidProto(v.ChatJID),
					SenderJID:    utils.EncodeJidProto(v.SenderJID),
					IsFromMe:     proto.Bool(v.IsFromMe),
					MessageID:    proto.String(v.MessageID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				messageEvent := MessageEvent{
					eventType: 53,
					message:   &starred,
				}
				eventChan <- messageEvent
			}
		case *events.RotateADVSecret:
			if subscribers[45] {
				rot := defproto.RotateADVSecret{
					OldSecret: proto.String(v.OldSecret),
					NewSecret: proto.String(v.NewSecret),
				}
				messageEvent := MessageEvent{
					eventType: 45,
					message:   &rot,
				}
				eventChan <- messageEvent
			}
		case *events.MediaRetry:
			if subscribers[29] {
				mr := defproto.MediaRetry{
					Ciphertext: v.Ciphertext,
					IV:         v.IV,
					Timestamp:  proto.Int64(v.Timestamp.Unix()),
					MessageID:  proto.String(v.MessageID),
					ChatID:     utils.EncodeJidProto(v.ChatID),
					FromMe:     proto.Bool(v.FromMe),
				}
				if !v.SenderID.IsEmpty() {
					mr.SenderID = utils.EncodeJidProto(v.SenderID)
				}
				if v.Error != nil {
					mr.Error = &defproto.MediaRetryError{Code: proto.Int32(int32(v.Error.Code))}
				}
				eventChan <- MessageEvent{eventType: 29, message: &mr}
			}
		case *events.AppState:
			if subscribers[55] {
				ev := defproto.AppState{
					Index:  v.Index,
					Action: v.SyncActionValue,
				}
				eventChan <- MessageEvent{eventType: 55, message: &ev}
			}
		case *events.AppStateSyncComplete:
			if subscribers[56] {
				ev := defproto.AppStateSyncComplete{
					Name:     proto.String(string(v.Name)),
					Version:  proto.Uint64(v.Version),
					Recovery: proto.Bool(v.Recovery),
				}
				eventChan <- MessageEvent{eventType: 56, message: &ev}
			}
		case *events.AppStateSyncError:
			if subscribers[57] {
				errStr := ""
				if v.Error != nil {
					errStr = v.Error.Error()
				}
				ev := defproto.AppStateSyncError{
					Name:     proto.String(string(v.Name)),
					Error:    proto.String(errStr),
					FullSync: proto.Bool(v.FullSync),
				}
				eventChan <- MessageEvent{eventType: 57, message: &ev}
			}
		case *events.Contact:
			if subscribers[58] {
				ev := defproto.ContactSync{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 58, message: &ev}
			}
		case *events.PushName:
			if subscribers[59] {
				ev := defproto.PushName{
					JID:         utils.EncodeJidProto(v.JID),
					OldPushName: proto.String(v.OldPushName),
					NewPushName: proto.String(v.NewPushName),
				}
				if !v.JIDAlt.IsEmpty() {
					ev.JIDAlt = utils.EncodeJidProto(v.JIDAlt)
				}
				if v.Message != nil {
					ev.Message = utils.EncodeMessageInfo(*v.Message)
				}
				eventChan <- MessageEvent{eventType: 59, message: &ev}
			}
		case *events.PushNameSetting:
			if subscribers[60] {
				ev := defproto.PushNameSetting{
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 60, message: &ev}
			}
		case *events.BusinessName:
			if subscribers[61] {
				ev := defproto.BusinessName{
					JID:             utils.EncodeJidProto(v.JID),
					OldBusinessName: proto.String(v.OldBusinessName),
					NewBusinessName: proto.String(v.NewBusinessName),
				}
				if v.Message != nil {
					ev.Message = utils.EncodeMessageInfo(*v.Message)
				}
				eventChan <- MessageEvent{eventType: 61, message: &ev}
			}
		case *events.UserAbout:
			if subscribers[62] {
				ev := defproto.UserAbout{
					JID:       utils.EncodeJidProto(v.JID),
					Status:    proto.String(v.Status),
					Timestamp: proto.Int64(v.Timestamp.Unix()),
				}
				eventChan <- MessageEvent{eventType: 62, message: &ev}
			}
		case *events.UserStatusMute:
			if subscribers[63] {
				ev := defproto.UserStatusMute{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 63, message: &ev}
			}
		case *events.UnarchiveChatsSetting:
			if subscribers[64] {
				ev := defproto.UnarchiveChatsSetting{
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 64, message: &ev}
			}
		case *events.LabelEdit:
			if subscribers[65] {
				ev := defproto.LabelEdit{
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					LabelID:      proto.String(v.LabelID),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 65, message: &ev}
			}
		case *events.LabelAssociationChat:
			if subscribers[66] {
				ev := defproto.LabelAssociationChat{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					LabelID:      proto.String(v.LabelID),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 66, message: &ev}
			}
		case *events.LabelAssociationMessage:
			if subscribers[67] {
				ev := defproto.LabelAssociationMessage{
					JID:          utils.EncodeJidProto(v.JID),
					Timestamp:    proto.Int64(v.Timestamp.Unix()),
					LabelID:      proto.String(v.LabelID),
					MessageID:    proto.String(v.MessageID),
					Action:       v.Action,
					FromFullSync: proto.Bool(v.FromFullSync),
				}
				eventChan <- MessageEvent{eventType: 67, message: &ev}
			}
		case *events.CallReject:
			if subscribers[68] {
				ev := defproto.CallReject{
					CallMeta: utils.EncodeBasicCallMeta(v.BasicCallMeta),
				}
				eventChan <- MessageEvent{eventType: 68, message: &ev}
			}
		case *events.FBCallEvent:
			if subscribers[69] {
				ev := defproto.FBCallEvent{
					ID:             proto.String(v.ID),
					From:           utils.EncodeJidProto(v.From),
					Chat:           utils.EncodeJidProto(v.Chat),
					Actor:          utils.EncodeJidProto(v.Actor),
					Timestamp:      proto.Int64(v.Timestamp.Unix()),
					CallType:       proto.String(v.CallType),
					EventType:      proto.String(v.EventType),
					Duration:       proto.Int64(int64(v.Duration)),
					ParentID:       proto.String(v.ParentID),
					ServerInfoData: proto.String(v.ServerInfoData),
				}
				eventChan <- MessageEvent{eventType: 69, message: &ev}
			}
		case *events.NewsletterMilestone:
			if subscribers[70] {
				ev := defproto.NewsletterMilestone{
					ID:              utils.EncodeJidProto(v.ID),
					MessageServerID: proto.Int64(int64(v.MessageServerID)),
					Type:            proto.String(v.Type),
					Value:           proto.Int32(int32(v.Value)),
					ReactionCode:    proto.String(v.ReactionCode),
					Timestamp:       proto.Int64(v.Mex.Timestamp.Unix()),
					OpName:          proto.String(v.Mex.OpName),
				}
				eventChan <- MessageEvent{eventType: 70, message: &ev}
			}
		case *events.CATRefreshError:
			if subscribers[71] {
				errStr := ""
				if v.Error != nil {
					errStr = v.Error.Error()
				}
				ev := defproto.CATRefreshError{
					Error: proto.String(errStr),
				}
				eventChan <- MessageEvent{eventType: 71, message: &ev}
			}
		case *events.ManualLoginReconnect:
			if subscribers[72] {
				eventChan <- MessageEvent{eventType: 72, message: &defproto.ManualLoginReconnect{}}
			}
		case *events.QRScannedWithoutMultidevice:
			if subscribers[73] {
				eventChan <- MessageEvent{eventType: 73, message: &defproto.QRScannedWithoutMultidevice{}}
			}
		case *events.NotifyAccountReachoutTimelock:
			if subscribers[74] {
				ev := defproto.NotifyAccountReachoutTimelock{
					EnforcementType:     proto.String(v.EnforcementType),
					IsActive:            proto.Bool(v.IsActive),
					TimeEnforcementEnds: proto.Int64(v.TimeEnforcementEnds.Time.Unix()),
					Timestamp:           proto.Int64(v.Mex.Timestamp.Unix()),
					OpName:              proto.String(v.Mex.OpName),
				}
				eventChan <- MessageEvent{eventType: 74, message: &ev}
			}
		case *events.PairPasskeyConfirmation:
			if subscribers[75] {
				ev := defproto.PairPasskeyConfirmation{
					Code:          proto.String(v.Code),
					SkipHandoffUX: proto.Bool(v.SkipHandoffUX),
				}
				eventChan <- MessageEvent{eventType: 75, message: &ev}
			}
		case *events.PairPasskeyError:
			if subscribers[76] {
				errStr := ""
				if v.Error != nil {
					errStr = v.Error.Error()
				}
				ev := defproto.PairPasskeyError{
					Error:        proto.String(errStr),
					Continuation: proto.Bool(v.Continuation),
				}
				eventChan <- MessageEvent{eventType: 76, message: &ev}
			}
		case *events.PairCodeRefresh:
			if subscribers[77] {
				ev := defproto.PairCodeRefresh{
					ForceManualRefresh: proto.Bool(v.ForceManualRefresh),
				}
				eventChan <- MessageEvent{eventType: 77, message: &ev}
			}
		case *events.ScheduledMessagePost:
			if subscribers[78] {
				ev := defproto.ScheduledMessagePost{
					ChatJID:     utils.EncodeJidProto(v.ChatJID),
					RevealKeyID: proto.String(v.RevealKeyID),
					Status:      proto.String(v.Status),
					Timestamp:   proto.Int64(v.Mex.Timestamp.Unix()),
					OpName:      proto.String(v.Mex.OpName),
				}
				eventChan <- MessageEvent{eventType: 78, message: &ev}
			}
		case *events.ScheduledMessageReveal:
			if subscribers[79] {
				ev := defproto.ScheduledMessageReveal{
					ChatJID:            utils.EncodeJidProto(v.ChatJID),
					SenderJID:          utils.EncodeJidProto(v.SenderJID),
					RevealKeyID:        proto.String(v.RevealKeyID),
					RevealKey:          v.RevealKey,
					ScheduledTimestamp: proto.Int64(v.ScheduledTimestamp.Unix()),
					Timestamp:          proto.Int64(v.Mex.Timestamp.Unix()),
					OpName:             proto.String(v.Mex.OpName),
				}
				eventChan <- MessageEvent{eventType: 79, message: &ev}
			}
		}

		// C.free(unsafe.Pointer(CData))
	}
	client.AddEventHandler(eventHandler)
	qrFuncCb := func(data string) {
		cstr := C.CString(data)
		defer C.free(unsafe.Pointer(cstr))
		cUUID := C.CString(uuid)
		defer C.free(unsafe.Pointer(cUUID))
		C.call_c_func_string(qrCb, cUUID, cstr)
	}
	logStatusCb := func(eventName string) {
		cstr := C.CString(eventName)
		defer C.free(unsafe.Pointer(cstr))
		cUUID := C.CString(uuid)
		defer C.free(unsafe.Pointer(cUUID))
		C.call_c_func_string(logStatus, cUUID, cstr)
	}
	if client.Store.ID == nil {
		// No ID stored, new login
		if int(pairphoneSize) > 0 {
			phone_number := getByteByAddr(pairphone, pairphoneSize)
			var PairPhone defproto.PairPhoneParams
			err_pairparams := proto.Unmarshal(phone_number, &PairPhone)
			if err_pairparams != nil {
				return C.CString(err_pairparams.Error())
			}
			phone := *PairPhone.Phone
			notif := *PairPhone.ShowPushNotification
			displayname := *PairPhone.ClientDisplayName
			clientType := *PairPhone.ClientType
			client.Connect()
			code_, code_err := client.PairPhone(context.Background(), phone, notif, pairClientTypeFromInt(clientType), displayname)
			if code_err != nil {
				return C.CString(code_err.Error())
			}
			fmt.Println("Pair Code: ", code_)
			// for stat := range loginStateChan {
			//	if stat {
			//		break
			//	}
			// }

		} else {
			// Tied to the client context so Stop also ends the QR wait below.
			qrChan, _ := client.GetQRChannel(ctx)
			err = client.Connect()
			if err != nil {
				return C.CString(err.Error())
			}
			// whatsmeow leaves the QR channel open when the client is
			// disconnected on purpose, so also stop waiting once Stop
			// cancels the client context.
		waitForQR:
			for {
				select {
				case evt, ok := <-qrChan:
					if !ok {
						break waitForQR
					}
					if evt.Event == "code" {
						// Render the QR code here
						// e.g. qrterminal.GenerateHalfBlock(evt.Code, qrterminal.L, os.Stdout)
						// or just manually `echo 2@... | qrencode -t ansiutf8` in a terminal
						qrFuncCb(evt.Code)
						// C.free(unsafe.Pointer(cstr))
					} else {
						fmt.Println("Login event:", evt.Event)
						logStatusCb(evt.Event)
					}
				case <-ctx.Done():
					return nil
				}
			}
		}
	} else {
		// Already logged in, just connect
		err = client.Connect()
		if err != nil {
			return C.CString(err.Error())
		}
	}

	if int(pairphoneSize) > 0 {
	waitForLogin:
		for {
			select {
			case stat := <-loginStateChan:
				if stat {
					break waitForLogin
				}
			case <-ctx.Done():
				return nil
			}
		}
	}

	// Listen to Ctrl+C (you can also do something else that prevents the program from exiting)
	if cbErr := CallbackFunction(ctx, event, uuid); cbErr != nil {
		return C.CString(cbErr.Error())
	}
	return nil
}

//export Disconnect
func Disconnect(id *C.char) {
	client := getClient(id)
	if client == nil {
		return
	}
	client.Disconnect()
}

//export DownloadAny
func DownloadAny(id *C.char, messageProto *C.uchar, size C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.DownloadReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var message waE2E.Message
	return_ := defproto.DownloadReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(messageProto, size), &message)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	targetMsg := events.UnwrapMessage(&message)
	if targetMsg == nil {
		targetMsg = &message
	}
	data_buff, err := client.DownloadAny(context.Background(), targetMsg)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if data_buff != nil {
		return_.Binary = data_buff
	}
	return ProtoReturnV3(&return_)
}

//export DownloadAnyToFile
func DownloadAnyToFile(id *C.char, messageProto *C.uchar, size C.int, filePath *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var message waE2E.Message
	if err := proto.Unmarshal(getByteByAddr(messageProto, size), &message); err != nil {
		return C.CString(err.Error())
	}
	targetMsg := events.UnwrapMessage(&message)
	if targetMsg == nil {
		targetMsg = &message
	}
	var downloadable whatsmeow.DownloadableMessage
	switch {
	case targetMsg.ImageMessage != nil:
		downloadable = targetMsg.ImageMessage
	case targetMsg.VideoMessage != nil:
		downloadable = targetMsg.VideoMessage
	case targetMsg.AudioMessage != nil:
		downloadable = targetMsg.AudioMessage
	case targetMsg.DocumentMessage != nil:
		downloadable = targetMsg.DocumentMessage
	case targetMsg.StickerMessage != nil:
		downloadable = targetMsg.StickerMessage
	}
	outPath := C.GoString(filePath)
	if downloadable != nil {
		f, err := os.Create(outPath)
		if err != nil {
			return C.CString(err.Error())
		}
		err = client.DownloadToFile(context.Background(), downloadable, f)
		closeErr := f.Close()
		if err != nil {
			_ = os.Remove(outPath)
			return C.CString(err.Error())
		}
		if closeErr != nil {
			_ = os.Remove(outPath)
			return C.CString(closeErr.Error())
		}
		return nil
	}
	data, err := client.DownloadAny(context.Background(), &message)
	if err != nil {
		return C.CString(err.Error())
	}
	if err := os.WriteFile(outPath, data, 0o644); err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export DownloadMediaWithPath
func DownloadMediaWithPath(id *C.char, directPath *C.char, encFileHash *C.uchar, encFileHashSize C.int, fileHash *C.uchar, fileHashSize C.int, mediakey *C.uchar, mediaKeySize C.int, fileLength C.int, mediaType C.int, mmsType *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.DownloadReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	_ = fileLength // fileLength no longer used by whatsmeow's DownloadMediaWithPath; kept in C signature for ABI compatibility
	data_buff, err := client.DownloadMediaWithPath(context.Background(), C.GoString(directPath), getByteByAddr(encFileHash, encFileHashSize), getByteByAddr(fileHash, fileHashSize), getByteByAddr(mediakey, mediaKeySize), utils.MediaType[mediaType], C.GoString(mmsType), false)
	return_ := defproto.DownloadReturnFunction{}
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if data_buff != nil {
		return_.Binary = data_buff
	}
	return ProtoReturnV3(&return_)
}

//export IsOnWhatsApp
func IsOnWhatsApp(id *C.char, numbers *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.IsOnWhatsAppReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	onWhatsApp := []*defproto.IsOnWhatsAppResponse{}
	return_ := defproto.IsOnWhatsAppReturnFunction{}
	response, err := client.IsOnWhatsApp(context.Background(), strings.Split(C.GoString(numbers), " "))
	for _, participant := range response {
		onWhatsApp = append(onWhatsApp, utils.EncodeIsOnWhatsApp(participant))
	}
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if len(onWhatsApp) > 0 {
		return_.IsOnWhatsAppResponse = onWhatsApp
	} else {
		return_.Error = proto.String("Function returned nothing.")
	}
	return ProtoReturnV3(&return_)
}

//export IsConnected
func IsConnected(id *C.char) C.bool {
	client := getClient(id)
	if client == nil {
		return false
	}
	check := client.IsConnected()
	return C.bool(check)
}

//export IsLoggedIn
func IsLoggedIn(id *C.char) C.bool {
	client := getClient(id)
	if client == nil {
		return false
	}
	check := client.IsLoggedIn()
	return C.bool(check)
}

//export GetUserInfo
func GetUserInfo(id *C.char, JIDSByte *C.uchar, JIDSSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetUserInfoReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var NeoJIDS defproto.JIDArray
	JIDSBuf := getByteByAddr(JIDSByte, JIDSSize)
	err := proto.Unmarshal(JIDSBuf, &NeoJIDS)
	return_ := defproto.GetUserInfoReturnFunction{}
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	JIDS := []types.JID{}
	for _, jid := range NeoJIDS.JIDS {
		JIDS = append(JIDS, utils.DecodeJidProto(jid))
	}
	user_info, err := client.GetUserInfo(context.Background(), JIDS)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	usersinfo := []*defproto.GetUserInfoSingleReturnFunction{}
	for jid, info := range user_info {
		singlereturn := &defproto.GetUserInfoSingleReturnFunction{
			JID:      utils.EncodeJidProto(jid),
			UserInfo: utils.EncodeUserInfo(info),
		}

		usersinfo = append(usersinfo, singlereturn)
	}
	return_.UsersInfo = usersinfo
	return ProtoReturnV3(&return_)
}

//export SetProxyAddress
func SetProxyAddress(id *C.char, proxySettingsRaw *C.struct_ProxySettings) *C.char {
	uuid := C.GoString(id)
	client, exists := lookupClient(uuid)
	if !exists {
		return C.CString("client not found")
	}
	err := applyProxySettings(client, proxySettingsRaw)
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

// /GROUP
//
//export GetGroupInfo
func GetGroupInfo(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		groupinfo := defproto.GetGroupInfoReturnFunction{Error: proto.String("client not found for the given uuid")}
		return ProtoReturnV3(&groupinfo)
	}
	var neoJIDProto defproto.JID
	jidbyte := getByteByAddr(JIDByte, JIDSize)
	groupinfo := defproto.GetGroupInfoReturnFunction{}
	err := proto.Unmarshal(jidbyte, &neoJIDProto)
	if err != nil {
		groupinfo.Error = proto.String(err.Error())
		return ProtoReturnV3(&groupinfo)
	}
	decodeJid := utils.DecodeJidProto(&neoJIDProto)
	info, err_info := client.GetGroupInfo(context.Background(), decodeJid)
	if err_info != nil {
		groupinfo.Error = proto.String(err_info.Error())
		return ProtoReturnV3(&groupinfo)
	}
	if info != nil {
		groupinfo.GroupInfo = utils.EncodeGroupInfo(info)
		return ProtoReturnV3(&groupinfo)
	}
	return ProtoReturnV3(&groupinfo)
}

//export GetGroupInfoFromInvite
func GetGroupInfoFromInvite(id *C.char, JIDByte *C.uchar, JIDSize C.int, inviter *C.uchar, inviterSize C.int, code *C.char, expiration C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_proto := defproto.GetGroupInfoReturnFunction{}
		return_proto.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_proto)
	}
	var JIDInviter defproto.JID
	var JID defproto.JID
	err_jid := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	return_proto := defproto.GetGroupInfoReturnFunction{}
	if err_jid != nil {
		return_proto.Error = proto.String(err_jid.Error())
		return ProtoReturnV3(&return_proto)
	}
	err_inviter := proto.Unmarshal(getByteByAddr(inviter, inviterSize), &JIDInviter)
	if err_inviter != nil {
		return_proto.Error = proto.String(err_inviter.Error())
		return ProtoReturnV3(&return_proto)
	}
	group_info, err := client.GetGroupInfoFromInvite(context.Background(), utils.DecodeJidProto(&JID), utils.DecodeJidProto(&JIDInviter), C.GoString(code), int64(expiration))
	if err != nil {
		return_proto.Error = proto.String(err.Error())
	}
	if group_info != nil {
		return_proto.GroupInfo = utils.EncodeGroupInfo(group_info)
	}
	return ProtoReturnV3(&return_proto)
}

//export GetGroupInfoFromLink
func GetGroupInfoFromLink(id *C.char, code *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_proto := defproto.GetGroupInfoReturnFunction{}
		return_proto.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_proto)
	}
	return_proto := defproto.GetGroupInfoReturnFunction{}
	info, err := client.GetGroupInfoFromLink(context.Background(), C.GoString(code))
	if err != nil {
		return_proto.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_proto)
	}
	if info != nil {
		return_proto.GroupInfo = utils.EncodeGroupInfo(info)
	}
	return ProtoReturnV3(&return_proto)
}

//export GetGroupRequestParticipants
func GetGroupRequestParticipants(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetGroupRequestParticipantsReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	return_ := defproto.GetGroupRequestParticipantsReturnFunction{}
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	request_participants, err_request := client.GetGroupRequestParticipants(context.Background(), utils.DecodeJidProto(&JID))
	participants := []*defproto.GroupParticipantRequest{}
	for _, participant := range request_participants {
		participants = append(participants, &defproto.GroupParticipantRequest{
			Participant: utils.EncodeJidProto(participant.JID),
			TimeAt:      proto.Uint64(uint64(participant.RequestedAt.UnixMicro())),
		})
	}
	return_.Participants = participants
	// return_ := defproto.GetGroupRequestParticipantsReturnFunction{
	// Participants: participants,
	// }
	if err_request != nil {
		return_.Error = proto.String(err_request.Error())
		return ProtoReturnV3(&return_)
	}
	return ProtoReturnV3(&return_)
}

//export GetLinkedGroupsParticipants
func GetLinkedGroupsParticipants(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.ReturnFunctionWithError{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	return_ := defproto.ReturnFunctionWithError{}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	JIDS, err_get := client.GetLinkedGroupsParticipants(context.Background(), utils.DecodeJidProto(&JID))
	if err_get != nil {
		return_.Error = proto.String(err_get.Error())
		return ProtoReturnV3(&return_)
	}
	neonizeJID := []*defproto.JID{}
	for _, jid := range JIDS {
		neonizeJID = append(neonizeJID, utils.EncodeJidProto(jid))
	}
	return_.Return = &defproto.ReturnFunctionWithError_GetLinkedGroupsParticipants{
		GetLinkedGroupsParticipants: &defproto.JIDArray{
			JIDS: neonizeJID,
		},
	}
	return ProtoReturnV3(&return_)
}

//export SetGroupName
func SetGroupName(id *C.char, JIDByte *C.uchar, JIDSize C.int, name *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	jidbyte := getByteByAddr(JIDByte, JIDSize)
	var neoJIDProto defproto.JID
	err := proto.Unmarshal(jidbyte, &neoJIDProto)
	if err != nil {
		return C.CString(err.Error())
	}
	status_err := client.SetGroupName(context.Background(), utils.DecodeJidProto(&neoJIDProto), C.GoString(name))
	if status_err != nil {
		return C.CString(status_err.Error())
	}
	return nil
}

//export RejectCall
func RejectCall(id *C.char, JIDByte *C.uchar, JIDSize C.int, callID *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	jidbyte := getByteByAddr(JIDByte, JIDSize)
	var neoJIDProto defproto.JID
	err := proto.Unmarshal(jidbyte, &neoJIDProto)
	if err != nil {
		return C.CString(err.Error())
	}
	// callFrom is the caller's JID (the CallOffer creator); whatsmeow addresses the <reject> to it.
	status_err := client.RejectCall(context.Background(), utils.DecodeJidProto(&neoJIDProto), C.GoString(callID))
	if status_err != nil {
		return C.CString(status_err.Error())
	}
	return nil
}

//export SetGroupPhoto
func SetGroupPhoto(id *C.char, JIDByte *C.uchar, JIDSize C.int, Photo *C.uchar, PhotoSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.SetGroupPhotoReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var neoJIDProto defproto.JID
	return_ := defproto.SetGroupPhotoReturnFunction{}
	JIDbyte := getByteByAddr(JIDByte, JIDSize)
	err := proto.Unmarshal(JIDbyte, &neoJIDProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	photo_buf := getByteByAddr(Photo, PhotoSize)
	response, err_status := client.SetGroupPhoto(context.Background(), utils.DecodeJidProto(&neoJIDProto), photo_buf)
	return_.PictureID = &response
	if err_status != nil {
		return_.Error = proto.String(err_status.Error())
	}
	return ProtoReturnV3(&return_)
}

//export SetProfilePhoto
func SetProfilePhoto(id *C.char, Photo *C.uchar, PhotoSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.SetGroupPhotoReturnFunction{Error: proto.String("client not found for the given uuid")}
		return ProtoReturnV3(&return_)
	}
	var empty types.JID
	photo_buf := getByteByAddr(Photo, PhotoSize)
	response, err_status := client.SetGroupPhoto(context.Background(), empty, photo_buf)
	return_ := defproto.SetGroupPhotoReturnFunction{
		PictureID: &response,
	}
	if err_status != nil {
		return_.Error = proto.String(err_status.Error())
	}
	return ProtoReturnV3(&return_)
}

//export LeaveGroup
func LeaveGroup(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var neoJIDProto defproto.JID
	JIDbyte := getByteByAddr(JIDByte, JIDSize)
	err := proto.Unmarshal(JIDbyte, &neoJIDProto)
	if err != nil {
		return C.CString(err.Error())
	}
	err_status := client.LeaveGroup(context.Background(), utils.DecodeJidProto(&neoJIDProto))
	if err_status != nil {
		return C.CString(err_status.Error())
	}
	return nil
}

//export GetGroupInviteLink
func GetGroupInviteLink(id *C.char, JIDByte *C.uchar, JIDSize C.int, revoke C.bool) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetGroupInviteLinkReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var neoJIDProto defproto.JID
	JIDbyte := getByteByAddr(JIDByte, JIDSize)
	return_ := defproto.GetGroupInviteLinkReturnFunction{}
	err := proto.Unmarshal(JIDbyte, &neoJIDProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	url, err := client.GetGroupInviteLink(context.Background(), utils.DecodeJidProto(&neoJIDProto), bool(revoke))
	return_.InviteLink = &url
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return ProtoReturnV3(&return_)
}

//export JoinGroupWithLink
func JoinGroupWithLink(id *C.char, code *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.JoinGroupWithLinkReturnFunction{Error: proto.String("client not found for the given uuid")}
		return ProtoReturnV3(&return_)
	}
	jid, err := client.JoinGroupWithLink(context.Background(), C.GoString(code))

	neojid := utils.EncodeJidProto(jid)

	return_ := defproto.JoinGroupWithLinkReturnFunction{
		Jid: neojid,
	}
	if err != nil {
		return_.Error = proto.String(err.Error())
	}

	return ProtoReturnV3(&return_)
}

//export JoinGroupWithInvite
func JoinGroupWithInvite(id *C.char, JIDByte *C.uchar, JIDSize C.int, inviterByte *C.uchar, inviterSize C.int, code *C.char, expiration C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID, Inviter defproto.JID
	err := proto.Unmarshal(getByteByAddr(inviterByte, inviterSize), &Inviter)
	if err != nil {
		return C.CString(err.Error())
	}
	err_unmarshal := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err_unmarshal != nil {
		return C.CString(err_unmarshal.Error())
	}
	err_join := client.JoinGroupWithInvite(context.Background(), utils.DecodeJidProto(&JID), utils.DecodeJidProto(&Inviter), C.GoString(code), int64(expiration))
	if err_join != nil {
		return C.CString(err_join.Error())
	}
	return nil
}

//export LinkGroup
func LinkGroup(id *C.char, parent *C.uchar, parentSize C.int, child *C.uchar, childSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var parentJID, childJID defproto.JID
	err_parent := proto.Unmarshal(getByteByAddr(parent, parentSize), &parentJID)
	if err_parent != nil {
		return C.CString(err_parent.Error())
	}
	err_child := proto.Unmarshal(getByteByAddr(child, childSize), &childJID)
	if err_child != nil {
		return C.CString(err_child.Error())
	}
	err := client.LinkGroup(context.Background(), utils.DecodeJidProto(&parentJID), utils.DecodeJidProto(&childJID))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SendChatPresence
func SendChatPresence(id *C.char, JIDByte *C.uchar, JIDSize C.int, state C.int, media C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	jidbyte := getByteByAddr(JIDByte, JIDSize)
	var neonize_jid defproto.JID
	err := proto.Unmarshal(jidbyte, &neonize_jid)
	if err != nil {
		return C.CString(err.Error())
	}
	err_status := client.SendChatPresence(
		context.Background(),
		utils.DecodeJidProto(&neonize_jid),
		utils.ChatPresence[int(state)],
		utils.ChatPresenceMedia[int(media)],
	)
	if err_status != nil {
		return C.CString(err_status.Error())
	}
	return nil
}

//export BuildRevoke
func BuildRevoke(id *C.char, ChatByte *C.uchar, ChatSize C.int, SenderByte *C.uchar, SenderSize C.int, messageID *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return ProtoReturnV3(&waE2E.Message{})
	}
	var Chat defproto.JID
	var Sender defproto.JID
	chatByte := getByteByAddr(ChatByte, ChatSize)
	senderByte := getByteByAddr(SenderByte, SenderSize)
	err := proto.Unmarshal(chatByte, &Chat)
	return_ := defproto.BuildMessageReturnFunction{}

	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	err_ := proto.Unmarshal(senderByte, &Sender)
	if err_ != nil {
		return_.Error = proto.String(err_.Error())
		return ProtoReturnV3(&return_)
	}
	message := client.BuildRevoke(
		utils.DecodeJidProto(&Chat),
		utils.DecodeJidProto(&Sender),
		C.GoString(messageID),
	)
	return_.Message = message
	return ProtoReturnV3(&return_)
}

//export BuildPollVoteCreation
func BuildPollVoteCreation(id *C.char, name *C.char, options *C.uchar, optionsSize C.int, selectableOptionCount C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return ProtoReturnV3(&waE2E.Message{})
	}
	var options_proto defproto.ArrayString
	option_byte := getByteByAddr(options, optionsSize)
	return_ := defproto.BuildMessageReturnFunction{}
	err := proto.Unmarshal(option_byte, &options_proto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	msg := client.BuildPollCreation(C.GoString(name), options_proto.Data, int(selectableOptionCount))
	return_.Message = msg
	return ProtoReturnV3(&return_)
}

//export CreateNewsletter
func CreateNewsletter(id *C.char, createNewsletterParams *C.uchar, size C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.CreateNewsLetterReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var neonizeParams defproto.CreateNewsletterParams
	params_byte := getByteByAddr(createNewsletterParams, size)
	return_ := defproto.CreateNewsLetterReturnFunction{}
	err := proto.Unmarshal(params_byte, &neonizeParams)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	metadata, err_metadata := client.CreateNewsletter(context.Background(), utils.DecodeCreateNewsletterParams(&neonizeParams))
	if err_metadata != nil {
		return_.Error = proto.String(err_metadata.Error())
	}
	if metadata != nil {
		return_.NewsletterMetadata = utils.EncodeNewsLetterMessageMetadata(*metadata)
	}
	return ProtoReturnV3(&return_)
}

//export FollowNewsletter
func FollowNewsletter(id *C.char, jid *C.uchar, size C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	jid_byte := getByteByAddr(jid, size)
	unmarshal_err := proto.Unmarshal(jid_byte, &JID)
	if unmarshal_err != nil {
		return C.CString(unmarshal_err.Error())
	}
	err := client.FollowNewsletter(context.Background(), utils.DecodeJidProto(&JID))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export GetNewsletterInfo
func GetNewsletterInfo(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		metadata_proto := defproto.CreateNewsLetterReturnFunction{Error: proto.String("client not found for the given uuid")}
		return ProtoReturnV3(&metadata_proto)
	}
	var JID defproto.JID
	metadata_proto := defproto.CreateNewsLetterReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		metadata_proto.Error = proto.String(err.Error())
		return ProtoReturnV3(&metadata_proto)
	}
	metadata, err_metadata := client.GetNewsletterInfo(context.Background(), utils.DecodeJidProto(&JID))
	if metadata != nil {
		metadata_proto.NewsletterMetadata = utils.EncodeNewsLetterMessageMetadata(*metadata)
	}
	if err_metadata != nil {
		metadata_proto.Error = proto.String(err_metadata.Error())
	}
	return ProtoReturnV3(&metadata_proto)
}

//export GetNewsletterInfoWithInvite
func GetNewsletterInfoWithInvite(id *C.char, key *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.CreateNewsLetterReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.CreateNewsLetterReturnFunction{}
	metadata, err := client.GetNewsletterInfoWithInvite(context.Background(), C.GoString(key))
	if metadata != nil {
		return_.NewsletterMetadata = utils.EncodeNewsLetterMessageMetadata(*metadata)
	}
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return ProtoReturnV3(&return_)
}

//export GetNewsletterMessageUpdate
func GetNewsletterMessageUpdate(id *C.char, JIDByte *C.uchar, JIDSize C.int, Count C.int, Since C.int, After C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetNewsletterMessageUpdateReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return_ := defproto.GetNewsletterMessageUpdateReturnFunction{}
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	newsletterMessage, errnewsletter := client.GetNewsletterMessageUpdates(context.Background(), utils.DecodeJidProto(&JID), &whatsmeow.GetNewsletterUpdatesParams{
		Count: int(Count),
		Since: time.Unix(int64(Since), 0),
		After: int(After),
	})
	return_ := defproto.GetNewsletterMessageUpdateReturnFunction{}
	if errnewsletter != nil {
		return_.Error = proto.String(errnewsletter.Error())
	}
	NewsletterMessages := []*defproto.NewsletterMessage{}
	for _, msg := range newsletterMessage {
		if encoded := utils.EncodeNewsletterMessage(msg); encoded != nil {
			NewsletterMessages = append(NewsletterMessages, encoded)
		}
	}
	if len(NewsletterMessages) > 0 {
		return_.NewsletterMessage = NewsletterMessages
	}
	return ProtoReturnV3(&return_)
}

//export GetNewsletterMessages
func GetNewsletterMessages(id *C.char, JIDByte *C.uchar, JIDSize C.int, Count C.int, Before C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetNewsletterMessageUpdateReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return_ := defproto.GetNewsletterMessageUpdateReturnFunction{}
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	newsletterMessage, errnewsletter := client.GetNewsletterMessages(context.Background(), utils.DecodeJidProto(&JID), &whatsmeow.GetNewsletterMessagesParams{
		Count:  int(Count),
		Before: int(Before),
	})
	return_ := defproto.GetNewsletterMessageUpdateReturnFunction{}
	if errnewsletter != nil {
		return_.Error = proto.String(errnewsletter.Error())
	}
	NewsletterMessages := []*defproto.NewsletterMessage{}
	for _, msg := range newsletterMessage {
		if encoded := utils.EncodeNewsletterMessage(msg); encoded != nil {
			NewsletterMessages = append(NewsletterMessages, encoded)
		}
	}
	if len(NewsletterMessages) > 0 {
		return_.NewsletterMessage = NewsletterMessages
	}
	return ProtoReturnV3(&return_)
}

//export Logout
func Logout(id *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.Logout(context.TODO())
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export MarkRead
func MarkRead(id *C.char, ids *C.char, timestamp C.int, chatByte *C.uchar, chatSize C.int, senderByte *C.uchar, senderSize C.int, receiptType *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var chatJID, senderJID defproto.JID
	chat_err := proto.Unmarshal(getByteByAddr(chatByte, chatSize), &chatJID)
	if chat_err != nil {
		return C.CString(chat_err.Error())
	}
	sender_err := proto.Unmarshal(getByteByAddr(senderByte, senderSize), &senderJID)
	if sender_err != nil {
		return C.CString(sender_err.Error())
	}
	err := client.MarkRead(context.Background(), strings.Split(C.GoString(ids), " "), time.Unix(int64(timestamp), 0), utils.DecodeJidProto(&chatJID), utils.DecodeJidProto(&senderJID), types.ReceiptType(C.GoString(receiptType)))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export NewsletterMarkViewed
func NewsletterMarkViewed(id *C.char, JIDByte *C.uchar, JIDSize C.int, MessageServerID *C.uchar, MessageServerIDSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	raw := getByteByAddr(MessageServerID, MessageServerIDSize)
	serverIDs := make([]int, 0, len(raw))
	for _, msid := range raw {
		serverIDs = append(serverIDs, int(msid))
	}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_return := client.NewsletterMarkViewed(context.Background(), utils.DecodeJidProto(&JID), serverIDs)
	if err_return != nil {
		return C.CString(err_return.Error())
	}
	return nil
}

//export  NewsletterSendReaction
func NewsletterSendReaction(id *C.char, JIDByte *C.uchar, JIDSize, messageServerID C.int, reaction *C.char, messageID *C.char) *C.char {
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_react := getClient(id).NewsletterSendReaction(context.Background(), utils.DecodeJidProto(&JID), int(messageServerID), C.GoString(reaction), C.GoString(messageID))
	if err_react != nil {
		return C.CString(err_react.Error())
	}
	return nil
}

//export NewsletterSubscribeLiveUpdates
func NewsletterSubscribeLiveUpdates(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.NewsletterSubscribeLiveUpdatesReturnFunction{Error: proto.String("client not found for the given uuid")}
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return_ := defproto.NewsletterSubscribeLiveUpdatesReturnFunction{}
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	duration, err_subs := client.NewsletterSubscribeLiveUpdates(context.Background(), utils.DecodeJidProto(&JID))
	return_ := defproto.NewsletterSubscribeLiveUpdatesReturnFunction{
		Duration: proto.Int64(int64(duration)),
	}
	if err_subs != nil {
		return_.Error = proto.String(err_subs.Error())
	}
	return ProtoReturnV3(&return_)
}

//export NewsletterToggleMute
func NewsletterToggleMute(id *C.char, JIDByte *C.uchar, JIDSize C.int, mute C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_togglemute := client.NewsletterToggleMute(context.Background(), utils.DecodeJidProto(&JID), bool(mute))
	if err_togglemute != nil {
		return C.CString(err_togglemute.Error())
	}
	return nil
}

//export ResolveBusinessMessageLink
func ResolveBusinessMessageLink(id *C.char, code *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.ResolveBusinessMessageLinkReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.ResolveBusinessMessageLinkReturnFunction{}
	message_link, err := client.ResolveBusinessMessageLink(context.Background(), C.GoString(code))
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	if message_link != nil {
		return_.MessageLinkTarget = utils.EncodeBusinessMessageLinkTarget(*message_link)
	}
	return ProtoReturnV3(&return_)
}

//export ResolveContactQRLink
func ResolveContactQRLink(id *C.char, code *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.ResolveContactQRLinkReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.ResolveContactQRLinkReturnFunction{}
	contact, err := client.ResolveContactQRLink(context.Background(), C.GoString(code))
	if contact != nil {
		return_.ContactQrLink = utils.EncodeContactQRLinkTarget(*contact)
	}
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return ProtoReturnV3(&return_)
}

//export PairPhone
func PairPhone(id *C.char, pairPhoneByte *C.uchar, pairPhoneSize C.int) *C.struct_BytesReturn {
	return_ := defproto.PairPhoneReturnFunction{}

	var pairPhoneParams defproto.PairPhoneParams
	err_unmarshal := proto.Unmarshal(getByteByAddr(pairPhoneByte, pairPhoneSize), &pairPhoneParams)
	if err_unmarshal != nil {
		return_.Error = proto.String(err_unmarshal.Error())
		return ProtoReturnV3(&return_)
	}

	client := getClient(id)
	if client == nil {
		return_.Error = proto.String("client is nil: ensure client is connected before calling PairPhone, or pass pairphone to connect()")
		return ProtoReturnV3(&return_)
	}
	code, err := client.PairPhone(
		context.Background(),
		*pairPhoneParams.Phone,
		*pairPhoneParams.ShowPushNotification,
		pairClientTypeFromInt(*pairPhoneParams.ClientType),
		*pairPhoneParams.ClientDisplayName,
	)

	if err != nil {
		return_.Error = proto.String(err.Error())
	} else {
		return_.Code = proto.String(code)
	}

	return ProtoReturnV3(&return_)
}

//export SendAppState
func SendAppState(id *C.char, patchByte *C.uchar, patchSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var patchInfo defproto.PatchInfo
	err_unmarshal := proto.Unmarshal(getByteByAddr(patchByte, patchSize), &patchInfo)
	if err_unmarshal != nil {
		return C.CString(err_unmarshal.Error())
	}
	err := client.SendAppState(context.Background(), *utils.DecodePatchInfo(&patchInfo))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export FetchAppState
func FetchAppState(id *C.char, name *C.char, fullSync C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.FetchAppState(context.Background(), appstate.WAPatchName(C.GoString(name)), fullSync != 0, false)
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export RequestAppStateRecovery
func RequestAppStateRecovery(id *C.char, name *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	_, err := client.SendPeerMessage(context.Background(), whatsmeow.BuildAppStateRecoveryRequest(appstate.WAPatchName(C.GoString(name))))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SetDefaultDisappearingTimer
func SetDefaultDisappearingTimer(id *C.char, timer C.int64_t) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.SetDefaultDisappearingTimer(context.Background(), time.Duration(int64(timer)))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SetDisappearingTimer
func SetDisappearingTimer(id *C.char, JIDByte *C.uchar, JIDSize C.int, timer C.int64_t, settingTS C.int64_t) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err_ := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err_ != nil {
		return C.CString(err_.Error())
	}
	err := client.SetDisappearingTimer(context.Background(), utils.DecodeJidProto(&JID), time.Duration(timer), time.UnixMilli(int64(settingTS)))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SetForceActiveDeliveryReceipts
func SetForceActiveDeliveryReceipts(id *C.char, active C.bool) {
	client := getClient(id)
	if client == nil {
		return
	}
	client.SetForceActiveDeliveryReceipts(bool(active))
}

//export SetGroupAnnounce
func SetGroupAnnounce(id *C.char, JIDByte *C.uchar, JIDSize C.int, announce C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_announce := client.SetGroupAnnounce(context.Background(), utils.DecodeJidProto(&JID), bool(announce))
	if err_announce != nil {
		return C.CString(err_announce.Error())
	}
	return nil
}

//export SetGroupLocked
func SetGroupLocked(id *C.char, JIDByte *C.uchar, JIDSize C.int, locked C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_locked := client.SetGroupLocked(context.Background(), utils.DecodeJidProto(&JID), bool(locked))
	if err_locked != nil {
		return C.CString(err_locked.Error())
	}
	return nil
}

//export SetGroupJoinApprovalMode
func SetGroupJoinApprovalMode(id *C.char, JIDByte *C.uchar, JIDSize C.int, mode C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_approval := client.SetGroupJoinApprovalMode(context.Background(), utils.DecodeJidProto(&JID), bool(mode))
	if err_approval != nil {
		return C.CString(err_approval.Error())
	}
	return nil
}

//export SetGroupMemberAddMode
func SetGroupMemberAddMode(id *C.char, JIDByte *C.uchar, JIDSize C.int, mode *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_mode := client.SetGroupMemberAddMode(context.Background(), utils.DecodeJidProto(&JID), types.GroupMemberAddMode(C.GoString(mode)))
	if err_mode != nil {
		return C.CString(err_mode.Error())
	}
	return nil
}

//export SetGroupTopic
func SetGroupTopic(id *C.char, JIDByte *C.uchar, JIDSize C.int, previousID, newID, topic *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_topic := client.SetGroupTopic(context.Background(), utils.DecodeJidProto(&JID), C.GoString(previousID), C.GoString(newID), C.GoString(topic))
	if err_topic != nil {
		return C.CString(err_topic.Error())
	}
	return nil
}

//export SetPrivacySetting
func SetPrivacySetting(id *C.char, name *C.char, value *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.SetPrivacySettingReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.SetPrivacySettingReturnFunction{}
	privacy_settings, err := client.SetPrivacySetting(context.Background(), types.PrivacySettingType(C.GoString(name)), types.PrivacySetting(C.GoString(value)))
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	return_.Settings = utils.EncodePrivacySettings(privacy_settings)
	return ProtoReturnV3(&return_)
}

//export SetPassive
func SetPassive(id *C.char, passive C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.SetPassive(context.Background(), bool(passive))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SetStatusMessage
func SetStatusMessage(id *C.char, msg, emoji *C.char, seconds C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	txt := C.GoString(msg)
	status := types.SetStatusInput{Text: &txt}
	if emojiText := C.GoString(emoji); emojiText != "" {
		status.Emoji = &types.SetStatusEmoji{Content: emojiText}
	}
	if seconds > 0 {
		status.Duration = jsontime.S(time.Duration(seconds) * time.Second)
	}
	err := client.SetStatusMessage(context.Background(), status)
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SubscribePresence
func SubscribePresence(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_ := client.SubscribePresence(context.Background(), utils.DecodeJidProto(&JID))
	if err_ != nil {
		return C.CString(err_.Error())
	}
	return nil
}

//export UnfollowNewsletter
func UnfollowNewsletter(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return C.CString(err.Error())
	}
	err_ := client.UnfollowNewsletter(context.Background(), utils.DecodeJidProto(&JID))
	if err_ != nil {
		return C.CString(err_.Error())
	}
	return nil
}

//export UnlinkGroup
func UnlinkGroup(id *C.char, parentByte *C.uchar, parentSize C.int, childByte *C.uchar, childSize C.int) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var parent, child defproto.JID
	err_p := proto.Unmarshal(getByteByAddr(parentByte, parentSize), &parent)
	if err_p != nil {
		return C.CString(err_p.Error())
	}
	err_c := proto.Unmarshal(getByteByAddr(childByte, childSize), &child)
	if err_c != nil {
		return C.CString(err_c.Error())
	}
	err := client.UnlinkGroup(context.Background(), utils.DecodeJidProto(&parent), utils.DecodeJidProto(&child))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export UpdateBlocklist
func UpdateBlocklist(id *C.char, jidByte *C.uchar, JIDSize C.int, action *C.char, dhash *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetBlocklistReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	return_ := defproto.GetBlocklistReturnFunction{}
	err_j := proto.Unmarshal(getByteByAddr(jidByte, JIDSize), &JID)
	if err_j != nil {
		return_.Error = proto.String(err_j.Error())
		return ProtoReturnV3(&return_)
	}
	blocklist, err := client.UpdateBlocklist(context.Background(), utils.DecodeJidProto(&JID), events.BlocklistChangeAction(C.GoString(action)), C.GoString(dhash))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if blocklist != nil {
		return_.Blocklist = utils.EncodeBlocklist(blocklist)
	}
	return ProtoReturnV3(&return_)
}

//export UpdateGroupParticipants
func UpdateGroupParticipants(id *C.char, JIDByte *C.uchar, JIDSize C.int, participantsChanges *C.uchar, participantSize C.int, action *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.UpdateGroupParticipantsReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	var jidArray defproto.JIDArray
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	return_ := defproto.UpdateGroupParticipantsReturnFunction{}
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	err_ := proto.Unmarshal(getByteByAddr(participantsChanges, participantSize), &jidArray)
	if err_ != nil {
		return_.Error = proto.String(err_.Error())
		return ProtoReturnV3(&return_)
	}
	ParticipantChanges := make([]types.JID, len(jidArray.JIDS))
	for i, participant := range jidArray.JIDS {
		ParticipantChanges[i] = utils.DecodeJidProto(participant)
	}
	participants, err_changes := client.UpdateGroupParticipants(context.Background(), utils.DecodeJidProto(&JID), ParticipantChanges, whatsmeow.ParticipantChange(C.GoString(action)))
	if err_changes != nil {
		return_.Error = proto.String(err_changes.Error())
	}
	neonizeParticipants := make([]*defproto.GroupParticipant, len(participants))
	for i, participant := range participants {
		neonizeParticipants[i] = utils.EncodeGroupParticipant(participant)
	}
	return_.Participants = neonizeParticipants
	return ProtoReturnV3(&return_)
}

//export UpdateGroupRequestParticipants
func UpdateGroupRequestParticipants(id *C.char, JIDByte *C.uchar, JIDSize C.int, participantsChanges *C.uchar, participantSize C.int, action *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.UpdateGroupParticipantsReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	var jidArray defproto.JIDArray
	return_ := defproto.UpdateGroupParticipantsReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	err_ := proto.Unmarshal(getByteByAddr(participantsChanges, participantSize), &jidArray)
	if err_ != nil {
		return_.Error = proto.String(err_.Error())
		return ProtoReturnV3(&return_)
	}
	ParticipantChanges := make([]types.JID, len(jidArray.JIDS))
	for i, participant := range jidArray.JIDS {
		ParticipantChanges[i] = utils.DecodeJidProto(participant)
	}
	participants, err_changes := client.UpdateGroupRequestParticipants(context.Background(), utils.DecodeJidProto(&JID), ParticipantChanges, whatsmeow.ParticipantRequestChange(C.GoString(action)))
	if err_changes != nil {
		return_.Error = proto.String(err_changes.Error())
	}
	neonizeParticipants := make([]*defproto.GroupParticipant, len(participants))
	for i, participant := range participants {
		neonizeParticipants[i] = utils.EncodeGroupParticipant(participant)
	}
	return_.Participants = neonizeParticipants
	return ProtoReturnV3(&return_)
}

//export GetPrivacySettings
func GetPrivacySettings(id *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return ProtoReturnV3(&defproto.PrivacySettings{})
	}
	settings := utils.EncodePrivacySettings(client.GetPrivacySettings(context.Background()))
	return ProtoReturnV3(settings)
}

//export GetProfilePicture
func GetProfilePicture(id *C.char, JIDByte *C.uchar, JIDSize C.int, paramsByte *C.uchar, paramsSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetProfilePictureReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var neonizeJID defproto.JID
	var neonizeParams defproto.GetProfilePictureParams
	return_ := defproto.GetProfilePictureReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &neonizeJID)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	err_params := proto.Unmarshal(getByteByAddr(paramsByte, paramsSize), &neonizeParams)
	if err_params != nil {
		return_.Error = proto.String(err_params.Error())
		return ProtoReturnV3(&return_)
	}
	picture, err_pict := client.GetProfilePictureInfo(context.Background(), utils.DecodeJidProto(&neonizeJID), utils.DecodeGetProfilePictureParams(&neonizeParams))
	if err_pict != nil {
		return_.Error = proto.String(err_pict.Error())
		return ProtoReturnV3(&return_)
	}
	if picture != nil {
		return_.Picture = utils.EncodeProfilePictureInfo(*picture)
	}
	return ProtoReturnV3(&return_)
}

//export GetBusinessProfile
func GetBusinessProfile(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	var neonizeJID defproto.JID
	return_ := defproto.GetBusinessProfileReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &neonizeJID)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	client := getClient(id)
	if client == nil {
		return_.Error = proto.String("client is nil")
		return ProtoReturnV3(&return_)
	}
	profile, err_profile := client.GetBusinessProfile(context.Background(), utils.DecodeJidProto(&neonizeJID))
	if err_profile != nil {
		return_.Error = proto.String(err_profile.Error())
		return ProtoReturnV3(&return_)
	}
	if profile != nil {
		return_.Profile = utils.EncodeBusinessProfile(*profile)
	}
	return ProtoReturnV3(&return_)
}

//export GetStatusPrivacy
func GetStatusPrivacy(id *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetStatusPrivacyReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.GetStatusPrivacyReturnFunction{}
	status_privacy_encoded := []*defproto.StatusPrivacy{}
	status_privacy, err := client.GetStatusPrivacy(context.Background())
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	for _, privacy := range status_privacy {
		status_privacy_encoded = append(status_privacy_encoded, utils.EncodeStatusPrivacy(privacy))
	}
	return_.StatusPrivacy = status_privacy_encoded
	return ProtoReturnV3(&return_)
}

//export GetSubGroups
func GetSubGroups(id *C.char, JIDByte *C.uchar, JIDSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetSubGroupsReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JID defproto.JID
	return_ := defproto.GetSubGroupsReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(JIDByte, JIDSize), &JID)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	groups := []*defproto.GroupLinkTarget{}
	linked_groups, group_err := client.GetSubGroups(context.Background(), utils.DecodeJidProto(&JID))
	if group_err != nil {
		return_.Error = proto.String(group_err.Error())
		return ProtoReturnV3(&return_)
	}
	for _, group := range linked_groups {
		groups = append(groups, utils.EncodeGroupLinkTarget(*group))
	}
	return_.GroupLinkTarget = groups
	return ProtoReturnV3(&return_)
}

//export GetSubscribedNewsletters
func GetSubscribedNewsletters(id *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetSubscribedNewslettersReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.GetSubscribedNewslettersReturnFunction{}
	newsletters_ := []*defproto.NewsletterMetadata{}
	newsletters, err_newsletter := client.GetSubscribedNewsletters(context.Background())
	for _, newsletter := range newsletters {
		newsletters_ = append(newsletters_, utils.EncodeNewsLetterMessageMetadata(*newsletter))
	}
	return_.Newsletter = newsletters_
	if err_newsletter != nil {
		return_.Error = proto.String(err_newsletter.Error())
	}
	return ProtoReturnV3(&return_)
}

//export GetUserDevices
func GetUserDevices(id *C.char, JIDSByte *C.uchar, JIDSSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetUserDevicesreturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var JIDS defproto.JIDArray
	jids := []types.JID{}
	return_ := defproto.GetUserDevicesreturnFunction{}
	err := proto.Unmarshal(getByteByAddr(JIDSByte, JIDSSize), &JIDS)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	for _, jid := range JIDS.JIDS {
		jids = append(jids, utils.DecodeJidProto(jid))
	}
	jidstypes, err_jids := client.GetUserDevicesContext(context.Background(), jids)
	neonizeJID := []*defproto.JID{}
	for _, jid := range jidstypes {
		neonizeJID = append(neonizeJID, utils.EncodeJidProto(jid))
	}
	return_.JID = neonizeJID
	if err_jids != nil {
		return_.Error = proto.String(err_jids.Error())
	}
	return ProtoReturnV3(&return_)
}

//export GetBlocklist
func GetBlocklist(id *C.char, dhash *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetBlocklistReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	blocklist, err := client.GetBlocklist(context.Background(), C.GoString(dhash))
	return_ := defproto.GetBlocklistReturnFunction{}
	if err != nil {
		return_.Error = proto.String(err.Error())
	}
	if blocklist != nil {
		return_.Blocklist = utils.EncodeBlocklist(blocklist)
	}
	return ProtoReturnV3(&return_)
}

//export BuildPollVote
func BuildPollVote(id *C.char, pollInfo *C.uchar, pollInfoSize C.int, optionName *C.uchar, optionNameSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.BuildPollVoteReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var msgInfo defproto.MessageInfo
	var optionNames defproto.ArrayString
	return_ := defproto.BuildPollVoteReturnFunction{}
	err := proto.Unmarshal(getByteByAddr(pollInfo, pollInfoSize), &msgInfo)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	err_2 := proto.Unmarshal(getByteByAddr(optionName, optionNameSize), &optionNames)
	if err_2 != nil {
		return_.Error = proto.String(err_2.Error())
		return ProtoReturnV3(&return_)
	}
	pollInfo_, err_poll := client.BuildPollVote(context.Background(), utils.DecodeMessageInfo(&msgInfo), optionNames.Data)
	if err_poll != nil {
		return_.Error = proto.String(err_poll.Error())
	}
	if pollInfo_ != nil {
		return_.PollVote = pollInfo_
	}
	return ProtoReturnV3(&return_)
}

//export BuildReaction
func BuildReaction(id *C.char, chat *C.uchar, chatSize C.int, sender *C.uchar, senderSize C.int, messageID *C.char, reaction *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return ProtoReturnV3(&waE2E.Message{})
	}
	var Chat defproto.JID
	var Sender defproto.JID
	return_ := defproto.BuildMessageReturnFunction{}
	chat_err := proto.Unmarshal(getByteByAddr(chat, chatSize), &Chat)
	if chat_err != nil {
		return_.Error = proto.String(chat_err.Error())
	}
	sender_err := proto.Unmarshal(getByteByAddr(sender, senderSize), &Sender)
	if sender_err != nil {
		return_.Error = proto.String(sender_err.Error())
	}
	msg := client.BuildReaction(
		utils.DecodeJidProto(&Chat),
		utils.DecodeJidProto(&Sender),
		C.GoString(messageID),
		C.GoString(reaction),
	)
	return_.Message = msg
	return ProtoReturnV3(&return_)
}

//export CreateGroup
func CreateGroup(id *C.char, createGroupByte *C.uchar, createGroupSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetGroupInfoReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.GetGroupInfoReturnFunction{}
	creategrupbyte := getByteByAddr(createGroupByte, createGroupSize)
	var reqCreateGroup defproto.ReqCreateGroup
	err := proto.Unmarshal(creategrupbyte, &reqCreateGroup)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	group_info, err_ := client.CreateGroup(context.Background(), utils.DecodeReqCreateGroup(&reqCreateGroup))
	if group_info != nil {
		return_.GroupInfo = utils.EncodeGroupInfo(group_info)
	}
	if err_ != nil {
		return_.Error = proto.String(err_.Error())
	}
	return ProtoReturnV3(&return_)
}

//export GetJoinedGroups
func GetJoinedGroups(id *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_ := defproto.GetJoinedGroupsReturnFunction{}
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	return_ := defproto.GetJoinedGroupsReturnFunction{}
	neonize_groups_info := []*defproto.GroupInfo{}
	joined_groups, err := client.GetJoinedGroups(context.Background())
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	for _, group_info := range joined_groups {
		neonize_groups_info = append(neonize_groups_info, utils.EncodeGroupInfo(group_info))
	}

	return_.Group = neonize_groups_info
	return ProtoReturnV3(&return_)
}

//export GetMe
func GetMe(id *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return ProtoReturnV3(&defproto.Device{})
	}
	cli := client.Store
	device := defproto.Device{
		PushName:      &cli.PushName,
		Platform:      &cli.Platform,
		BussinessName: &cli.BusinessName,
		Initialized:   &cli.Initialized,
	}
	if cli.ID != nil {
		device.JID = utils.EncodeJidProto(*cli.ID)
	}
	device.LID = utils.EncodeJidProto(cli.LID)
	return ProtoReturnV3(&device)
}

//export GetContactQRLink
func GetContactQRLink(id *C.char, revoke C.bool) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		QRLinkReturn := defproto.GetContactQRLinkReturnFunction{Error: proto.String("client not found for the given uuid")}
		return ProtoReturnV3(&QRLinkReturn)
	}
	link, err := client.GetContactQRLink(context.Background(), bool(revoke))
	QRLinkReturn := defproto.GetContactQRLinkReturnFunction{
		Link: &link,
	}
	if err != nil {
		QRLinkReturn.Error = proto.String(err.Error())
	}
	return ProtoReturnV3(&QRLinkReturn)
}

//export GetMessageForRetry
func GetMessageForRetry(id *C.char, requester *C.uchar, requesterSize C.int, to *C.uchar, toSize C.int, messageID *C.char) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return ProtoReturnV3(&waE2E.Message{})
	}
	var RequesterJID, toJID defproto.JID
	return_ := defproto.GetMessageForRetryReturnFunction{}
	err_req := proto.Unmarshal(getByteByAddr(requester, requesterSize), &RequesterJID)
	if err_req != nil {
		return_.Error = proto.String(err_req.Error())
		return ProtoReturnV3(&return_)
	}
	err_to := proto.Unmarshal(getByteByAddr(to, toSize), &toJID)
	if err_to != nil {
		return_.Error = proto.String(err_to.Error())
		return ProtoReturnV3(&return_)
	}
	msg := client.GetMessageForRetry(utils.DecodeJidProto(&RequesterJID), utils.DecodeJidProto(&toJID), C.GoString(messageID))
	if msg == nil {
		return_.IsEmpty = proto.Bool(true)
	} else {
		return_.Message = msg
	}
	return ProtoReturnV3(&return_)
}

// chat_settings_store.go
//
//export PutPinned
func PutPinned(id *C.char, user *C.uchar, userSize C.int, pinned C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	proto.Unmarshal(getByteByAddr(user, userSize), &JID)
	err := client.Store.ChatSettings.PutPinned(context.Background(), utils.DecodeJidProto(&JID), bool(pinned))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export PutArchived
func PutArchived(id *C.char, user *C.uchar, userSize C.int, archived C.bool) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	var JID defproto.JID
	proto.Unmarshal(getByteByAddr(user, userSize), &JID)
	err := client.Store.ChatSettings.PutArchived(context.Background(), utils.DecodeJidProto(&JID), bool(archived))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export GetAllDevices
func GetAllDevices(db *C.char, logCb C.ptr_to_python_function_callback_bytes2) *C.char {
	dbLog := utils.NewLogger("Database", "ERROR", utils.Callback(logCb))
	container, err := getDB(db, dbLog)
	if err != nil {
		return C.CString("error: " + err.Error())
	}

	deviceStore, err := container.GetAllDevices(context.TODO())
	if err != nil {
		return C.CString("error: " + err.Error())
	}

	var result strings.Builder
	for i, device := range deviceStore {
		if i > 0 {
			// an arbitrary delimiter (a unicode to make sure pushname doesn't collide with it)
			result.WriteString("|\u0001|")
		}
		result.WriteString(fmt.Sprintf("%s,%s,%s,%t",
			device.ID.String(),
			device.PushName,
			device.BusinessName,
			device.Initialized))
	}

	return C.CString(result.String())
}

//export SendPresence
func SendPresence(id *C.char, presence *C.char) *C.char {
	client := getClient(id)
	if client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.SendPresence(context.Background(), types.Presence(C.GoString(presence)))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export DecryptPollVote
func DecryptPollVote(id *C.char, message *C.uchar, messageSize C.int) *C.struct_BytesReturn {
	client := getClient(id)
	if client == nil {
		return_proto := defproto.ReturnFunctionWithError{}
		return_proto.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_proto)
	}
	var pvmessage defproto.Message
	return_proto := defproto.ReturnFunctionWithError{}
	err := proto.Unmarshal(getByteByAddr(message, messageSize), &pvmessage)
	if err != nil {
		return_proto.Error = proto.String(err.Error())
	}
	result, err := client.DecryptPollVote(context.Background(), utils.DecodeEventTypesMessage(&pvmessage))
	if err != nil {
		return_proto.Error = proto.String(err.Error())
	} else {
		return_proto.Return = &defproto.ReturnFunctionWithError_PollVoteMessage{
			PollVoteMessage: result,
		}
	}
	return ProtoReturnV3(&return_proto)
}

//export SendFBMessage
func SendFBMessage(id *C.char, to *C.uchar, toSize C.int, message *C.uchar, messageSize C.int, metadata *C.uchar, metadataSize C.int, extra *C.uchar, extraSize C.int) *C.struct_BytesReturn {
	_return := defproto.SendMessageReturnFunction{}
	var toJID defproto.JID
	var waConsumerApp waConsumerApplication.ConsumerApplication
	var waConsumerAppMetadata waMsgApplication.MessageApplication_Metadata
	var SendRequestExtra defproto.SendRequestExtra
	err := proto.Unmarshal(
		getByteByAddr(
			to,
			toSize,
		),
		&toJID,
	)
	if err != nil {
		_return.Error = proto.String(err.Error())
		return ProtoReturnV3(&_return)
	}
	err_1 := proto.Unmarshal(
		getByteByAddr(
			message,
			messageSize,
		),
		&waConsumerApp,
	)
	if err_1 != nil {
		_return.Error = proto.String(err_1.Error())
		return ProtoReturnV3(&_return)
	}
	err_2 := proto.Unmarshal(
		getByteByAddr(metadata, metadataSize),
		&waConsumerAppMetadata,
	)
	if err_2 != nil {
		_return.Error = proto.String(err_2.Error())
		return ProtoReturnV3(&_return)
	}
	err_3 := proto.Unmarshal(
		getByteByAddr(extra, extraSize),
		&SendRequestExtra,
	)
	if err_3 != nil {
		_return.Error = proto.String(err_3.Error())
		return ProtoReturnV3(&_return)
	}
	resp, err_fbmessage := getClient(id).SendFBMessage(
		context.Background(),
		utils.DecodeJidProto(&toJID),
		&waConsumerApp,
		&waConsumerAppMetadata,
		utils.DecodeSendRequestExtra(
			&SendRequestExtra,
		),
	)
	if err_fbmessage != nil {
		_return.Error = proto.String(err_fbmessage.Error())
	}
	response := defproto.SendResponse{
		Timestamp:    proto.Int64(resp.Timestamp.UnixNano()),
		ID:           proto.String(resp.ID),
		ServerID:     proto.Int64(int64(resp.ServerID)),
		DebugTimings: utils.EncodeMessageDebugTimings(resp.DebugTimings),
		Sender:       utils.EncodeJidProto(resp.Sender),
		Chat:         utils.EncodeJidProto(resp.Chat),
	}
	_return.SendResponse = &response
	return ProtoReturnV3(&_return)
}

func main() {
}

func FetchMe(ctx context.Context, id string) *defproto.Device {
	client := clientFor(id)
	if client == nil {
		return nil
	}
	cli := client.Store

	// Block until cli.ID is set, or until the client is stopped (a client
	// stopped before it ever logged in never gets an ID)
	if cli.ID == nil {
		ticker := time.NewTicker(100 * time.Millisecond)
		defer ticker.Stop()
		for cli.ID == nil {
			select {
			case <-ctx.Done():
				return nil
			case <-ticker.C:
			}
		}
	}

	device := defproto.Device{
		PushName:      &cli.PushName,
		Platform:      &cli.Platform,
		BussinessName: &cli.BusinessName,
		Initialized:   &cli.Initialized,
	}

	// Now guaranteed to have value
	device.JID = utils.EncodeJidProto(*cli.ID)
	device.LID = utils.EncodeJidProto(cli.LID)

	return &device
}

// comment
func CallbackFunction(ctx context.Context, callback C.ptr_to_python_function_bytes, id string) error {
	uuid := C.CString(id)
	defer C.free(unsafe.Pointer(uuid)) // released when the client's event loop exits; was leaked once per session
	channel := getEventChannel(id)
	me := FetchMe(ctx, id)
	if me == nil {
		return nil
	}
	buff, err := proto.Marshal(me)
	if err != nil {
		return err
	}
	uchars, size := getBytesAndSize(buff)
	C.call_c_func_callback_bytes(callback, uuid, uchars, size, C.int(0))
	for {
		select {
		case <-ctx.Done():
			return nil
		case message := <-channel:
			bufPtr := getBuf()
			buff, err := proto.MarshalOptions{}.MarshalAppend((*bufPtr)[:0], message.message)
			if err != nil {
				putBuf(bufPtr)
				return err
			}
			uchars, size := getBytesAndSize(buff)
			C.call_c_func_callback_bytes(callback, uuid, uchars, size, C.int(message.eventType))
			*bufPtr = buff
			putBuf(bufPtr)
		}
	}
}

//export FreeBytesStruct
func FreeBytesStruct(bytesReturn *C.struct_BytesReturn) {
	if bytesReturn == nil {
		return
	}
	if bytesReturn.data != nil {
		inlinePtr := unsafe.Add(unsafe.Pointer(bytesReturn), unsafe.Sizeof(C.struct_BytesReturn{}))
		if unsafe.Pointer(bytesReturn.data) != inlinePtr {
			C.free(unsafe.Pointer(bytesReturn.data))
		}
	}
	C.free(unsafe.Pointer(bytesReturn))
}

// FreeString releases a C string returned to Python by a function whose
// result is a *C.char (allocated by Go's C.CString). The Python side declares
// such functions restype = c_void_p and calls this from a ctypes errcheck hook
// once the string has been copied; without it the allocation is leaked, since
// a c_char_p restype would discard the pointer.
//
//export FreeString
func FreeString(str *C.char) {
	if str != nil {
		C.free(unsafe.Pointer(str))
	}
}

// RequestHistorySync asks the user's primary device for older messages.
//
// WhatsApp keeps no server-side archive for a linked device, so messages older
// than what the client already holds can only be obtained by asking the phone.
// The request is anchored on a message the client already has; the phone
// answers with up to `count` messages immediately preceding it.
//
// The answer arrives asynchronously as a HistorySync event with syncType
// ON_DEMAND, not as the return value of this call.
//
//export RequestHistorySync
func RequestHistorySync(
	id *C.char,
	ChatByte *C.uchar, ChatSize C.int,
	messageID *C.char,
	fromMe C.int,
	timestamp C.longlong,
	count C.int,
) *C.struct_BytesReturn {
	return_ := defproto.SendMessageReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var chat defproto.JID
	if err := proto.Unmarshal(getByteByAddr(ChatByte, ChatSize), &chat); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	info := types.MessageInfo{
		MessageSource: types.MessageSource{
			Chat:     utils.DecodeJidProto(&chat),
			IsFromMe: int(fromMe) != 0,
		},
		ID:        types.MessageID(C.GoString(messageID)),
		Timestamp: time.Unix(int64(timestamp), 0),
	}
	message := client.BuildHistorySyncRequest(&info, int(count))
	if message == nil {
		return_.Error = proto.String("failed to build history sync request")
		return ProtoReturnV3(&return_)
	}
	resp, err := client.SendPeerMessage(context.Background(), message)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.SendResponse = utils.EncodeSendResponse(resp)
	return ProtoReturnV3(&return_)
}

// SendPeerMessage sends an already-built protocol message to the user's own
// devices.
//
// Peer messages carry the PeerDataOperationRequest family — on-demand history,
// full history sync over a time window, placeholder resends, chunk retries.
// whatsmeow only ships a builder for one of them, so rather than binding each
// operation separately this takes a serialised waE2E.Message and lets the caller
// construct whichever request it needs.
//
//export SendPeerMessage
func SendPeerMessage(id *C.char, messageByte *C.uchar, messageSize C.int) *C.struct_BytesReturn {
	return_ := defproto.SendMessageReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var message waE2E.Message
	if err := proto.Unmarshal(getByteByAddr(messageByte, messageSize), &message); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	resp, err := client.SendPeerMessage(context.Background(), &message)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.SendResponse = utils.EncodeSendResponse(resp)
	return ProtoReturnV3(&return_)
}

//export DeleteMedia
func DeleteMedia(id *C.char, mediaType *C.char, directPath *C.char, encFileHash *C.uchar, encFileHashSize C.int, encHandle *C.char) *C.char {
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.DeleteMedia(
		context.Background(),
		whatsmeow.MediaType(C.GoString(mediaType)),
		C.GoString(directPath),
		getByteByAddr(encFileHash, encFileHashSize),
		C.GoString(encHandle),
	)
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export FetchStickerPack
func FetchStickerPack(id *C.char, packID *C.char) *C.struct_BytesReturn {
	return_ := defproto.FetchStickerPackReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	pack, err := client.FetchStickerPack(context.Background(), C.GoString(packID))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.StickerPack = utils.EncodeStickerPack(pack)
	return ProtoReturnV3(&return_)
}

//export GetBotListV2
func GetBotListV2(id *C.char) *C.struct_BytesReturn {
	return_ := defproto.GetBotListV2ReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	bots, err := client.GetBotListV2(context.Background())
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	encoded := make([]*defproto.BotListInfo, len(bots))
	for i, b := range bots {
		encoded[i] = utils.EncodeBotListInfo(b)
	}
	return_.Bots = encoded
	return ProtoReturnV3(&return_)
}

//export GetBotProfiles
func GetBotProfiles(id *C.char, botInfoByte *C.uchar, botInfoSize C.int) *C.struct_BytesReturn {
	return_ := defproto.GetBotProfilesReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var arr defproto.BotListInfoArray
	if err := proto.Unmarshal(getByteByAddr(botInfoByte, botInfoSize), &arr); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	profiles, err := client.GetBotProfiles(context.Background(), utils.DecodeBotListInfoArray(&arr))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	encoded := make([]*defproto.BotProfileInfo, len(profiles))
	for i, p := range profiles {
		encoded[i] = utils.EncodeBotProfileInfo(p)
	}
	return_.Profiles = encoded
	return ProtoReturnV3(&return_)
}

//export GetOrderDetails
func GetOrderDetails(id *C.char, orderID *C.char, tokenBase64 *C.char) *C.struct_BytesReturn {
	return_ := defproto.GetOrderDetailsReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	order, err := client.GetOrderDetails(context.Background(), C.GoString(orderID), C.GoString(tokenBase64))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.OrderDetails = utils.EncodeOrderDetails(order)
	return ProtoReturnV3(&return_)
}

//export DecryptComment
func DecryptComment(id *C.char, messageByte *C.uchar, messageSize C.int) *C.struct_BytesReturn {
	return_ := defproto.BuildMessageReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var msgProto defproto.Message
	if err := proto.Unmarshal(getByteByAddr(messageByte, messageSize), &msgProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	decrypted, err := client.DecryptComment(context.Background(), utils.DecodeEventTypesMessage(&msgProto))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.Message = decrypted
	return ProtoReturnV3(&return_)
}

//export DecryptReaction
func DecryptReaction(id *C.char, messageByte *C.uchar, messageSize C.int) *C.struct_BytesReturn {
	return_ := defproto.DecryptReactionReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var msgProto defproto.Message
	if err := proto.Unmarshal(getByteByAddr(messageByte, messageSize), &msgProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	decrypted, err := client.DecryptReaction(context.Background(), utils.DecodeEventTypesMessage(&msgProto))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.Reaction = decrypted
	return ProtoReturnV3(&return_)
}

//export EncryptComment
func EncryptComment(id *C.char, infoByte *C.uchar, infoSize C.int, commentByte *C.uchar, commentSize C.int) *C.struct_BytesReturn {
	return_ := defproto.BuildMessageReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var infoProto defproto.MessageInfo
	if err := proto.Unmarshal(getByteByAddr(infoByte, infoSize), &infoProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	var commentProto waE2E.Message
	if err := proto.Unmarshal(getByteByAddr(commentByte, commentSize), &commentProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	encrypted, err := client.EncryptComment(context.Background(), utils.DecodeMessageInfo(&infoProto), &commentProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.Message = encrypted
	return ProtoReturnV3(&return_)
}

//export EncryptReaction
func EncryptReaction(id *C.char, infoByte *C.uchar, infoSize C.int, reactionByte *C.uchar, reactionSize C.int) *C.struct_BytesReturn {
	return_ := defproto.EncryptReactionReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var infoProto defproto.MessageInfo
	if err := proto.Unmarshal(getByteByAddr(infoByte, infoSize), &infoProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	var reactionProto waE2E.ReactionMessage
	if err := proto.Unmarshal(getByteByAddr(reactionByte, reactionSize), &reactionProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	encrypted, err := client.EncryptReaction(context.Background(), utils.DecodeMessageInfo(&infoProto), &reactionProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.EncReaction = encrypted
	return ProtoReturnV3(&return_)
}

//export EncryptPollVote
func EncryptPollVote(id *C.char, infoByte *C.uchar, infoSize C.int, voteByte *C.uchar, voteSize C.int) *C.struct_BytesReturn {
	return_ := defproto.EncryptPollVoteReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var infoProto defproto.MessageInfo
	if err := proto.Unmarshal(getByteByAddr(infoByte, infoSize), &infoProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	var voteProto waE2E.PollVoteMessage
	if err := proto.Unmarshal(getByteByAddr(voteByte, voteSize), &voteProto); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	encrypted, err := client.EncryptPollVote(context.Background(), utils.DecodeMessageInfo(&infoProto), &voteProto)
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.PollUpdate = encrypted
	return ProtoReturnV3(&return_)
}

//export StoreLIDPNMapping
func StoreLIDPNMapping(id *C.char, firstByte *C.uchar, firstSize C.int, secondByte *C.uchar, secondSize C.int) *C.char {
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return C.CString("client not found for the given uuid")
	}
	var firstJID, secondJID defproto.JID
	if err := proto.Unmarshal(getByteByAddr(firstByte, firstSize), &firstJID); err != nil {
		return C.CString(err.Error())
	}
	if err := proto.Unmarshal(getByteByAddr(secondByte, secondSize), &secondJID); err != nil {
		return C.CString(err.Error())
	}
	client.StoreLIDPNMapping(context.Background(), utils.DecodeJidProto(&firstJID), utils.DecodeJidProto(&secondJID))
	return nil
}

//export TryFetchPrivacySettings
func TryFetchPrivacySettings(id *C.char, ignoreCache C.bool) *C.struct_BytesReturn {
	return_ := defproto.TryFetchPrivacySettingsReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	settings, err := client.TryFetchPrivacySettings(context.Background(), bool(ignoreCache))
	if err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if settings != nil {
		return_.Settings = utils.EncodePrivacySettings(*settings)
	}
	return ProtoReturnV3(&return_)
}

//export MarkNotDirty
func MarkNotDirty(id *C.char, cleanType *C.char, ts C.longlong) *C.char {
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return C.CString("client not found for the given uuid")
	}
	err := client.MarkNotDirty(context.Background(), C.GoString(cleanType), time.Unix(int64(ts), 0))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export SendMediaRetryReceipt
func SendMediaRetryReceipt(id *C.char, infoByte *C.uchar, infoSize C.int, mediaKey *C.uchar, mediaKeySize C.int) *C.char {
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return C.CString("client not found for the given uuid")
	}
	var infoProto defproto.MessageInfo
	if err := proto.Unmarshal(getByteByAddr(infoByte, infoSize), &infoProto); err != nil {
		return C.CString(err.Error())
	}
	err := client.SendMediaRetryReceipt(context.Background(), utils.DecodeMessageInfo(&infoProto), getByteByAddr(mediaKey, mediaKeySize))
	if err != nil {
		return C.CString(err.Error())
	}
	return nil
}

//export BuildUnavailableMessageRequest
func BuildUnavailableMessageRequest(id *C.char, chatByte *C.uchar, chatSize C.int, senderByte *C.uchar, senderSize C.int, msgID *C.char) *C.struct_BytesReturn {
	return_ := defproto.BuildMessageReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var chatJID, senderJID defproto.JID
	if err := proto.Unmarshal(getByteByAddr(chatByte, chatSize), &chatJID); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	if err := proto.Unmarshal(getByteByAddr(senderByte, senderSize), &senderJID); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.Message = client.BuildUnavailableMessageRequest(utils.DecodeJidProto(&chatJID), utils.DecodeJidProto(&senderJID), C.GoString(msgID))
	return ProtoReturnV3(&return_)
}

//export BuildEdit
func BuildEdit(id *C.char, chatByte *C.uchar, chatSize C.int, msgID *C.char, newContentByte *C.uchar, newContentSize C.int) *C.struct_BytesReturn {
	return_ := defproto.BuildMessageReturnFunction{}
	client, ok := lookupClient(C.GoString(id))
	if !ok || client == nil {
		return_.Error = proto.String("client not found for the given uuid")
		return ProtoReturnV3(&return_)
	}
	var chatJID defproto.JID
	if err := proto.Unmarshal(getByteByAddr(chatByte, chatSize), &chatJID); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	var newContent waE2E.Message
	if err := proto.Unmarshal(getByteByAddr(newContentByte, newContentSize), &newContent); err != nil {
		return_.Error = proto.String(err.Error())
		return ProtoReturnV3(&return_)
	}
	return_.Message = client.BuildEdit(utils.DecodeJidProto(&chatJID), C.GoString(msgID), &newContent)
	return ProtoReturnV3(&return_)
}

// Thread-safe access to the global session maps.
// Exported entry points run on arbitrary Python threads; unsynchronized
// concurrent access to a Go map is a fatal runtime error that aborts the
// whole embedding process (SIGABRT).
var sessionsLock sync.RWMutex

func clientFor(id string) *whatsmeow.Client {
	sessionsLock.RLock()
	defer sessionsLock.RUnlock()
	return clients[id]
}

func lookupClient(id string) (*whatsmeow.Client, bool) {
	sessionsLock.RLock()
	defer sessionsLock.RUnlock()
	c, ok := clients[id]
	return c, ok
}

func setClient(id string, c *whatsmeow.Client) {
	sessionsLock.Lock()
	defer sessionsLock.Unlock()
	clients[id] = c
}

func deleteClient(id string) {
	sessionsLock.Lock()
	defer sessionsLock.Unlock()
	delete(clients, id)
}

func clientIDs() []string {
	sessionsLock.RLock()
	defer sessionsLock.RUnlock()
	keys := make([]string, 0, len(clients))
	for key := range clients {
		keys = append(keys, key)
	}
	return keys
}

func lookupStopSignal(id string) (context.CancelFunc, bool) {
	sessionsLock.RLock()
	defer sessionsLock.RUnlock()
	f, ok := StopSignal[id]
	return f, ok
}

func setStopSignal(id string, cancel context.CancelFunc) {
	sessionsLock.Lock()
	defer sessionsLock.Unlock()
	StopSignal[id] = cancel
}

func deleteStopSignal(id string) {
	sessionsLock.Lock()
	defer sessionsLock.Unlock()
	delete(StopSignal, id)
}

func getEventChannel(id string) chan MessageEvent {
	sessionsLock.RLock()
	defer sessionsLock.RUnlock()
	return eventChannel[id]
}

func setEventChannel(id string, ch chan MessageEvent) {
	sessionsLock.Lock()
	defer sessionsLock.Unlock()
	eventChannel[id] = ch
}

func deleteEventChannel(id string) {
	sessionsLock.Lock()
	defer sessionsLock.Unlock()
	delete(eventChannel, id)
}
