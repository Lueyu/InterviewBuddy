# interviewbuddy (npm CLI Launcher)

Official zero-dependency npm launcher for the InterviewBuddy host-native Edge CLI.

## Usage

```bash
# Pair a new computer (auto-enables silent background autostart & interviewbuddy://reconnect)
npx interviewbuddy pair <6-digit-code> --server https://interview-buddy.com

# Or install globally
npm install -g interviewbuddy

# Reconnect an already-paired computer
interviewbuddy up
```

## How It Works

1. Reuses an isolated runtime at `~/.interviewbuddy/venv` (never pollutes system Python).
2. On first run, installs `interviewbuddy-cli` from PyPI via `uv` (auto-provisioning standalone Python 3.12) or system Python 3.12+, with automatic Tsinghua / Aliyun PyPI mirror fallback.
3. Forwards all CLI arguments directly to the native `interviewbuddy` binary.
