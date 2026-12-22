#!/bin/bash -eu
cd "$SRC/neonize/goneonize"
go get github.com/AdamKorcz/go-118-fuzz-build/testing
compile_native_go_fuzzer github.com/krypton-byte/neonize/utils FuzzDecodeJidProto fuzz_decode_jid_proto
