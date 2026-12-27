## 变更说明

<!-- 简述本 PR 解决的问题、设计取舍与影响范围 -->

## 自检清单

- [ ] `uv run ruff check src tests scripts packaging` 与 `uv run ruff format --check src tests scripts packaging` 通过
- [ ] `uv run mypy src/bili_dl` 通过
- [ ] `uv run pytest` 全部通过（含 `tests/test_architecture_guard.py` 与 `tests/test_seams.py`）
- [ ] 如变更依赖，已同步更新 `uv.lock`（`uv lock --check` 通过）
- [ ] 如为用户可见变更，已更新 `CHANGELOG.md` 的 `[Unreleased]`
