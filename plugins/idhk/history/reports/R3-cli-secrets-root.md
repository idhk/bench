# R3 调查报告：CLI 秘密日志与 root 判定（F-04、F-11）

## A1-1｜调查元数据与结论

| 项目 | 值 |
| --- | --- |
| BASE_COMMIT | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| Branch | `audit/r3-cli-secrets-root` |
| Worktree | `/Users/mac/dev/frappe-bench/.orchestration/worktrees/r3-cli-secrets-root` |
| 调查范围 | F-04、F-11；只读生产代码，仅本报告为新增文件 |
| F-04 状态 | **CONFIRMED** |
| F-11 状态 | **CONFIRMED** |
| 生产代码修改 | 无 |
| 安全边界 | 所有动态验证仅使用字面标记 `<redacted>`；未使用真实秘密、真实认证 URL 或可直接利用的 payload |

结论：F-04 和 F-11 都不是推测。F-04 有静态调用链和临时目录中的文件落盘证据；F-11 有静态调用链和 mock 隔离的权限决策矩阵。F-11 当前列为 P2，但其 false-positive 路径会让 root 进程跳过降权，建议主控交 C1 复核影响等级。

根因假设经验证后确定为：

1. F-04：日志层把未经分类的原始参数和内部命令当作普通字符串，成功、失败和异常链均没有统一脱敏边界。
2. F-11：权限策略在 Click 解析前读取固定的 `sys.argv[1]`/`sys.argv[2]`，既不验证完整命令路径，也不使用已经存在的命令解析结果；另有一个字符串而非 tuple 的成员判断。

## A1-2｜F-04：完整 `sys.argv` 到持久化日志

### A1-2.1｜主调用链

```text
sys.argv
  └─ bench/cli.py:65 cli()
       ├─ :70  " ".join(sys.argv) -> command
       ├─ :79  change_working_directory()
       │    └─ :223-231 定位并切换到父 Bench 根目录
       ├─ :80  setup_logging()
       │    └─ bench/utils/__init__.py:208-230
       │         ├─ :218-220 logs/ 存在时创建 logs/bench.log FileHandler
       │         └─ :225-228 格式化并启用 DEBUG 级别
       └─ :81  logger.info(command)
```

正常 Bench 目录具有 `logs/`，所以完整参数会持久化到 `logs/bench.log`。只有当前目录没有 `logs/` 时，`setup_logging()` 才在 `bench/utils/__init__.py:221-222` 使用 `NullHandler`；这不削弱正常 Bench 内的确认结论。

无害动态验证覆盖了敏感值的两种 Click 形式：

| 形式 | `logger.info` 含 `<redacted>` | 记录值等于原始参数的空格拼接 |
| --- | ---: | ---: |
| 分离形式 | True | True |
| `=` 形式 | True | True |

临时目录文件验证：创建临时 `logs/` 后调用 `setup_logging(temp_root)`，`bench.log_created=True` 且 `marker_persisted=True`。临时目录由 `TemporaryDirectory` 创建和回收，未触碰真实 Bench 日志。

### A1-2.2｜失败路径重复记录

`bench/cli.py:130-132` 把同一个未脱敏 `command` 传给 `execute_cmd()`。当原生命令抛出异常或非零 `SystemExit`：

- `bench/cli.py:53-60` 在终端显示异常，并把完整命令再次写为 warning；
- `bench/cli.py:62` 重新抛出异常；
- `bench/cli.py:247-267` 安装的异常处理器会格式化 `CommandFailedError` 的异常链。

动态验证结果：`outer_warning_marker=True`。因此失败并非只增加退出码信息，还会让同一敏感参数在日志中再次出现。

### A1-2.3｜证据状态

| 证据项 | 状态 | 依据 |
| --- | --- | --- |
| 原始 `sys.argv` 写入 `bench.log` | CONFIRMED | `bench/cli.py:70-81`；临时目录落盘验证 |
| 分离形式泄露 | CONFIRMED | mock logger 验证 `marker_in_info=True` |
| `=` 形式泄露 | CONFIRMED | mock logger 验证 `marker_in_info=True` |
| 原生命令失败时重复写入 | CONFIRMED | `bench/cli.py:47-60,130-132`；`outer_warning_marker=True` |
| Bench 外持久化 | NOT REPRODUCED | `setup_logging()` 在无 `logs/` 时使用 `NullHandler`；终端输出风险仍存在 |

## A1-3｜F-04：内部命令、异常与 URL 的 sink

### A1-3.1｜统一内部命令 sink 当前不存在

所有 `Bench.run()` 调用经下列路径进入字符串型执行器：

```text
bench/bench.py:48-50 Base.run(cmd)
  └─ bench/utils/__init__.py:179-194 exec_cmd(cmd)
       ├─ :183 终端回显完整 cmd
       ├─ :185-187 组合 cwd 后 logger.debug(cmd_log)
       ├─ :188 shlex.split(cmd)
       ├─ :191 非零退出时 logger.warning(cmd_log + exit code)
       └─ :193 CommandFailedError(cmd) from CalledProcessError(..., cmd)
```

动态失败验证得到：

```text
internal_debug_marker=True
internal_warning_marker=True
exception_marker=True
```

这证明值会同时进入成功前的 debug 记录、失败 warning 和异常对象。`bench/cli.py:247-267` 随后格式化异常链，终端也会暴露原始命令。

### A1-3.2｜认证 URL 的输入传播路径

报告不记录任何认证 URL；下表仅用字段名描述输入。

| 输入源 | 传播路径 | sink | 状态 |
| --- | --- | --- | --- |
| `bench get` / `get-app` 的 `git-url` | `bench/commands/make.py:130-190` → `bench/app.py:659-696` → `App.get()` `:187-206` → `Base.run()` | `exec_cmd()` 的终端、debug、warning、异常 | CONFIRMED |
| `bench remote-set-url` 的 `git-url` | `bench/commands/git.py:15-18` → `set_git_remote_url()` `bench/utils/__init__.py:337-350` | 同上 | CONFIRMED |
| `bench init --frappe-path` | `bench/commands/make.py:23,48-90` → `bench/utils/system.py:83-94` → `get_app()` | 同上；验证失败异常也可包含输入 | CONFIRMED |
| `bench init --apps_path` 中的应用 URL | `bench/utils/system.py:96-98` → `bench/app.py:1071-1090` → `get_app()` | 同上 | CONFIRMED（静态） |
| 无效 `frappe_path` | `bench/utils/__init__.py:87-111` 直接把输入插入 `InvalidRemoteException` | `execute_cmd()` 的终端异常输出 | CONFIRMED（静态） |

无害 mock 验证了 `remote-set-url` 传入的带认证结构 URL 未变化地到达内部命令：`auth_url_reaches_internal_cmd=True`、`auth_url_reaches_unredacted=True`。输出只记录布尔结论，不记录该 URL。

`bench/commands/git.py:28-36 remote_urls()` 会按命令本意把配置的 remote URL 输出到终端。这不是 `bench.log` sink，但如果 remote 自身携带凭据，仍是独立输出面。它属于显式“显示 URL”行为；不要在 F-04 最小修复中静默改变，除非产品和兼容性审查明确要求。

### A1-3.3｜playbook 异常链

`bench/commands/install.py:25-41 install_mariadb()` 把密码放入 `extra_vars`；`bench/utils/__init__.py:353-370 run_playbook()` 把 JSON 作为 subprocess argv。若 `check_call()` 失败，`CalledProcessError` 的字符串包含 argv，而 `bench/cli.py:53-60` 会显示该异常。

无害 mock 结果：`playbook_argv=True`、`exception_text=True`。因此只修 `logger.info(sys.argv)` 仍不足以关闭 F-04。

### A1-3.4｜其他异常日志的检查结果

| 位置 | 行为 | 秘密来源结论 |
| --- | --- | --- |
| `bench/app.py:385-392` | app cache 解包失败时 `logger.exception()` | 未发现当前调用链中的密码/token 来源 |
| `bench/utils/bench.py:274-275` | Python env migration 失败时 `exc_info=True` | 当前命令通常仅含路径；通用异常脱敏仍应覆盖 |
| `bench/commands/make.py:94-104` | init 失败打印完整 traceback | `frappe_path`/内部命令异常可能进入终端；不直接写 logger |
| `bench/app.py:942-953` | 安装失败打印异常对象 | `CommandFailedError` 会携带原始内部命令 |

## A1-4｜F-04：Easy Install 跨范围确认项

该项不属于 I1 的 `bench/cli.py` 文件所有权，必须交给 **R6/I7 的 `easy-install.py` owner**；I1 不应越界修改。

```text
easy-install.py:16-21
  └─ easy-install.log，filemode="w"，INFO

easy-install.py:603-630 create_site()
  └─ :612-624 把两个敏感值放入 subprocess argv
       └─ :632-640 失败时 logging.error(..., exc_info=True)
                    且 cprint(..., exception)
```

在 `/private/tmp` 的 `TemporaryDirectory` 内导入模块并 mock subprocess 失败，结果为：

```text
easy_install_exc_info=True
easy_install_trace_marker=True
easy_install_log_target=True
```

这条路径会把 `CalledProcessError.cmd` 中的值写入 `easy-install.log` 并输出到终端。修复建议是不要对含敏感 argv 的 `CalledProcessError` 记录原始 `exc_info` 或异常字符串；用统一安全 runner/异常类型只保留退出码、已脱敏 argv 和必要上下文。

## A1-5｜密码、token、secret 参数名清单

### A1-5.1｜BASE_COMMIT 内 Bench 自有 Click 选项

| 命令 | Click 参数名 | CLI spelling | 位置 |
| --- | --- | --- | --- |
| `install mariadb` | `mysql_root_password` | `--mysql_root_password`, `--mysql-root-password`, `--mariadb_root_password`, `--mariadb-root-password` | `bench/commands/install.py:25-31` |
| `setup role` | `mysql_root_password` | `--mysql_root_password`, `--mariadb_root_password` | `bench/commands/setup.py:380-385` |

BASE_COMMIT 的 Bench Click 树中没有其他名称直接含 `password`、`token` 或 `secret` 的值选项。

### A1-5.2｜Bench 会原样转发但不在本仓库注册的参数

Bench 的动态 Frappe/app 命令通过 `bench/cli.py:198-201 frappe_cmd()` 原样转发，因此不能只根据 Bench 自有 Click 参数生成脱敏表。本仓库自身已有下列使用证据：

| 名称 | 本仓库证据 |
| --- | --- |
| `--root-password` | `bench/tests/test_base.py:41-52` |
| `--admin-password` | `bench/tests/test_base.py:93-99`; `easy-install.py:612-624` |
| `--mariadb-root-password` | `bench/tests/test_base.py:93-99` |
| `--db-root-password` | `easy-install.py:612-624` |
| `--password` | 编排要求 A7 指定的动态 CLI 必测项；BASE_COMMIT 内无本地声明 |

当前本地 Frappe checkout（不属于该 BASE_COMMIT，只作兼容性抽样）还存在 `--db-password`、`--rq-password`、位置参数 `password`/`admin-password` 等形式；证据分别位于 `/Users/mac/dev/frappe-bench/apps/frappe/frappe/commands/site.py:21,35,56,647,670,989-992,1080-1098` 和 `/Users/mac/dev/frappe-bench/apps/frappe/frappe/commands/scheduler.py:194`。因此最终 redactor 必须采用语义规则和命令上下文，不能维护一个只覆盖当前 Bench 文件的短列表。

`easy-install.py:875` 的 `--secret` 是 Docker BuildKit 的元数据开关，后一个参数是 secret 文件描述而不是 secret 内容；出于日志最小披露原则仍可脱敏其值。动态插件可能另行定义 `token`/`secret` 参数，完整枚举在 BASE_COMMIT 上不可证明。

## A1-6｜统一 `argv` redactor 设计（不实现）

建议基础接口由 I0 提供：

```python
def redact_argv(argv: Sequence[str]) -> list[str]:
    """Return a redacted copy; never mutate or change execution argv."""
```

### A1-6.1｜最小算法契约

1. 输入先复制；真实 argv 只用于执行，任何 logger、终端命令回显和异常展示只接收返回副本。
2. 选项名按大小写折叠，并把 `_` 与 `-` 规范为同一比较形式。
3. 同时支持 `--name value` 和 `--name=value`；保留选项名和 token 数量，只把值替换为 `<redacted>`。
4. 敏感语义至少覆盖：`password`/`passwd`、`token`、`secret`、`credential`、`api-key`、`access-key`、`private-key` 及其前缀组合（admin/db/root/rq/client/refresh 等）。不要把所有普通 `key` 都视为秘密，否则 `cache-key` 等诊断信息会被无意义抹除。
5. 对任意 token 检查 URL userinfo 和 query 中的敏感键；只替换凭据部分，保留 scheme、host 和非敏感 path 以支持诊断。日志和测试输出不得记录原始认证 URL。
6. 支持 `NAME=value` 环境赋值 token，因为内部工具会把凭据放在环境式参数中。
7. 对 `set-password`、`set-admin-password` 等敏感命令的位置参数使用命令上下文规则；纯名称扫描无法可靠判断“用户、密码”等多个位置参数。
8. 过滤 CR/LF 和不可见控制字符，避免一个参数伪造多条日志记录。
9. 返回值必须保持参数顺序和边界；日志使用结构化列表/JSON 表示，不再用空格 join。日志格式例如 `argv=%r`，具体格式由兼容性审查确定。

### A1-6.2｜短选项与动态命令边界

不能全局把 `-p` 视为密码：本仓库中它也表示 procfile 等非秘密值，本地 Frappe 抽样中才有密码语义。安全方案有两层：

1. 通用 `redact_argv()` 处理无歧义长选项、环境赋值和认证 URL；
2. CLI 在 Click 已解析上下文中把当前命令的敏感 option/argument 元数据传入 redactor，或让动态 Frappe 子进程在自己的 Click context 内再次脱敏。

若接口坚持只有 `Sequence[str]` 一个参数，则必须在“全局过度脱敏短选项”和“动态短选项可能漏报”之间明确选择，不能宣称完全覆盖。

### A1-6.3｜必须接入的 sink

| Owner | sink | 最小动作 |
| --- | --- | --- |
| I1 | `bench/cli.py:70-81` | 记录 token 化的脱敏 argv，不构造原始 `command` 字符串 |
| I1 | `bench/cli.py:47-60` | warning 只接收脱敏 argv；异常消息不可复用原始命令 |
| I0 | `bench/utils/__init__.py:179-194` | 执行原始 argv，终端/debug/warning/异常只展示脱敏副本 |
| I0/I1 | `bench/cli.py:247-267` | `CommandFailedError` 及其 cause 不得保存可展示的原始命令 |
| R6/I7 owner | `easy-install.py:603-640` | 敏感 subprocess 失败不得用原始 `CalledProcessError` 写 `exc_info`/终端 |
| 相应 owner | `bench/utils/__init__.py:87-111` | URL 异常只包含脱敏后的远端标识 |

仅修 `bench/cli.py:81` 会留下内部执行器、playbook 异常和 Easy Install 三类已确认路径，因此不能把 F-04 标为完成。

## A1-7｜F-11：root 判定调用链

权限判断发生在 Click 调用之前：

```text
bench/cli.py:65 cli()
  ├─ :74 get_cmd_from_sysargv() 已计算 cmd_from_sys
  ├─ :85-87 check_uid(); change_uid()
  │    ├─ :140-143 check_uid() -> cmd_requires_root() -> is_root()
  │    └─ :181-189 change_uid() -> cmd_requires_root()
  └─ :121-137 之后才解析/执行 bench_command()

bench/cli.py:146-167 cmd_requires_root()
  ├─ 固定读取 sys.argv[2]，但不验证 sys.argv[1] 是 setup
  ├─ 固定读取 sys.argv[1] 识别少量顶层命令
  └─ :166 使用 sys.argv[1] in ("install")
```

`bench/utils/__init__.py:578-613 get_cmd_from_sysargv()` 已能跳过 `--site`、`--profile`、`--force`、`--verbose` 等上下文参数，但 `cmd_requires_root()` 完全不使用其结果。

当前手写策略清单为：

- 嵌套 leaf：`production`、`sudoers`、`lets-encrypt`、`fonts`、`print`、`firewall`、`ssh-port`、`role`、`fail2ban`、`wildcard-ssl`（`bench/cli.py:147-159`），但代码没有验证父 command；
- 顶层：`patch`、`renew-lets-encrypt`、`disable-production`（`bench/cli.py:160-165`）；
- `install` 下任意三个及以上 token 的调用（`bench/cli.py:166-167`），当前实现还会把字符串的非等值成员误判为 `install`。

## A1-8｜F-11：动态矩阵与逐项证据

以下标签描述安全的函数级 mock 输入，不给出可用于真实部署的操作步骤：

| 场景标签 | `get_cmd_from_sysargv()` | `cmd_requires_root()` | 期望 | 状态 |
| --- | --- | ---: | ---: | --- |
| 标准嵌套 root 命令 | `setup` | True | True | PASS 基线 |
| 在嵌套命令前加入全局 flag | `setup` | False | True | **CONFIRMED false-negative** |
| 在嵌套命令前加入带值全局 option（两种形式） | 取决于现有解析器 | False | True | **CONFIRMED false-negative** |
| 标准转发 root 命令 | `patch` | True | True | PASS 基线 |
| 带 `--site` 上下文的同一转发命令 | `patch` | False | True | **CONFIRMED false-negative** |
| 非目标父命令、第二 token 恰等于特权 leaf | `unrelated` | True | False | **CONFIRMED false-positive** |
| `install` 标准子命令 | `install` | True | True | PASS 基线 |
| 第一 token 是 `install` 字符串的非等值成员 | 非目标 token | True | False | **CONFIRMED 字符串成员错误** |
| `install` group help | `install` | True | False（无副作用） | **CONFIRMED false-positive** |

进一步 mock 了权限动作而不是只测布尔函数：

```text
false_positive_root_retained=True
false_negative_nonroot_gate_skipped=True
```

解释：

- false-negative 时，`check_uid()` 不会在非 root 进程上退出；实际命令可能在下游失败、提示 sudo，或先产生部分状态。
- false-positive 时，`change_uid()` 因错误地认为命令需要 root 而不调用 `drop_privileges()`；动态 Frappe/app 命令可能以 root 身份继续。此影响值得 C1 单独复核。

### A1-8.1｜alias 和嵌套命令

`bench/utils/cli.py:17-36 MultiCommandGroup.add_command()` 支持一个 Click Command 对象注册多个名称。当前确认：

```text
get_alias_same_object=True
remove_alias_same_object=True
```

当前 root-required 命令没有 alias，所以未出现一个现成的“特权 alias 漏判”实例。但任何基于字符串名称的未来策略都容易复发；应把权限元数据绑定到解析后的 Click Command 对象，使所有 alias 自动共享策略。

`cmd_requires_root()` 的嵌套列表与当前 `setup` 注册树比较：9 个名称已注册，`print` 未注册。这个 orphan 表明手写字符串表已经发生漂移。

## A1-9｜root 策略设计（不实现）

### A1-9.1｜推荐模型

1. Click 先解析全局选项、alias 和嵌套 command path；处理 `--help`/`--version` 后再做权限决策。
2. 权限元数据绑定到解析后的 Click Command 对象（例如 `requires_root=True`），而不是原始 token 的固定索引。
3. 对 `install` group 采用“有效 leaf 全部需要 root”的组策略；无有效 leaf 或 help 不触发权限要求。
4. 对历史/动态 Frappe 命令使用解析后的 canonical command name 做精确匹配；不能做子串匹配。
5. 解析结果只计算一次，并把同一个 `requires_root: bool` 传给 `check_uid()` 和 `change_uid()`，避免两次读取可变的 `sys.argv`。
6. 完整路径必须参与决策；`setup` 的特权 leaf 只在父 command 确为 `setup` 时匹配。

建议策略接口形状：

```python
def command_requires_root(ctx: click.Context, command: click.Command) -> bool:
    ...

def check_uid(*, requires_root: bool) -> None:
    ...

def change_uid(*, requires_root: bool) -> None:
    ...
```

### A1-9.2｜文件所有权冲突

A7 把 I1 的生产文件限定为 `bench/cli.py`，但“基于已解析 Click context”最自然的接入点可能是 `bench/utils/cli.py:17-36 MultiCommandGroup` 或各 command 的 decorator。建议主控在 I0/I1 之间先确定一个窄接口：

- I0 可在 `MultiCommandGroup` 提供解析后、invoke 前的 policy hook；
- I1 仅在 `bench/cli.py` 定义 root policy 和当前 allowlist。

不建议 I1 复制 Click 私有解析逻辑。动态验证中访问 `Context.protected_args` 已产生 Click 9 移除警告；实现应只使用项目支持版本中的公共 API，并由 F-17 兼容性审查确认。

## A1-10｜最小回归测试设计

### A1-10.1｜F-04 测试

建议 I0/I1 新增参数化单元测试。测试内部使用非秘密 sentinel，任何失败输出和报告只显示 `<redacted>`；subprocess/logger 全部 mock：

1. `test_cli_log_redacts_separate_sensitive_option`
2. `test_cli_log_redacts_equals_sensitive_option`
3. `test_cli_log_redacts_all_known_password_aliases`
4. `test_cli_log_redacts_tokenized_https_url`
5. `test_redact_argv_does_not_mutate_input_or_token_boundaries`
6. `test_redact_argv_preserves_non_sensitive_options`
7. `test_exec_cmd_redacts_console_debug_warning_and_exception`
8. `test_playbook_failure_does_not_render_sensitive_extra_vars`
9. `test_positional_password_command_is_redacted`
10. `test_config_pair_with_sensitive_key_is_redacted`

每个测试同时断言：原 sentinel 不存在；`<redacted>` 存在；非敏感邻近参数仍存在；输入 argv 未改变。文件落盘测试只在 `tmp_path/logs/bench.log` 上运行。

Easy Install 由 R6/I7 owner 新增：

1. `test_create_site_failure_does_not_log_sensitive_argv`
2. `test_create_site_failure_does_not_print_called_process_command`

### A1-10.2｜F-11 测试

建议对解析后的 policy 做表驱动测试：

1. 标准顶层和嵌套 root 命令返回 True；
2. 每个支持的全局 flag/option 放在命令前仍保持同一结果；
3. 分离值和 `=` 值两种全局 option 形式；
4. 错误父命令加同名 leaf 必须返回 False；
5. `install` 的字符串非等值成员必须返回 False；
6. `--help`、`--version` 不要求 root；
7. alias 指向同一 Command 对象时继承同一策略；
8. 动态 Frappe 命令带 `--site`/`--profile` 时 canonical command 不变；
9. false-positive 场景下 root 进程必须执行降权路径；
10. false-negative 场景下非 root 必须在任何命令副作用前退出。

实现阶段需做 Red-Green：这些测试在 BASE_COMMIT 上应按目标缺陷失败，修复后通过；不能只断言 mock 调用而不检查最终日志文本和权限动作。

## A1-11｜兼容性边界与不应修改范围

### A1-11.1｜兼容性边界

| 边界 | 要求/风险 |
| --- | --- |
| Click | `pyproject.toml:22` 为 `Click~=8.2.0`；不要依赖已弃用的 `protected_args` 或复制私有解析流程 |
| alias | `Command.name` 在本项目可为 list；策略应依赖解析后的对象身份/元数据，不假定字符串 |
| 动态 Frappe/app 命令 | 命令树不在 BASE_COMMIT 内，必须保留转发；敏感短选项和位置参数无法靠静态 Bench 列表完全覆盖 |
| 日志格式 | 从字符串改为 token 列表可能影响外部日志解析器；应记录行为变化，但不能因此保留秘密 |
| 异常接口 | `CommandFailedError.args` 当前含原始命令；若外部调用方读取它，改为安全异常需兼容性测试 |
| URL | 只脱敏日志副本，不得修改传给 Git/requests 的真实 URL |
| root allowlist | 保留现有已注册命令的权限语义；移除 orphan `print` 或调整其它命令应另立证据 |
| 平台 | macOS/Python 3.14 mock 已验证；真实 Linux root 行为、Windows 和容器环境未测试 |

### A1-11.2｜本调查不应修改

1. 不修改任何生产代码或现有测试。
2. 不在 I1 中修改 `easy-install.py`；交 R6/I7 owner。
3. 不在 F-04 PR 中改变 `remote-urls` 的显式用户输出，除非单独决策。
4. 不改变真实执行 argv、Git URL、环境变量或 Click 参数解析结果；只改变可观察日志/异常副本。
5. 不顺带重构 `get_cmd_from_sysargv()`、动态 Frappe 路由、安装流程或 playbook 内容。
6. 不把 `-p` 全局硬编码成密码选项。
7. 不用宽泛 `except` 静默吞掉执行失败。
8. 不在真实 Bench、用户 home 或系统目录验证日志和 root 行为。

## A1-12｜执行证据、退出码与测试缺口

所有命令均从 R3 worktree 运行；最终 Python 环境为 `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python`。

| 命令/探针 | 退出码 | 结果 |
| --- | ---: | --- |
| `git rev-parse HEAD`, `git branch --show-current`, `git status --short` | 0 | BASE_COMMIT/branch 正确；调查开始时洁净 |
| `rg`/`nl`/`git blame` 对 CLI、logger、exception、URL、Click option 的只读审计 | 0 | 得到本报告精确调用链；未发现现有 redactor |
| 专用 Python 的 F-04/F-11 mock 矩阵（所有值仅 `<redacted>`） | 0 | 9 项断言均 True；覆盖两种敏感形式、内部 debug/warning/exception 和 root 错误决策 |
| 临时 `bench.log`、认证 URL 传播、Easy Install 异常组合探针 | 0 | `bench_file_sink=True`, `auth_url_flow=True`, `easy_install_exception=True` |
| playbook `CalledProcessError` 探针 | 0 | `playbook_argv=True`, `exception_text=True` |
| `python -m pytest --collect-only -q bench/tests -p no:cacheprovider` | 0 | 36 tests collected |
| `python -m pytest -q bench/tests/test_completions.py -p no:cacheprovider` | 0 | 17 passed，27 subtests passed，4.09s |
| `python -m pytest --collect-only -q bench/tests -k 'secret or redact or root or cmd_requires_root' -p no:cacheprovider` | 5 | 36 deselected，**没有现有定向测试**；此退出码是无匹配测试的 pytest 状态 |
| 提交前 `git status --short --untracked-files=all` 与文件范围检查 | 0 | 仅 `reports/R3-cli-secrets-root.md`；生产文件无变更 |

未运行完整测试套件：本阶段不实现修复，且部分既有集成测试会创建/删除非 `tmp_path` 下的 Bench。完整 suite 属于实现/集成门，不应在只读调查中用不安全路径执行。

## A1-13｜未知项与交接

1. **动态命令全集未知**：Frappe 和第三方 app 的 Click 参数不属于 BASE_COMMIT，无法证明所有短选项和位置型秘密名称。
2. **真实 root 环境未运行**：为避免系统副作用，只 mock 了 `is_root`、`drop_privileges` 和 `sys.exit`；布尔与动作调用链已确认。
3. **日志消费者未知**：没有仓库内证据说明外部工具是否解析当前空格字符串格式；实现需记录格式兼容性。
4. **Easy Install 所有权**：CONFIRMED，但必须由 R6/I7 owner 修复并回归；I1 单独完成不能关闭全部 F-04。
5. **URL 显式输出策略**：`remote-urls` 是否也应默认脱敏需要产品/兼容性决策，不在本调查中假定。
6. **Click context 接口**：推荐 I0 提供 invoke 前 policy hook，避免 I1 使用弃用 API；主控需在实施前锁定所有权。
7. **安全披露**：F-04 按 A13 优先私下报告。本报告不包含真实秘密、认证 URL 或可直接复制的利用步骤。

交接建议：I0 先实现并验证 `redact_argv`/安全异常表示；I1 再接入 CLI 日志和解析后 root policy；R6/I7 独立处理 Easy Install 异常日志；C1 复核 F-11 的不降权影响和所有 sink 均已关闭。
