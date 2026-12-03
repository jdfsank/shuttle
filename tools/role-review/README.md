# Shuttle 原生独立子代理复验工具

在同一份冻结代码上连续三轮验收五个固定角色。每轮先跑全部已知回归，每个角色再由单独新建的 Codex 子代理实际试用并判定。固定任务与验收边界见 presets-fixed.json。

## 准备候选

在 Shuttle 项目里按项目 README 安装依赖并准备 Chrome、Docker 和本机模型网关。以下示例在项目根目录执行。

```sh
review_tools="$PWD/tools/role-review"
review_run="$(mktemp -d)"
.venv/bin/python "$review_tools/snapshot.py" "$PWD" "$review_run/candidate"
```

## 每轮验收

1. 建立新的轮次目录并运行完整回归。例如第一轮运行下列命令。

   ```sh
   mkdir "$review_run/round1"
   .venv/bin/python "$review_tools/full_regression.py" "$review_run/candidate" "$review_run/round1/full-regression"
   ```

2. 在 Codex 主任务使用 `collaboration.spawn_agent`，为 `novice`、`pm`、`dev`、`qa` 和 `release` 分别新建子代理。每次设置 `fork_turns="none"`，使用从未用过的 task_name。把该角色预设、下方真实命令与判定要求直接发给对应子代理。禁止读取其他聊天、记忆、旧报告或同伴判定。槽位有限时可以分批创建五人。
3. 每个子代理在自己的会话运行以下命令，按角色名替换 ROLE。使用绝对路径传递给各子代理；可通过 SHUTTLE_NODE 指定 Node。脚本为每人创建新的浏览器、数据库或 Git 样例数据。公开导入会联系 GitHub 和配置的模型网关；发布测试使用本地 Git 远端与 GitHub 写接口替身。

   ```sh
   .venv/bin/python "$review_tools/native_trial.py" "$review_run/candidate" "$review_run/round1" ROLE
   ```

4. 子代理亲自根据当前 trial.json 的输出，在自己的角色目录中写 verdict.json。字段为 verdict（PASS、FAIL、BLOCKED）、evidence（实际观察的列表）、issues（预设任务的问题列表）、limitations（验证边界）。未完成不得判通过。issues 为空表示该预设任务没有报告问题。
5. 主任务向 native_accept.py 传入轮次目录和五个实际原生子代理的名称，顺序必须是 novice、pm、dev、qa、release。名称由调度工具返回，例如 `/root/r1_novice`。

   ```sh
   .venv/bin/python "$review_tools/native_accept.py" "$review_run/round1" /root/r1_novice /root/r1_pm /root/r1_dev /root/r1_qa /root/r1_release
   ```

6. 成功后进入下一轮。任一角色失败、证据缺失或代码改变，重置连续轮数。修复产品后重新生成候选。连续三轮五人通过后，以三个连续轮次目录运行 verify_three.py，再结束评估。

```sh
.venv/bin/python "$review_tools/verify_three.py" "$review_run/round1" "$review_run/round2" "$review_run/round3"
```

完整回归保留后端输出、桌面/窄屏浏览器报告、三个预先约定的视口跳过项和真实 API 浏览器结果。native_trial.py 是试用执行器；独立子代理由 Codex 调度器新建。主任务还应核对其工具返回的名称和实际会话回复。
