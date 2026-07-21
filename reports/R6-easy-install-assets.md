# R6 / F-18 — Easy Install upgrade 后静态资源缺失调查

| 字段 | 值 |
| --- | --- |
| 状态 | **INSUFFICIENT EVIDENCE** |
| Bench 基线 | `6dbfd026e3cb4ccd26725baba08e1a6f48e81588` |
| 分支 | `audit/r6-easy-install-assets` |
| 直接对象 | [frappe/bench#1713 — easy-install.py upgrade breaks site](https://github.com/frappe/bench/issues/1713) |
| 调查日期 | 2026-07-21 |
| 产物边界 | 仅本报告；未修改生产代码或测试 |

## A1-1｜结论

F-18 不能在现有证据下归因，也不能把 first-bad step 落到 Bench、镜像构建、Docker volume、manifest、Redis cache、Nginx 或外层反向代理中的任一层。

直接 issue 能证明的只有：报告者在 2026-05-13 描述了自定义镜像升级后页面失去样式，正文称 frontend 出现大量静态资源 404；附件显示的是未正确加载样式的登录页。它没有提供升级前后 Easy Install SHA、`frappe_docker` SHA、构建日志、镜像 digest/config、渲染后的 Compose、container mount、`assets.json`、Redis `assets_json`、HTML 引用 hash、frontend 直接请求结果或外层代理日志。Issue 至本次调查时仍为 open，评论数为 0，没有 maintainer reproduction。

本机只有 Docker client，daemon socket 不存在；因此没有运行容器实验，也没有创建、删除或清理任何 Docker image/container/volume/network。一个完全位于临时目录、使用 mock subprocess 的结构探针只证明 BASE 的 Easy Install 会生成 Compose、`up --force-recreate`、再执行 migrate；它不是 Docker 端到端复现。

因此：

- 目标 run 的 before/after artifact chain 不存在；
- 多个已被上游分别验证的故障模式会产生同样的“旧 hash 被引用、实际文件不存在/不匹配”表象；
- 当前 BASE 与 issue 发生时的 Easy Install 实现不同；
- implementation gate 保持关闭，不提出猜测性 repair。

## A1-2｜确认标准与 first-bad 定义

本调查把“资源缺失”定义为同一逻辑 bundle 在下列链条上首次出现不一致，并且 frontend 直接请求对应 URL 返回失败：

```text
apps/ref 输入
  → build 生成的 hashed files + assets.json
  → image layer 中的文件
  → runtime copy/symlink
  → sites volume 看到的 manifest/files
  → Redis assets_json
  → HTML 引用的 hashed URL
  → frontend Nginx /assets try_files
  → 外层 Traefik 或其他 reverse proxy
```

first-bad step 必须由同一次升级的相邻两个观测点确定：前一层仍为期望的 after 值，后一层首次保留 before 值、缺文件或返回错误。仅凭浏览器页面无样式或 Nginx 404，不能区分生成失败、错误镜像、persistent manifest、缓存或代理。

## A1-3｜直接 issue 证据与缺口

[Bench #1713](https://github.com/frappe/bench/issues/1713) 报告的流程为：更新一个未固定 commit 的 `frappe_docker/main`，修改自定义 app 描述，使用可变 `latest` tag 重建，再调用 Easy Install `upgrade`。正文说初次 deploy 正常，升级后登录不可用且 frontend 报资源 404。

### A1-3.1 已有证据

| 证据 | 结果 |
| --- | --- |
| Issue 元数据 | 2026-05-13 创建；open；0 comments；无 maintainer 复现 |
| 附件 | 登录 HTML 可见但无正常样式；不能读出具体 bundle hash、HTTP hop 或 image/volume 状态 |
| 报告的 app 描述 | 使用 `version` 字段；BASE 的 `bench/app.py:1071-1079` 只读取 `branch`，因此报告中的目标 ref 不会由该代码路径使用 |
| 报告的镜像标识 | `latest`；无 immutable digest |
| 报告的 `frappe_docker` 状态 | 只说 pull `main`；无 SHA、tag、pull 输出或生成 Compose 的来源证明 |
| Easy Install 日志 | 正文称 build/upgrade 无报错，但未附日志或脚本 checksum/SHA |

### A1-3.2 阻止归因的必需缺失项

1. 升级前、构建后、启动后的 image ID/digest 与 app commit 列表。
2. `easy-install.py` checksum/SHA；报告发生在 BASE 的 2026-07 修复之前。
3. `frappe_docker` 实际 SHA 和生成后的 Compose，而不是“main”这一移动引用。
4. frontend/backend 的 image ID、`Config.Volumes`、entrypoint 与 mounts。
5. 两侧 `sites/assets` 的 `readlink`、manifest digest 和 bundle 文件名。
6. Redis `assets_json` 的 digest，以及 HTML 中引用的 bundle hash。
7. 同一 asset URL 对 frontend 直连和公网入口的状态码。
8. 升级前可工作的同一组 artifact 值。

没有这些数据，无法知道升级是否真的换了镜像，也无法知道 404 请求的是旧 manifest、旧 cache 还是根本未被构建进镜像的 app asset。

## A1-4｜BASE Easy Install 的实际边界

### A1-4.1 代码路径

| 边界 | BASE 行为 | F-18 含义 |
| --- | --- | --- |
| `easy-install.py:46-57` | 下载 `frappe_docker/main.zip`，未 pin commit/tag | 新安装的生成输入随时间变化 |
| `easy-install.py:193-210` | 目录存在就不刷新；仅缺目录时下载 | upgrade 使用哪个 `frappe_docker` 取决于本地遗留状态 |
| `easy-install.py:147-175` | `.env` 固定写 `PULL_POLICY=missing` | 同名本地/远端 tag 不等于已拉取新 digest |
| `easy-install.py:235-237, 359-378` | 先接收 CLI image/tag，existing `.env` 分支随后用已存 `CUSTOM_IMAGE`/`CUSTOM_TAG`/`ERPNEXT_VERSION` 覆盖 | 单凭 upgrade CLI 不能证明 image ref 改变 |
| `easy-install.py:381-417` | 由本地 `frappe_docker` 生成扁平 Compose | manifest/volume/proxy 语义来自外部仓库，而非 Bench 内置模板 |
| `easy-install.py:419-442` | `up --force-recreate --remove-orphans -d`，无显式 `pull` | 会重建 container，但不证明获得了新 image |
| `easy-install.py:496-515` | 启动后只调用 `bench --site all migrate` | Easy Install 没有显式 asset copy、asset hash 校验、cache parity 校验或 HTTP static-asset gate |
| `easy-install.py:841-889` | BASE 已用 BuildKit `apps_json` secret；未传上游 `CACHE_BUST` | secret 内容变化不一定使 Docker build cache 失效 |
| `easy-install.py:932-939` | `--force-pull` 删除本地 `frappe_docker` 后重新下载 main | 该选项改变模板来源，但仍不 pin SHA |

### A1-4.2 临时结构探针

使用要求的解释器 `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python`，在 `TemporaryDirectory` 中导入 BASE 脚本，mock 容器运行时，并给 existing `.env` 提供纯占位数据。探针 exit 0，观察到：

- 请求的新 image/tag 没有替换 existing `.env` 中的旧 image/tag；
- `PULL_POLICY` 仍为 `missing`；
- 依次产生 3 个 subprocess 边界：Compose config、Compose up、backend migrate；
- up argv 含 force-recreate/remove-orphans，但无 pull；
- argv 中无显式 asset/build step。

这只确认 orchestration 形状；mock 没有 Docker image/volume/cache/Nginx 语义，不能作为 F-18 复现。

### A1-4.3 CI 覆盖缺口

`.github/workflows/easy-install.yml:29-37` 只覆盖 fresh `build --deploy`，随后验证 app 列表和 `/api/method/ping`。它没有：

- 用 image A 部署后再用 image B upgrade；
- 比较 before/after image digest；
- 请求 HTML 实际引用的 hashed CSS/JS；
- 比较 `assets.json`、Redis `assets_json` 与 frontend 文件；
- 保留 volume 后执行第二次构建。

所以当前 CI 通过不能排除 F-18。

## A1-5｜可产生同一症状的独立上游比较项

以下都是诊断 comparator；没有一项被提升为 #1713 的实际原因。

### A1-5.1 Generation：Bench 与 `frappe_docker` 的 BuildKit secret 合约曾断裂

`frappe_docker` commit [`ae275df`](https://github.com/frappe/frappe_docker/commit/ae275df16173dd2778146fc241baef7cb9ffabae) 在 2026-04-05 把 `APPS_JSON_BASE64` build arg 改为 BuildKit secret。Issue 创建时，Bench develop 的时间点 commit 是 `08ccbf61347f67fe42d3de845956814f111250e8`，仍只传旧 build arg；同一时点 `frappe_docker/main` 为 `cec5b935460eb09a85fb3c32cba798a6fcf88845`，已要求 secret。

在这一组合下，Containerfile 找不到 secret 时把 `APP_INSTALL_ARGS` 留空，镜像可成功构建但不包含 app 描述中的额外 apps。这是确定存在过的 integration gap。Bench commit [`61aa0ab`](https://github.com/frappe/bench/commit/61aa0abd235df98bd3b82cb9304f45369c65dd6a) / [PR #1724](https://github.com/frappe/bench/pull/1724) 在 2026-07-02 才改成 `--secret` 并让 build failure fail-fast；BASE 已包含该修复。

若 #1713 实际使用上述两个 SHA，最早坏点会在 generation/image contents：新 image 的 app 列表和 asset 从一开始就不完整。但 issue 没有 Easy Install SHA、image 内 app 列表或 build layer 输出，不能证明该条件成立。

另一个 generation 不确定性是报告中的 app JSON 使用 `version`，而 `bench/app.py:1071-1079` 自 2022 年起读取的是 `branch`。因此报告声称的目标 app ref 与实际 build ref 不能视为相同。

### A1-5.2 Build cache：secret 内容不参与 cache key

当前 `frappe_docker` 官方文档 `docs/03-production/06-automated-builds-and-deployment.md:28-48` 明确说明：BuildKit secret 内容不进入 layer cache key；只改变 apps JSON 可能复用旧的 `bench init` layer，上游通过 `CACHE_BUST` 提供显式失效输入。BASE `easy-install.py:869-878` 未传该 build arg。

预测：若这是 first-bad，before/after image digest 或 image 内 app commit/asset hash不会按请求改变，但 volume、cache、proxy 可能彼此一致。#1713 没有这些值。

### A1-5.3 Volume / manifest：`frappe_docker` v3.0.1 的已知回归

[`frappe_docker` PR #1879](https://github.com/frappe/frappe_docker/pull/1879) 在 v3.0.1 中由 commit `63f5169610e483770069061aa99040aeaaa13bce` 从 custom/production image 移除了 nested `sites/assets` VOLUME，却仍把 assets 放在 parent `sites` 下。首次创建会把 image A 的 manifest 写入 named sites volume；随后 image B 重建时非空 persistent volume 不会被 image 内容刷新。此时 app asset symlink 的目标来自 image B，而 volume 中真实 `assets.json` 仍可能是 A。

[Issue #1883](https://github.com/frappe/frappe_docker/issues/1883) 给出了可区分的官方现场：

```text
volume assets.json = A
HTML / Redis        = A
frontend actual file = B
```

另一名用户复核了同样的 A/A/B，并在 manifest 与 cache 对齐后恢复。评论还明确提到该现象曾通过 `bench/easy-install.py upgrade` 出现。

[`frappe_docker` PR #1894](https://github.com/frappe/frappe_docker/pull/1894) / merge `5cdd428a665214ea7d058250ffadabae4ae91226`（核心实现 commit `64e6536592bbdefc3ec046bb0bfa2916debc3ba6`）在 v3.2.0 把 assets 移到 image-layer 路径，并在 container startup 将 `sites/assets` 重建为指向该路径的 symlink。当前官方 [How Assets are handled](https://github.com/frappe/frappe_docker/blob/main/docs/08-reference/07-how-assets-are-handled.md) 也把 stale volume 与 manifest mismatch 列为旧设计问题。

但 #1713 创建时的 `frappe_docker/main`（`cec5b93`）已经包含 v3.2.0 的该修复。如果报告者所述 `git pull` 成功且生成/运行的确是这个版本，那么 v3.0.1 回归不是最早坏点；如果实际 Compose/image 仍旧，则又可能成立。缺少 SHA、image config、mount/readlink，无法二选一。

### A1-5.4 Cache：Frappe v16 的 `assets_json` 可在 migrate/clear-cache 后保留旧值

[Frappe issue #39812](https://github.com/frappe/frappe/issues/39812) 记录了 v16 中标准 `frappe.clear_cache()` 没有删除 bench-level `assets_json`；Docker image/manifest 已更新时，HTML 仍可从 Redis 得到旧 hash。[PR #39986](https://github.com/frappe/frappe/pull/39986) 于 2026-06-15 merge `46c259a78fade6268a68088d7e3120a1e6e6635d`，把 bench cache keys 纳入 full cache clear。

#1713 发生在该修复之前；Easy Install BASE 的升级尾部也只是 migrate。但是 issue 没有 Frappe commit、Redis key digest、disk manifest 或 HTML hash，故只能列为相容预测：

```text
image / volume manifest = B
frontend file           = B
Redis / HTML            = A
```

### A1-5.5 Reverse proxy：当前证据没有把错误定位到代理

当前 `frappe_docker` Nginx template 的 `/assets` 使用 `try_files $uri =404`，root 为 `sites`；它会如实把不存在的 hash 返回 404。HTTPS override 中 Traefik 只把 host rule 路由到 frontend 8080。没有“frontend 直连 200、公网入口 404”的成对请求，也没有路由/access log，因此不能把 reverse proxy 判为 first-bad；同样也不能完全排除报告者环境中的额外代理。

## A1-6｜Before / after artifact map

`?` 表示 #1713 未提供。右栏是能区分故障层的观测，不是 repair。

| 阶段 | 升级前应捕获 | 升级后应捕获 | #1713 | 可定位的 first-bad 签名 |
| --- | --- | --- | --- | --- |
| 输入/provenance | Easy Install SHA；`frappe_docker` SHA；apps file hash/ref | 同类值 | ? / main / mutable refs | 目标 ref 与 builder 实际 ref 不同 → 输入/生成 |
| Generation | app commit；logical bundle → hash；builder `assets.json` digest | 同类值 B | ? | 请求 B，但 builder 仍 A 或缺 app → generation/cache layer |
| Copy/baked path | image 内 `sites/assets` 或 baked path digest/readlink | 同类值 B | ? | builder B、final stage 缺失/仍 A → copy/final image |
| Image identity | service image digest；Volumes；Entrypoint | 新 digest；预期 volume/symlink contract | mutable `latest`；无 digest | digest 不变 → image selection/pull/build cache |
| Compose | 完整渲染来源 SHA；image；mount target；pull policy | 同类值 | ? | image B 已有、Compose 仍 A 或错误 mount → manifest/orchestration |
| Runtime mount | backend/frontend image ID；mount source；`sites/assets` readlink | 同类值 | ? | backend 与 frontend 不同 image/mount → image/volume |
| Volume manifest | `assets.json` digest A | digest B | ? | image manifest B、volume manifest A → volume persistence |
| Actual file | frontend 上 manifest 所指 bundle A 存在 | bundle B 存在 | 只称 404 | manifest B、file 缺失 → generation/copy/image；manifest A、file B → volume |
| Redis cache | `assets_json` digest A | digest B | ? | disk B、Redis A → cache |
| HTML | 实际引用 hash A | 实际引用 hash B | ? | Redis B、HTML A → web/cache 层 |
| Frontend direct HTTP | 对 HTML 引用 URL 为 200 | 为 200 | ? | file 存在但 direct 404 → Nginx/path/permission |
| Public HTTP | 与 direct 相同 | 与 direct 相同 | 仅最终页面 | direct 200、public 404 → 外层 proxy |

## A1-7｜目标 first-bad-step 结果

**未定位。**

按当前证据，最早可验证的目标状态甚至早于 asset generation：无法证明升级请求换成了预期 app ref 或新 image digest。后续所有层都没有同一次 run 的 before/after 值。

历史比较项的 first-bad 只能条件化表达：

| 条件 | 条件成立时的 first-bad |
| --- | --- |
| Issue-time Bench 只传旧 build arg、issue-time `frappe_docker` 只读 secret | generation：自定义 apps 未进入 image |
| secret 内容变化但 cached `bench init` layer 被复用 | generation/build cache：image 内容未随输入改变 |
| v3.0.1 asset layout + non-empty parent sites volume | volume manifest：A 被保留而 image files 已为 B |
| disk manifest/files 均为 B、Redis/HTML 仍为 A | cache：`assets_json` 未失效 |
| frontend direct 200、公网 404 | reverse proxy |

这些条件不能从 #1713 的截图或 404 描述中判定。

## A1-8｜只读诊断建议（不包含修复）

在原环境再次发生前后，应一次性保存以下 bundle；命令需要用实际 project/container/site 占位替换，但不要采集 `.env` 内容、container environment、密码 argv 或认证 URL：

1. Provenance：`sha256sum easy-install.py apps.json`；`git -C frappe_docker rev-parse HEAD`；保存 Easy Install 与 Docker build 的完整退出码和非敏感日志。
2. Image selection：`docker compose ... config --images`；记录各 service 的 container image ID；记录目标 image 的 repo digest、`Config.Volumes` 与 entrypoint。
3. Mount contract：只导出 frontend/backend 的 image ID 和 mounts；分别记录 `readlink sites/assets`，不要导出 container env。
4. Artifact parity：在 image、backend、frontend 三处对 `assets.json` 做 digest；从 manifest 选一个登录页实际引用的 CSS 和 JS logical key，记录各自 hashed filename 与文件 digest。
5. Cache parity：对 Redis `assets_json` 的序列化值只做 digest，不输出原值；与 disk manifest digest、HTML 引用 hash 对照。
6. HTTP boundary：保存登录 HTML 引用的实际 asset URL；对同一 URL 分别从 frontend 直连与公网入口执行 HEAD/GET，记录 status、content type、响应 hop 与时间戳。
7. Logs：仅截取该 URL/时间窗的 frontend access/error log 与外层 proxy access log。
8. 重复性：在 pin 住两个 image digest 和同一 persistent volume 的隔离 project 中运行至少两次 A→B；每次比较上表全部 artifact。

上述诊断不会修改 cache、manifest、volume 或容器内容。本报告不建议复制 asset、清 cache、删除 volume、重建镜像或改代理，因为这些动作会破坏 first-bad 证据且当前状态未达到实现门槛。

## A1-9｜Implementation gate

**Gate：CLOSED。**

不修改 `easy-install.py`、生产代码或测试。打开 gate 至少需要同时满足：

1. 使用 pin 住的 Easy Install SHA、`frappe_docker` SHA、image A/B digest 和隔离 project；
2. A→B 连续两次出现同一失败；
3. A1-6 中相邻层能确定唯一 first-bad；
4. 证明该 first-bad 在 BASE 仍存在，而不是 `61aa0ab`、`frappe_docker` v3.2.0 或 Frappe `46c259a` 已修的历史状态；
5. ownership 明确：Bench 只修自身 orchestration/contract/test，image/volume 交 `frappe_docker`，`assets_json` 失效交 Frappe，外层路由交相应 proxy。

即使将来打开 gate，回归 seam 也必须是“保留 sites volume 的 image A→B upgrade + manifest/cache/file/HTTP parity”，不能只测 fresh deploy 或 `/api/method/ping`。

## A1-10｜R3 跨范围观察（与 F-18 因果独立）

R3 报告指出：BASE 的 `easy-install.py:create_site` 把两个敏感值放进 child-process argv；child 失败时 `logging.error(..., exc_info=True)` 并把异常对象交给终端输出，而 `CalledProcessError` 可以渲染其原始 argv。该路径可能把敏感 argv 带入 `easy-install.log` 或终端。

本报告只记录 ownership handoff，不展示任何真实值、示例值或完整 operational argv，也不把它误认为静态资源 404 的原因。它属于独立的 F-04 安全修复门槛，应由 `easy-install.py` owner 使用脱敏异常表示处理。

## A1-11｜执行过的命令与退出结果

| 命令/探针 | Exit | 结果 |
| --- | ---: | --- |
| `git status --short --branch`、`git rev-parse HEAD`、branch/base ancestor check | 0 | worktree 初始 clean；HEAD 精确为 BASE；分支正确 |
| `nl`/`rg`/`git blame`/`git log`/`git show` 检查 BASE | 0 | 建立 Easy Install build→compose→up→migrate 边界和历史 |
| 沙箱内首次 clone 官方 `frappe_docker` | 128 | DNS 被 sandbox 阻止；没有产生 worktree 修改 |
| 经批准 clone 官方 `frappe_docker` 到唯一临时目录 | 0 | HEAD `c004361e790125ed13aaa933d11f7838711a8960`；用于只读 history/docs 分析 |
| GitHub public API：Bench #1713/#1724、`frappe_docker` #1353/#1883/#1879/#1894、Frappe #39812/#39986 | 0 | 获取官方 issue/PR 元数据、评论和 patch；#1713 为 0 comments |
| 下载并检查 #1713 附件到唯一临时文件 | 0 | 只证明无样式登录页；没有可用于定位的 hash/log |
| 指定 venv Python + `TemporaryDirectory` + mocked subprocess | 0 | existing env 优先、无 pull、无显式 asset step；仅结构证据 |
| `docker version --format ...` | 1 | client `29.5.2` 可用；daemon socket 不存在 |
| Docker image/container/volume/network 实验 | 未运行 | 遵守安全边界；无 host install、无 daemon 启动、无 cleanup |
| 末次 `git status` 与 worktree log 检查 | 0 | 写报告前仍 clean，且未在 worktree 产生 `easy-install.log` |

所有 Python 调查探针均使用 `/Users/mac/dev/frappe-bench/.orchestration/venv/bin/python`。临时输入均为占位数据，报告不保留其 payload。

## A1-12｜剩余 unknowns

1. #1713 实际运行的 `easy-install.py` 版本/checksum。
2. 报告中的 `git pull` 是否成功，以及实际 `frappe_docker` SHA。
3. 初始 deploy 与 upgrade 的 builder cache 命中、app commit 和 image digest。
4. 报告中的 `version` 字段是否就是实际 file，还是 issue transcription。
5. Existing `.env` 中的 image/tag 是否与 CLI 请求相同；不读取该文件是为了避免敏感信息暴露。
6. frontend/backend 是否使用同一 image ID。
7. image 是否包含预期 ERPNext/CRM apps 和对应 assets。
8. runtime 是旧 nested anonymous assets volume、parent sites volume，还是 v3.2 symlink contract。
9. disk `assets.json`、Redis `assets_json`、HTML 引用和实际 frontend 文件分别是哪一代 hash。
10. 404 在 frontend 直连已经存在，还是只在外层 proxy 出现。
11. Frappe image 是否包含 2026-06-15 的 cache fix。
12. 报告者是否在 build/upgrade 之间复用了旧的 mutable `latest` 或旧 builder layer。

在这些 unknowns 被同一次 A→B run 的 artifact bundle 关闭前，F-18 维持 **INSUFFICIENT EVIDENCE**。
