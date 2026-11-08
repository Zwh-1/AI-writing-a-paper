# Build once, inspect the resulting image ID, and configure M34.r_image=sha256:...
# This source builds a free R runtime. The MCP adapter uses --pull=never at runtime.
FROM r-base:4.5.2
WORKDIR /output
USER 65534:65534
ENTRYPOINT []
CMD ["Rscript", "--version"]
