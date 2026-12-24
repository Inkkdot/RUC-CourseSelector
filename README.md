<div align="center">

# RUC Course Selector

中国人民大学选课监控、放号规律观测与本地管理控制台工具。

<p>
  <a href="https://github.com/Inkkdot/RUC-CourseSelector/actions"><img alt="CI" src="https://github.com/Inkkdot/RUC-CourseSelector/actions/workflows/ci.yml/badge.svg" /></a>
  <img alt="模式" src="https://img.shields.io/badge/模式-API%20%7C%20点击确认%20%7C%20混合-38bdf8" />
  <img alt="控制台" src="https://img.shields.io/badge/界面-本地%20Web%20控制台-22c55e" />
  <img alt="平台" src="https://img.shields.io/badge/平台-Windows%20%7C%20macOS%20%7C%20Linux-64748b" />
</p>

<p>
  <a href="#功能一览">功能一览</a> •
  <a href="#教务系统机制说明">教务系统机制</a> •
  <a href="#使用场景">使用场景</a> •
  <a href="#快速开始">快速开始</a> •
  <a href="#进阶配置">进阶配置</a> •
  <a href="#文档与致谢">文档与致谢</a>
</p>

</div>

---

> [!WARNING]
> - 仅适用于**时间优先（可选可退、即选即得）**的选课阶段。自动化选课可能违反学校规定，请自行评估并承担风险。
> - 不包含任何验证码识别、绕过或密码自动登录逻辑；统一身份认证由用户在浏览器中手动完成。
> - `.data/` 与 `.env` 包含个人会话信息，请勿分享或提交至仓库。

---

## 功能一览

```mermaid
flowchart LR
    Login["浏览器手动登录"] --> Hub["本地配置与会话"]
    Hub --> Sel["按编号自动抢课\nAPI / 点击确认 / 混合"]
    Hub --> Obs["只读放号观测\n整点富集与昼夜统计"]
    Hub --> Gui["本地 Web 控制台\n查课 · 开关 · 图表 · 日志"]
    Sel --> Ext["提醒与扩展\nWebhook · 提示音 · CSV"]
    Obs --> Ext
```

- **按编号自动定位**：输入课程编号（`kcbh`）、教学班号（`kth`）或教学班 ID，自动检索全校分类并区分多级子分类；支持运行时新增目标热重载。
- **三种提交模式**：支持 `api`（直接提交）、`click`（浏览器点击「选课」并自动点击确认弹窗）、`hybrid`（API 优先，异常时回退浏览器点击），可配合 `safe`（单次）或 `burst`（连击）策略。
- **全校放号观测与分析**：提供 100% 只读的余量变化观测器（不调用选/退课接口），自动区分满员放出、未满退课、抢满与扩容，输出整 5/10 分钟边界富集比、延迟分位数及昼夜分布报告。
- **本地 Web 控制台**：内置离线单页界面，提供会话状态检测、按编号查课与一键加课、任务启停、功能开关、原生 SVG 放号统计图及脱敏日志（仅绑定 `127.0.0.1`，带 CSRF 令牌校验）。
- **功能开关与扩展系统**：通过 `.data/config.json` 或界面管理 11 项功能开关；支持在 `extensions/` 与 `.data/extensions/` 挂载异常隔离的扩展钩子（内置桌面提示音 `desktop_beep` 与 CSV 导出 `csv_exporter`）。
- **多端运行**：支持 Windows 本机防休眠与一键启动脚本，也提供 `systemd` / Docker 部署模板及 SSH 隧道远程查看控制台。

---

## 教务系统机制说明

以下行为基于 `2026-2027-2` 常规学期「即选即得」阶段的公开页面与接口整理：

### 认证与网络
- 统一身份认证门户为 `cas.ruc.edu.cn` / `my.ruc.edu.cn`，选课主页面无验证码。
- `jw.ruc.edu.cn`、`cas.ruc.edu.cn`、`my.ruc.edu.cn` 均支持校外公网直连，无需校园网 VPN。
- 登录后签发的会话令牌有效期约 12 小时，支持续期接口与「7 天内自动登录」；令牌与出口 IP 绑定，切换代理出口会导致旧令牌失效。

### 分类与余量变化
- 课程目录包含多级结构（例如「通识核心课」下的多个子分类），查询模板需同时区分大类与子分类。
- 退课释放的名额集中于整 5 分钟（尤其整 10 分钟）边界结算，通常出现在整点后 0–30 秒内。
- 教务人工扩容即时生效，不限于整 5 分钟边界，触发时可能伴随数秒缓存刷新提示。
- 网关查询限流阈值较为宽松（数千次 / 30 秒）；全校观测默认约 1.5 次 / 秒（约每 20 秒完成一轮全校扫描）。

### 提交与错误码
- 页面点击「选课」后的「确认选课?」为前端弹窗；时间冲突在前端先通过课表接口预检，后端同时执行最终校验。
- 后端接口返回国际化键名，前端按语言包翻译为中文提示。本工具已内置 `errorMessage.zh_CN.json` 中的 31 条选课相关映射：

| 后端 `errorCode` | 中文含义 | 处理方式 |
| :--- | :--- | :--- |
| `eywxt.save.stuLimit.error` | 选课人数已经到达上限 | 保持监控 |
| `eywxt.save.xkrsDyPkrs.error` | 该课程限选人数已满 | 保持监控 |
| `eywxt.save.cantXkByCopy.error` / `eywxt.stuIsAlreadyXk.error` | 无法重复选课 / 已选该课程 | 移出目标列表 |
| `eywxt.save.kbCt.error` | 上课时间冲突 | 停止该门课并告警 |
| `eywxt.save.xfLimit.error` / `msLimit.error` / `zmsCckz.error` | 学分 / 门数超过上限 | 停止该门课并告警 |
| `security.httpstatu.401.3011`–`3031` | 在线人数 / 终端数过多，建议重试 | 退避重试 |
| `security.httpstatu.401.1006` | 登录已过期（token 无效） | 自动续期或等待热重载 |
| `HTTP_STATUS.429` | 网络繁忙，请稍后再试 | 限流退避 |

---

## 使用场景

| 场景 | 推荐命令 / 方式 |
| :--- | :--- |
| 图形化查课、加课与查看图表 | 双击 [`scripts/start_gui.bat`](scripts/start_gui.bat) 或运行 `uv run main.py gui --open` |
| 笔记本本地监控（含防休眠与点击兜底） | `uv run main.py run --submit-mode hybrid --cdp-port 9222 --keep-awake` |
| 服务器常驻监控 | 参考 [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md) 部署 `systemd` / Docker |
| 全校放号规律只读采集 | `uv run main.py observe --interval 4.0 --rps 1.5 --watch-session` |

---

## 快速开始

环境要求：已安装 [`uv`](https://docs.astral.sh/uv/) 以及 Chrome 或 Microsoft Edge（仅首次登录采集时需要）。

### 1. 本地 Web 控制台
- **Windows**：双击 [`scripts/start_gui.bat`](scripts/start_gui.bat)
- **macOS / Linux**：执行 `./scripts/start_gui.sh`
- 或手动运行：
  ```bash
  uv sync
  uv run main.py gui --open
  ```
启动后访问 `http://127.0.0.1:18080/`，在页面右上角完成登录采集后即可使用查课、开关与图表功能。

### 2. 命令行抢课
```bash
# 采集会话（建议勾选“7天内自动登录”）
uv run main.py choose --observe-only

# 按课程编号 / 教学班号 / 教学班 ID 查找并添加（加 --dry-run 仅预览）
uv run main.py add --code 21060944 --dry-run
uv run main.py add --code 00410448089

# 查看列表与校验会话
uv run main.py list && uv run main.py check

# 启动监控
uv run main.py run --schedule window_24h_5min --strategy burst --submit-mode api --watch-session --watch-targets --keep-awake
```

### 3. 放号规律只读观测
```bash
uv run main.py observe --interval 4.0 --rps 1.5 --watch-session
uv run main.py analyze
```

---

## 进阶配置

<details>
<summary><b>功能开关（.data/config.json）</b></summary>

配置优先级：`命令行参数 > 环境变量 (RUC_*) > .data/config.json > 内置默认`。

```bash
uv run main.py config show
uv run main.py config set features.enable_dry_run true
uv run main.py config set features.enable_keep_awake true
uv run main.py config set submit_mode hybrid
uv run main.py config set enabled_extensions desktop_beep,csv_exporter
uv run main.py config reset
```
环境变量模板见 [`.env.example`](.env.example)。
</details>

<details>
<summary><b>自定义扩展插件</b></summary>

在 `.data/extensions/` 下新增 `.py` 文件，按需实现以下任意钩子（支持同步或异步）：

```python
EXTENSION_INFO = {
    "name": "my_hook",
    "description": "自定义提醒扩展",
}

def on_available(payload: dict) -> None:
    print("发现余量：", payload["class_name"], payload["message"])

def on_submit_result(payload: dict) -> None:
    print("提交结果：", payload["status"], payload["message"])

def on_seat_change(payload: dict) -> None:
    pass
```
在 Web 控制台或通过 `main.py config set enabled_extensions my_hook` 启用。
</details>

<details>
<summary><b>服务器部署与分发</b></summary>

- **常驻服务**：[`deploy/ruc-course-selector.service`](deploy/ruc-course-selector.service)、[`deploy/ruc-course-observer.service`](deploy/ruc-course-observer.service)、[`deploy/Dockerfile`](deploy/Dockerfile)、[`deploy/docker-compose.yml`](deploy/docker-compose.yml) 与 `deploy/sync_session.{ps1,sh}`，详见 [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md)。
- **远程访问控制台**：`ssh -L 18080:127.0.0.1:18080 user@your-server`
- **其他安装方式**：`uv tool install .`（提供 `ruc-course` 命令）或运行 [`deploy/build_exe.ps1`](deploy/build_exe.ps1) 构建 Windows 单文件 EXE。
</details>

---

## 文档与致谢

- [`docs/FEASIBILITY.md`](docs/FEASIBILITY.md) — 分发、本机/云端、扩展开关、GUI 与开源仓库可行性评估
- [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md) — 会话恢复机制与服务器持久化部署指南
- [`DEVELOPMENT.md`](DEVELOPMENT.md) — 教务系统接口字段参考

衍生自 [functionx37/RUC-CourseSelector](https://github.com/functionx37/RUC-CourseSelector)（原仓库未附带 LICENSE 文件，保留完整归属且不擅自变更许可声明），接口研究参考 [panjd123/RUC-CourseSelectionTool](https://github.com/panjd123/RUC-CourseSelectionTool)。仅供学习与技术研究使用。
