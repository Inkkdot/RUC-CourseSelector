<div align="center">

# 🎓 RUC Course Selector

**中国人民大学选课全能助手 · 实测放号规律洞察 · 可视化控制台 · 扩展生态**

<p>
  <a href="https://github.com/Inkkdot/RUC-CourseSelector/actions"><img alt="CI" src="https://github.com/Inkkdot/RUC-CourseSelector/actions/workflows/ci.yml/badge.svg" /></a>
  <img alt="模式" src="https://img.shields.io/badge/选课模式-API%20%7C%20点击确认%20%7C%20混合兜底-38bdf8" />
  <img alt="控制台" src="https://img.shields.io/badge/界面-本地可视化%20Web%20控制台-22c55e" />
  <img alt="观测" src="https://img.shields.io/badge/观测-全校放号规律只读分析-f59e0b" />
  <img alt="平台" src="https://img.shields.io/badge/平台-Windows%20%7C%20macOS%20%7C%20Linux-64748b" />
</p>

<p>
  <a href="#-人大教务选课机制实测探明">教务机制探明</a> •
  <a href="#-多功能全景">多功能全景</a> •
  <a href="#-场景速选指南">场景速选</a> •
  <a href="#-快速上手">快速上手</a> •
  <a href="#-进阶与扩展">进阶与扩展</a> •
  <a href="#-文档与致谢">文档与致谢</a>
</p>

</div>

---

> [!WARNING]
> **合规与使用须知**
> - 本工具**仅面向时间优先（可选可退、即选即得）**的选课阶段，自动化选课可能违反学校相关规定，请使用者自行评估并承担一切风险。
> - **严禁且不包含**任何验证码识别/绕过、明文密码自动登录或突破登录墙逻辑；所有登录操作均由你在浏览器中手动完成。
> - 本机运行产生的 `.data/` 与 `.env` 包含个人会话信息，**切勿分享给他人或提交至代码仓库**。

---

## 🔍 人大教务选课机制实测探明

基于 `2026-2027-2` 常规学期「即选即得」阶段的只读观测与真实对照实验，本项目系统探明了以下关键行为——**很多选课脚本之所以失效、误停或漏抢，根源都在这里**：

### 1. 认证门户、校外可达性与 IP 绑定
- **新门户与免验证码选课**：统一认证已迁移至新门户（`cas.ruc.edu.cn` / `my.ruc.edu.cn` 体系），选课主页面**本身无验证码**。
- **校外公网直连**：实测 `jw.ruc.edu.cn`、`cas.ruc.edu.cn`、`my.ruc.edu.cn` 均可**校外公网直连，无需校园网 VPN**。
- **会话寿命与出口 IP 绑定**：登录后签发约 **12 小时**的会话令牌，支持官方无感续期与勾选「7 天内自动登录」；但令牌对出口 IP 敏感——**切换代理/节点会导致旧会话瞬间提示 `token无效`**。

### 2. 放号规律真相：退课释放 vs 人工扩容
通过对全校 **30 个课程分类 / 262 门课程**的连续低负载只读观测，我们发现了两套完全不同的余量变化机制：

| 余量来源 | 实测时间规律 | 典型现象 | 对抢课策略的启示 |
| :--- | :--- | :--- | :--- |
| **退课名额释放** | **高度集中于整 5 分钟（尤其整 10 分钟）边界**，实测满员放出 `6/6`（100%）落于边界 ±30s 内，**中位延迟约 2 秒** | `12:10:02`（批量 3 门）、`12:15:02`（批量 2 门）、`12:50:02`、`12:50:05` | 在整 5 分钟前后 ±30s 集中监控即可精准覆盖绝大部分退课放号，避免全天无效高频请求 |
| **教务人工扩容** | **非整点即时生效**，不卡 5 分钟边界 | `12:08:22`（120→150）、`12:22:03`（140→150）、`12:51:38`（140→150，伴随数秒缓存重建） | 重点盯防可能临时扩班的热门课时，可按需切换至全时段温和轮询 |

### 3. 前端弹窗机制与官方错误码（i18n）真相
- **「确认选课?」只是前端弹窗**：点击「选课」后的确认框不会追加额外签名或验证码。经**无冲突余量课实选 + 立即退选**对照验证，直接调用提交接口同样 **100% 生效并立即入库**（往返仅约 `100–130 ms`），退选后课表可精确复原。
- **「时间冲突」在前端先拦了一遍**：浏览器会先拉取课表在本地比对周次/节次，撞时间直接弹提示而不再发请求；直调接口时后端同样会做终态校验。
- **网页中文提示 vs 后端英文键名**：教务系统采用前后端分离的多语言字典——**后端返回的是英文键名，前端查字典后才弹出中文**！

| 后端原始 `errorCode` | 网页弹出中文含义 | 正确处理策略 |
| :--- | :--- | :--- |
| `eywxt.save.stuLimit.error` | 选课人数已经到达上限 | **继续持久监控**下一轮放号（切勿误判为未知错误停机） |
| `eywxt.save.xkrsDyPkrs.error` | 该课程限选人数已满 | 继续监控 |
| `eywxt.save.cantXkByCopy.error` / `eywxt.stuIsAlreadyXk.error` | 无法重复选课 / 已选该课程 | 视为已完成并移出目标列表 |
| `eywxt.save.kbCt.error` | 上课时间冲突 | 立即停止该门课并明确告警 |
| `eywxt.save.xfLimit.error` / `msLimit.error` / `zmsCckz.error` | 学分 / 门数超过上限 | 视为限制完成并提醒 |
| `security.httpstatu.401.3011` ~ `3031` | 在线人数/终端过多，建议重试 | **退避重试**（切勿误判为登录过期） |
| `security.httpstatu.401.1006` | 登录已过期（token 无效） | 触发自动续期 / 告警等待热重载 |
| `HTTP_STATUS.429` | 网络繁忙，请稍后再试 | 尊重限流头自动退避 |

> 本项目已内置官方 `errorMessage.zh_CN.json` 中全部 **31 条**选课相关错误码映射与中文参数插值翻译，日志和提醒直接展示清晰中文。

### 4. 多级子分类与低限流阈值
- 诸如「通识核心课」等大类下包含多个子分类，查询与抢课必须按 **`大类 + 子分类`** 精准区分，否则会查错课程列表。
- 实测教务网关查询配额宽松（达数千次/30 秒）；本项目的全校只读观测默认仅约 **1.5 次/秒**（约每 20 秒扫全校一圈），不到限额的 **1.2%**，且实测连续 3 次间隔 `0.25s` 的提交均平稳返回。

---

## ✨ 多功能全景

```mermaid
flowchart LR
    Login["👤 浏览器手动登录\n（可选 7 天自动登录）"] --> Hub["🎛️ 统一本地配置与会话"]
    Hub --> S["🎯 自动定位抢课\n按课程编号 / 教学班号 / ID\n支持子分类自动区分"]
    Hub --> O["📊 全校放号规律观测\n100% 只读差分采样\n整 5/10min 富集与昼夜报告"]
    Hub --> G["🖥️ 本地 Web 控制台\n查课加课 · 功能开关\nSVG 图表 · 实时日志"]
    S --> M["⚡ 三种提交模式\n极速 API / 自动点击确认 / 混合兜底\nsafe 单次 · burst 连击"]
    S --> E["🔔 提醒与扩展生态\n飞书/钉钉/Bark Webhook\n桌面提示音 · CSV 导出 · 自定义钩子"]
    O --> E
```

### 六大核心能力

1. **🎯 按编号跨全校自动定位 & 热重载**
   - 无需提前手动翻分类或抓包点选课——直接输入 **课程编号（`kcbh`）**、**教学班号（`kth`）** 或 **教学班 ID**，自动扫描全校分类并精准区分「通识核心课」等子分类。
   - 当同一课程编号对应多个教学班时，会列出全部班号并防止误加；运行时新增/修改目标自动无重启热重载。
2. **⚡ 三种提交模式 + 连击策略**
   - **`api` 模式**（默认）：直接提交，延迟低、不依赖浏览器常驻，最适合服务器挂机。
   - **`click` 模式**：自动在页面表格定位课程行 → 点击「选课」→ **自动点击「确认选课?」弹窗「确定」** → 读取结果提示。
   - **`hybrid` 模式**：优先走极速 API，遇到未知异常自动回退到浏览器点击确认兜底。
   - 配合 **`safe`（单次）** / **`burst`（连击）** 策略，发现余量即刻把握机会。
3. **📊 全校放号规律只读观测与统计分析**
   - 100% 只读差分采集（**绝不调用选/退课接口**），自动识别满员放出（`full_to_open`）、未满退课（`open_drop`）、抢满（`open_to_full`）与临时扩容（`capacity_up`）。
   - 一键生成统计报告：整 5/10 分钟边界富集比、放号延迟分位数（`p10`/`median`/`p90`）、批量释放均值、30 秒分桶、`minute % 10` 以及昼夜（07–23 vs 23–07）对比。
4. **🖥️ 离线本地可视化 Web 控制台**
   - 无需安装桌面框架、完全不依赖外部 CDN：打开浏览器即可完成会话健康检测、按编号查课与一键加课、启停抢课/观测、可视化拨动开关、查看原生 SVG 放号柱状图与脱敏日志。
   - 仅绑定本机回环地址，附带随机 CSRF 令牌保护，且永不向界面回传任何令牌或 Cookie 原文。
5. **🧩 11 项功能开关与隔离插件体系**
   - 演练模式（`dry_run`）、连击、自动续期、静默重登、会话/目标热重载、Webhook、防休眠、插件等全部支持开关化即时管理。
   - 内置**桌面提示音**（`desktop_beep`）与**放号 CSV 导出**（`csv_exporter`），支持自行放入钩子扩展且单插件报错绝不拖垮主流程。
6. **💻 本机笔记本 & ☁️ 云端服务器双栖运行**
   - **本机模式**：Windows 原生防休眠 + 一键双击启动脚本，数据完全留在个人电脑。
   - **云端模式**：提供 `systemd` / Docker 开机自启模板与会话同步脚本，固定出口 IP、极低内存占用（约 25 MB），也可通过 SSH 隧道安全打开云端 Web 控制台。

---

## 🧭 场景速选指南

| 你想做什么 | 推荐方式 | 关键优势 |
| :--- | :--- | :--- |
| **第一次上手，想点点鼠标直观操作** | 双击 [`scripts/start_gui.bat`](scripts/start_gui.bat) 或运行 `uv run main.py gui --open` | 零门槛查课、加课、看图表、切开关 |
| **在自己笔记本上盯几门心仪课程** | `run --submit-mode hybrid --cdp-port 9222 --keep-awake` | 极速 API + 点击确认双保险 + 防休眠 |
| **全天候无值守抢退课放出（如烘焙/热门通识）** | 云端部署 `systemd` / Docker + `--schedule window_24h_5min --strategy burst` | 精准命中整 5 分钟放出、固定 IP、自动续期 |
| **研究全校放号时间与扩容规律（不动课表）** | `observe` + `analyze`（可叠加 `csv_exporter` 插件） | 100% 只读、超低负载、支持 Excel/Pandas 二次分析 |

---

## 🚀 快速上手

> 运行前提：本机已安装 [`uv`](https://docs.astral.sh/uv/) 以及 Chrome 或 Microsoft Edge（仅首次登录采集时需要）。

### 1. 一键打开可视化控制台（最推荐）
- **Windows**：双击 [`scripts/start_gui.bat`](scripts/start_gui.bat)
- **macOS / Linux**：运行 `./scripts/start_gui.sh`
- 或在终端执行：
  ```bash
  uv sync
  uv run main.py gui --open
  ```
启动后会自动打开 `http://127.0.0.1:18080/`，先点击右上角完成一次登录与会话检测，即可查课、一键加入并启停任务。

### 2. 命令行按课程编号抢课
```bash
# ① 首次登录采集会话（建议在统一认证页勾选“7天内自动登录”）
uv run main.py choose --observe-only

# ② 按课程编号(kcbh) / 教学班号(kth) / 教学班ID 查找（可先加 --dry-run 预览）
uv run main.py add --code 21060944 --dry-run
uv run main.py add --code 00410448089

# ③ 查看目标与校验会话
uv run main.py list && uv run main.py check

# ④ 启动抢课（支持 --dry-run 演练、--submit-mode api/click/hybrid、--keep-awake 防休眠）
uv run main.py run --schedule window_24h_5min --strategy burst --submit-mode api --watch-session --watch-targets --keep-awake
```

### 3. 全校放号规律只读实验
```bash
# 低负载只读轮询全校分类（约 1.5 次/秒，绝不触发选/退课）
uv run main.py observe --interval 4.0 --rps 1.5 --watch-session

# 生成统计报告（或加 --json 导出给其他分析工具）
uv run main.py analyze
```

---

## 🧰 进阶与扩展

<details>
<summary><b>功能开关与配置管理（点击展开）</b></summary>

配置持久化在 `.data/config.json`，优先级：`命令行参数 > 环境变量 (RUC_*) > .data/config.json > 内置默认`。

```bash
uv run main.py config show
uv run main.py config set features.enable_dry_run true
uv run main.py config set features.enable_keep_awake true
uv run main.py config set submit_mode hybrid
uv run main.py config set enabled_extensions desktop_beep,csv_exporter
uv run main.py config reset
```
可选环境变量模板见 [`.env.example`](.env.example)。
</details>

<details>
<summary><b>编写自定义扩展插件（点击展开）</b></summary>

在 `.data/extensions/my_hook.py` 放入任意 Python 文件，按需实现任意钩子（支持同步或异步）：

```python
EXTENSION_INFO = {
    "name": "my_hook",
    "description": "我的自定义提醒扩展",
}

def on_available(payload: dict) -> None:
    print("发现余量：", payload["class_name"], payload["message"])

def on_submit_result(payload: dict) -> None:
    print("提交结果：", payload["status"], payload["message"])

def on_seat_change(payload: dict) -> None:
    # observer 捕获的放号 / 退课 / 扩容事件
    pass
```
启用后在 Web GUI 即可一键开关，或运行 `uv run main.py config set enabled_extensions my_hook`。
</details>

<details>
<summary><b>服务器持久化部署与分发（点击展开）</b></summary>

- **服务器 24×7 挂机**：内置 [`deploy/ruc-course-selector.service`](deploy/ruc-course-selector.service)、[`deploy/ruc-course-observer.service`](deploy/ruc-course-observer.service)、[`deploy/Dockerfile`](deploy/Dockerfile)、[`deploy/docker-compose.yml`](deploy/docker-compose.yml) 及会话同步脚本 `deploy/sync_session.{ps1,sh}`，详见 [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md)。
- **远程打开云端控制台**：
  ```bash
  ssh -L 18080:127.0.0.1:18080 user@your-server
  ```
- **其他分发方式**：支持 `uv tool install .` 全局安装 `ruc-course` 命令，或使用 [`deploy/build_exe.ps1`](deploy/build_exe.ps1) 按需打包 Windows 单文件 EXE。
</details>

---

## 📚 文档与致谢

| 文档 | 内容说明 |
| :--- | :--- |
| [`docs/FEASIBILITY.md`](docs/FEASIBILITY.md) | 分发、本机 vs 云端、功能开关/扩展、GUI 与开源仓库五维可行性评估 |
| [`SERVER_DEPLOYMENT.md`](SERVER_DEPLOYMENT.md) | 三层会话恢复、校外公网可达性实测与服务器持久化部署指南 |
| [`DEVELOPMENT.md`](DEVELOPMENT.md) | 人大教务系统接口字段参考 |

**致谢**
- 本项目衍生自 [functionx37/RUC-CourseSelector](https://github.com/functionx37/RUC-CourseSelector)（原仓库未附带 LICENSE 文件，本项目完整保留上游来源归属且不擅自变更许可声明）。
- 协议分析参考了 [panjd123/RUC-CourseSelectionTool](https://github.com/panjd123/RUC-CourseSelectionTool)。
- 仅供学习与技术研究交流使用。
