# Deterministic Harness Hooks (`.agents/hooks.json`)

- **`PreToolUse` (`read_file|view_file|run_command`):** `scripts/hooks/block_secrets.py` (timeout `5s`) — stdlib-only fail-closed blocker for `.env*` (except `.env.example`), `.git/config`, SSH keys (`id_rsa`, etc.), `.pem`, `.key`, and `credentials.json`.
- **`PostToolUse` (`write_file|edit_file|replace_file_content`):** `scripts/hooks/fast_lint.py` (timeout `15s`) — runs `uv run ruff check <file>` with `shell=False` on edited `.py` files; exits `0` on non-Python files.
- **Note on Antigravity Hook CWD:** Antigravity executes `.agents/hooks.json` commands with `cwd = .agents/`, so hook paths use `../scripts/hooks/*.py`.
- **Optional `Stop` Hook (`scripts/hooks/verify_before_stop.py`):** Omitted from the default `.agents/hooks.json` so trivial read-only chats stay fast. To enforce lint + fast tests at turn end, add to `"hooks"` in `.agents/hooks.json`:

```json
"Stop": [
  {
    "hooks": [
      {
        "type": "command",
        "command": "uv run python ../scripts/hooks/verify_before_stop.py",
        "timeout": 120
      }
    ]
  }
]
```

`verify_before_stop.py` returns exit code `2` with the last 40 lines of failure output on `stderr` so hook runners reject completion until fixed. Override commands via `--lint-cmd` / `--test-cmd` or `SUSHI_STOP_LINT_CMD` / `SUSHI_STOP_TEST_CMD`.
