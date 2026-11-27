# sorry

项目开发结束后，在 Agent 里发 `sorry`，即可保存本轮工作记录，同时盘点当前项目的可再生缓存、构建产物和临时文件。Agent 会列出候选、大小和清理依据。确认清单后，在 Windows 把选中的文件移入回收站。

## 安装

将 [SKILL.md](SKILL.md) 和 [scripts/sorry.py](scripts/sorry.py) 按原结构放入 Agent 实际读取的技能目录，技能文件夹命名为 `sorry`。常见的项目级路径是 `.agents/skills/sorry/`（Codex）或 `.claude/skills/sorry/`（Claude Code），个人级安装位置以实际环境为准。

```text
sorry/
├── SKILL.md
└── scripts/
    └── sorry.py
```

扫描需要 Python 3.10+ 和 Git。Windows 版通过注册表定位 Git for Windows，回收还需要同一个 Python 环境中的 `pywin32`。macOS 和 Linux 可先使用只读扫描。未初始化 Git 的项目需要 `package.json` 或 `pyproject.toml` 等项目标记。

## 使用

1. 在开发项目的对话中发 `sorry`。Codex 可显式调用 `$sorry`，Claude Code 可尝试 `/sorry`。
2. Agent 会追加项目已有的迭代史。项目缺少相应文档时会新建 `开发设计维护迭代史.md`，记录本轮起因、踩坑与解决、结果、当前进度和接手事项。
3. 查看清单并确认要处理的文件。执行前会复核清单和文件，跳过已变化的项。
4. 从结果中查看回收成功的文件，Agent 会把结果补进本轮条目。文件可从 Windows 回收站恢复，清空回收站后才释放相应的磁盘空间。

也可以在终端先做只读扫描。将下面的示例路径替换为项目的绝对路径。

```powershell
python -X utf8 scripts/sorry.py scan --root 'D:\path\to\project'
```

Windows 已用模拟项目验证逐文件回收、清单变化和文件变化处理。首次在其他机器部署时，先使用临时模拟项目验证技能触发和只读扫描。
