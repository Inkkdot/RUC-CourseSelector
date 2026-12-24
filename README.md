# RUC Course Selector

<p align="center">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" />
  <img alt="Dependencies" src="https://img.shields.io/badge/Dependencies-Ultra%20Light-22c55e" />
  <img alt="Web GUI" src="https://img.shields.io/badge/Web%20GUI-127.0.0.1%20Zero--CDN-38bdf8" />
  <img alt="Platform" src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-64748b" />
  <a href="https://github.com/Inkkdot/RUC-CourseSelector/actions"><img alt="CI" src="https://github.com/Inkkdot/RUC-CourseSelector/actions/workflows/ci.yml/badge.svg" /></a>
</p>

面向中国人民大学新教务系统（`jw.ruc.edu.cn` / `cas.ruc.edu.cn` / `my.ruc.edu.cn`）的轻量级选课监控、按编号自动定位抢课与放号规律只读分析工具。支持 **零依赖本地 Web 图形化控制台**、**11 项可视化功能开关**、**本地插件扩展**、**本机笔记本防休眠** 与 **服务器持久化守护**。

> **⚠️ 合规与风险提示**
> - 选课自动化可能违反学校相关规定，使用者需自行评估并承担**一切风险**。
> - 本项目**仅适用于时间优先（可选可退、即选即得）**的选课阶段。
> - 本项目**严禁且不包含**任何验证码识别/绕过、明文密码自动登录或强行突破登录墙逻辑。
> - **切勿**向他人分享或提交 `.data/` 目录与 `.env` 文件（含会话令牌与课程请求体）。

---

## 系统架构

```mermaid
flowchart LR
    U["用户手动登录 / 7天 rememberMe"] --> B["Chrome / Edge (CDP)"]
    B --> S[".data/query-session.json (chmod 600)"]
    C[".data/config.json (11项功能开关)"] --> G["本地 Web GUI (127.0.0.1)"]
    C --> R["CourseRunner (抢课引擎)"]
    C --> O["CourseReleaseObserver (只读观测)"]
    S --> R
    S --> O
    R --> API["jw.ruc.edu.cn (HTTP Keep-Alive)"]
    O --> API
    O --> J["release-events.jsonl"]
    J --> A["Analyzer (5/10min 富集与昼夜报告)"]
    R --> E["ExtensionManager (异常隔离钩子)"]
    O --> E
    E --> P1["desktop_beep / csv_exporter / 自定义插件"]
    G --> R
    G --> O
    G --> A
```

---

## 核心特性

| 模块 | 能力亮点 |
| :--- | :--- |
| **按编号自动抢课** | 支持 `kcbh`（课程编号）、`kth`（教学班号）、`id`（教学班 ID）跨 30+ 分类检索；自动区分「通识核心课」等子分类（`kclbMapper:xxklbcode`），避免模板键冲突 |
| **零依赖本地 Web GUI** | `main.py gui --open` 启动离线单页控制台（无 CDN），支持会话检测、查课/一键加课、启停抢课与观测、功能开关、SVG 放号图表与脱敏日志 |
| **三层会话恢复** | Tier 1 官方 `/secService/kaptcha/renew` 自动续期 JWT → Tier 2 可选 7 天 `rememberMe` 静默 OAuth2 重进（遇登录墙立即中止）→ Tier 3 Webhook 告警 + 热重载 |
| **功能开关与插件扩展** | `.data/config.json` 提供 11 项开关；`extensions/` 与 `.data/extensions/` 支持异常隔离的同步/异步钩子（内置提示音与 CSV 导出扩展） |
| **放号规律只读实验** | `observe` 100% 只读差分轮询（绝不调用选/退课接口），`analyze` 自动计算整 5/10 分钟边界富集比、延迟分位数、批量均值与昼夜对比 |
| **低延迟与热重载** | stdlib HTTP Keep-Alive 连接池 + gzip + 网关限流退避 + `burst` 连击 + `--watch-session` / `--watch-targets` 无重启热重载 |
| **本机笔记本优化** | 内置 Windows 原生防休眠（`KeepAwake` / `--keep-awake`）与双击一键启动脚本 |

---

## 快速开始

### 前置要求
- Python 3.11+ 与 [`uv`](https://docs.astral.sh/uv/)
- 已安装 Chrome 或 Microsoft Edge（仅首次登录采集会话时需要）

### 方式 A：本机一键启动图形化控制台（推荐）
- **Windows**：双击 [`scripts/start_gui.bat`](scripts/start_gui.bat)
- **macOS / Linux**：运行 `./scripts/start_gui.sh`
- 或手动执行：
  ```bash
  uv sync
  uv run main.py gui --open
  ```
启动后浏览器自动打开 `http://127.0.0.1:18080/`（仅绑定本机回环地址，附带随机 `X-GUI-Token` CSRF 令牌校验）。

### 方式 B：命令行按课程编号自动抢课
```bash
# 1. 首次手动登录并采集查询/提交会话（建议勾选“7天内自动登录”）
uv run main.py choose --observe-only

# 2. 按课程编号(kcbh)/教学班号(kth)/教学班ID 检索（可先加 --dry-run 预览）
uv run main.py add --code 21060944 --dry-run
uv run main.py add --code 00410448089

# 3. 检查会话与目标列表
uv run main.py list
uv run main.py check

# 4. 启动监控（支持 burst 连击、api/click/hybrid 三种提交模式、热重载与本机防休眠）
uv run main.py run --schedule window_24h_5min --strategy burst --submit-mode api --watch-session --watch-targets --keep-awake

# 若希望保留浏览器自动点击「选课」+「确认选课?」弹窗兜底（需先开启 Chrome/Edge 远程调试端口）
uv run main.py run --submit-mode hybrid --cdp-port 9222 --watch-session --watch-targets

# 单次只读演练（绝不提交）
uv run main.py run --code 00410448089 --schedule always --dry-run --once
```

### 方式 C：全量课程放号规律只读实验
```bash
# 启动全分类低负载只读观测（默认 ~1.5 req/s，约每 20 秒扫全校一圈）
uv run main.py observe --interval 4.0 --rps 1.5 --watch-session

# 输出整 5/10 分钟边界富集比、延迟分位数、批量释放与昼夜对比报告
uv run main.py analyze
uv run main.py analyze --json
```

### 方式 D：服务器持久化运行（`systemd` / Docker）
详见 [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md)，已内置 [`deploy/ruc-course-selector.service`](deploy/ruc-course-selector.service)、[`deploy/ruc-course-observer.service`](deploy/ruc-course-observer.service)、[`deploy/Dockerfile`](deploy/Dockerfile)、[`deploy/docker-compose.yml`](deploy/docker-compose.yml) 及会话同步脚本 `deploy/sync_session.{ps1,sh}`。

> 远程查看云端 Web GUI 可直接使用 SSH 端口转发：
> ```bash
> ssh -L 18080:127.0.0.1:18080 user@your-server
> ```

---

## 本机笔记本 vs 云端服务器对比

| 维度 | 本机笔记本部署 | 云端服务器部署（华北/北京） |
| :--- | :--- | :--- |
| **登录便利度** | 极高（本地真实浏览器 + Tier 2 `rememberMe`） | 需通过 SSH 隧道在本地签发同出口 IP 会话并上传 |
| **网络与 IP 稳定性** | 切换代理/休眠会导致断线或 `token无效` | 固定出口 IP，Keep-Alive 暖连接实测约 **18–19 ms** |
| **24×7 持久性** | 需插电 + 开启 `KeepAwake` 防休眠 | `systemd` / Docker 开机自启，内存峰值约 **27 MB** |
| **隐私边界** | 数据完全留在本地电脑 | 需妥善保管 SSH 密钥与 `.data/` 文件权限 |

完整五维工程评估请参阅 [`docs/FEASIBILITY.md`](docs/FEASIBILITY.md)。

---

## 功能开关与扩展插件

配置持久化在 `.data/config.json`，优先级为：`CLI 参数 > 环境变量 (RUC_*) > .data/config.json > 内置默认`。

```bash
uv run main.py config show
uv run main.py config set features.enable_dry_run true
uv run main.py config set features.enable_keep_awake true
uv run main.py config set enabled_extensions desktop_beep,csv_exporter
uv run main.py config reset
```

### 编写自定义扩展
在 `.data/extensions/my_hook.py` 放入任意 Python 文件，按需实现以下任意钩子（同步或 `async` 均可）：

```python
EXTENSION_INFO = {
    "name": "my_hook",
    "description": "自定义提醒扩展",
}

def on_available(payload: dict) -> None:
    print("发现余量：", payload["class_name"], payload["message"])

def on_submit_result(payload: dict) -> None:
    print("提交结果：", payload["status"])

def on_seat_change(payload: dict) -> None:
    # observer 捕获的放号/退课/扩容差分事件
    pass
```

然后在 Web GUI「扩展插件」面板一键启用，或执行 `uv run main.py config set enabled_extensions my_hook`。

---

## 打包与分发

- **命令行全局安装**：`uv tool install .`（提供 `ruc-course` 命令）
- **Windows 单文件 EXE（可选）**：运行 [`deploy/build_exe.ps1`](deploy/build_exe.ps1) 生成 `dist/RUC-CourseSelector.exe`
- **环境模板**：复制 [`.env.example`](.env.example) 为 `.env` 配置可选的 Webhook 与代理

---

## 文档导航

- [`docs/FEASIBILITY.md`](docs/FEASIBILITY.md) — 分发、本机/云端、扩展开关、GUI 与开源仓库五维可行性评估
- [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md) — 新旧门户差异、三层会话恢复、公网可达性实测与服务器部署指南
- [`DEVELOPMENT.md`](DEVELOPMENT.md) — 人大教务系统接口参考文档

---

## 致谢与声明

- 本项目衍生自 [functionx37/RUC-CourseSelector](https://github.com/functionx37/RUC-CourseSelector)（原仓库未附带 LICENSE 文件，本项目保留完整来源归属且不擅自变更上游许可声明）。
- 协议研究参考了 [panjd123/RUC-CourseSelectionTool](https://github.com/panjd123/RUC-CourseSelectionTool)。
- 仅供学习与技术研究使用，使用前请确认符合所在学校相关规定。
