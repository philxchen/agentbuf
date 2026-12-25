FROM gcr.io/oss-fuzz-base/base-builder@sha256:18e953357501d89596715aac10518459dbedef53677a01ae183f8046d5a2e139
COPY . $SRC/agentbuf
WORKDIR $SRC/agentbuf
COPY .clusterfuzzlite/build.sh $SRC/build.sh
