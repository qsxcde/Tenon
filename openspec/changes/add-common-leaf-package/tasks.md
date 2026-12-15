## 1. 新增叶子包

- [x] 1.1 新建 `src/tenon/common/__init__.py`(仅 docstring,声明"只允许标准库")
- [x] 1.2 新建 `src/tenon/common/atomic_write.py`:`atomic_write_text(path, text, *, fsync=True, mode=None)`(唯一临时名 → flush/可选 fsync → 可选 chmod → `os.replace` → 失败清理)
- [x] 1.3 删除 `src/tenon/core/support/atomic_write.py`(`core/support/` 保留 `awaiting.py`)

## 2. 迁移三处调用

- [x] 2.1 `session/persistence/index.py`:import 改为 `tenon.common.atomic_write`,保持 `fsync=True, mode=0o600`
- [x] 2.2 `tools/shared/checkpoints.py`:删除本地 `_atomic_write`,改用 `atomic_write_text`(保持 fsync 语义)
- [x] 2.3 `app/config.py` 的 `.env` 写入改用 `atomic_write_text(..., fsync=False, mode=0o600)`,语义与旧实现一致
- [x] 2.4 `tests/core/test_atomic_write.py` 更新 import 路径

## 3. 边界门禁

- [x] 3.1 `tests/test_decoupling.py`:`_forbidden_for` 增加 `common/` 显式分支,`test_scan_has_content` 断言扫描到 `common/`
- [x] 3.2 新增 `tests/contracts/test_common_leaf.py`:AST 校验导入顶层名属于 `sys.stdlib_module_names`、模块白名单、扫描非空
- [x] 3.3 `scripts/type_scan.py` 的 `LAYER_ROOTS` 与 `docs/type-baseline.json` 增加 `common`(基线 0)
- [x] 3.4 `scripts/layer_scan.py` 的 `LAYERS` 增加 `common`

## 4. 文档

- [x] 4.1 AGENTS.md:项目结构与分层边界增加 `common/` 及准入条件
- [x] 4.2 `docs/design/architecture.md`:§4.1 目录树、§4.2 职责表、§8.1 依赖规则与补充说明
- [x] 4.3 `docs/wiki/10-dependency-map.md`:依赖矩阵、禁止前缀表、强制手段、横切关注点、类型棘轮层数
- [x] 4.4 README:层职责表与目录树

## 5. 验证

- [x] 5.1 窄测试:`tests/test_decoupling.py`、`tests/contracts/test_common_leaf.py`、`tests/core/test_atomic_write.py`、`tests/tools/test_checkpoints.py`、`tests/test_config.py`
- [x] 5.2 `uv run pytest -m "unit or contract" -q` 与 `uv run pytest -m "integration or e2e or platform or compatibility" -q`
- [x] 5.3 `uv run ruff check src tests evals scripts`、`uv run ruff format --check src tests evals scripts`、`uv run python scripts/type_scan.py`、`uv run python scripts/scale_scan.py`
- [x] 5.4 `openspec validate --specs` 与 `openspec validate --changes`
