## Why

仓库里存在三处"替换式写文件"的原子写实现,持久性与权限语义已经漂移:

- `session/persistence/index.py`:临时文件 + flush/fsync + `os.replace`,并保持 0600;
- `tools/shared/checkpoints.py`:本地 `_atomic_write`,含 fsync,注释声明"因分层禁止 import core 才各自保留";
- `app/config.py` 写 `~/.tenon/.env`:自建 mkstemp 流程,收紧 0600 但**没有 fsync**,与另外两处不一致。

分层规则禁止 `tools/` import `core/`、`app/` import `core/`,所以"把实现放 core 供大家用"走不通。收敛方向是新增一个**纯标准库叶子包** `tenon.common`:没有领域状态、不依赖任何业务层,任何层都可以依赖它。这样三处写入共用一份实现,同时不产生新的反向依赖边。

## What Changes

- **新增 `src/tenon/common/`**(新包,叶子层):`__init__.py` 仅 docstring;首期只放 `atomic_write.py`,提供 `atomic_write_text(path, text, *, fsync=True, mode=None)`(同目录唯一临时文件 → flush/可选 fsync → 可选 chmod → `os.replace` → 失败清理);
- **迁移三处调用**:`session/persistence/index.py` 改 import;`tools/shared/checkpoints.py` 删除本地 `_atomic_write` 改用公共实现(保持 fsync 语义);`app/config.py` 的 `.env` 写入改用公共实现并显式 `fsync=False, mode=0o600`,**保持原有语义不变**;
- **删除 `core/support/atomic_write.py`** 及测试中的旧 import 路径(`core/support/` 仍保留 `awaiting.py`);
- **边界门禁**:`tests/test_decoupling.py` 增加 `common/` 显式分支(禁止 `tenon.app/core/session/ai/tools/config`)并纳入扫描覆盖断言;新增 `tests/contracts/test_common_leaf.py`(AST 校验导入顶层名必须属于 `sys.stdlib_module_names`、模块白名单、防空转断言);
- **门禁脚本与文档同步**:`scripts/type_scan.py` 的层列表与 `docs/type-baseline.json` 增加 `common`(基线 0),`scripts/layer_scan.py` 增加 `common`;AGENTS.md、`docs/design/architecture.md`、`docs/wiki/10-dependency-map.md`、README 的目录树/依赖矩阵同步。

## Capabilities

### New Capabilities

- `common`:跨层共享的纯标准库工具包能力——叶子包依赖边界、模块准入清单与原子文本写入契约。

### Modified Capabilities

无(现有能力的行为不变;`app/config.py` 的 `.env` 写入语义刻意保持"无 fsync + 0600")。

## Impact

- **受影响代码**:新增 `src/tenon/common/{__init__,atomic_write}.py`;修改 `session/persistence/index.py`、`tools/shared/checkpoints.py`、`app/config.py`;删除 `core/support/atomic_write.py`;测试修改 `tests/core/test_atomic_write.py`、`tests/test_decoupling.py`,新增 `tests/contracts/test_common_leaf.py`;
- **不受影响**:外部行为、持久化格式、CLI/TUI 接口均不变;`checkpoints` 索引仍是 fsync 原子写,`.env` 仍是无 fsync + 0600 原子写;
- **依赖**:零新增;
- **治理成本**:多一层需要维护的边界(门禁脚本、类型基线与四份文档),换取的是一份原子写实现和"新共享工具必须先证明被 ≥2 层使用"的准入约束。
