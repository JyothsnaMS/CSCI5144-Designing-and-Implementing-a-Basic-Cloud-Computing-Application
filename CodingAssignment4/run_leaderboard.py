"""One command for the leaderboard: start a fresh 3-node cluster, benchmark it, stop it.

  python3 run_leaderboard.py
  python3 run_leaderboard.py --ops 50000          # any benchmark.py option can be added

Needs only Python 3.8+ (no pip install, no Docker).
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
python = sys.executable

subprocess.run([python, os.path.join(HERE, "cluster.py"), "start", "--fresh"], check=True)
try:
    code = subprocess.run([python, os.path.join(HERE, "benchmark.py")] + sys.argv[1:]).returncode
finally:
    subprocess.run([python, os.path.join(HERE, "cluster.py"), "stop"])
sys.exit(code)
