# R1 — 进程执行与注入调查

> 私下安全调查材料。本文故意不包含可直接复制的命令执行载荷、凭据或真实服务器路径。

## 1. 范围与基线

- 负责缺陷：F-01、F-09、F-12。
- 仓库基线：`6dbfd026e3cb4ccd26725baba08e1a6f48e81588`（`feat(completions): add filesystem path tab completion (#1723)`）。
- 调查分支：`audit/r1-process-boundary`。
- 本次复核开始时 HEAD 与指定基线一致；`git diff --quiet` 与 `git diff --cached --quiet` 均为 0，说明 tracked 生产代码和测试没有改动。完整工作树并非空白：`git status --short --branch` 还显示前一次未完成调查遗留的未跟踪 `reports/R1-process-boundary.md`，且没有其他未跟踪路径。本次只复核、修订并提交该指定报告。
- 已读：任务给定范围、`docs/contribution_guidelines.md`，`bench/tests/test_utils.py`、`bench/tests/test_init.py`、`bench/tests/test_base.py`，以及 `.github/workflows/ci.yml`。仓库内未找到落盘的 `AGENTS.md` 或 `CLAUDE.md`；本次仍遵循调用方提供的外层指令。
- 调查只读取生产代码；动态验证只使用已断言位于 `/private/tmp` 下的临时目录。未访问网络，未触碰真实 Bench，未运行破坏性生产命令。

## 2. 结论摘要

| ID / 子项 | 状态 | 结论 |
|---|---|---|
| F-01 Git ref 进入 shell | **CONFIRMED** | 外部 branch/ref 可经 CLI、本地 Git 元数据或 `apps.json` 到达 `shell=True` 字符串。无害 marker 验证确认外部值原样进入两个真实 shell sink；本报告有意不构造或执行任何攻击载荷。 |
| F-09 env 优先级 | **CONFIRMED** | `exec_cmd()` 以 `env.update(os.environ.copy())` 合并，父环境覆盖调用者同名值，且原地修改传入字典。 |
| F-12 空格路径 | **CONFIRMED** | `exec_cmd()` 对整条字符串做 `shlex.split()`；未引用的 Bench/应用/Python 路径被拆成多个 argv。无害对照中字符串边界失败，列表 argv 成功。 |
| `os.system` 生产调用 | **NOT REPRODUCED** | AST 扫描 `bench/**/*.py` 与 `easy-install.py` 为 0。 |
| repo URL 直接进入 `shell=True` | **NOT REPRODUCED** | repo URL 进入 `App.get()` / `set_git_remote_url()` 后经 `exec_cmd()` 的 `shlex.split()` 和 `shell=False` subprocess；未找到 URL 直达 `shell=True` 的路径。但本地 URL/路径含空格仍受 F-12 影响。 |
| restore/backup 文件参数经 `exec_cmd()` | **NOT REPRODUCED** | Bench 将 Frappe CLI 参数以 tuple/list 传入 `Popen`/`execv`，该路由保留单个路径参数。但备份 cron 命令本身是未引用的 shell 字符串，另见 F-12。 |
| 外部插件对 `exec_cmd(str)` / `Base.run(str)` 的依赖 | **INSUFFICIENT EVIDENCE** | 仓库内可统计，但未搜索外部插件；直接破坏字符串公共接口会有兼容性风险。 |

## 3. 执行 sink 完整盘点

AST 扫描范围为生产 Python 文件（排除 `bench/tests/`）：共 41 个直接 `subprocess.*` 调用，其中 Bench 代码 30 个、Easy Install 11 个；确定 10 个 `shell=True`。Easy Install 的 11 个调用均为 list argv；但 `easy-install.py::install_docker` 561–566 明确启动 `/bin/bash` 并将固定 URL 下载结果传入 stdin，语义上仍是真 shell 边界。该供应链边界不属于 F-01/F-09/F-12，本调查未访问网络或动态验证它。`bench/utils/render.py:17` 的 `shell=True` 仅位于 docstring 示例，不计入可执行 sink。

### 3.1 全部可执行 `shell=True`

| 文件 / 函数 | 行 | 命令数据 | 风险分类 |
|---|---:|---|---|
| `bench/utils/__init__.py::get_cmd_output` | 259–270（sink 262–264） | 通用 `cmd` 参数 | 高；13 个仓内调用者，包含动态 Python/Bench 路径 |
| `bench/utils/app.py::get_upstream_version` | 141–166（sink 147–149） | `branch` | 高；CLI `switch-to-branch` 可达 |
| `bench/utils/app.py::get_upstream_version` | 141–166（sink 154–159） | `branch` 与 `app` | 高；CLI branch + app 名 |
| `bench/bench.py::BenchApps.update_apps_states` | 192–262（sink 238–240） | 静态 Git 查询 | 低；无动态命令片段，但不需 shell |
| `bench/bench.py::BenchApps.update_apps_states` | 192–262（sink 245–249） | `branch` | 高；静态 source-to-sink 已确认 |
| `bench/app.py::install_resolved_deps` | 792–859（sink 814–819） | 静态 Git 查询 | 低；不需 shell |
| `bench/app.py::install_resolved_deps` | 792–859（sink 823–828） | `installed_branch` | 高；来自 `apps.json` 或本地 Git 元数据 |
| `bench/app.py::install_resolved_deps` | 792–859（sink 830–839） | `current_remote` | 高；来自 Git config 查询结果 |
| `bench/app.py::pull_apps` | 977–1050（sink 993–996） | 静态 `git status` | 低；不需 shell |
| `bench/config/redis.py::get_redis_version` | 70–81（sink 73） | 静态 Redis 查询 | 低；不需 shell |

`os.system` 数量：**0**。除上表外，未发现直接以字符串且 `shell=False` 调用 `subprocess.*` 的生产 sink；这类调用主要被下述 helper 集中转换。

### 3.2 字符串型 helper 及全部仓内调用位置

1. `bench/utils/__init__.py::exec_cmd`（179–194）：接受整条字符串，188 行 `shlex.split(cmd)`，189 行以 list argv / `shell=False` 调用 subprocess。仓内有 42 个直接功能调用点，另有 33 个 `Base.run()`/`Bench.run()` 调用点，合计 75 个字符串边界。
2. `bench/bench.py::Base.run`（48–50）：对 `exec_cmd()` 的公开式转发。
3. `bench/utils/__init__.py::get_cmd_output`（259–270）：保留字符串并强制 `shell=True`。仓内 13 个调用点（12 个字符串、1 个 list）。

`exec_cmd()` 直接调用位置（排除 `Base.run` 的转发行）：

- `bench/commands/setup.py`: 291, 296, 298
- `bench/config/lets_encrypt.py`: 70, 141, 176
- `bench/config/production_setup.py`: 26, 28, 30, 32, 117, 120, 130, 187, 188, 192, 205
- `bench/config/systemd.py`: 39, 281, 284, 292, 293
- `bench/patches/v5/fix_user_permissions.py`: 58, 61
- `bench/utils/__init__.py`: 350
- `bench/utils/app.py`: 73, 74, 90
- `bench/utils/bench.py`: 195, 226, 228, 253, 255, 261, 263, 265, 377, 382, 393, 405
- `bench/utils/system.py`: 210, 216

`Base.run()` / `Bench.run()` 字符串调用位置：

- `bench/app.py`: 203, 273, 275, 938, 947, 964, 1034, 1041–1044, 1046–1050
- `bench/bench.py`: 370, 372, 375, 392, 397, 432, 436, 450, 454, 540, 545
- `bench/utils/bench.py`: 104, 106, 110, 114, 158, 333, 367

`get_cmd_output()` 调用位置：

- `bench/bench.py`: 164, 166
- `bench/cli.py`: 215
- `bench/commands/completions.py`: 325
- `bench/commands/setup.py`: 80
- `bench/config/production_setup.py`: 165
- `bench/patches/v5/fix_user_permissions.py`: 23（传入 list，与 helper 的 shell 契约不一致）
- `bench/utils/__init__.py`: 253, 442
- `bench/utils/app.py`: 180
- `bench/utils/bench.py`: 338, 344, 350

## 4. 外部输入传播图

### 4.1 branch / tag → shell sink

**路径 A：`switch-to-branch` CLI**

```text
Click argument `branch`
  bench/commands/update.py:83-93
    → switch_to_branch()
      bench/utils/app.py:112-113
        → switch_branch(branch, ...)
          bench/utils/app.py:41-90
            → is_version_upgrade(branch=branch)
              bench/utils/app.py:24-25
                → get_upstream_version(branch=branch)
                  → subprocess.call(f"git fetch ... {branch}", shell=True)  [147-149]
                  → subprocess.check_output(f"git show ... {branch} ...", shell=True) [154-159]
```

`switch_branch()` 后续的 `git checkout` 在 90 行经 `exec_cmd()` 执行，不使用 shell，但仍存在 F-12 的重新分词问题。

**路径 B：`get-app --branch` / app tag / apps JSON**

```text
Click `git-url` + `--branch`
  bench/commands/make.py:130-191
  或 init `--frappe-branch` / `--apps_path`
  bench/commands/make.py:5-90
  bench/utils/system.py:24-109
  bench/app.py:1071-1090
    → bench.app.get_app(git_url, branch)
      bench/app.py:659-699
        → AppMeta 解析 `name@tag` / branch
          bench/app.py:51-148
        → App.get() 克隆（字符串→shlex，shell=False）
          bench/app.py:187-206
        → App.install() → install_app(tag=self.tag)
          bench/app.py:231-263, 891-966
        → BenchApps.sync(branch=tag)
          bench/bench.py:264-280
        → BenchApps.update_apps_states(branch=branch)
          bench/bench.py:192-262
        → subprocess.check_output(f"git rev-parse {branch}", shell=True)
          bench/bench.py:245-249
```

`bench init` 在 `bench/utils/system.py:86` 先调用 GitPython `ls_remote()` 验证 ref，但 Git 允许部分 shell 元字符存在于合法 ref 中，因此“远端存在”不等于“可安全嵌入 shell”。直接 `get-app` 路径不保证先调用该验证。

**路径 C：本地 Git / `apps.json` 元数据**

```text
Git active branch 或 apps.json resolution.branch
  → BenchApps.update_apps_states() [bench/bench.py:192-262]
      → dynamic `git rev-parse {branch}` shell sink [245-249]

apps.json resolution.branch 或 Git active branch
  → install_resolved_deps() [bench/app.py:792-859]
      → dynamic `git config branch.{installed_branch}.remote` shell sink [823-828]
      → Git config 输出 `current_remote`
          → dynamic `git symbolic-ref refs/remotes/{current_remote}/HEAD` shell sink [830-839]
```

这些路径的边界不是“必须信任的内部常量”：Git ref/remote 是仓库数据，`apps.json` 是 Bench 状态文件。无论数据来源是远端、本地用户还是损坏状态，都不应通过 shell 重新解析。

### 4.2 repo URL / 本地路径 → 字符串 argv 边界

```text
Click `git-url` / init `--frappe-path`
  → AppMeta.url [bench/app.py:51-164]
  → App.get() 构造 `git clone ...` 或 `ln -s ...` 字符串 [187-206]
  → Base.run() [bench/bench.py:48-50]
  → exec_cmd() → shlex.split() [bench/utils/__init__.py:179-189]

Click `remote-set-url`
  bench/commands/git.py:15-18
  → set_git_remote_url()
    bench/utils/__init__.py:337-350
  → exec_cmd(f"git remote set-url ... {git_url}")
```

此处 `shell=False`，所以未证明 repo URL 自身直接造成 shell 注入；但未引用的空格会被分词，且动态值与 Git 选项处于同一字符串语法层，应迁移为显式 argv 并在需要时加 `--` 结束选项。

### 4.3 Bench / Python / app 路径 → 字符串 argv 或 shell

`bench/utils/bench.py::get_env_cmd`（34–50）会返回 Bench 下 Python 的绝对路径。该值后续在多处被无引用插入字符串：

- `bench/bench.py:160-168` → `get_cmd_output(..., shell=True)`；
- `bench/cli.py:211-220` 和 `bench/utils/__init__.py:431-451` → `get_cmd_output(..., shell=True)`；
- `bench/commands/completions.py:317-325` → `get_cmd_output(..., shell=True)`；
- `bench/app.py:273-275, 938-949` → `Bench.run()` → `shlex.split()`；
- `bench/bench.py:351-399, 420-455, 510-545` → `Base.run()` → `shlex.split()`；
- `bench/utils/bench.py:80-116, 198-265` → `Bench.run()` / `exec_cmd()` → `shlex.split()`。

因此空格 Bench 路径不只影响一个命令：安装、freeze、帮助生成、补全、虚拟环境创建和依赖更新都共享同一边界。对 `get_cmd_output()` 路由，含 shell 元字符的路径还具有比“空格失败”更高的执行边界风险。

### 4.4 env 传播

```text
调用者 env（如 PKG_CONFIG_PATH / BENCH_DEVELOPER / USING_CACHED）
  bench/app.py:922-949
  bench/bench.py:379-400, 523-545
  bench/utils/bench.py:396-405
    → Base.run(..., env=env) / exec_cmd(..., env=env)
      → if env: env.update(os.environ.copy())
        bench/utils/__init__.py:179-182
      → subprocess.call(..., env=env)
        bench/utils/__init__.py:188-189
```

合并方向相反：父进程在 `dict.update()` 的右侧，因而覆盖调用者。同一操作修改原始 mapping。另外，空字典因为为 false，不进入合并分支且会以空环境传给子进程；这与非空 mapping 的“覆盖集”语义也不一致。

### 4.5 cron shell 边界（F-12 相邻项）

`bench/bench.py::BenchSetup.backups` 477–489 和 `bench/utils/bench.py::remove_backups_crontab` 566–580 将 `bench_dir`、`sys.argv[0]` 与 `logfile` 无引用插入 crontab shell 命令。这不经 subprocess，但空格路径会破坏 cron，含 shell 元字符的路径会被 cron shell 重新解析。此处不能机械改成 ProcessRunner；应对每个 shell token 做可靠 quoting，或生成只接收结构化参数的 wrapper script。

## 5. 无害动态验证

### 5.1 F-01

在已验证的临时根中，以纯字母数字 marker 调用真实的
`bench.utils.app.get_upstream_version()`，仅替换其两个 subprocess 函数以记录边界，未启动 shell、Git 或网络。结果：

- 两个 sink 均收到 `str` 命令，且 `shell=True`；
- 外部 marker 原样出现在两个 sink 的字符串中；
- 真实版本解析逻辑正常返回；验证 harness 退出码 0。

这给出安全的 source-to-sink 运行时证据。结合 147–159 行明确的 `shell=True` 和无 quoting/argv 隔离，足以确认进程边界缺陷；本调查刻意没有构造、存储、打印或执行可操作载荷。

### 5.2 F-09

临时 helper 读取一个专用无敏感环境变量：父环境为 `parent-value`，调用者 mapping 为 `caller-value`。`exec_cmd()` 返回 0，子进程观察到的是父值，调用后原 mapping 新增了父环境键。两个断言均为 True。

### 5.3 F-12

临时 helper 要求接收一个“含空格的目录”作为单个 argv：

- `exec_cmd(f"... {path}")` 路由退出 23，helper 观察到参数被拆分；
- `subprocess.run([executable, helper, path])` 对照路由退出 0，路径保持为单个参数；
- 两条路由均只在已验证的临时根中读写。

## 6. 最小回归测试设计

### F-01

1. `test_update_apps_states_passes_ref_as_one_argv`：使用安全的普通 ref 和 fake ProcessRunner，断言 Git 调用是 list argv、ref 恰占一个元素且 `shell=False`；旧代码因传入 string + `shell=True` 而失败。测试不需要、也不应包含可执行载荷。
2. `test_get_upstream_version_uses_argv_for_branch_and_app`：替换 ProcessRunner，断言两个 Git 调用均为 list argv、`branch` 和 `app` 各占一个元素、无 shell。旧代码传入字符串/`shell=True`，测试失败。
3. `test_install_resolved_deps_uses_argv_for_git_metadata`：构造临时 repo 和本地 `apps.json`，断言 branch/remote 不会被嵌入 shell；覆盖 active branch、state branch 与 remote 三个来源。
4. 红绿验证：在旧 commit 上至少 1、2 失败；修复后全部通过。测试不记录 ref 载荷或完整 shell 字符串。

### F-09

1. `test_process_env_caller_overrides_parent`：`monkeypatch.setenv()` 设置父值，传入同名调用者值，临时 helper 回写观察值，断言为调用者值。
2. `test_process_env_mapping_is_not_mutated`：调用前 deep/shallow copy mapping，调用后断言相等。
3. `test_empty_env_mapping_has_documented_override_semantics`：明确 `{}` 与 `None` 的行为；建议 `{}` 表示“无额外 override”而不是“清空整个环境”。

### F-12

1. `test_runner_preserves_single_path_argument_with_spaces`：`tmp_path / "bench with spaces"` 作为单个 argv，helper 回写 `sys.argv`。
2. `test_init_preserves_python_executable_path_with_spaces`：在 `tmp_path` 下创建含空格的 Python symlink/包装路径，替换重型安装步骤，断言 venv 调用的 executable 是一个 argv。
3. `test_app_install_preserves_editable_path_with_spaces`：使用假 runner 捕获 pip/uv argv，断言 `-e` 后 app path 为单个元素。
4. `test_local_repo_url_with_spaces_is_one_clone_argument`：使用 `tmp_path` 本地 repo，不访问网络。
5. `test_frappe_restore_path_is_preserved`：保留当前 tuple/list 调用保障，证明备份文件路径不因重构回归。
6. `test_backup_cron_quotes_bench_executable_and_log_path`：使用 fake `CronTab`，不修改真实 crontab；在受控 shell 中只验证空格路径能被完整解析，不包含命令载荷。

## 7. 建议的 argv ProcessRunner（不实现）

最小基础接口：

```python
from collections.abc import Mapping, Sequence
from pathlib import Path
from subprocess import CompletedProcess

def run_checked(
    argv: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    capture_output: bool = False,
) -> CompletedProcess[str]:
    ...
```

契约必须包含：

1. 运行时拒绝裸 `str`/`bytes` 作为 `argv`，要求非空 `Sequence[str]`；
2. 固定 `shell=False`，每个动态 ref、URL、路径只占一个 argv 元素；
3. `child_env = os.environ.copy(); child_env.update(dict(env or {}))`，即调用者覆盖父环境；不修改传入 mapping；
4. `cwd` 显式传入 subprocess，不依赖全局 `chdir()`；
5. 返回 `CompletedProcess[str]`，默认 `check=True`，不用空集合/空字符串隐藏未知状态；
6. 日志从 argv token 生成，并在记录前调用统一 redactor；不使用字符串回拼作为执行输入；
7. Git 命令在语法允许时使用 `--` 分隔选项与 ref/path，但不能用 `--` 代替 argv 边界。

为承接当前 `_raise=False` 调用，可再提供一个更底层的明确接口：

```python
def run_process(
    argv: Sequence[str],
    *,
    cwd: Path | str | None = None,
    env: Mapping[str, str] | None = None,
    capture_output: bool = False,
    check: bool = True,
) -> CompletedProcess[str]:
    ...
```

`run_checked()` 可以是 `check=True` 的窄封装。不建议让新接口同时接受 `str | Sequence[str]`，否则字符串边界会继续渗透。

迁移顺序：

1. I0 在 `bench/utils/` 新增 runner 及 env/redaction 单元测试；
2. I2 迁移 `bench/bench.py` 的 Git ref sink；
3. I4 迁移 `bench/app.py` 与 `bench/utils/app.py` 的 Git sink（后者须与 I0/I5 协调所有权）；
4. I5 按路径风险迁移剩余 75 个 `exec_cmd`/`Base.run` 调用，每个 owner 文件独立小 commit；
5. 最后才对公共 `exec_cmd(str)` / `Base.run(str)` 做废弃或兼容层决策。

## 8. 不应在本修复中修改的范围

- 不在 R1 调查 commit 中修改任何生产代码或测试。
- F-02/F-03/F-05/F-06/F-07/F-08/F-10/F-11/F-13–F-18 的语义和修复归属其他 Agent；迁移命令边界时不顺手重构删除、状态、依赖或 URL parser。
- `easy-install.py` 已有 subprocess 调用均为 list argv；不为追求“全部统一”而修改。
- `run_frappe_cmd()` 的 tuple argv、`run_playbook()` 的 list argv、completion batch 的 list argv 和 `os.execv()` 路由已保留参数边界，不应回退为字符串。
- `bench/config/systemd.py:39` 和 `bench/utils/bench.py:377-385` 的现有字符串含 pipeline/command substitution，但 `exec_cmd()` 实际不运行 shell。这是单独的行为兼容/功能问题；不应为“保持字符串外观”而引入 shell，应将查询与 `systemctl` 调用拆成多个 argv 进程。
- cron 是真正的 shell 消费者；必须单独 quoting/wrapper，不应用 ProcessRunner 伪装成单进程 argv。
- 不在公开 PR/测试/日志中记录可武器化 ref 值或完整利用步骤。F-01 应先私下报告维护者。

## 9. 基线与调查命令证据

| 命令 / 验证 | 退出码 | 结果 |
|---|---:|---|
| `git rev-parse HEAD` + `git branch --show-current` | 0 | HEAD 等于 BASE_COMMIT；分支为 `audit/r1-process-boundary` |
| `git diff --quiet` + `git diff --cached --quiet` | 0 / 0 | tracked 与 staged 内容均 clean；生产代码和现有测试未被修改 |
| `git status --short --branch`（复核开始） | 0 | 仅分支行和遗留的 `?? reports/`；指定报告之外无未跟踪路径 |
| `rg` + Python AST：`shell=True` / `os.system` / `subprocess.*` | 0 | 41 个生产 subprocess sink，10 个 `shell=True`，0 个 `os.system` |
| Python AST：`exec_cmd` / `get_cmd_output` / `*.run` 调用点 | 0 | 75 个 `exec_cmd` 字符串边界，13 个 `get_cmd_output` 调用点 |
| 专用 Python 3.14：`python -m pytest --version` | 0 | pytest 9.1.1 |
| 在已验证 `/private/tmp` CWD 中以 `-B`、`-p no:cacheprovider` 运行 `pytest -vv` 的 `test_app_utils` + `test_app_states`，并将 `--basetemp` 置于同一临时根 | 0 | **2 passed in 0.15s**；现有测试未覆盖 F-01/F-09/F-12，且未在工作树留下 cache |
| F-01 安全 marker → 真实函数 → mocked process boundary | 0 | 两个动态 Git sink 均为 string + `shell=True`，且保留外部 marker；没有启动 shell 或网络 |
| F-09 临时 helper 验证 | 0 | 父值覆盖调用者=True；输入 mapping 被修改=True |
| F-12 临时 helper + list argv 对照 | 0（验证 harness） | 旧字符串路由的受测子进程=23；list argv 对照=0 |

环境说明：所有 Python 命令均使用调用方指定的 `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python`（Python 3.14.5 / pytest 9.1.1）。首次 pytest 复核产生的忽略型 cache 已立即删除；随后以禁止 bytecode/cache 的同一测试重新运行并得到上表结果，复核后工作树只剩指定报告。

## 10. 未知项与限制

- 未运行网络依赖的 `get-app` / `switch-to-branch` 端到端流程；安全 marker probe 只确认 `get_upstream_version()` 的真实 source-to-sink 边界，`BenchApps.update_apps_states()` 与 `install_resolved_deps()` 的传播结论来自逐行静态追踪。
- 未审计或动态验证 `easy-install.py:561–566` 的固定 URL 下载后交给 `/bin/bash` 的供应链边界；它不属于本 Agent 负责的三个缺陷。
- 未测 Windows shell 语义；macOS/POSIX 本地验证为 CONFIRMED。Linux 路由有同样的 POSIX shell 代码，但本 Agent 未在 Linux 运行，应标记 **NOT TESTED** 而非“已兼容”。
- 未对 GitPython 内部实现做供应链审计；本报告只确认本仓传入 GitPython 的参数是分立参数，且危险 sink 是本仓显式 `shell=True`。
- 未知外部 Bench 插件/脚本对 `exec_cmd(str)` 和 `Base.run(str)` 的依赖量。在没有兼容性调查前，不应直接删除这两个公共字符串接口。
- 未运行完整测试集；现有 CI 的 `test_init` 会 clone 网络仓库、创建 Bench 且可访问数据库，不符合本调查的无网络/无真实 Bench 约束。
