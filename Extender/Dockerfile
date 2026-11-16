FROM golang:1.26.2-bookworm AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY *.go ./
RUN CGO_ENABLED=0 go build -trimpath -o /gpu-extender .

FROM gcr.io/distroless/static-debian12:nonroot
COPY --from=build /gpu-extender /gpu-extender
EXPOSE 8080
ENTRYPOINT ["/gpu-extender"]
