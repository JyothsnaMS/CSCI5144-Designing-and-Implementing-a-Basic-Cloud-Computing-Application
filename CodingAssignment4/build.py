import os
import platform
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "kvnode")
BIN = os.path.join(SRC, "bin")
TARGETS = [("linux", "amd64"), ("linux", "arm64"), ("darwin", "amd64"), ("darwin", "arm64"), ("windows", "amd64")]


def this_platform():
    os_name = {"linux": "linux", "darwin": "darwin", "win": "windows"}.get(sys.platform.rstrip("0123456789"))
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
        platform.machine().lower())
    return os_name, arch


def binary_name(goos, goarch):
    return f"kvnode-{goos}-{goarch}" + (".exe" if goos == "windows" else "")


def go_build(goos, goarch, out):
    env = dict(os.environ, CGO_ENABLED="0", GOOS=goos, GOARCH=goarch)
    subprocess.run(["go", "build", "-trimpath", "-ldflags=-s -w", "-o", out, "."],
                   cwd=SRC, env=env, check=True)


def works(path):
    try:
        return subprocess.run([path, "-h"], capture_output=True, timeout=10).returncode in (0, 2)
    except OSError:
        return False


def find_kvnode(rebuild=False, quiet=True):
    goos, goarch = this_platform()
    if goos is None or goarch is None:
        return None
    name = binary_name(goos, goarch)
    local = os.path.join(SRC, name)
    prebuilt = os.path.join(BIN, name)
    if shutil.which("go"):
        src = os.path.join(SRC, "main.go")
        if rebuild or not os.path.exists(local) or os.path.getmtime(local) < os.path.getmtime(src):
            try:
                go_build(goos, goarch, local)
                if not quiet:
                    print(f"Built {local}")
            except (OSError, subprocess.CalledProcessError) as e:
                if not quiet:
                    print(f"Go build failed ({e}); trying the prebuilt binary")
        if os.path.exists(local) and works(local):
            return local
    if os.path.exists(prebuilt):
        prepare(prebuilt)
        if works(prebuilt):
            return prebuilt
    return None


def prepare(path):
    """Make a prebuilt binary runnable: some unzip tools drop the execute bit, and macOS blocks
    files marked as downloaded from the internet (quarantine)."""
    try:
        os.chmod(path, 0o755)
    except OSError:
        pass
    if sys.platform == "darwin":
        try:
            subprocess.run(["xattr", "-d", "com.apple.quarantine", path], capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


if __name__ == "__main__":
    if "--all" in sys.argv:
        os.makedirs(BIN, exist_ok=True)
        for goos, goarch in TARGETS:
            out = os.path.join(BIN, binary_name(goos, goarch))
            go_build(goos, goarch, out)
            print("built", out)
    else:
        path = find_kvnode(rebuild=True, quiet=False)
        if not path:
            sys.exit("No kvnode for this computer. Install Go (https://go.dev/dl/) and run again.")
        print(f"kvnode ready: {path}")