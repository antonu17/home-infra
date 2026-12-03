FROM --platform=$BUILDPLATFORM golang:1.24.1-alpine@sha256:43c094ad24b6ac0546c62193baeb3e6e49ce14d3250845d166c77c25f64b0386 AS decoder
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go install github.com/netsampler/goflow2/v2/cmd/goflow2@v2.2.7 \
 && find /go/bin -type f -name goflow2 -exec cp {} /goflow2 \; \
 && test -x /goflow2

FROM python:3.12.7-slim@sha256:60d9996b6a8a3689d36db740b49f4327be3be09a21122bd02fb8895abb38b50d
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY --from=decoder /goflow2 /usr/local/bin/goflow2
COPY adapter.py mapping.yaml /opt/internet-traffic/
USER 10001:10001
EXPOSE 2055/udp 8080/tcp
CMD ["python", "/opt/internet-traffic/adapter.py"]
