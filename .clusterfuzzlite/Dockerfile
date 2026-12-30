FROM gcr.io/oss-fuzz-base/base-builder:v1@sha256:2746059e813327461cb39b5002d7297e9ee6a7294c8de4413102db192a5b8d5f
COPY . $SRC/agentbuf
WORKDIR $SRC/agentbuf
COPY .clusterfuzzlite/build.sh $SRC/build.sh
