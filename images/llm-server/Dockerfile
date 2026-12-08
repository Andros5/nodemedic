# llama.cpp server with the served model baked in (ADR 0013): the demo needs no network.
# Qwen2.5-0.5B-Instruct, GGUF Q4_K_M (~400 MB): small and fast on CPU, no thinking mode.
ARG LLAMA_CPP_TAG=server-b13043
FROM ghcr.io/ggml-org/llama.cpp:${LLAMA_CPP_TAG}
ARG MODEL_URL=https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/main/qwen2.5-0.5b-instruct-q4_k_m.gguf
# A remote URL needs ADD (COPY cannot fetch); the file is a single model blob.
# hadolint ignore=DL3020
ADD --chmod=644 ${MODEL_URL} /models/model.gguf
ENV LLAMA_ARG_MODEL=/models/model.gguf \
    LLAMA_ARG_HOST=0.0.0.0 \
    LLAMA_ARG_PORT=8080 \
    LLAMA_ARG_CTX_SIZE=2048 \
    LLAMA_ARG_N_PARALLEL=2 \
    LLAMA_ARG_ENDPOINT_METRICS=1 \
    LLAMA_ARG_ALIAS=served
EXPOSE 8080
