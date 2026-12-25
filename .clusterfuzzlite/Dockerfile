FROM gcr.io/oss-fuzz-base/base-builder:v1@sha256:5c8097e05e14db2ed56754ef6e6f14131df453af715070a64478285dacd09948
COPY . $SRC/agentbuf
WORKDIR $SRC/agentbuf
COPY .clusterfuzzlite/build.sh $SRC/build.sh
