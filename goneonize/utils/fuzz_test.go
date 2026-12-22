package utils

import (
	"testing"

	defproto "github.com/krypton-byte/neonize/defproto"
	"google.golang.org/protobuf/proto"
)

func FuzzDecodeJidProto(f *testing.F) {
	f.Add("628123456789", uint32(0), uint32(0), uint32(0), "s.whatsapp.net", false)
	f.Add("", uint32(1), uint32(2), uint32(3), "lid", true)

	f.Fuzz(func(t *testing.T, user string, rawAgent uint32, device uint32, integrator uint32, server string, isEmpty bool) {
		msg := &defproto.JID{
			User:       proto.String(user),
			RawAgent:   proto.Uint32(rawAgent),
			Device:     proto.Uint32(device),
			Integrator: proto.Uint32(integrator),
			Server:     proto.String(server),
			IsEmpty:    proto.Bool(isEmpty),
		}
		jid := DecodeJidProto(msg)
		if jid.User != user || jid.Server != server {
			t.Fatalf("unexpected decoded JID: %+v", jid)
		}
	})
}
