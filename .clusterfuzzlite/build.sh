#!/bin/bash -eu

$CXX $CXXFLAGS -std=c++23 -O2 -DAGENTBUF_LIBFUZZER \
  -I"$SRC/agentbuf/native/src/agentbuf_native" \
  "$SRC/agentbuf/verification/fuzz_native.cpp" \
  $LIB_FUZZING_ENGINE \
  -o "$OUT/fuzz_native"
