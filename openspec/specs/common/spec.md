# common Specification

## Purpose
定义跨层共享的纯标准库工具包 `tenon.common` 的依赖边界、模块准入条件与原子文本写入契约。它是叶子层:所有业务层都可以依赖它,它不依赖任何业务层。
## Requirements
### Requirement: 叶子包依赖边界

`tenon.common` SHALL 只 import Python 标准库,不得 import 任何 `tenon.*` 业务模块;任何业务层(app/core/session/ai/tools)MAY 依赖 `tenon.common`。

#### Scenario: 业务层导入公共工具

- **WHEN** `session/`、`tools/` 或 `app/` 中的模块 import `tenon.common.atomic_write`
- **THEN** `tests/test_decoupling.py` 的分层扫描通过,不产生反向依赖边

#### Scenario: 公共工具反向依赖业务层

- **WHEN** `common/` 下任一模块 import `tenon.core`(或其他任何 `tenon.*` 业务层)
- **THEN** `tests/test_decoupling.py` 与 `tests/contracts/test_common_leaf.py` 均失败并指出违规模块

#### Scenario: 扫描防空转

- **WHEN** `common/` 目录被改名或清空
- **THEN** `tests/contracts/test_common_leaf.py` 的扫描非空断言失败,规则不会静默失效

### Requirement: 模块准入清单

`tenon.common` SHALL 只承载被至少两个业务层使用、且不持有状态的工具;新增模块 SHALL 先在契约测试的白名单中登记。

#### Scenario: 未登记的新模块

- **WHEN** 向 `common/` 添加未在 `ALLOWED_MODULES` 中登记的新模块
- **THEN** `tests/contracts/test_common_leaf.py` 的白名单测试失败,要求先确认准入条件

### Requirement: 原子文本写入

`atomic_write_text(path, text, *, fsync=True, mode=None)` SHALL 通过与目标同目录的唯一临时文件写入并 `os.replace` 到目标路径;`fsync=True` 时 SHALL 在替换前 flush 并 fsync;`mode` SHALL 仅在 POSIX 应用于临时文件。任何失败路径 SHALL 清理临时文件且保留原文件内容。

#### Scenario: 写入并替换已有文件

- **WHEN** 对已存在文件调用 `atomic_write_text`
- **THEN** 目标内容被完整替换为新文本,且不残留临时文件

#### Scenario: 父目录不存在

- **WHEN** 目标路径的父目录不存在
- **THEN** 父目录被递归创建,写入成功

#### Scenario: 应用私有权限

- **WHEN** 在 POSIX 以 `mode=0o600` 调用
- **THEN** 目标文件权限为 0600;Windows 跳过 chmod

#### Scenario: 替换失败

- **WHEN** `os.replace` 抛出异常
- **THEN** 临时文件被清理、原文件内容保持不变,异常继续抛出

