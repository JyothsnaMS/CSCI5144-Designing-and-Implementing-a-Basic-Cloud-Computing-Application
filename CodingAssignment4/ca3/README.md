# ca3/

Unchanged copies of two files from `../CodingAssignment3/`, so `CodingAssignment4/` runs on its own:

| File | Used by |
|---|---|
| `hash_ring.py` | `benchmark.py`, `benchmark_asyncio.py`: SHA-256 consistent-hash ring, 100 virtual nodes per store |
| `store.py` | `fast_server.py`: storage, write-ahead log and snapshots of the Python fallback store |
