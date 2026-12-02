# One image for every role: a store node or the benchmark.
# Build from the REPO ROOT (docker-compose.yaml does this), because the image also needs
# store.py and hash_ring.py from ../CodingAssignment3. Only the standard library is used,
# so there is nothing to pip install.
FROM python:3.11-alpine
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY CodingAssignment3/store.py CodingAssignment3/hash_ring.py /app/CodingAssignment3/
WORKDIR /app/CodingAssignment4
COPY CodingAssignment4/fast_server.py CodingAssignment4/benchmark.py ./
EXPOSE 8080
CMD ["python", "fast_server.py", "--host", "0.0.0.0", "--port", "8080"]
