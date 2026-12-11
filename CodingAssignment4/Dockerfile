FROM golang:1.22-alpine AS build
WORKDIR /src
COPY CodingAssignment4/kvnode/go.mod CodingAssignment4/kvnode/main.go ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /kvnode .

FROM python:3.11-alpine
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY CodingAssignment3/hash_ring.py CodingAssignment3/store.py /app/CodingAssignment3/
WORKDIR /app/CodingAssignment4
COPY --from=build /kvnode /usr/local/bin/kvnode
COPY CodingAssignment4/benchmark.py CodingAssignment4/fast_server.py CodingAssignment4/tune.py ./
EXPOSE 8080
CMD ["kvnode", "--host", "0.0.0.0", "--port", "8080", "--data-dir", "/app/data", "--access-log", "/app/data/access.log"]