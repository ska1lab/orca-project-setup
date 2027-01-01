# orca-project-setup

给已有 Git 仓库装上 Orca 自动交付流程。初始化器只使用 Python 3.11+ 标准库和 Git；启用 GitHub.com 分支保护还需登录 GitHub CLI（`gh`）并具备仓库管理权限。

## 全局安装

在 PowerShell 或 Bash 中执行：

```sh
git clone https://github.com/ska1lab/orca-project-setup.git "$HOME/.agents/skills/orca-project-setup"
```

重新加载支持 `~/.agents/skills` 的客户端。其他客户端可把整个仓库克隆到它的全局 skills 目录，或直接读取 [SKILL.md](SKILL.md)。保留 `assets` 下的隐藏目录。更新用 `git -C "$HOME/.agents/skills/orca-project-setup" pull --ff-only`，不会追改已初始化的项目。

## 在目标项目中使用

打开目标仓库，直接说：

> 用 orca-project-setup 初始化当前项目，按实际技术栈适配 CI、Agent、Skill 和 Worktree，保留已有规范。先只写本地，不发布。

也可以在项目根目录直接运行（默认只预览）：

```sh
python -B "$HOME/.agents/skills/orca-project-setup/scripts/setup.py" .
python -B "$HOME/.agents/skills/orca-project-setup/scripts/setup.py" . --apply
```

默认读取本地 `origin/HEAD`，缺失则用 `main`。目标不同时，给初始化和保护命令都加 `--branch develop`。脚本不安装项目依赖、不运行项目脚本、不提交。先核对 `git status --short -uall` 和忽略规则，再按仓库流程发布。入口文件只追加，内容相同跳过；其他同名文件不一致时整批停止，手动对照模板合并差异。初始化前建议用干净分支，撤销时只还原本次增加的文件和入口段落。

| 生成位置 | 职责 |
| --- | --- |
| `AGENTS.md`、`CLAUDE.md`、`.orca/delivery.md` | 主控入口、授权、恢复、范围与合入条件 |
| `.claude/agents/orca-{planner,reviewer}.md` | 只读规划、独立审查 |
| `.claude/skills/orca-{plan,implement,review}/SKILL.md` | 计划交接、实现自证、跨模型审查 |
| `.orca/worktree.py` | 检查、建树、首次写入前核验 PlanHead |
| `.github/workflows/orca-pr-gate.yml` | 并行模块检查，汇总成一个 `PR Gate` |

### CI 的识别范围

扫描 Git 已跟踪与未忽略的文件，按清单所在目录生成作业。默认所有模块都跑，避免共享配置变更被漏掉。每个作业都成功才放行。已有其他工作流不删除；若发现另一个显式同名门禁则停止，由维护者合并。新增技术栈或更换命令后要重新评估工作流。

| 入口 | 初始检查 |
| --- | --- |
| package.json | npm、pnpm 或 Yarn，读取锁文件、packageManager、.nvmrc、engines.node 和已有 lint、类型检查、test、build 脚本 |
| pyproject.toml、requirements.txt 或无其他清单时的 tests/test*.py | Python 3.12、pip、pytest |
| pom.xml、build.gradle(.kts) | Temurin 21，优先使用 Maven/Gradle Wrapper |
| go.mod、Cargo.toml | Go 模块测试、Rust workspace 测试 |

未识别的仓库、无可用脚本的 Node 项目或包管理器冲突会生成明确失败的占位检查。混合仓库中没有已知清单的模块需要补充。共享 workspace、父子构建、数据库、私有依赖、平台和版本约束不能只靠扫描推断；发布前按项目实际入口校准。不要在未受信任的环境直接执行仓库脚本。

### GitHub 分支保护（独立授权）

先让工作流进入目标分支并在最新提交的 **push** 事件跑绿。不要提前把不存在的检查设为必需。将下面的 OWNER/REPO 换成与 origin 一致的仓库：

```sh
python -B "$HOME/.agents/skills/orca-project-setup/scripts/protect.py" . --repo OWNER/REPO
python -B "$HOME/.agents/skills/orca-project-setup/scripts/protect.py" . --repo OWNER/REPO --apply
```

第一条只读。第二条验证 GitHub Actions 来源和检查结果后新增精确匹配目标分支的 Ruleset，并回读生效规则。要求 PR、讨论解决、分支跟上基线、`PR Gate` 成功；禁止删除和强推，不加绕过者。规则本身要求 0 个人工批准，**不会降低已有保护**。保留其他规则，不替换同名规则。权限、套餐或证据不足时停止；创建后回读失败先去 Settings → Rules → Rulesets 核实，勿盲目重试。需要撤销时仅停用本次新增的 `orca-pr-gate-分支名`。

### 开始一次自动交付

初始化不会安装或启动 Orca，不提供模型账户，也不等同于批准后续开发。需要可调度只读子 Agent、执行者和独立模型的主控；可使用现有 orca-flow 环境。示例：

> 授权你在 OWNER/REPO 自动交付 #42，仅改 src/parser 和对应测试。可建树、提交、推送任务分支、开 PR、修复和合入。由只读子 Agent 规划，orca-implement 执行；当前提交跨模型审查通过、CI 全绿且范围未越界时直接合入，不逐计划审批。禁止部署和改仓库设置。

在已提交初始化文件、已有 origin 和目标分支的干净仓库中，主控可用下面的 Git 路径（使用 Orca 原生树时不要重复创建）：

```sh
python -B .orca/worktree.py check
python -B .orca/worktree.py create 42
# 在输出的新工作区中，用定版计划记录的完整 SHA 替换 PLAN_HEAD
python -B .orca/worktree.py verify 42 --head PLAN_HEAD
```

只读规划 → 单执行者实现与自证 → PR → 并行审查与 CI → 主控复核并锁定 SHA 合入。**跨模型结论和范围由主控核验，不是 GitHub 强制检查**。任何新提交都要重新审查。没有不同模型、授权不明或检查失败时，不自动合入。详见[项目交付模板](assets/.orca/delivery.md.in)。

## 开发验证

```sh
python -B -m unittest discover -s tests -v
```

测试使用临时 Git 仓库和模拟 GitHub API，不会修改远端设置。本仓库自己的 Actions 使用生成器的 Python 门禁。
