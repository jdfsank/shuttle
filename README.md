# Shuttle

Shuttle 是本机运行的 GitHub 仓库工作台。它把 React 与 Python 源码组织成可追溯的架构图，让用户先确认要实现的行为，再批准执行范围和验证矩阵。通过检查后，可以查看差异并发布同仓草稿 PR。

## 本机启动

首版面向 macOS。准备 Git、Docker Desktop、Python 3.12、uv、Node 22 或更新版本，以及 npm。在项目根目录运行：

```sh
uv sync --python 3.12
npm --prefix web ci
npm --prefix web run build
uv run shuttle serve
```

打开 <http://127.0.0.1:8765>。开发前端时可另外运行 `npm --prefix web run dev`，Vite 会将 API 请求转发到本机 8765 端口。后端提供的交互式 API 文档位于 `/docs`。

### 连接 Claude 和 GitHub

- Claude 的认证、网关地址、模型及 effort 来自启动用户的 `~/.claude/settings.json`。支持 `env.ANTHROPIC_AUTH_TOKEN` 或 `env.ANTHROPIC_API_KEY`、`ANTHROPIC_BASE_URL`、模型映射、顶层 `model` 和 `effortLevel`。只把接入模型所需的配置传给 SDK。任务调用模型时，相关需求和源码会发送至已配置的网关。
- GitHub 使用 macOS Git 凭证钥匙串。已有 github.com 的 HTTPS 凭证可直接使用。需要配置时运行 `uv run shuttle github-login` 并按终端提示输入。公开仓库可匿名导入；向指定仓库发布草稿 PR 需要该仓库的 Contents 和 Pull requests 写权限。
- 工作台显示 SDK 配置、Docker 与 GitHub 的就绪状态。Docker 用于安装候选仓库的依赖和执行检查。首次使用配置时需要下载相应镜像与依赖。

## 从仓库到草稿 PR

1. 输入 GitHub HTTPS 仓库地址及分支，留空分支即导入其默认分支。导入固定到提交。支持 React/TypeScript、FastAPI 和 Django/DRF。点选连线可查看证据行与置信度，点选端点可浏览对应声明及处理函数。图谱按静态源码推断；DRF 方法限制来自运行时配置时，会以低置信“可能”关系保留可定位的路由与处理函数供核实，明确禁用的方法不会显示。
2. 从仓库或图节点发起任务，校订目标和可观察的验收条件。确认执行方案时检查允许修改的相对路径、约束、命令和验收编号。确认后开始修改独立工作副本。
3. 每轮在候选提交上进行只读审查和运行验证。检查可以组合 `python`、`node`、`fullstack` 或 `playwright` 工具环境与检查策略。默认根据锁文件准备依赖。也可以在确认前填写 `setup_command` 定制联网的依赖准备步骤，以及 `timeout_seconds` 设置单次检查的时间上限。测试阶段使用隔离网络。若已有自定义验收脚本，例如 `checks/orders.py`，可在相应检查中填写 `"baseline_files": ["checks/orders.py"]`。候选修改原有验收文件时，工作台会恢复基线规则再运行检查。展开检查记录可分别查看候选和基线复核的状态、退出码、日志及恢复文件。
4. 打开任务查看 diff 和检查记录。点击“创建草稿 PR”才会推送候选分支并创建 GitHub 草稿 PR。目标分支前移时会重新验证。发布失败可从原任务重试。

默认数据目录为 `~/Library/Application Support/Shuttle`，可在启动前设置 `SHUTTLE_HOME` 指定另一个独立目录。仓库副本、任务数据库、版本化确认记录和验证产物均保存在这里。每个数据目录由一个服务进程独占。

## 验证项目

```sh
uv run pytest
npm --prefix web run build
npm --prefix web exec -- playwright install chromium
npm --prefix web run test:e2e
```

后端测试使用真实 Git 工作副本验证越界写入、验收覆盖、规则保护、基线前移和发布重试。框架样例运行真实 FastAPI 和 Django/DRF 处理函数。前端交互测试在桌面和窄屏视口模拟用户。常规回归测试替换外部 Claude 和 GitHub 写操作，可独立运行。

使用真实 API 验证筛选时，先启动浏览器依赖，然后从 `web` 目录运行 `./node_modules/.bin/playwright test -c playwright.live.config.ts`。测试会启动临时数据库和独立的本机服务，校验列表内容、API 计数和刷新后的 URL。可用 `SHUTTLE_VIEWPORT=desktop` 或 `narrow` 指定单一视口，已安装本机 Chrome 时也可设置 `SHUTTLE_BROWSER=chrome`。构建步骤不会运行额外的 hash 检查。

五个预设用户任务的结果和复跑步骤见[五角色验收记录](docs/acceptance/2026-12-03.md)。
