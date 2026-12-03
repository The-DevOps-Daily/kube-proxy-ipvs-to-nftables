FROM golang:1.24.6-alpine AS build
WORKDIR /src
COPY go.mod main.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /probe .

FROM busybox:1.37.0
COPY --from=build /probe /usr/local/bin/probe
ENTRYPOINT ["/usr/local/bin/probe"]
