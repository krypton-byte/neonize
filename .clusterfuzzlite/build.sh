#!/bin/bash -eu
cd "$SRC/neonize/goneonize"
compile_native_go_fuzzer github.com/krypton-byte/neonize/utils FuzzDecodeJidProto fuzz_decode_jid_proto
